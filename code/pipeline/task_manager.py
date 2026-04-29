from __future__ import annotations

import copy
import shutil
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from pipeline.introspection import (
    read_json_if_exists,
    snapshot_book_runtime,
    snapshot_stage0,
)
from stage0.service import process_source_root as run_stage0_source_root
from stage1.discovery import detect_doc_kind, discover_book_dir
from stage1.json_io import read_json, read_jsonl, to_jsonable, write_json, write_jsonl
from stage1.models import DocKind
from stage1.service import process_book as run_stage1_book
from stage2.service import process_book_root as run_stage2_book_root
from stage3.service import process_explicit_inputs as run_stage3_explicit_inputs
from stage3.stop import Stage3StopRequested
from stage4.service import run_stage4 as run_stage4_match
from stage5.service import run_stage5

TASK_STAGES = ("stage1", "stage2", "stage3", "stage4", "stage5")
TASK_TERMINAL_STATES = {"completed", "completed_with_warning", "failed", "stopped"}
TASK_CONTINUE_ELIGIBLE_STATES = {"failed", "stopped", "interrupted"}
STAGE0_FIXED_PARALLELISM = 1
QUESTION_DIR_ALIASES = ("习题", DocKind.QUESTION.cn_suffix)
ANSWER_DIR_ALIASES = ("答案", DocKind.ANSWER.cn_suffix)
CATALOGUE_DIR_ALIASES = ("目录",)
SKELETON_NAME_TOKENS = ("骨架",)
QUESTION_MD_TOKENS = ("question", "习题")
ANSWER_MD_TOKENS = ("answer", "答案")
AUTO_CONTINUE_DELAY_SECONDS = 300.0
_TASK_EVENT_FILE_LOCK = threading.RLock()


@dataclass
class Stage0Handle:
    source_root: Path
    workspace_root: Path
    provider_profile: str | None
    workers: int
    requested_at: str
    status: str = "queued"
    started_at: str | None = None
    finished_at: str | None = None
    last_error_message: str = ""
    thread: threading.Thread | None = None


@dataclass
class TaskHandle:
    task_id: str
    source_root: Path
    workspace_root: Path
    options: dict[str, Any]
    action_mode: str
    requested_stage: str | None
    chain: list[str]
    requested_at: str
    status: str = "queued"
    current_stage: str | None = None
    started_at: str | None = None
    finished_at: str | None = None
    last_error_message: str = ""
    stop_requested: bool = False
    stop_stage: str | None = None
    stop_requested_at: str | None = None
    thread: threading.Thread | None = None

    @property
    def key(self) -> tuple[str, str]:
        return (str(self.workspace_root), self.task_id)


@dataclass
class AutoContinueHandle:
    task_key: tuple[str, str]
    fingerprint: str
    scheduled_for: str
    timer: threading.Timer


class TaskBoardManager:
    def __init__(self, *, max_parallel_tasks: int = 40) -> None:
        self._lock = threading.RLock()
        self._slots = threading.Condition(self._lock)
        self._active_tasks: dict[tuple[str, str], TaskHandle] = {}
        self._auto_continue_tasks: dict[tuple[str, str], AutoContinueHandle] = {}
        self._active_running_count = 0
        self._max_parallel_tasks = max(1, int(max_parallel_tasks))
        self._stage0_handle: Stage0Handle | None = None

    def get_board(self, *, source_root: Path, workspace_root: Path) -> dict[str, Any]:
        source_root = source_root.resolve()
        workspace_root = workspace_root.resolve()
        tasks = self._scan_tasks(source_root=source_root, workspace_root=workspace_root)
        stage0_payload = self._build_stage0_payload(source_root=source_root, workspace_root=workspace_root)
        counts = {
            "total": len(tasks),
            "gray_disabled": len([task for task in tasks if task["readiness_status"] == "gray_disabled"]),
            "ready_partial": len([task for task in tasks if task["readiness_status"] == "ready_partial"]),
            "ready_full": len([task for task in tasks if task["readiness_status"] == "ready_full"]),
            "queued": len([task for task in tasks if task["status"] == "queued"]),
            "running": len([task for task in tasks if task["status"] == "running"]),
            "completed": len([task for task in tasks if task["status"] == "completed"]),
            "completed_with_warning": len([task for task in tasks if task["status"] == "completed_with_warning"]),
            "interrupted": len([task for task in tasks if task["status"] == "interrupted"]),
            "failed": len([task for task in tasks if task["status"] == "failed"]),
            "bulk_selectable": len([task for task in tasks if task["bulk_selectable"]]),
        }
        return {
            "source_root": str(source_root),
            "workspace_root": str(workspace_root),
            "updated_at": _utc_now_iso(),
            "stage0": stage0_payload,
            "tasks": tasks,
            "counts": counts,
            "runtime_settings": self.get_runtime_settings(),
            "max_parallel_tasks": self._current_max_parallel_tasks(),
        }

    def get_task(self, task_id: str, *, source_root: Path, workspace_root: Path) -> dict[str, Any]:
        source_root = source_root.resolve()
        workspace_root = workspace_root.resolve()
        task = self._scan_task(task_id=task_id, source_root=source_root, workspace_root=workspace_root)
        if task is None:
            raise KeyError(f"Unknown task_id: {task_id}")
        return task

    def get_runtime_settings(self) -> dict[str, int]:
        return {
            "stage0_parallelism": STAGE0_FIXED_PARALLELISM,
            "task_parallelism": self._current_max_parallel_tasks(),
        }

    def update_runtime_settings(self, *, task_parallelism: int) -> dict[str, int]:
        self._set_max_parallel_tasks(task_parallelism)
        return self.get_runtime_settings()

    def run_stage0(
        self,
        *,
        source_root: Path,
        workspace_root: Path,
        provider_profile: str | None = None,
        workers: int = STAGE0_FIXED_PARALLELISM,
    ) -> dict[str, Any]:
        source_root = source_root.resolve()
        workspace_root = workspace_root.resolve()
        with self._lock:
            if self._stage0_is_active_locked():
                raise RuntimeError("stage0 importer is already running.")
            if self._active_tasks:
                raise RuntimeError("Cannot start stage0 while book tasks are queued or running.")
            handle = Stage0Handle(
                source_root=source_root,
                workspace_root=workspace_root,
                provider_profile=provider_profile,
                workers=STAGE0_FIXED_PARALLELISM,
                requested_at=_utc_now_iso(),
            )
            self._stage0_handle = handle

        thread = threading.Thread(
            target=self._run_stage0_worker,
            args=(handle,),
            name=f"stage0-import-{source_root.name}",
            daemon=True,
        )
        handle.thread = thread
        thread.start()
        return self._build_stage0_payload(source_root=source_root, workspace_root=workspace_root)

    def run_tasks_bulk(
        self,
        *,
        source_root: Path,
        workspace_root: Path,
        task_ids: list[str],
        provider_profile: str | None = None,
        model: str = "gpt-5.4",
        reasoning_effort: str = "high",
        dpi: int = 200,
        prefix_limit: int = 12,
        suffix_limit: int = 12,
        move_catalogue_pages: bool = True,
        strip_pages: bool = True,
        resume: bool = True,
        max_question_pages: int | None = None,
        max_answer_pages: int | None = None,
        answer_two_pass_mode: bool = True,
        max_parallel_tasks: int | None = None,
    ) -> dict[str, Any]:
        source_root = source_root.resolve()
        workspace_root = workspace_root.resolve()
        requested_ids = [str(task_id).strip() for task_id in task_ids if str(task_id).strip()]
        requested_ids = sorted(dict.fromkeys(requested_ids))
        if not requested_ids:
            raise RuntimeError("No task_ids were provided.")

        accepted: list[str] = []
        rejected: list[dict[str, str]] = []
        for task_id in requested_ids:
            task = self._scan_task(task_id=task_id, source_root=source_root, workspace_root=workspace_root)
            if task is None:
                rejected.append({"task_id": task_id, "reason": "Task was not found."})
                continue
            if task["readiness_status"] != "ready_full":
                rejected.append({"task_id": task_id, "reason": "Task is not ready for bulk stage1->5 execution."})
                continue
            if not task["bulk_selectable"]:
                rejected.append(
                    {
                        "task_id": task_id,
                        "reason": task.get("bulk_disabled_reason", "Task cannot be selected right now."),
                    }
                )
                continue
            try:
                self._enqueue_task_action(
                    task=task,
                    source_root=source_root,
                    workspace_root=workspace_root,
                    action_mode="full",
                    requested_stage=None,
                    options={
                        "provider_profile": provider_profile,
                        "model": model,
                        "reasoning_effort": reasoning_effort,
                        "dpi": dpi,
                        "prefix_limit": prefix_limit,
                        "suffix_limit": suffix_limit,
                        "move_catalogue_pages": move_catalogue_pages,
                        "strip_pages": strip_pages,
                        "resume": resume,
                        "max_question_pages": max_question_pages,
                        "max_answer_pages": max_answer_pages,
                        "answer_two_pass_mode": bool(answer_two_pass_mode),
                    },
                )
                accepted.append(task_id)
            except RuntimeError as exc:
                rejected.append({"task_id": task_id, "reason": str(exc)})
        return {
            "status": "accepted" if accepted else "rejected",
            "accepted_task_ids": accepted,
            "rejected": rejected,
            "board": self.get_board(source_root=source_root, workspace_root=workspace_root),
        }

    def run_task(
        self,
        *,
        task_id: str,
        source_root: Path,
        workspace_root: Path,
        action_mode: str,
        stage: str | None = None,
        provider_profile: str | None = None,
        model: str = "gpt-5.4",
        reasoning_effort: str = "high",
        dpi: int = 200,
        prefix_limit: int = 12,
        suffix_limit: int = 12,
        move_catalogue_pages: bool = True,
        strip_pages: bool = True,
        resume: bool = True,
        max_question_pages: int | None = None,
        max_answer_pages: int | None = None,
        answer_two_pass_mode: bool = True,
        max_parallel_tasks: int | None = None,
    ) -> dict[str, Any]:
        source_root = source_root.resolve()
        workspace_root = workspace_root.resolve()
        task = self._scan_task(task_id=task_id, source_root=source_root, workspace_root=workspace_root)
        if task is None:
            raise KeyError(f"Unknown task_id: {task_id}")

        self._enqueue_task_action(
            task=task,
            source_root=source_root,
            workspace_root=workspace_root,
            action_mode=action_mode,
            requested_stage=stage,
            options={
                "provider_profile": provider_profile,
                "model": model,
                "reasoning_effort": reasoning_effort,
                "dpi": dpi,
                "prefix_limit": prefix_limit,
                "suffix_limit": suffix_limit,
                "move_catalogue_pages": move_catalogue_pages,
                "strip_pages": strip_pages,
                "resume": resume,
                "max_question_pages": max_question_pages,
                "max_answer_pages": max_answer_pages,
                "answer_two_pass_mode": bool(answer_two_pass_mode),
            },
        )
        return self.get_task(task_id=task_id, source_root=source_root, workspace_root=workspace_root)

    def continue_task(
        self,
        *,
        task_id: str,
        source_root: Path,
        workspace_root: Path,
        provider_profile: str | None = None,
        model: str = "gpt-5.4",
        reasoning_effort: str = "high",
        dpi: int = 200,
        prefix_limit: int = 12,
        suffix_limit: int = 12,
        move_catalogue_pages: bool = True,
        strip_pages: bool = True,
        max_question_pages: int | None = None,
        max_answer_pages: int | None = None,
        answer_two_pass_mode: bool = True,
    ) -> dict[str, Any]:
        source_root = source_root.resolve()
        workspace_root = workspace_root.resolve()
        task = self._scan_task(task_id=task_id, source_root=source_root, workspace_root=workspace_root)
        if task is None:
            raise KeyError(f"Unknown task_id: {task_id}")

        continue_action = dict(task.get("continue_action") or {})
        if not continue_action.get("available"):
            raise RuntimeError(
                str(continue_action.get("reason") or "No interrupted/stopped task state is available to continue.")
            )

        resume_stage = _normalize_stage(continue_action.get("resume_stage"))
        if resume_stage is None:
            raise RuntimeError("Unable to determine which stage should be resumed.")
        resume_chain = [
            normalized_stage
            for item in continue_action.get("chain", [])
            if (normalized_stage := _normalize_stage(item)) is not None
        ]
        if not resume_chain:
            raise RuntimeError("Unable to determine the remaining stage chain for continuation.")

        self._enqueue_task_action(
            task=task,
            source_root=source_root,
            workspace_root=workspace_root,
            action_mode="continue_auto",
            requested_stage=resume_stage,
            chain_override=resume_chain,
            options={
                "provider_profile": provider_profile,
                "model": model,
                "reasoning_effort": reasoning_effort,
                "dpi": dpi,
                "prefix_limit": prefix_limit,
                "suffix_limit": suffix_limit,
                "move_catalogue_pages": move_catalogue_pages,
                "strip_pages": strip_pages,
                # Continue must preserve and reuse checkpoints by design.
                "resume": True,
                "max_question_pages": max_question_pages,
                "max_answer_pages": max_answer_pages,
                "answer_two_pass_mode": bool(answer_two_pass_mode),
            },
        )
        return self.get_task(task_id=task_id, source_root=source_root, workspace_root=workspace_root)

    def set_task_timeout_auto_continue(
        self,
        *,
        task_id: str,
        source_root: Path,
        workspace_root: Path,
        enabled: bool,
    ) -> dict[str, Any]:
        source_root = source_root.resolve()
        workspace_root = workspace_root.resolve()
        task = self._scan_task(task_id=task_id, source_root=source_root, workspace_root=workspace_root)
        if task is None:
            raise KeyError(f"Unknown task_id: {task_id}")
        config = dict(task.get("task_config") or {})
        config["auto_continue_on_timeout"] = bool(enabled)
        config["updated_at"] = _utc_now_iso()
        _write_task_config(Path(str(task["book_root"])), config)
        self._append_task_event(
            task=task,
            handle=_synthetic_task_handle(task_id=task_id, source_root=source_root, workspace_root=workspace_root),
            level="info",
            kind="task_config_updated",
            message=(
                "Enabled automatic continue 5 minutes after timeout-like interruptions."
                if enabled
                else "Disabled automatic continue after timeout-like interruptions."
            ),
            details={"auto_continue_on_timeout": bool(enabled)},
        )
        refreshed = self.get_task(task_id=task_id, source_root=source_root, workspace_root=workspace_root)
        return refreshed

    def clear_task_stage(
        self,
        *,
        task_id: str,
        source_root: Path,
        workspace_root: Path,
        stage: str,
    ) -> dict[str, Any]:
        source_root = source_root.resolve()
        workspace_root = workspace_root.resolve()
        normalized_stage = _normalize_stage(stage)
        if normalized_stage is None:
            raise RuntimeError("A stage must be provided for clear_task_stage.")
        task = self._scan_task(task_id=task_id, source_root=source_root, workspace_root=workspace_root)
        if task is None:
            raise KeyError(f"Unknown task_id: {task_id}")

        with self._lock:
            if (str(workspace_root), task_id) in self._active_tasks:
                raise RuntimeError("Cannot clear stage outputs while the task is queued or running.")

        cleared_paths = _clear_stage_outputs(Path(str(task["book_root"])), normalized_stage)
        _delete_task_runtime_snapshots(Path(str(task["book_root"])))
        _append_task_event_row(
            task_runtime_paths=task["task_runtime_paths"],
            task_id=task["task_id"],
            book_name=task["book_name"],
            level="info",
            kind="clear_stage",
            status="idle",
            stage=normalized_stage,
            message=f"Cleared outputs for {normalized_stage} and downstream stages.",
            details={"cleared_paths": cleared_paths},
        )
        return self.get_task(task_id=task_id, source_root=source_root, workspace_root=workspace_root)

    def request_stop_task_stage(
        self,
        *,
        task_id: str,
        source_root: Path,
        workspace_root: Path,
        stage: str,
    ) -> dict[str, Any]:
        source_root = source_root.resolve()
        workspace_root = workspace_root.resolve()
        normalized_stage = _normalize_stage(stage)
        if normalized_stage is None:
            raise RuntimeError("A stage must be provided for request_stop_task_stage.")
        task = self._scan_task(task_id=task_id, source_root=source_root, workspace_root=workspace_root)
        if task is None:
            raise KeyError(f"Unknown task_id: {task_id}")

        with self._lock:
            handle = self._active_tasks.get((str(workspace_root), task_id))
            if handle is None:
                raise RuntimeError("This task is not queued or running.")
            if normalized_stage not in handle.chain:
                raise RuntimeError(f"{normalized_stage} is not part of the active task action.")
            self._cancel_timeout_auto_continue_locked((str(workspace_root), task_id))
            handle.stop_requested = True
            handle.stop_stage = normalized_stage
            handle.stop_requested_at = handle.stop_requested_at or _utc_now_iso()

        refreshed_task = self.get_task(task_id=task_id, source_root=source_root, workspace_root=workspace_root)
        self._append_task_event(
            task=refreshed_task,
            handle=handle,
            level="warning",
            kind="stop_requested",
            stage=normalized_stage,
            message=(
                f"Stop requested for {normalized_stage}. "
                "The task will stop before this stage starts, or after the current stage returns."
            ),
        )
        self._update_task_runtime_state(task=refreshed_task, handle=handle, status=handle.status)
        return self.get_task(task_id=task_id, source_root=source_root, workspace_root=workspace_root)

    def _run_stage0_worker(self, handle: Stage0Handle) -> None:
        with self._lock:
            handle.status = "running"
            handle.started_at = _utc_now_iso()
            handle.last_error_message = ""
        try:
            run_stage0_source_root(
                handle.source_root,
                workspace_root=handle.workspace_root,
                provider_profile=handle.provider_profile,
                workers=handle.workers,
            )
            with self._lock:
                handle.status = "completed"
                handle.finished_at = _utc_now_iso()
        except Exception as exc:
            with self._lock:
                handle.status = "failed"
                handle.finished_at = _utc_now_iso()
                handle.last_error_message = str(exc)

    def _enqueue_task_action(
        self,
        *,
        task: dict[str, Any],
        source_root: Path,
        workspace_root: Path,
        action_mode: str,
        requested_stage: str | None,
        chain_override: list[str] | None = None,
        options: dict[str, Any],
    ) -> None:
        normalized_mode = _normalize_action_mode(action_mode)
        normalized_stage = _normalize_stage(requested_stage)
        if chain_override is not None:
            chain = [
                normalized_item
                for item in chain_override
                if (normalized_item := _normalize_stage(item)) is not None
            ]
        else:
            chain = _resolve_action_chain(normalized_mode, normalized_stage)
        validation = _validate_action(task=task, action_mode=normalized_mode, chain=chain)
        if not validation["ok"]:
            raise RuntimeError(str(validation["reason"]))

        with self._lock:
            if self._stage0_is_active_locked():
                raise RuntimeError("stage0 importer is running. Wait for it to finish before starting book tasks.")
            task_key = (str(workspace_root), str(task["task_id"]))
            if task_key in self._active_tasks:
                raise RuntimeError("This task is already queued or running.")
            self._cancel_timeout_auto_continue_locked(task_key)
            handle = TaskHandle(
                task_id=str(task["task_id"]),
                source_root=source_root,
                workspace_root=workspace_root,
                options=dict(options),
                action_mode=normalized_mode,
                requested_stage=normalized_stage,
                chain=chain,
                requested_at=_utc_now_iso(),
            )
            self._active_tasks[task_key] = handle

        self._update_task_runtime_state(task=task, handle=handle, status="queued")
        self._append_task_event(
            task=task,
            handle=handle,
            level="info",
            kind="queued",
            message=f"Task queued for {' -> '.join(chain)}.",
            details={"chain": chain, "action_mode": normalized_mode},
        )

        thread = threading.Thread(
            target=self._run_task_worker,
            args=(handle,),
            name=f"task-{handle.task_id}-{handle.action_mode}",
            daemon=True,
        )
        handle.thread = thread
        thread.start()

    def _run_task_worker(self, handle: TaskHandle) -> None:
        task: dict[str, Any] | None = None
        slot_acquired = False
        stage_results: dict[str, dict[str, Any]] = {}
        try:
            slot_acquired = self._acquire_slot(handle)
            task = self._scan_task(
                task_id=handle.task_id,
                source_root=handle.source_root,
                workspace_root=handle.workspace_root,
            )
            if task is None:
                raise RuntimeError("Task disappeared from source_root before execution started.")
            self._append_task_event(
                task=task,
                handle=handle,
                level="info",
                kind="action_start",
                message=f"Task started: {' -> '.join(handle.chain)}.",
            )
            self._update_task_runtime_state(task=task, handle=handle, status="running")

            for stage_name in handle.chain:
                if _should_stop_before_stage(handle, stage_name):
                    task = self._scan_task(
                        task_id=handle.task_id,
                        source_root=handle.source_root,
                        workspace_root=handle.workspace_root,
                    )
                    if task is not None:
                        self._finalize_stopped_task(
                            task=task,
                            handle=handle,
                            stage_name=stage_name,
                            boundary="before_stage",
                            stage_results=stage_results,
                        )
                    return
                task = self._scan_task(
                    task_id=handle.task_id,
                    source_root=handle.source_root,
                    workspace_root=handle.workspace_root,
                )
                if task is None:
                    raise RuntimeError("Task disappeared during execution.")
                stage_info = dict(task["stages"].get(stage_name, {}))
                if not stage_info.get("available", False):
                    raise RuntimeError(str(stage_info.get("reason") or f"{stage_name} is not currently available."))

                handle.current_stage = stage_name
                self._append_task_event(
                    task=task,
                    handle=handle,
                    level="info",
                    kind="stage_start",
                    stage=stage_name,
                    message=f"{stage_name} started.",
                )
                self._update_task_runtime_state(task=task, handle=handle, status="running")

                result = self._execute_stage(handle=handle, task=task, stage_name=stage_name)
                stage_results[stage_name] = result
                if _should_stop_after_stage(handle, stage_name):
                    task = self._scan_task(
                        task_id=handle.task_id,
                        source_root=handle.source_root,
                        workspace_root=handle.workspace_root,
                    )
                    if task is not None:
                        self._finalize_stopped_task(
                            task=task,
                            handle=handle,
                            stage_name=stage_name,
                            boundary="after_stage",
                            stage_results=stage_results,
                        )
                    return
                task = self._scan_task(
                    task_id=handle.task_id,
                    source_root=handle.source_root,
                    workspace_root=handle.workspace_root,
                )
                assert task is not None
                self._append_task_event(
                    task=task,
                    handle=handle,
                    level="info",
                    kind="stage_complete",
                    stage=stage_name,
                    message=f"{stage_name} completed.",
                    details={"result": _stage_result_excerpt(stage_name, result)},
                )
                self._update_task_runtime_state(task=task, handle=handle, status="running", last_result=result)

            task = self._scan_task(
                task_id=handle.task_id,
                source_root=handle.source_root,
                workspace_root=handle.workspace_root,
            )
            assert task is not None
            terminal_status = _resolve_task_terminal_status(task=task, stage_results=stage_results)
            handle.status = terminal_status
            handle.finished_at = _utc_now_iso()
            self._append_task_event(
                task=task,
                handle=handle,
                level="info",
                kind="action_complete",
                message=f"Task finished with status {terminal_status}.",
                details={"stage_results": {key: _stage_result_excerpt(key, value) for key, value in stage_results.items()}},
            )
            self._update_task_runtime_state(
                task=task,
                handle=handle,
                status=terminal_status,
                last_result=stage_results.get(handle.chain[-1]) if handle.chain else None,
            )
            refreshed_task = self._scan_task(
                task_id=handle.task_id,
                source_root=handle.source_root,
                workspace_root=handle.workspace_root,
            )
            if refreshed_task is not None:
                self._write_exception_report(refreshed_task)
        except Stage3StopRequested:
            handle.finished_at = _utc_now_iso()
            task = task or self._scan_task(
                task_id=handle.task_id,
                source_root=handle.source_root,
                workspace_root=handle.workspace_root,
            )
            if task is not None:
                self._finalize_stopped_task(
                    task=task,
                    handle=handle,
                    stage_name=handle.current_stage or handle.stop_stage or "",
                    boundary="during_stage",
                    stage_results=stage_results,
                )
        except Exception as exc:
            handle.status = "failed"
            handle.finished_at = _utc_now_iso()
            handle.last_error_message = str(exc)
            task = task or self._scan_task(
                task_id=handle.task_id,
                source_root=handle.source_root,
                workspace_root=handle.workspace_root,
            )
            if task is not None:
                self._append_task_event(
                    task=task,
                    handle=handle,
                    level="error",
                    kind="stage_failed",
                    stage=handle.current_stage,
                    message=str(exc),
                    details={"error_type": exc.__class__.__name__},
                )
                self._update_task_runtime_state(task=task, handle=handle, status="failed")
                refreshed_task = self._scan_task(
                    task_id=handle.task_id,
                    source_root=handle.source_root,
                    workspace_root=handle.workspace_root,
                )
                if refreshed_task is not None:
                    self._write_exception_report(refreshed_task)
        finally:
            if slot_acquired:
                self._release_slot(handle)
            with self._lock:
                self._active_tasks.pop(handle.key, None)
            self._scan_task(
                task_id=handle.task_id,
                source_root=handle.source_root,
                workspace_root=handle.workspace_root,
            )

    def _finalize_stopped_task(
        self,
        *,
        task: dict[str, Any],
        handle: TaskHandle,
        stage_name: str,
        boundary: str,
        stage_results: dict[str, dict[str, Any]],
    ) -> None:
        handle.status = "stopped"
        handle.finished_at = _utc_now_iso()
        message = (
            f"Task stopped at {stage_name} ({boundary})."
            if stage_name
            else "Task stopped before execution."
        )
        self._append_task_event(
            task=task,
            handle=handle,
            level="warning",
            kind="stopped",
            stage=stage_name,
            message=message,
            details={
                "boundary": boundary,
                "stop_stage": handle.stop_stage,
                "stage_results": {key: _stage_result_excerpt(key, value) for key, value in stage_results.items()},
            },
        )
        self._update_task_runtime_state(
            task=task,
            handle=handle,
            status="stopped",
            last_result=stage_results.get(stage_name),
        )
        refreshed_task = self._scan_task(
            task_id=handle.task_id,
            source_root=handle.source_root,
            workspace_root=handle.workspace_root,
        )
        if refreshed_task is not None:
            self._write_exception_report(refreshed_task)

    def _execute_stage(self, *, handle: TaskHandle, task: dict[str, Any], stage_name: str) -> dict[str, Any]:
        options = dict(handle.options)
        task_paths = dict(task["paths"])
        book_name = str(task["book_name"])
        workspace_root = handle.workspace_root
        book_root = Path(str(task["book_root"]))

        if stage_name == "stage1":
            question_pdf = _path_or_none(task_paths.get("question_pdf"))
            answer_pdf = _path_or_none(task_paths.get("answer_pdf"))
            return run_stage1_book(
                book_name=book_name,
                question_pdf=question_pdf,
                answer_pdf=answer_pdf,
                workspace_root=workspace_root,
                provider_profile=options.get("provider_profile"),
                model=str(options.get("model", "gpt-5.4")),
                dpi=int(options.get("dpi", 200)),
                prefix_limit=int(options.get("prefix_limit", 12)),
                suffix_limit=int(options.get("suffix_limit", 12)),
                reasoning_effort=str(options.get("reasoning_effort", "high")),
                move_catalogue_pages=bool(options.get("move_catalogue_pages", True)),
                strip_pages=bool(options.get("strip_pages", True)),
                resume=bool(options.get("resume", True)),
            )
        if stage_name == "stage2":
            return run_stage2_book_root(
                book_root,
                provider_profile=options.get("provider_profile"),
                model=str(options.get("model", "gpt-5.4")),
                reasoning_effort=str(options.get("reasoning_effort", "high")),
                resume=bool(options.get("resume", True)),
            )
        if stage_name == "stage3":
            question_dir = _required_path(task_paths.get("question_dir"), label="question_dir")
            answer_dir = _required_path(task_paths.get("answer_dir"), label="answer_dir")
            skeleton_md = _required_path(task_paths.get("skeleton_md"), label="skeleton_md")
            def stage3_should_stop() -> bool:
                with self._lock:
                    return bool(handle.stop_requested and handle.stop_stage == "stage3")
            return run_stage3_explicit_inputs(
                book_name=book_name,
                question_dir=question_dir,
                answer_dir=answer_dir,
                skeleton_md=skeleton_md,
                output_root=workspace_root,
                provider_profile=options.get("provider_profile"),
                model=str(options.get("model", "gpt-5.4")),
                reasoning_effort=str(options.get("reasoning_effort", "high")),
                resume=bool(options.get("resume", True)),
                max_question_pages=_int_or_none(options.get("max_question_pages")),
                max_answer_pages=_int_or_none(options.get("max_answer_pages")),
                answer_two_pass_mode=bool(options.get("answer_two_pass_mode", True)),
                mode="all",
                should_stop=stage3_should_stop,
            )
        if stage_name == "stage4":
            stage3_output_dir = _required_path(task_paths.get("stage3_output_dir"), label="stage3_output_dir")
            def stage4_should_stop() -> bool:
                with self._lock:
                    return bool(handle.stop_requested and handle.stop_stage == "stage4")
            return run_stage4_match(
                output_dir=stage3_output_dir,
                provider_profile=options.get("provider_profile"),
                model=str(options.get("model", "gpt-5.4")),
                reasoning_effort=str(options.get("reasoning_effort", "high")),
                resume=bool(options.get("resume", True)),
                should_stop=stage4_should_stop,
            )
        if stage_name == "stage5":
            stage3_output_dir = _required_path(task_paths.get("stage3_output_dir"), label="stage3_output_dir")
            return run_stage5(output_dir=stage3_output_dir)
        raise RuntimeError(f"Unsupported stage: {stage_name}")

    def _scan_tasks(self, *, source_root: Path, workspace_root: Path) -> list[dict[str, Any]]:
        if not source_root.exists():
            return []
        tasks = [
            self._build_task_snapshot(entry=entry, source_root=source_root, workspace_root=workspace_root)
            for entry in sorted(source_root.iterdir(), key=lambda item: item.name.lower())
        ]
        tasks.sort(key=lambda item: (item["readiness_status"] == "gray_disabled", item["task_id"].lower()))
        return tasks

    def _scan_task(self, *, task_id: str, source_root: Path, workspace_root: Path) -> dict[str, Any] | None:
        entry = source_root / task_id
        if not entry.exists():
            return None
        return self._build_task_snapshot(entry=entry, source_root=source_root, workspace_root=workspace_root)

    def _build_stage0_payload(self, *, source_root: Path, workspace_root: Path) -> dict[str, Any]:
        record_path = workspace_root / source_root.name / "stage0_record.json"
        observed = snapshot_stage0(record_path)
        with self._lock:
            handle = self._stage0_handle
            active = (
                handle is not None
                and handle.source_root == source_root
                and handle.workspace_root == workspace_root
                and handle.thread is not None
                and handle.thread.is_alive()
            )
            requested_at = handle.requested_at if handle is not None else None
            started_at = handle.started_at if handle is not None else None
            finished_at = handle.finished_at if handle is not None else None
            last_error_message = handle.last_error_message if handle is not None else ""
            workers = handle.workers if handle is not None else None
            status = handle.status if active else str(observed.get("status", "not_started"))
        return {
            "active": active,
            "status": status,
            "requested_at": requested_at,
            "started_at": started_at,
            "finished_at": finished_at,
            "last_error_message": last_error_message or str(observed.get("last_error_message", "")),
            "workers": workers,
            "record_path": str(record_path),
            "observed": observed,
        }

    def _build_task_snapshot(self, *, entry: Path, source_root: Path, workspace_root: Path) -> dict[str, Any]:
        source_root = source_root.resolve()
        workspace_root = workspace_root.resolve()
        book_input = discover_book_dir(entry) if entry.is_dir() else None
        if book_input is None:
            return self._build_gray_task_snapshot(entry=entry, source_root=source_root, workspace_root=workspace_root)

        book_name = entry.name
        book_root = workspace_root / book_name
        runtime = snapshot_book_runtime(book_root)
        task_paths = _discover_task_paths(book_name=book_name, source_dir=entry, book_root=book_root, runtime=runtime)
        task_runtime = self._read_task_runtime(book_root)
        active_handle = self._active_handle_for(book_name, workspace_root=workspace_root)
        current_action = _build_current_action(active_handle, task_runtime["state"])
        readiness_status = "ready_full" if task_paths["question_pdf"] and task_paths["answer_pdf"] else "ready_partial"
        status = _resolve_display_status(
            readiness_status=readiness_status,
            runtime=runtime,
            task_state=task_runtime["state"],
            active_handle=active_handle,
        )
        runtime = _normalize_runtime_for_display(
            runtime=runtime,
            task_state=task_runtime["state"],
            active_handle=active_handle,
            status=status,
        )
        stages = _build_stage_controls(
            task_paths=task_paths,
            task_state=task_runtime["state"],
            active_handle=active_handle,
        )
        for stage_name in TASK_STAGES:
            runtime_status = str(runtime.get(stage_name, {}).get("status", "")).strip()
            if runtime_status:
                stages[stage_name]["status"] = runtime_status
        last_error_message = _resolve_last_error(task_runtime["state"], runtime)
        warning_count = _resolve_warning_count(runtime)
        current_stage = _resolve_current_stage(active_handle, task_runtime["state"], runtime)
        continue_action = _build_continue_action(
            active_handle=active_handle,
            task_state=task_runtime["state"],
            runtime=runtime,
            status=status,
            current_stage=current_stage,
            events=task_runtime["events"],
        )
        bulk_disabled_reason = None
        if readiness_status != "ready_full":
            bulk_disabled_reason = "Task is not ready for stage1->5 execution."
        elif active_handle is not None:
            bulk_disabled_reason = "Task is already queued or running."
        elif self._stage0_is_active_for(source_root=source_root, workspace_root=workspace_root):
            bulk_disabled_reason = "stage0 importer is running."

        exception_report = copy.deepcopy(task_runtime["exception_report"]) if task_runtime["exception_report"] else None
        if isinstance(exception_report, dict):
            exception_report["status"] = status

        snapshot = {
            "task_id": book_name,
            "book_name": book_name,
            "task_kind": "book",
            "source_root": str(source_root),
            "workspace_root": str(workspace_root),
            "source_path": str(entry.resolve()),
            "book_root": str(book_root),
            "status": status,
            "readiness_status": readiness_status,
            "bulk_selectable": bulk_disabled_reason is None,
            "bulk_disabled_reason": bulk_disabled_reason,
            "current_stage": current_stage,
            "last_error_message": last_error_message,
            "warning_count": warning_count,
            "runtime": runtime,
            "stages": stages,
            "warnings": list(book_input.warnings),
            "paths": {key: str(value) if isinstance(value, Path) else value for key, value in task_paths.items()},
            "current_action": current_action,
            "continue_action": continue_action,
            "task_config": task_runtime["config"],
            "task_runtime_paths": task_runtime["paths"],
            "updated_at": _utc_now_iso(),
            "events": task_runtime["events"],
            "event_count": len(task_runtime["events"]),
            "exception_report": exception_report or _build_exception_report(
                task_id=book_name,
                status=status,
                runtime=runtime,
                current_action=current_action,
                last_error_message=last_error_message,
                warnings=book_input.warnings,
            ),
        }
        snapshot["timeout_auto_continue"] = self._reconcile_timeout_auto_continue(snapshot, task_runtime["state"])
        return snapshot

    def _build_gray_task_snapshot(self, *, entry: Path, source_root: Path, workspace_root: Path) -> dict[str, Any]:
        reason = _gray_reason_for_entry(entry)
        return {
            "task_id": entry.name,
            "book_name": entry.name,
            "task_kind": "gray",
            "source_root": str(source_root),
            "workspace_root": str(workspace_root),
            "source_path": str(entry.resolve()),
            "book_root": str((workspace_root / entry.name).resolve()),
            "status": "gray_disabled",
            "readiness_status": "gray_disabled",
            "bulk_selectable": False,
            "bulk_disabled_reason": reason,
            "current_stage": None,
            "last_error_message": "",
            "warning_count": 0,
            "runtime": {
                "stage1": {"status": "not_started"},
                "stage2": {"status": "not_started"},
                "stage3": {"status": "not_started"},
                "stage4": {"status": "not_started"},
                "stage5": {"status": "not_started"},
            },
            "stages": {
                stage_name: {"available": False, "reason": reason, "status": "not_started"}
                for stage_name in TASK_STAGES
            },
            "warnings": [],
            "paths": {
                "question_pdf": None,
                "answer_pdf": None,
                "question_dir": None,
                "answer_dir": None,
                "catalogue_dir": None,
                "skeleton_md": None,
                "stage3_output_dir": None,
                "stage4_match_dir": None,
                "stage4_source_snapshot_dir": None,
                "stage4_source_snapshot_manifest": None,
                "stage5_result_dir": None,
                "stage5_record": None,
                "stage5_aggregated_json": None,
                "stage5_preview": None,
            },
            "current_action": None,
            "continue_action": {
                "available": False,
                "resume_stage": None,
                "chain": [],
                "reason": reason,
                "interruption_reason": "",
                "source_status": None,
            },
            "task_config": _default_task_config(),
            "task_runtime_paths": _task_runtime_paths(workspace_root / entry.name),
            "updated_at": _utc_now_iso(),
            "events": [],
            "event_count": 0,
            "exception_report": {
                "task_id": entry.name,
                "updated_at": _utc_now_iso(),
                "status": "gray_disabled",
                "last_error_message": "",
                "last_failure": None,
                "warnings": [],
                "stage_issues": [],
                "recovery_suggestions": ["Run stage0 importer to normalize this top-level item into a canonical book task."],
            },
            "timeout_auto_continue": {
                "enabled": False,
                "scheduled": False,
                "scheduled_for": None,
                "delay_seconds": int(AUTO_CONTINUE_DELAY_SECONDS),
                "timeout_like": False,
                "reason": reason,
            },
        }

    def _read_task_runtime(self, book_root: Path) -> dict[str, Any]:
        paths = _task_runtime_paths(book_root)
        state = read_json_if_exists(Path(paths["task_state_path"])) or {}
        exception_report = read_json_if_exists(Path(paths["exception_report_path"])) or None
        events_path = Path(paths["task_events_path"])
        events = read_jsonl(events_path) if events_path.exists() else []
        config = _read_task_config(book_root)
        return {
            "paths": paths,
            "state": state,
            "events": events,
            "exception_report": exception_report,
            "config": config,
        }

    def _update_task_runtime_state(
        self,
        *,
        task: dict[str, Any],
        handle: TaskHandle,
        status: str,
        last_result: dict[str, Any] | None = None,
    ) -> None:
        task_state_path = Path(str(task["task_runtime_paths"]["task_state_path"]))
        current_action = {
            "mode": handle.action_mode,
            "requested_stage": handle.requested_stage,
            "chain": list(handle.chain),
            "status": status,
            "requested_at": handle.requested_at,
            "started_at": handle.started_at,
            "finished_at": handle.finished_at,
            "stop_requested": handle.stop_requested,
            "stop_stage": handle.stop_stage,
            "stop_requested_at": handle.stop_requested_at,
        }
        payload = {
            "task_id": task["task_id"],
            "book_name": task["book_name"],
            "source_path": task["source_path"],
            "book_root": task["book_root"],
            "status": status,
            "readiness_status": task["readiness_status"],
            "current_stage": handle.current_stage,
            "current_action": current_action,
            "runtime": task["runtime"],
            "last_result": to_jsonable(last_result) if last_result is not None else None,
            "last_options": to_jsonable(handle.options),
            "last_error_message": handle.last_error_message,
            "warning_count": task["warning_count"],
            "updated_at": _utc_now_iso(),
        }
        write_json(task_state_path, payload)
        report_path = Path(str(task["task_runtime_paths"]["exception_report_path"]))
        if not report_path.exists():
            write_json(
                report_path,
                _build_exception_report(
                    task_id=str(task["task_id"]),
                    status=status,
                    runtime=dict(task["runtime"]),
                    current_action=current_action,
                    last_error_message=handle.last_error_message,
                    warnings=[str(item) for item in task.get("warnings", [])],
                ),
            )

    def _append_task_event(
        self,
        *,
        task: dict[str, Any],
        handle: TaskHandle,
        level: str,
        kind: str,
        message: str,
        stage: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        events_path = Path(str(task["task_runtime_paths"]["task_events_path"]))
        with _TASK_EVENT_FILE_LOCK:
            rows = read_jsonl(events_path) if events_path.exists() else []
            rows.append(
                {
                    "event_id": len(rows) + 1,
                    "at": _utc_now_iso(),
                    "level": level,
                    "kind": kind,
                    "task_id": task["task_id"],
                    "book_name": task["book_name"],
                    "status": handle.status,
                    "stage": stage,
                    "action_mode": handle.action_mode,
                    "requested_stage": handle.requested_stage,
                    "chain": list(handle.chain),
                    "message": message,
                    "details": to_jsonable(details or {}),
                }
            )
            write_jsonl(events_path, rows)

    def _write_exception_report(self, task: dict[str, Any]) -> None:
        report = _build_exception_report(
            task_id=str(task["task_id"]),
            status=str(task["status"]),
            runtime=dict(task["runtime"]),
            current_action=task.get("current_action"),
            last_error_message=str(task.get("last_error_message", "")),
            warnings=[str(item) for item in task.get("warnings", [])],
        )
        report_path = Path(str(task["task_runtime_paths"]["exception_report_path"]))
        write_json(report_path, report)

    def _acquire_slot(self, handle: TaskHandle) -> bool:
        with self._slots:
            while self._active_running_count >= self._max_parallel_tasks:
                self._slots.wait(timeout=0.2)
            self._active_running_count += 1
            handle.status = "running"
            handle.started_at = _utc_now_iso()
            if handle.chain:
                handle.current_stage = handle.chain[0]
            return True

    def _release_slot(self, handle: TaskHandle) -> None:
        with self._slots:
            self._active_running_count = max(0, self._active_running_count - 1)
            self._slots.notify_all()

    def _current_max_parallel_tasks(self) -> int:
        with self._lock:
            return self._max_parallel_tasks

    def _set_max_parallel_tasks(self, value: int) -> None:
        with self._slots:
            self._max_parallel_tasks = max(1, int(value or 1))
            self._slots.notify_all()

    def _active_handle_for(self, task_id: str, *, workspace_root: Path) -> TaskHandle | None:
        with self._lock:
            return self._active_tasks.get((str(workspace_root), task_id))

    def _stage0_is_active_locked(self) -> bool:
        handle = self._stage0_handle
        return handle is not None and handle.thread is not None and handle.thread.is_alive()

    def _stage0_is_active_for(self, *, source_root: Path, workspace_root: Path) -> bool:
        with self._lock:
            handle = self._stage0_handle
            return (
                handle is not None
                and handle.source_root == source_root
                and handle.workspace_root == workspace_root
                and handle.thread is not None
                and handle.thread.is_alive()
            )

    def _reconcile_timeout_auto_continue(self, task: dict[str, Any], task_state: dict[str, Any]) -> dict[str, Any]:
        config = _normalize_task_config(task.get("task_config"))
        enabled = bool(config.get("auto_continue_on_timeout", False))
        task_key = (str(task["workspace_root"]), str(task["task_id"]))
        continue_action = dict(task.get("continue_action") or {})
        timeout_like = _is_timeout_like_task(task)
        manual_stop_requested = _task_action_has_manual_stop_request(task_state)
        reason = ""
        desired = False
        fingerprint = ""
        scheduled_for = None

        if not enabled:
            reason = "未开启超时后自动继续。"
        elif manual_stop_requested:
            reason = "A manual stop was requested for this task action, so timeout auto-continue will stay disabled."
        elif not timeout_like:
            reason = "当前中断/失败不是超时型异常，不会自动继续。"
        elif not continue_action.get("available"):
            reason = str(continue_action.get("reason") or "当前没有可继续的断点。")
        else:
            trigger_at = _timeout_auto_continue_trigger_at(task_state=task_state, events=task.get("events", []))
            if trigger_at is None:
                reason = "无法确定超时中断发生时间。"
            else:
                scheduled_dt = max(_utc_now(), trigger_at + timedelta(seconds=AUTO_CONTINUE_DELAY_SECONDS))
                scheduled_for = scheduled_dt.isoformat(timespec="seconds")
                fingerprint = _timeout_auto_continue_fingerprint(
                    task_state=task_state,
                    continue_action=continue_action,
                    trigger_at=trigger_at,
                    last_error_message=str(task.get("last_error_message", "")),
                )
                desired = True
                reason = "将在超时中断后等待 5 分钟再自动继续。"

        scheduled = False
        scheduled_reason = reason
        with self._lock:
            existing = self._auto_continue_tasks.get(task_key)
            if not desired:
                if existing is not None:
                    self._cancel_timeout_auto_continue_locked(task_key)
                existing = None
            elif existing is None or existing.fingerprint != fingerprint or existing.scheduled_for != scheduled_for:
                self._cancel_timeout_auto_continue_locked(task_key)
                assert scheduled_for is not None
                delay_seconds = max(
                    0.0,
                    (_parse_iso_datetime(scheduled_for) - _utc_now()).total_seconds(),
                )
                timer = threading.Timer(
                    delay_seconds,
                    self._fire_timeout_auto_continue,
                    kwargs={
                        "task_id": str(task["task_id"]),
                        "source_root": Path(str(task["source_root"])),
                        "workspace_root": Path(str(task["workspace_root"])),
                        "task_key": task_key,
                        "fingerprint": fingerprint,
                    },
                )
                timer.daemon = True
                self._auto_continue_tasks[task_key] = AutoContinueHandle(
                    task_key=task_key,
                    fingerprint=fingerprint,
                    scheduled_for=scheduled_for,
                    timer=timer,
                )
                timer.start()
                existing = self._auto_continue_tasks.get(task_key)
            scheduled = existing is not None
            if existing is not None:
                scheduled_for = existing.scheduled_for
                scheduled_reason = "已排队等待自动继续。"

        return {
            "enabled": enabled,
            "scheduled": scheduled,
            "scheduled_for": scheduled_for,
            "delay_seconds": int(AUTO_CONTINUE_DELAY_SECONDS),
            "timeout_like": timeout_like,
            "reason": scheduled_reason,
        }

    def _cancel_timeout_auto_continue_locked(self, task_key: tuple[str, str]) -> None:
        existing = self._auto_continue_tasks.pop(task_key, None)
        if existing is not None:
            existing.timer.cancel()

    def _fire_timeout_auto_continue(
        self,
        *,
        task_id: str,
        source_root: Path,
        workspace_root: Path,
        task_key: tuple[str, str],
        fingerprint: str,
    ) -> None:
        with self._lock:
            existing = self._auto_continue_tasks.get(task_key)
            if existing is None or existing.fingerprint != fingerprint:
                return
            self._auto_continue_tasks.pop(task_key, None)

        task = self._scan_task(task_id=task_id, source_root=source_root, workspace_root=workspace_root)
        if task is None:
            return
        timeout_payload = dict(task.get("timeout_auto_continue") or {})
        continue_action = dict(task.get("continue_action") or {})
        if not timeout_payload.get("enabled") or not timeout_payload.get("timeout_like") or not continue_action.get("available"):
            return

        task_state = read_json_if_exists(Path(str(task["task_runtime_paths"]["task_state_path"]))) or {}
        if _task_action_has_manual_stop_request(task_state):
            return
        continue_kwargs = _saved_continue_kwargs_from_task_state(task_state)
        _append_task_event_row(
            task_runtime_paths=task["task_runtime_paths"],
            task_id=str(task["task_id"]),
            book_name=str(task["book_name"]),
            level="info",
            kind="timeout_auto_continue_triggered",
            status=str(task.get("status", "")),
            stage=_normalize_stage(continue_action.get("resume_stage")),
            message="Timeout cooldown elapsed; auto-continue is resuming the task.",
            details={
                "resume_stage": continue_action.get("resume_stage"),
                "chain": continue_action.get("chain", []),
            },
        )
        try:
            self.continue_task(
                task_id=task_id,
                source_root=source_root,
                workspace_root=workspace_root,
                **continue_kwargs,
            )
        except Exception as exc:
            _append_task_event_row(
                task_runtime_paths=task["task_runtime_paths"],
                task_id=str(task["task_id"]),
                book_name=str(task["book_name"]),
                level="warning",
                kind="timeout_auto_continue_failed",
                status=str(task.get("status", "")),
                stage=_normalize_stage(continue_action.get("resume_stage")),
                message=f"Auto-continue could not resume the task: {exc}",
                details={"error_type": exc.__class__.__name__},
            )


def _build_stage_controls(
    *,
    task_paths: dict[str, Path | None],
    task_state: dict[str, Any],
    active_handle: TaskHandle | None,
) -> dict[str, dict[str, Any]]:
    stage1_available = task_paths["question_pdf"] is not None
    stage2_available = bool(task_paths["question_dir"] and task_paths["catalogue_dir"])
    stage3_available = bool(task_paths["question_dir"] and task_paths["answer_dir"] and task_paths["skeleton_md"])
    stage4_available = bool(
        task_paths["stage3_output_dir"]
        and task_paths["stage3_record"]
        and task_paths["question_checkpoint"]
        and task_paths["answer_checkpoint"]
        and task_paths["question_markdown"]
        and task_paths["answer_markdown"]
    )
    stage5_available = bool(
        task_paths["stage3_output_dir"]
        and (
            (
                task_paths["matched_pairs"]
                and task_paths["stage4_source_snapshot_dir"]
                and task_paths["stage4_source_snapshot_manifest"]
            )
            or task_paths["question_markdown"]
            or task_paths["answer_markdown"]
        )
    )

    stage_map = {
        "stage1": {
            "available": stage1_available,
            "reason": None if stage1_available else "Missing canonical question PDF in source_file.",
        },
        "stage2": {
            "available": stage2_available,
            "reason": None if stage2_available else "Missing stage1 question pages or catalogue pages.",
        },
        "stage3": {
            "available": stage3_available,
            "reason": None if stage3_available else "Missing question pages, answer pages, or stage2 skeleton markdown.",
        },
        "stage4": {
            "available": stage4_available,
            "reason": None if stage4_available else "Missing stage3 record, checkpoints, or markdown outputs.",
        },
        "stage5": {
            "available": stage5_available,
            "reason": None if stage5_available else "Missing stage3 transcription outputs or stage4 matched_pairs/source snapshot outputs.",
        },
    }
    clearable_outputs = {
        "stage1": bool(
            task_paths.get("stage1_manifest_dir")
            or task_paths.get("question_dir")
            or task_paths.get("answer_dir")
            or task_paths.get("catalogue_dir")
            or task_paths.get("stage2_output_dir")
            or task_paths.get("stage3_output_dir")
            or task_paths.get("stage4_match_dir")
            or task_paths.get("stage5_result_dir")
        ),
        "stage2": bool(
            task_paths.get("stage2_output_dir")
            or task_paths.get("stage3_output_dir")
            or task_paths.get("stage4_match_dir")
            or task_paths.get("stage5_result_dir")
        ),
        "stage3": bool(task_paths.get("stage3_output_dir") or task_paths.get("stage4_match_dir") or task_paths.get("stage5_result_dir")),
        "stage4": bool(task_paths.get("stage4_match_dir") or task_paths.get("stage5_result_dir")),
        "stage5": bool(task_paths.get("stage5_result_dir")),
    }
    if task_state:
        current_action = dict(task_state.get("current_action", {}))
        for stage_name, payload in stage_map.items():
            payload["status"] = _nested_stage_status(task_state, stage_name)
            payload["current_action"] = current_action
            payload["clear_available"] = clearable_outputs[stage_name]
            payload["clear_reason"] = None if clearable_outputs[stage_name] else f"No outputs exist for {stage_name}."
            payload["stop_available"] = _stop_available_for_stage(active_handle, stage_name)
            payload["stop_reason"] = None
            if not payload["stop_available"]:
                payload["stop_reason"] = "Stop is only available for stages in the current queued/running action."
            if active_handle is not None:
                payload["ui_blocked_reason"] = "Task is already queued or running."
    else:
        for stage_name, payload in stage_map.items():
            payload["clear_available"] = clearable_outputs[stage_name]
            payload["clear_reason"] = None if clearable_outputs[stage_name] else f"No outputs exist for {stage_name}."
            payload["stop_available"] = _stop_available_for_stage(active_handle, stage_name)
            payload["stop_reason"] = None
            if not payload["stop_available"]:
                payload["stop_reason"] = "Stop is only available for stages in the current queued/running action."
    return stage_map


def _discover_task_paths(
    *,
    book_name: str,
    source_dir: Path,
    book_root: Path,
    runtime: dict[str, Any],
) -> dict[str, Path | None]:
    question_pdf = None
    answer_pdf = None
    for pdf_path in sorted(source_dir.glob("*.pdf")):
        doc_kind = detect_doc_kind(pdf_path.stem)
        if doc_kind is None:
            continue
        if doc_kind is DocKind.QUESTION and question_pdf is None:
            question_pdf = pdf_path.resolve()
        elif doc_kind is DocKind.ANSWER and answer_pdf is None:
            answer_pdf = pdf_path.resolve()

    stage1_manifest_path = book_root / "01_manifest" / "stage1_manifest.json"
    stage1_manifest = read_json(stage1_manifest_path) if stage1_manifest_path.exists() else {}
    question_dir = _resolve_doc_dir_from_manifest(
        stage1_manifest=stage1_manifest,
        book_root=book_root,
        book_name=book_name,
        doc_kind="question",
        aliases=QUESTION_DIR_ALIASES,
    )
    answer_dir = _resolve_doc_dir_from_manifest(
        stage1_manifest=stage1_manifest,
        book_root=book_root,
        book_name=book_name,
        doc_kind="answer",
        aliases=ANSWER_DIR_ALIASES,
    )
    catalogue_dir = _resolve_catalogue_dir(book_root=book_root, book_name=book_name)
    skeleton_md = _resolve_skeleton_markdown(book_root=book_root, runtime=runtime)
    stage3_output_dir = (book_root / "03_transcription").resolve() if (book_root / "03_transcription").exists() else None
    stage3_summary = dict(runtime.get("stage3", {}).get("summary", {}))
    question_markdown = _summary_path(stage3_summary.get("question_markdown_path")) or _find_markdown(
        stage3_output_dir,
        include_tokens=QUESTION_MD_TOKENS,
    )
    answer_markdown = _summary_path(stage3_summary.get("answer_markdown_path")) or _find_markdown(
        stage3_output_dir,
        include_tokens=ANSWER_MD_TOKENS,
    )
    figure_assets = _summary_path(stage3_summary.get("figure_assets_path"))
    stage3_record = (
        stage3_output_dir / "stage3_record.json"
        if stage3_output_dir and (stage3_output_dir / "stage3_record.json").exists()
        else None
    )
    question_checkpoint = (
        stage3_output_dir / "question_checkpoint.json"
        if stage3_output_dir and (stage3_output_dir / "question_checkpoint.json").exists()
        else None
    )
    answer_checkpoint = (
        stage3_output_dir / "answer_checkpoint.json"
        if stage3_output_dir and (stage3_output_dir / "answer_checkpoint.json").exists()
        else None
    )

    stage4_summary = dict(runtime.get("stage4", {}))
    stage4_match_dir = book_root / "05_match"
    match_record = _summary_path(stage4_summary.get("record_path")) or (
        stage4_match_dir / "match_record.json" if (stage4_match_dir / "match_record.json").exists() else None
    )
    match_checkpoint = _summary_path(stage4_summary.get("checkpoint_path")) or (
        stage4_match_dir / "match_checkpoint.json" if (stage4_match_dir / "match_checkpoint.json").exists() else None
    )
    matched_pairs = _summary_path(stage4_summary.get("matched_pairs_path")) or (
        stage4_match_dir / "matched_pairs.json" if (stage4_match_dir / "matched_pairs.json").exists() else None
    )
    matched_preview = _summary_path(stage4_summary.get("matched_preview_path")) or (
        stage4_match_dir / "matched_preview.md" if (stage4_match_dir / "matched_preview.md").exists() else None
    )
    stage4_source_snapshot_dir = (
        _summary_path(stage4_summary.get("source_snapshot_dir"))
        or (
            (stage4_match_dir / "source_snapshot").resolve()
            if (stage4_match_dir / "source_snapshot").exists()
            else None
        )
    )
    stage4_source_snapshot_manifest = _summary_path(stage4_summary.get("source_snapshot_manifest_path")) or (
        (stage4_match_dir / "source_snapshot_manifest.json").resolve()
        if (stage4_match_dir / "source_snapshot_manifest.json").exists()
        else None
    )

    stage5_summary = dict(runtime.get("stage5", {}).get("summary", {}))
    stage5_result_dir = (
        _summary_path(runtime.get("stage5", {}).get("output_dir"))
        or _summary_path(stage5_summary.get("output_dir"))
        or _first_existing_path(_stage5_result_dir_candidates(book_root, book_name=book_name))
    )
    stage5_record = _summary_path(stage5_summary.get("record_path")) or (
        stage5_result_dir / "stage5_record.json"
        if stage5_result_dir is not None and (stage5_result_dir / "stage5_record.json").exists()
        else None
    )
    stage5_aggregated_json = _summary_path(runtime.get("stage5", {}).get("aggregated_json_path")) or _summary_path(stage5_summary.get("aggregated_json_path")) or _find_stage5_output(
        stage5_result_dir,
        suffix=".json",
        exclude_names=("stage5_record.json",),
    )
    stage5_preview = _summary_path(runtime.get("stage5", {}).get("preview_path")) or _summary_path(stage5_summary.get("preview_path")) or _find_stage5_output(
        stage5_result_dir,
        suffix=".md",
    )

    return {
        "question_pdf": question_pdf,
        "answer_pdf": answer_pdf,
        "stage1_manifest_dir": stage1_manifest_path.parent if stage1_manifest_path.parent.exists() else None,
        "stage1_manifest": stage1_manifest_path if stage1_manifest_path.exists() else None,
        "question_dir": question_dir,
        "answer_dir": answer_dir,
        "catalogue_dir": catalogue_dir,
        "stage2_output_dir": (book_root / "02_dictionary").resolve() if (book_root / "02_dictionary").exists() else None,
        "skeleton_md": skeleton_md,
        "stage3_output_dir": stage3_output_dir,
        "stage3_record": stage3_record,
        "question_checkpoint": question_checkpoint,
        "answer_checkpoint": answer_checkpoint,
        "question_markdown": question_markdown,
        "answer_markdown": answer_markdown,
        "figure_assets": figure_assets,
        "stage4_match_dir": stage4_match_dir.resolve() if stage4_match_dir.exists() else None,
        "stage4_source_snapshot_dir": stage4_source_snapshot_dir,
        "stage4_source_snapshot_manifest": stage4_source_snapshot_manifest,
        "match_record": match_record,
        "match_checkpoint": match_checkpoint,
        "matched_pairs": matched_pairs,
        "matched_preview": matched_preview,
        "stage5_result_dir": stage5_result_dir,
        "stage5_record": stage5_record,
        "stage5_aggregated_json": stage5_aggregated_json,
        "stage5_preview": stage5_preview,
    }


def _resolve_doc_dir_from_manifest(
    *,
    stage1_manifest: dict[str, Any],
    book_root: Path,
    book_name: str,
    doc_kind: str,
    aliases: tuple[str, ...],
) -> Path | None:
    docs = stage1_manifest.get("docs", [])
    if isinstance(docs, list):
        for item in docs:
            if not isinstance(item, dict):
                continue
            if str(item.get("doc_kind", "")).strip().lower() != doc_kind:
                continue
            doc_dir = _summary_path(item.get("doc_dir"))
            if doc_dir is not None and doc_dir.exists():
                return doc_dir
    raw_root = book_root / "00_cut_raw_image"
    for alias in aliases:
        candidate = raw_root / f"{book_name}_{alias}"
        if candidate.exists() and any(candidate.glob("page_*.png")):
            return candidate.resolve()
    return None


def _resolve_catalogue_dir(*, book_root: Path, book_name: str) -> Path | None:
    raw_root = book_root / "00_cut_raw_image"
    for alias in CATALOGUE_DIR_ALIASES:
        candidate = raw_root / f"{book_name}_{alias}"
        if candidate.exists() and any(candidate.glob("*.png")):
            return candidate.resolve()
    return None


def _resolve_skeleton_markdown(*, book_root: Path, runtime: dict[str, Any]) -> Path | None:
    stage2_summary = dict(runtime.get("stage2", {}).get("summary", {}))
    summary_path = _summary_path(stage2_summary.get("skeleton_markdown_path"))
    if summary_path is not None:
        return summary_path
    output_dir = book_root / "02_dictionary"
    if not output_dir.exists():
        return None
    for candidate in sorted(output_dir.glob("*.md")):
        if any(token in candidate.name for token in SKELETON_NAME_TOKENS):
            return candidate.resolve()
    return None


def _find_markdown(output_dir: Path | None, *, include_tokens: tuple[str, ...]) -> Path | None:
    if output_dir is None or not output_dir.exists():
        return None
    for candidate in sorted(output_dir.glob("*.md")):
        lowered = candidate.name.lower()
        if any(token.lower() in lowered for token in include_tokens):
            return candidate.resolve()
    return None


def _find_stage5_output(
    output_dir: Path | None,
    *,
    suffix: str,
    exclude_names: tuple[str, ...] = (),
) -> Path | None:
    if output_dir is None or not output_dir.exists():
        return None
    excluded = set(exclude_names)
    for candidate in sorted(output_dir.glob(f"*{suffix}")):
        if candidate.name in excluded:
            continue
        return candidate.resolve()
    return None


def _resolve_display_status(
    *,
    readiness_status: str,
    runtime: dict[str, Any],
    task_state: dict[str, Any],
    active_handle: TaskHandle | None,
) -> str:
    if active_handle is not None:
        return active_handle.status
    state_status = str(task_state.get("status", "")).strip().lower()
    if state_status in TASK_TERMINAL_STATES:
        return state_status
    current_action = dict(task_state.get("current_action", {}))
    current_action_status = str(current_action.get("status", "")).strip().lower()
    if bool(current_action.get("stop_requested")) and (
        current_action_status in {"queued", "running"} or state_status in {"queued", "running"}
    ):
        return "stopped"
    if current_action_status in {"queued", "running"} or state_status in {"queued", "running"}:
        return "interrupted"
    if any(str(runtime.get(stage, {}).get("status", "")).strip().lower() == "running" for stage in TASK_STAGES):
        return "interrupted"
    if any(str(runtime.get(stage, {}).get("status", "")).strip().lower() == "failed" for stage in TASK_STAGES):
        return "failed"
    if any(str(runtime.get(stage, {}).get("status", "")).strip().lower() == "stopped" for stage in TASK_STAGES):
        return "stopped"
    return readiness_status


def _resolve_current_stage(
    active_handle: TaskHandle | None,
    task_state: dict[str, Any],
    runtime: dict[str, Any],
) -> str | None:
    if active_handle is not None:
        return _normalize_stage(active_handle.current_stage)
    current_action = dict(task_state.get("current_action", {}))
    current_action_status = str(current_action.get("status", "")).strip().lower()
    current_stage = _normalize_stage(task_state.get("current_stage"))
    if current_stage and current_action_status in {"queued", "running"}:
        return current_stage
    for stage_name in TASK_STAGES:
        if str(runtime.get(stage_name, {}).get("status", "")).strip().lower() == "running":
            return stage_name
    for stage_name in reversed(TASK_STAGES):
        stage_status = str(runtime.get(stage_name, {}).get("status", "")).strip().lower()
        if stage_status and stage_status != "not_started":
            return stage_name
    if current_stage:
        return current_stage
    return None


def _normalize_runtime_for_display(
    *,
    runtime: dict[str, Any],
    task_state: dict[str, Any],
    active_handle: TaskHandle | None,
    status: str,
) -> dict[str, Any]:
    normalized = copy.deepcopy(runtime)
    if active_handle is not None:
        return normalized

    current_action = dict(task_state.get("current_action", {}))
    current_action_status = str(current_action.get("status", "")).strip().lower()
    state_status = str(task_state.get("status", "")).strip().lower()
    has_stale_running = (
        current_action_status in {"queued", "running"}
        or state_status in {"queued", "running"}
        or any(str(normalized.get(stage, {}).get("status", "")).strip().lower() == "running" for stage in TASK_STAGES)
    )
    if not has_stale_running:
        return normalized

    stop_requested = bool(current_action.get("stop_requested"))
    stop_stage = _normalize_stage(current_action.get("stop_stage")) or _normalize_stage(task_state.get("current_stage"))
    normalized_task_status = str(status or "").strip().lower()

    for stage_name in TASK_STAGES:
        payload = normalized.get(stage_name)
        if not isinstance(payload, dict):
            continue
        stage_status = str(payload.get("status", "")).strip().lower()
        if stage_status != "running":
            continue
        if stop_requested and normalized_task_status == "stopped" and stage_name == stop_stage:
            payload["status"] = "stopped"
        else:
            payload["status"] = "interrupted"
    return normalized


def _resolve_last_error(task_state: dict[str, Any], runtime: dict[str, Any]) -> str:
    state_error = str(task_state.get("last_error_message", "")).strip()
    if state_error:
        return state_error
    for stage_name in reversed(TASK_STAGES):
        stage_payload = dict(runtime.get(stage_name, {}))
        stage_error = str(stage_payload.get("last_error_message", "")).strip()
        if stage_error:
            return stage_error
    return ""


def _resolve_warning_count(runtime: dict[str, Any]) -> int:
    total = 0
    for stage_name in TASK_STAGES:
        payload = dict(runtime.get(stage_name, {}))
        total += int(payload.get("warning_count", 0) or 0)
    return total


def _build_current_action(active_handle: TaskHandle | None, task_state: dict[str, Any]) -> dict[str, Any] | None:
    if active_handle is not None:
        return {
            "mode": active_handle.action_mode,
            "requested_stage": active_handle.requested_stage,
            "chain": list(active_handle.chain),
            "status": active_handle.status,
            "requested_at": active_handle.requested_at,
            "started_at": active_handle.started_at,
            "finished_at": active_handle.finished_at,
            "stop_requested": active_handle.stop_requested,
            "stop_stage": active_handle.stop_stage,
            "stop_requested_at": active_handle.stop_requested_at,
        }
    current_action = task_state.get("current_action")
    if isinstance(current_action, dict) and current_action:
        return copy.deepcopy(current_action)
    return None


def _build_continue_action(
    *,
    active_handle: TaskHandle | None,
    task_state: dict[str, Any],
    runtime: dict[str, Any],
    status: str,
    current_stage: str | None,
    events: list[dict[str, Any]],
) -> dict[str, Any]:
    if active_handle is not None:
        return {
            "available": False,
            "resume_stage": None,
            "chain": [],
            "reason": "Task is already queued or running.",
            "interruption_reason": "",
            "source_status": active_handle.status,
        }
    current_action = _build_current_action(None, task_state)
    if current_action is None:
        return {
            "available": False,
            "resume_stage": None,
            "chain": [],
            "reason": "No previous task action was recorded.",
            "interruption_reason": "",
            "source_status": None,
        }

    normalized_status = str(status or "").strip().lower()
    if normalized_status not in TASK_CONTINUE_ELIGIBLE_STATES:
        return {
            "available": False,
            "resume_stage": None,
            "chain": [],
            "reason": "No interrupted/stopped execution is waiting to continue.",
            "interruption_reason": "",
            "source_status": normalized_status or None,
        }
    if bool(current_action.get("stop_requested")) and normalized_status != "stopped":
        return {
            "available": False,
            "resume_stage": None,
            "chain": [],
            "reason": "A manual stop has been requested for this task action.",
            "interruption_reason": _continue_reason(
                task_state=task_state,
                status=normalized_status,
                events=events,
                current_action=current_action,
            ),
            "source_status": normalized_status or None,
        }

    original_chain = [
        normalized_stage
        for item in current_action.get("chain", [])
        if (normalized_stage := _normalize_stage(item)) is not None
    ]
    resume_stage = _resolve_continue_stage(
        current_action=current_action,
        task_state=task_state,
        runtime=runtime,
        current_stage=current_stage,
        status=normalized_status,
        chain=original_chain,
        events=events,
    )
    if resume_stage is None:
        return {
            "available": False,
            "resume_stage": None,
            "chain": [],
            "reason": "Unable to determine which stage should resume from saved state.",
            "interruption_reason": _continue_reason(
                task_state=task_state,
                status=normalized_status,
                events=events,
                current_action=current_action,
            ),
            "source_status": normalized_status or None,
        }
    return {
        "available": True,
        "resume_stage": resume_stage,
        "chain": _continue_chain(resume_stage=resume_stage, original_chain=original_chain),
        "reason": None,
        "interruption_reason": _continue_reason(
            task_state=task_state,
            status=normalized_status,
            events=events,
            current_action=current_action,
        ),
        "source_status": normalized_status or None,
    }


def _resolve_continue_stage(
    *,
    current_action: dict[str, Any],
    task_state: dict[str, Any],
    runtime: dict[str, Any],
    current_stage: str | None,
    status: str,
    chain: list[str],
    events: list[dict[str, Any]],
) -> str | None:
    last_event = _latest_control_event(events, current_action=current_action)
    event_stage = _normalize_stage((last_event or {}).get("stage"))
    boundary = str(((last_event or {}).get("details") or {}).get("boundary", "")).strip().lower()
    if str((last_event or {}).get("kind", "")).strip().lower() == "stopped" and event_stage is not None:
        if boundary == "after_stage":
            return _next_stage_in_chain(event_stage, chain) or event_stage
        return event_stage
    if str((last_event or {}).get("kind", "")).strip().lower() == "stage_failed" and event_stage is not None:
        return event_stage
    if current_stage is not None:
        return current_stage
    if chain:
        first_unfinished = _first_unfinished_stage(chain, runtime)
        if first_unfinished is not None:
            return first_unfinished
        return chain[0]
    if status == "interrupted":
        return _last_active_runtime_stage(runtime)
    return None


def _continue_chain(*, resume_stage: str, original_chain: list[str]) -> list[str]:
    normalized_resume_stage = _normalize_stage(resume_stage)
    normalized_chain = [stage for stage in original_chain if _normalize_stage(stage) is not None]
    if normalized_resume_stage is None:
        return list(normalized_chain)
    if normalized_resume_stage in normalized_chain:
        index = normalized_chain.index(normalized_resume_stage)
        return list(normalized_chain[index:])
    if normalized_resume_stage not in TASK_STAGES:
        return list(normalized_chain)
    stage_index = TASK_STAGES.index(normalized_resume_stage)
    return list(TASK_STAGES[stage_index:])


def _continue_reason(
    *,
    task_state: dict[str, Any],
    status: str,
    events: list[dict[str, Any]],
    current_action: dict[str, Any],
) -> str:
    last_event = _latest_control_event(events, current_action=current_action)
    if last_event is not None:
        event_message = str(last_event.get("message", "")).strip()
        if event_message:
            return event_message
    last_error = str(task_state.get("last_error_message", "")).strip()
    if last_error:
        return last_error
    if status == "interrupted":
        return "Previous execution no longer has a live worker, but the saved task state still shows an unfinished run."
    if status == "stopped":
        return "Previous execution stopped at a safe boundary and left checkpoints in place."
    if status == "failed":
        return "Previous execution failed after saving intermediate state."
    return ""


def _latest_control_event(events: list[dict[str, Any]], *, current_action: dict[str, Any]) -> dict[str, Any] | None:
    relevant_events = _events_for_current_action(events, current_action=current_action)
    for event in reversed(relevant_events):
        kind = str(event.get("kind", "")).strip().lower()
        if kind in {"stopped", "stage_failed"}:
            return event
    return None


def _events_for_current_action(events: list[dict[str, Any]], *, current_action: dict[str, Any]) -> list[dict[str, Any]]:
    requested_at = str(current_action.get("requested_at", "")).strip()
    if not requested_at:
        return events
    return [
        event
        for event in events
        if str(event.get("at", "")).strip() >= requested_at
    ]


def _next_stage_in_chain(stage_name: str, chain: list[str]) -> str | None:
    if stage_name not in chain:
        return None
    index = chain.index(stage_name) + 1
    if index >= len(chain):
        return None
    return chain[index]


def _first_unfinished_stage(chain: list[str], runtime: dict[str, Any]) -> str | None:
    for stage_name in chain:
        stage_status = str(runtime.get(stage_name, {}).get("status", "")).strip().lower()
        if stage_status not in {"completed", "completed_with_warning"}:
            return stage_name
    return None


def _last_active_runtime_stage(runtime: dict[str, Any]) -> str | None:
    for stage_name in reversed(TASK_STAGES):
        stage_status = str(runtime.get(stage_name, {}).get("status", "")).strip().lower()
        if stage_status in {"running", "stopped", "failed"}:
            return stage_name
    return None


def _stop_available_for_stage(active_handle: TaskHandle | None, stage_name: str) -> bool:
    if active_handle is None:
        return False
    if active_handle.status not in {"queued", "running"}:
        return False
    return stage_name in active_handle.chain


def _validate_action(*, task: dict[str, Any], action_mode: str, chain: list[str]) -> dict[str, Any]:
    if task["readiness_status"] == "gray_disabled":
        return {"ok": False, "reason": task.get("bulk_disabled_reason") or "Task is disabled."}
    if not chain:
        return {"ok": False, "reason": "No stages selected."}

    stages = dict(task["stages"])
    if action_mode == "full":
        if task["readiness_status"] != "ready_full":
            return {"ok": False, "reason": "Task is not ready for stage1->5 execution."}
        return {"ok": True}

    first_stage = chain[0]
    if action_mode == "from_stage" and first_stage == "stage1":
        if task["readiness_status"] != "ready_full":
            return {"ok": False, "reason": "Running from stage1 to stage5 requires both question and answer PDFs."}
        return {"ok": True}

    stage_info = dict(stages.get(first_stage, {}))
    if not stage_info.get("available", False):
        return {"ok": False, "reason": stage_info.get("reason") or f"{first_stage} is not available."}
    return {"ok": True}


def _resolve_action_chain(action_mode: str, requested_stage: str | None) -> list[str]:
    if action_mode == "full":
        return list(TASK_STAGES)
    if requested_stage is None:
        raise RuntimeError("A stage must be provided for this action.")
    index = TASK_STAGES.index(requested_stage)
    if action_mode == "from_stage":
        return list(TASK_STAGES[index:])
    if action_mode == "stage_only":
        return [requested_stage]
    if action_mode == "continue_auto":
        raise RuntimeError("continue_auto requires an explicit resume chain.")
    raise RuntimeError(f"Unsupported action mode: {action_mode}")


def _normalize_action_mode(value: str) -> str:
    normalized = str(value or "").strip().lower()
    mapping = {
        "full": "full",
        "run_full": "full",
        "from_stage": "from_stage",
        "run_from_stage": "from_stage",
        "stage_only": "stage_only",
        "run_stage_only": "stage_only",
        "continue_auto": "continue_auto",
        "continue": "continue_auto",
    }
    if normalized not in mapping:
        raise RuntimeError(f"Unsupported action mode: {value!r}")
    return mapping[normalized]


def _normalize_stage(value: str | None) -> str | None:
    if value is None:
        return None
    normalized = str(value).strip().lower()
    if normalized not in TASK_STAGES:
        raise RuntimeError(f"Unsupported stage name: {value!r}")
    return normalized


def _resolve_task_terminal_status(*, task: dict[str, Any], stage_results: dict[str, dict[str, Any]]) -> str:
    for result in stage_results.values():
        if str(result.get("status", "")).strip().lower() == "completed_with_warning":
            return "completed_with_warning"
    if task["warning_count"]:
        return "completed_with_warning"
    for stage_name in TASK_STAGES:
        stage_status = str(task["runtime"].get(stage_name, {}).get("status", "")).strip().lower()
        if stage_status == "completed_with_warning":
            return "completed_with_warning"
    return "completed"


def _build_exception_report(
    *,
    task_id: str,
    status: str,
    runtime: dict[str, Any],
    current_action: dict[str, Any] | None,
    last_error_message: str,
    warnings: list[str],
) -> dict[str, Any]:
    stage_issues: list[dict[str, Any]] = []
    warning_messages = list(warnings)
    last_failure: dict[str, Any] | None = None

    for stage_name in TASK_STAGES:
        stage_payload = dict(runtime.get(stage_name, {}))
        stage_status = str(stage_payload.get("status", "")).strip().lower()
        warning_count = int(stage_payload.get("warning_count", 0) or 0)
        issue: dict[str, Any] | None = None
        if stage_status == "failed":
            issue = {
                "stage": stage_name,
                "severity": "error",
                "message": str(stage_payload.get("last_error_message", "")).strip() or f"{stage_name} failed.",
            }
        elif stage_status == "completed_with_warning" or warning_count > 0:
            issue = {
                "stage": stage_name,
                "severity": "warning",
                "message": f"{stage_name} completed with {warning_count} warning(s).",
            }
        if issue is not None:
            stage_issues.append(issue)
            if issue["severity"] == "error" and last_failure is None:
                last_failure = issue
        if warning_count > 0 and issue is not None:
            warning_messages.append(issue["message"])

    if last_error_message and last_failure is None:
        last_failure = {
            "stage": current_action.get("requested_stage") if isinstance(current_action, dict) else None,
            "severity": "error",
            "message": last_error_message,
        }

    return {
        "task_id": task_id,
        "updated_at": _utc_now_iso(),
        "status": status,
        "current_action": current_action,
        "last_error_message": last_error_message,
        "last_failure": last_failure,
        "warnings": warning_messages,
        "stage_issues": stage_issues,
        "recovery_suggestions": _recovery_suggestions(last_failure=last_failure, stage_issues=stage_issues),
    }


def _recovery_suggestions(*, last_failure: dict[str, Any] | None, stage_issues: list[dict[str, Any]]) -> list[str]:
    stage_name = str((last_failure or {}).get("stage", "")).strip().lower()
    if stage_name == "stage1":
        return ["Check the canonical question/answer PDFs, then rerun stage1 or run the full task again."]
    if stage_name == "stage2":
        return ["Check catalogue page splitting results under 00_cut_raw_image, then retry from stage2."]
    if stage_name == "stage3":
        return ["Inspect stage3 checkpoints and markdown outputs, then retry from stage3."]
    if stage_name == "stage4":
        return ["Inspect match checkpoints and unresolved answers, then retry from stage4."]
    if stage_name == "stage5":
        return ["If stage4 is complete, inspect matched_pairs.json and source_snapshot under 05_match. Otherwise, rerun stage5 from the completed 03_transcription outputs."]
    if any(issue.get("severity") == "warning" for issue in stage_issues):
        return ["Review warnings in the task log and rerun the affected stage only if the outputs look wrong."]
    return ["No active exception. You can rerun a specific stage from the task detail view if needed."]


def _should_stop_before_stage(handle: TaskHandle, stage_name: str) -> bool:
    return bool(handle.stop_requested and handle.stop_stage == stage_name)


def _should_stop_after_stage(handle: TaskHandle, stage_name: str) -> bool:
    return bool(handle.stop_requested and handle.stop_stage == stage_name)


def _clear_stage_outputs(book_root: Path, stage_name: str) -> list[str]:
    cascade_map = {
        "stage1": ["00_cut_raw_image", "01_manifest", "02_dictionary", "03_transcription", "05_match"],
        "stage2": ["02_dictionary", "03_transcription", "05_match"],
        "stage3": ["03_transcription", "05_match"],
        "stage4": ["05_match"],
        "stage5": [],
    }
    cleared: list[str] = []
    cleared_targets: set[str] = set()
    for relative_name in cascade_map[stage_name]:
        target = book_root / relative_name
        if not target.exists():
            continue
        shutil.rmtree(target, ignore_errors=True)
        cleared_targets.add(str(target))
        cleared.append(str(target))
    for target in _stage5_result_dir_candidates(book_root):
        if not target.exists():
            continue
        shutil.rmtree(target, ignore_errors=True)
        normalized_target = str(target)
        if normalized_target in cleared_targets:
            continue
        cleared_targets.add(normalized_target)
        cleared.append(normalized_target)
    return cleared


def _delete_task_runtime_snapshots(book_root: Path) -> None:
    task_root = book_root / "_task"
    for target in [task_root / "task_state.json", task_root / "exception_report.json"]:
        if target.exists():
            target.unlink()


def _append_task_event_row(
    *,
    task_runtime_paths: dict[str, str],
    task_id: str,
    book_name: str,
    level: str,
    kind: str,
    status: str,
    stage: str | None,
    message: str,
    details: dict[str, Any] | None = None,
) -> None:
    events_path = Path(str(task_runtime_paths["task_events_path"]))
    with _TASK_EVENT_FILE_LOCK:
        rows = read_jsonl(events_path) if events_path.exists() else []
        rows.append(
            {
                "event_id": len(rows) + 1,
                "at": _utc_now_iso(),
                "level": level,
                "kind": kind,
                "task_id": task_id,
                "book_name": book_name,
                "status": status,
                "stage": stage,
                "action_mode": None,
                "requested_stage": None,
                "chain": [],
                "message": message,
                "details": to_jsonable(details or {}),
            }
        )
        write_jsonl(events_path, rows)


def _task_runtime_paths(book_root: Path) -> dict[str, str]:
    task_root = book_root / "_task"
    return {
        "task_root": str(task_root),
        "task_state_path": str(task_root / "task_state.json"),
        "task_events_path": str(task_root / "task_events.jsonl"),
        "exception_report_path": str(task_root / "exception_report.json"),
        "task_config_path": str(task_root / "task_config.json"),
    }


def _default_task_config() -> dict[str, Any]:
    return {
        "auto_continue_on_timeout": False,
    }


def _normalize_task_config(payload: object) -> dict[str, Any]:
    base = _default_task_config()
    if not isinstance(payload, dict):
        return base
    base["auto_continue_on_timeout"] = bool(payload.get("auto_continue_on_timeout", False))
    if payload.get("updated_at"):
        base["updated_at"] = str(payload.get("updated_at"))
    return base


def _read_task_config(book_root: Path) -> dict[str, Any]:
    payload = read_json_if_exists(Path(_task_runtime_paths(book_root)["task_config_path"])) or {}
    return _normalize_task_config(payload)


def _write_task_config(book_root: Path, payload: dict[str, Any]) -> None:
    config_path = Path(_task_runtime_paths(book_root)["task_config_path"])
    config_path.parent.mkdir(parents=True, exist_ok=True)
    write_json(config_path, _normalize_task_config(payload))


def _is_timeout_like_text(value: object) -> bool:
    text = str(value or "").strip().lower()
    if not text:
        return False
    return any(
        token in text
        for token in (
            "timeout",
            "timed out",
            "readtimeout",
            "read timeout",
            "gateway timeout",
            "524",
            "超时",
        )
    )


def _is_timeout_like_task(task: dict[str, Any]) -> bool:
    texts = [
        task.get("last_error_message"),
        dict(task.get("continue_action") or {}).get("interruption_reason"),
        dict(task.get("exception_report") or {}).get("last_error_message"),
    ]
    current_action = dict(task.get("current_action") or {})
    for event in reversed(_events_for_current_action(task.get("events", []), current_action=current_action)):
        kind = str(event.get("kind", "")).strip().lower()
        if kind in {"stage_failed", "stopped"}:
            texts.append(event.get("message"))
            break
    return any(_is_timeout_like_text(text) for text in texts)


def _timeout_auto_continue_trigger_at(
    *,
    task_state: dict[str, Any],
    events: list[dict[str, Any]],
) -> datetime | None:
    current_action = dict(task_state.get("current_action", {}))
    last_event = _latest_control_event(events, current_action=current_action)
    for raw_value in (
        (last_event or {}).get("at"),
        current_action.get("finished_at"),
        task_state.get("updated_at"),
    ):
        parsed = _parse_optional_iso_datetime(raw_value)
        if parsed is not None:
            return parsed
    return None


def _timeout_auto_continue_fingerprint(
    *,
    task_state: dict[str, Any],
    continue_action: dict[str, Any],
    trigger_at: datetime,
    last_error_message: str,
) -> str:
    current_action = dict(task_state.get("current_action", {}))
    requested_at = str(current_action.get("requested_at", "")).strip()
    resume_stage = str(continue_action.get("resume_stage", "")).strip()
    return "|".join(
        [
            requested_at,
            trigger_at.isoformat(timespec="seconds"),
            resume_stage,
            str(last_error_message or "").strip(),
        ]
    )


def _saved_continue_kwargs_from_task_state(task_state: dict[str, Any]) -> dict[str, Any]:
    payload = dict(task_state.get("last_options", {}) or {})
    return {
        "provider_profile": payload.get("provider_profile"),
        "model": str(payload.get("model", "gpt-5.4")),
        "reasoning_effort": str(payload.get("reasoning_effort", "high")),
        "dpi": int(payload.get("dpi", 200) or 200),
        "prefix_limit": int(payload.get("prefix_limit", 12) or 12),
        "suffix_limit": int(payload.get("suffix_limit", 12) or 12),
        "move_catalogue_pages": bool(payload.get("move_catalogue_pages", True)),
        "strip_pages": bool(payload.get("strip_pages", True)),
        "max_question_pages": _int_or_none(payload.get("max_question_pages")),
        "max_answer_pages": _int_or_none(payload.get("max_answer_pages")),
        "answer_two_pass_mode": bool(payload.get("answer_two_pass_mode", True)),
    }


def _task_action_has_manual_stop_request(task_state: dict[str, Any]) -> bool:
    current_action = dict(task_state.get("current_action", {}) or {})
    return bool(current_action.get("stop_requested"))


def _synthetic_task_handle(*, task_id: str, source_root: Path, workspace_root: Path) -> TaskHandle:
    return TaskHandle(
        task_id=task_id,
        source_root=source_root,
        workspace_root=workspace_root,
        options={},
        action_mode="task_config",
        requested_stage=None,
        chain=[],
        requested_at=_utc_now_iso(),
        status="completed",
    )


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _parse_optional_iso_datetime(raw_value: object) -> datetime | None:
    if raw_value in (None, ""):
        return None
    try:
        return _parse_iso_datetime(str(raw_value))
    except ValueError:
        return None


def _parse_iso_datetime(raw_value: str) -> datetime:
    parsed = datetime.fromisoformat(str(raw_value))
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _gray_reason_for_entry(entry: Path) -> str:
    if entry.is_file():
        return "Top-level file is not a canonical book directory. Run stage0 importer first."
    return "Directory is not a canonical book task yet. Expected direct child PDFs like <dir>_习题.pdf / <dir>_答案.pdf."


def _stage_result_excerpt(stage_name: str, result: dict[str, Any]) -> dict[str, Any]:
    keys_by_stage = {
        "stage1": ("status", "manifest_path", "record_path", "summary_path"),
        "stage2": ("status", "record_path", "output_dir", "skeleton_markdown_path"),
        "stage3": ("status", "record_path", "output_dir", "question_markdown_path", "answer_markdown_path"),
        "stage4": ("status", "record_path", "matched_pairs_path", "matched_preview_path", "source_snapshot_dir", "source_snapshot_manifest_path", "exact_count", "probable_count"),
        "stage5": ("status", "record_path", "output_dir", "export_mode", "full_transcription_dir", "aggregated_json_path", "preview_path", "pair_count"),
    }
    keys = keys_by_stage.get(stage_name, tuple(result.keys()))
    return {key: to_jsonable(result.get(key)) for key in keys if key in result}


def _stage5_result_dir_candidates(book_root: Path, *, book_name: str | None = None) -> tuple[Path, ...]:
    resolved_book_name = book_name or book_root.name
    preferred = book_root.parent.parent / "result" / resolved_book_name
    legacy = book_root / "result" / resolved_book_name
    if preferred == legacy:
        return (preferred,)
    return (preferred, legacy)


def _first_existing_path(candidates: tuple[Path, ...]) -> Path | None:
    for candidate in candidates:
        if candidate.exists():
            return candidate.resolve()
    return None


def _summary_path(raw_value: object) -> Path | None:
    if raw_value in (None, ""):
        return None
    candidate = Path(str(raw_value))
    if candidate.exists():
        return candidate.resolve()
    return None


def _required_path(raw_value: object, *, label: str) -> Path:
    path = _path_or_none(raw_value)
    if path is None:
        raise RuntimeError(f"Missing required path: {label}")
    return path


def _path_or_none(raw_value: object) -> Path | None:
    if raw_value in (None, ""):
        return None
    return Path(str(raw_value)).resolve()


def _int_or_none(raw_value: object) -> int | None:
    if raw_value in (None, ""):
        return None
    return int(raw_value)


def _nested_stage_status(task_state: dict[str, Any], stage_name: str) -> str | None:
    runtime = dict(task_state.get("runtime", {}))
    stage_payload = runtime.get(stage_name)
    if isinstance(stage_payload, dict):
        status = str(stage_payload.get("status", "")).strip()
        return status or None
    return None


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()
