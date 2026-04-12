from __future__ import annotations

import copy
import json
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from stage0.service import process_source_root as run_stage0_source_root
from stage1.discovery import discover_books
from stage1.json_io import read_json
from stage1.models import BookInput
from stage1.service import process_book as run_stage1_book
from stage2.service import process_book_root as run_stage2_book_root
from stage3.service import process_explicit_inputs as run_stage3_explicit_inputs
from stage4.service import run_stage4 as run_stage4_match
from stage5.service import run_stage5

from pipeline.introspection import snapshot_book_runtime, snapshot_stage0

QUESTION_DIR_SUFFIX = "\u4e60\u9898"
ANSWER_DIR_SUFFIX = "\u7b54\u6848"
SKELETON_MARKDOWN_SUFFIX = "\u4e60\u9898_\u76ee\u5f55\u6587\u6863\u9aa8\u67b6.md"
PIPELINE_STAGES = ("stage1", "stage2", "stage3", "stage4", "stage5")


@dataclass
class RunHandle:
    run_id: str
    state_path: Path
    state: dict[str, Any]
    lock: threading.RLock = field(default_factory=threading.RLock)
    thread: threading.Thread | None = None
    retry_threads: dict[str, threading.Thread] = field(default_factory=dict)


class PipelineRunManager:
    def __init__(self) -> None:
        self._runs: dict[str, RunHandle] = {}
        self._lock = threading.RLock()

    def start_run(
        self,
        *,
        source_root: Path,
        workspace_root: Path,
        provider_profile: str | None = None,
        model: str = "gpt-5.4",
        reasoning_effort: str = "high",
        dpi: int = 200,
        prefix_limit: int = 12,
        suffix_limit: int = 12,
        stage0_workers: int = 4,
        max_parallel_books: int = 2,
        move_catalogue_pages: bool = True,
        strip_pages: bool = True,
        resume: bool = True,
        include_stage0: bool = True,
        book_names: Iterable[str] | None = None,
        max_question_pages: int | None = None,
        max_answer_pages: int | None = None,
        answer_two_pass_mode: bool = True,
    ) -> dict[str, Any]:
        source_root = source_root.resolve()
        workspace_root = workspace_root.resolve()
        run_id = _build_run_id()
        state_path = workspace_root / "_pipeline_runs" / run_id / "state.json"
        state = {
            "run_id": run_id,
            "source_root": str(source_root),
            "workspace_root": str(workspace_root),
            "provider_profile": provider_profile,
            "status": "queued",
            "created_at": _utc_now_iso(),
            "started_at": None,
            "finished_at": None,
            "updated_at": _utc_now_iso(),
            "active": False,
            "last_error_message": "",
            "options": {
                "model": model,
                "reasoning_effort": reasoning_effort,
                "dpi": dpi,
                "prefix_limit": prefix_limit,
                "suffix_limit": suffix_limit,
                "stage0_workers": max(1, int(stage0_workers)),
                "max_parallel_books": max(1, int(max_parallel_books)),
                "move_catalogue_pages": bool(move_catalogue_pages),
                "strip_pages": bool(strip_pages),
                "resume": bool(resume),
                "include_stage0": bool(include_stage0),
                "book_names": sorted(_normalize_book_names(book_names)),
                "max_question_pages": max_question_pages,
                "max_answer_pages": max_answer_pages,
                "answer_two_pass_mode": bool(answer_two_pass_mode),
            },
            "stage0": {
                "status": "pending" if include_stage0 else "skipped",
                "record_path": str(workspace_root / source_root.name / "stage0_record.json"),
                "started_at": None,
                "finished_at": None,
                "summary": None,
                "last_error_message": "",
            },
            "books": [],
            "missing_selected_books": [],
            "book_status_counts": {},
        }
        handle = RunHandle(run_id=run_id, state_path=state_path, state=state)
        with self._lock:
            self._runs[run_id] = handle
        self._persist(handle)

        thread = threading.Thread(
            target=self._execute_run,
            args=(handle,),
            name=f"pipeline-run-{run_id}",
            daemon=True,
        )
        handle.thread = thread
        thread.start()
        return self.get_run(run_id, include_runtime=False)

    def list_runs(self) -> list[dict[str, Any]]:
        with self._lock:
            run_ids = sorted(self._runs, key=lambda item: self._runs[item].state.get("created_at", ""), reverse=True)
        return [self.get_run(run_id, include_runtime=False) for run_id in run_ids]

    def get_run(self, run_id: str, *, include_runtime: bool = True) -> dict[str, Any]:
        handle = self._require_run(run_id)
        with handle.lock:
            snapshot = copy.deepcopy(handle.state)
        if not include_runtime:
            return snapshot

        snapshot["stage0"]["observed"] = snapshot_stage0(Path(snapshot["stage0"]["record_path"]))
        for book in snapshot.get("books", []):
            book_root_raw = str(book.get("book_root", "")).strip()
            if not book_root_raw:
                continue
            book["observed"] = snapshot_book_runtime(Path(book_root_raw))
        return snapshot

    def retry_book(self, run_id: str, book_id: str, *, from_stage: str | None = None) -> dict[str, Any]:
        handle = self._require_run(run_id)
        normalized_stage = _normalize_stage_name(from_stage)
        with handle.lock:
            if handle.state.get("active"):
                raise RuntimeError("The run is still active. Retry is only available after the current work settles.")
            book = _find_book(handle.state, book_id)
            if book is None:
                raise KeyError(f"Unknown book_id: {book_id}")
            if normalized_stage is None:
                normalized_stage = _default_retry_stage(book)
            _reset_book_for_retry(book, from_stage=normalized_stage)
            book["retry_count"] = int(book.get("retry_count", 0) or 0) + 1
            handle.state["active"] = True
            handle.state["started_at"] = handle.state.get("started_at") or _utc_now_iso()
            handle.state["finished_at"] = None
            handle.state["updated_at"] = _utc_now_iso()
            self._refresh_state_locked(handle.state)
            self._persist_locked(handle)

        thread = threading.Thread(
            target=self._retry_book_worker,
            args=(handle, book_id, normalized_stage),
            name=f"pipeline-retry-{run_id}-{book_id}",
            daemon=True,
        )
        with handle.lock:
            handle.retry_threads[book_id] = thread
        thread.start()
        return self.get_run(run_id, include_runtime=False)

    def _execute_run(self, handle: RunHandle) -> None:
        try:
            self._mark_run_started(handle)
            options = dict(handle.state["options"])
            source_root = Path(handle.state["source_root"])
            workspace_root = Path(handle.state["workspace_root"])

            if options["include_stage0"]:
                self._mark_stage0_running(handle)
                try:
                    stage0_summary = run_stage0_source_root(
                        source_root,
                        workspace_root=workspace_root,
                        provider_profile=handle.state.get("provider_profile"),
                        workers=int(options["stage0_workers"] or 1),
                    )
                    self._mark_stage0_completed(handle, stage0_summary)
                except Exception as exc:
                    self._mark_stage0_failed(handle, exc)
                    self._finish_run_if_idle(handle)
                    return
            else:
                self._mark_stage0_skipped(handle)

            books = discover_books(source_root)
            selected = set(options.get("book_names", []))
            if selected:
                books = [book for book in books if book.book_name in selected]

            self._initialize_books(handle, books=books, selected_books=selected)
            runnable_book_ids = [
                book["book_id"]
                for book in handle.state["books"]
                if book.get("status") == "queued"
            ]
            if not runnable_book_ids:
                self._finish_run_if_idle(handle)
                return

            with ThreadPoolExecutor(max_workers=max(1, int(options["max_parallel_books"] or 1))) as executor:
                futures = {
                    executor.submit(self._run_book_pipeline, handle, book_id, "stage1"): book_id
                    for book_id in runnable_book_ids
                }
                for future in as_completed(futures):
                    future.result()
        finally:
            self._finish_run_if_idle(handle)

    def _retry_book_worker(self, handle: RunHandle, book_id: str, start_stage: str) -> None:
        try:
            self._run_book_pipeline(handle, book_id, start_stage)
        finally:
            with handle.lock:
                handle.retry_threads.pop(book_id, None)
            self._finish_run_if_idle(handle)

    def _run_book_pipeline(self, handle: RunHandle, book_id: str, start_stage: str) -> None:
        options = dict(handle.state["options"])
        provider_profile = handle.state.get("provider_profile")
        stage_name = start_stage
        try:
            book_state = self._get_book_snapshot(handle, book_id)
            if book_state is None:
                return
            book = BookInput(
                book_name=str(book_state["book_name"]),
                question_pdf=Path(book_state["question_pdf"]) if book_state.get("question_pdf") else None,
                answer_pdf=Path(book_state["answer_pdf"]) if book_state.get("answer_pdf") else None,
                warnings=list(book_state.get("warnings", [])),
            )
            workspace_root = Path(handle.state["workspace_root"])
            book_root = Path(book_state["book_root"])

            if _stage_index(start_stage) <= _stage_index("stage1"):
                stage_name = "stage1"
                self._mark_book_stage_running(handle, book_id, stage_name)
                stage1_summary = run_stage1_book(
                    book_name=book.book_name,
                    question_pdf=book.question_pdf,
                    answer_pdf=book.answer_pdf,
                    warnings=book.warnings,
                    workspace_root=workspace_root,
                    provider_profile=provider_profile,
                    model=str(options["model"]),
                    dpi=int(options["dpi"]),
                    prefix_limit=int(options["prefix_limit"]),
                    suffix_limit=int(options["suffix_limit"]),
                    reasoning_effort=str(options["reasoning_effort"]),
                    move_catalogue_pages=bool(options["move_catalogue_pages"]),
                    strip_pages=bool(options["strip_pages"]),
                    resume=bool(options["resume"]),
                )
                self._mark_book_stage_completed(handle, book_id, stage_name, stage1_summary)
            else:
                stage1_summary = _require_stage_summary(self._get_book_snapshot(handle, book_id), "stage1")

            manifest_path = Path(str(stage1_summary["manifest_path"])).resolve()
            manifest = read_json(manifest_path)
            book_name = _resolve_book_name(manifest, manifest_path)
            question_dir = _resolve_doc_dir(
                book_root=book_root,
                book_name=book_name,
                stage1_manifest=manifest,
                doc_kind="question",
                fallback_suffix=QUESTION_DIR_SUFFIX,
            )
            answer_dir = _resolve_doc_dir(
                book_root=book_root,
                book_name=book_name,
                stage1_manifest=manifest,
                doc_kind="answer",
                fallback_suffix=ANSWER_DIR_SUFFIX,
            )
            self._update_book_paths(handle, book_id, question_dir=question_dir, answer_dir=answer_dir)

            if question_dir is None:
                self._stop_book_with_warning(
                    handle,
                    book_id,
                    stop_stage="stage1",
                    reason="stage2 requires a question page directory from stage1.",
                )
                return

            if _stage_index(start_stage) <= _stage_index("stage2"):
                stage_name = "stage2"
                self._mark_book_stage_running(handle, book_id, stage_name)
                stage2_summary = run_stage2_book_root(
                    book_root,
                    provider_profile=provider_profile,
                    model=str(options["model"]),
                    reasoning_effort=str(options["reasoning_effort"]),
                    resume=bool(options["resume"]),
                )
                self._mark_book_stage_completed(handle, book_id, stage_name, stage2_summary)
            else:
                stage2_summary = _require_stage_summary(self._get_book_snapshot(handle, book_id), "stage2")

            skeleton_md = _resolve_skeleton_path(
                book_root=book_root,
                book_name=book_name,
                stage2_summary=stage2_summary,
            )
            self._update_book_paths(handle, book_id, skeleton_md=skeleton_md)

            if answer_dir is None:
                self._stop_book_with_warning(
                    handle,
                    book_id,
                    stop_stage="stage2",
                    reason="stage3 requires an answer page directory from stage1.",
                )
                return

            if _stage_index(start_stage) <= _stage_index("stage3"):
                stage_name = "stage3"
                self._mark_book_stage_running(handle, book_id, stage_name)
                stage3_summary = run_stage3_explicit_inputs(
                    book_name=book_name,
                    question_dir=question_dir,
                    answer_dir=answer_dir,
                    skeleton_md=skeleton_md,
                    output_root=workspace_root,
                    provider_profile=provider_profile,
                    model=str(options["model"]),
                    reasoning_effort=str(options["reasoning_effort"]),
                    resume=bool(options["resume"]),
                    max_question_pages=options.get("max_question_pages"),
                    max_answer_pages=options.get("max_answer_pages"),
                    answer_two_pass_mode=bool(options.get("answer_two_pass_mode", True)),
                    mode="all",
                )
                self._mark_book_stage_completed(handle, book_id, stage_name, stage3_summary)
            else:
                stage3_summary = _require_stage_summary(self._get_book_snapshot(handle, book_id), "stage3")

            if _stage_index(start_stage) <= _stage_index("stage4"):
                stage_name = "stage4"
                self._mark_book_stage_running(handle, book_id, stage_name)
                stage4_summary = run_stage4_match(
                    output_dir=Path(str(stage3_summary["output_dir"])).resolve(),
                    provider_profile=provider_profile,
                    model=str(options["model"]),
                    reasoning_effort=str(options["reasoning_effort"]),
                    resume=bool(options["resume"]),
                )
                self._mark_book_stage_completed(handle, book_id, stage_name, stage4_summary)
            else:
                stage4_summary = _require_stage_summary(self._get_book_snapshot(handle, book_id), "stage4")

            if _stage_index(start_stage) <= _stage_index("stage5"):
                stage_name = "stage5"
                self._mark_book_stage_running(handle, book_id, stage_name)
                stage5_summary = run_stage5(output_dir=Path(str(stage3_summary["output_dir"])).resolve())
                self._mark_book_stage_completed(handle, book_id, stage_name, stage5_summary)
            else:
                stage5_summary = _require_stage_summary(self._get_book_snapshot(handle, book_id), "stage5")

            final_status = _combine_statuses(
                [
                    stage1_summary.get("status"),
                    stage2_summary.get("status"),
                    stage3_summary.get("status"),
                    stage4_summary.get("status"),
                    stage5_summary.get("status"),
                ]
            )
            self._mark_book_finished(handle, book_id, status=final_status)
        except Exception as exc:
            self._mark_book_stage_failed(handle, book_id, stage_name, exc)

    def _initialize_books(self, handle: RunHandle, *, books: list[BookInput], selected_books: set[str]) -> None:
        with handle.lock:
            existing_missing = sorted(selected_books - {book.book_name for book in books}) if selected_books else []
            handle.state["missing_selected_books"] = existing_missing
            book_rows = [
                _build_book_state(index=index, book=book, workspace_root=Path(handle.state["workspace_root"]))
                for index, book in enumerate(sorted(books, key=lambda item: item.book_name), start=1)
            ]
            next_index = len(book_rows) + 1
            for missing_name in existing_missing:
                book_rows.append(
                    {
                        "book_id": f"book_{next_index:04d}",
                        "book_name": missing_name,
                        "book_root": "",
                        "question_pdf": None,
                        "answer_pdf": None,
                        "warnings": [],
                        "status": "skipped",
                        "current_stage": None,
                        "current_stage_status": "skipped",
                        "stop_stage": None,
                        "stop_reason": "Book was not discovered under the current source root.",
                        "last_error_message": "",
                        "retry_count": 0,
                        "updated_at": _utc_now_iso(),
                        "stages": _build_stage_state_map(),
                    }
                )
                next_index += 1
            handle.state["books"] = book_rows
            self._refresh_state_locked(handle.state)
            self._persist_locked(handle)

    def _mark_run_started(self, handle: RunHandle) -> None:
        with handle.lock:
            handle.state["status"] = "running"
            handle.state["active"] = True
            handle.state["started_at"] = handle.state.get("started_at") or _utc_now_iso()
            handle.state["finished_at"] = None
            handle.state["updated_at"] = _utc_now_iso()
            self._refresh_state_locked(handle.state)
            self._persist_locked(handle)

    def _mark_stage0_running(self, handle: RunHandle) -> None:
        with handle.lock:
            handle.state["stage0"]["status"] = "running"
            handle.state["stage0"]["started_at"] = _utc_now_iso()
            handle.state["stage0"]["finished_at"] = None
            handle.state["updated_at"] = _utc_now_iso()
            self._refresh_state_locked(handle.state)
            self._persist_locked(handle)

    def _mark_stage0_completed(self, handle: RunHandle, summary: dict[str, Any]) -> None:
        with handle.lock:
            handle.state["stage0"]["status"] = str(summary.get("status", "completed"))
            handle.state["stage0"]["summary"] = _json_ready(summary)
            handle.state["stage0"]["finished_at"] = _utc_now_iso()
            handle.state["updated_at"] = _utc_now_iso()
            self._refresh_state_locked(handle.state)
            self._persist_locked(handle)

    def _mark_stage0_failed(self, handle: RunHandle, exc: Exception) -> None:
        with handle.lock:
            handle.state["stage0"]["status"] = "failed"
            handle.state["stage0"]["finished_at"] = _utc_now_iso()
            handle.state["stage0"]["last_error_message"] = str(exc)[:400]
            handle.state["last_error_message"] = str(exc)[:400]
            self._refresh_state_locked(handle.state)
            self._persist_locked(handle)

    def _mark_stage0_skipped(self, handle: RunHandle) -> None:
        with handle.lock:
            handle.state["stage0"]["status"] = "skipped"
            handle.state["stage0"]["finished_at"] = _utc_now_iso()
            self._refresh_state_locked(handle.state)
            self._persist_locked(handle)

    def _mark_book_stage_running(self, handle: RunHandle, book_id: str, stage_name: str) -> None:
        with handle.lock:
            book = _find_book(handle.state, book_id)
            if book is None:
                return
            stage = book["stages"][stage_name]
            stage["status"] = "running"
            stage["started_at"] = stage.get("started_at") or _utc_now_iso()
            stage["finished_at"] = None
            stage["summary"] = None
            book["status"] = "running"
            book["current_stage"] = stage_name
            book["current_stage_status"] = "running"
            book["updated_at"] = _utc_now_iso()
            handle.state["updated_at"] = _utc_now_iso()
            self._refresh_state_locked(handle.state)
            self._persist_locked(handle)

    def _mark_book_stage_completed(
        self,
        handle: RunHandle,
        book_id: str,
        stage_name: str,
        summary: dict[str, Any],
        ) -> None:
        with handle.lock:
            book = _find_book(handle.state, book_id)
            if book is None:
                return
            stage = book["stages"][stage_name]
            stage["status"] = str(summary.get("status", "completed"))
            stage["finished_at"] = _utc_now_iso()
            stage["summary"] = _json_ready(summary)
            if "record_path" in summary:
                stage["record_path"] = str(summary["record_path"])
            book["current_stage"] = stage_name
            book["current_stage_status"] = stage["status"]
            book["updated_at"] = _utc_now_iso()
            handle.state["updated_at"] = _utc_now_iso()
            self._refresh_state_locked(handle.state)
            self._persist_locked(handle)

    def _mark_book_stage_failed(self, handle: RunHandle, book_id: str, stage_name: str, exc: Exception) -> None:
        with handle.lock:
            book = _find_book(handle.state, book_id)
            if book is None:
                return
            stage = book["stages"][stage_name]
            stage["status"] = "failed"
            stage["finished_at"] = _utc_now_iso()
            stage["summary"] = {"status": "failed", "error": str(exc)[:400]}
            book["status"] = "failed"
            book["current_stage"] = stage_name
            book["current_stage_status"] = "failed"
            book["last_error_message"] = str(exc)[:400]
            book["updated_at"] = _utc_now_iso()
            handle.state["last_error_message"] = str(exc)[:400]
            handle.state["updated_at"] = _utc_now_iso()
            self._refresh_state_locked(handle.state)
            self._persist_locked(handle)

    def _mark_book_finished(self, handle: RunHandle, book_id: str, *, status: str) -> None:
        with handle.lock:
            book = _find_book(handle.state, book_id)
            if book is None:
                return
            book["status"] = status
            book["current_stage_status"] = status
            book["updated_at"] = _utc_now_iso()
            handle.state["updated_at"] = _utc_now_iso()
            self._refresh_state_locked(handle.state)
            self._persist_locked(handle)

    def _stop_book_with_warning(self, handle: RunHandle, book_id: str, *, stop_stage: str, reason: str) -> None:
        with handle.lock:
            book = _find_book(handle.state, book_id)
            if book is None:
                return
            book["status"] = "completed_with_warning"
            book["current_stage"] = stop_stage
            book["current_stage_status"] = "completed_with_warning"
            book["stop_stage"] = stop_stage
            book["stop_reason"] = reason
            book["updated_at"] = _utc_now_iso()
            handle.state["updated_at"] = _utc_now_iso()
            self._refresh_state_locked(handle.state)
            self._persist_locked(handle)

    def _update_book_paths(
        self,
        handle: RunHandle,
        book_id: str,
        *,
        question_dir: Path | None = None,
        answer_dir: Path | None = None,
        skeleton_md: Path | None = None,
    ) -> None:
        with handle.lock:
            book = _find_book(handle.state, book_id)
            if book is None:
                return
            if question_dir is not None:
                book["question_dir"] = str(question_dir)
            if answer_dir is not None:
                book["answer_dir"] = str(answer_dir)
            if skeleton_md is not None:
                book["skeleton_markdown_path"] = str(skeleton_md)
            book["updated_at"] = _utc_now_iso()
            handle.state["updated_at"] = _utc_now_iso()
            self._persist_locked(handle)

    def _get_book_snapshot(self, handle: RunHandle, book_id: str) -> dict[str, Any] | None:
        with handle.lock:
            book = _find_book(handle.state, book_id)
            return copy.deepcopy(book) if book is not None else None

    def _finish_run_if_idle(self, handle: RunHandle) -> None:
        with handle.lock:
            current_thread = threading.current_thread()
            if _is_thread_alive(handle.thread) and handle.thread is not current_thread:
                return
            if any(
                _is_thread_alive(thread) and thread is not current_thread
                for thread in handle.retry_threads.values()
            ):
                return
            handle.state["active"] = False
            handle.state["finished_at"] = _utc_now_iso()
            handle.state["updated_at"] = _utc_now_iso()
            self._refresh_state_locked(handle.state)
            self._persist_locked(handle)

    def _persist(self, handle: RunHandle) -> None:
        with handle.lock:
            self._persist_locked(handle)

    def _persist_locked(self, handle: RunHandle) -> None:
        handle.state_path.parent.mkdir(parents=True, exist_ok=True)
        temp_path = handle.state_path.with_suffix(".tmp")
        temp_path.write_text(json.dumps(_json_ready(handle.state), ensure_ascii=False, indent=2), encoding="utf-8")
        temp_path.replace(handle.state_path)

    def _refresh_state_locked(self, state: dict[str, Any]) -> None:
        book_status_counts: dict[str, int] = {}
        for book in state.get("books", []):
            status = str(book.get("status", "unknown"))
            book_status_counts[status] = book_status_counts.get(status, 0) + 1
        state["book_status_counts"] = book_status_counts

        active = bool(state.get("active"))
        if active:
            state["status"] = "running"
            return

        statuses = [state.get("stage0", {}).get("status")] + [book.get("status") for book in state.get("books", [])]
        state["status"] = _combine_statuses(statuses, treat_skipped_as_warning=True)

    def _require_run(self, run_id: str) -> RunHandle:
        with self._lock:
            handle = self._runs.get(run_id)
        if handle is None:
            raise KeyError(f"Unknown run_id: {run_id}")
        return handle


def _build_book_state(*, index: int, book: BookInput, workspace_root: Path) -> dict[str, Any]:
    now = _utc_now_iso()
    return {
        "book_id": f"book_{index:04d}",
        "book_name": book.book_name,
        "book_root": str((workspace_root / book.book_name).resolve()),
        "question_pdf": str(book.question_pdf) if book.question_pdf is not None else None,
        "answer_pdf": str(book.answer_pdf) if book.answer_pdf is not None else None,
        "warnings": list(book.warnings),
        "status": "queued",
        "current_stage": None,
        "current_stage_status": "pending",
        "stop_stage": None,
        "stop_reason": "",
        "last_error_message": "",
        "retry_count": 0,
        "updated_at": now,
        "stages": _build_stage_state_map(),
    }


def _build_stage_state_map() -> dict[str, dict[str, Any]]:
    return {
        stage_name: {
            "status": "pending",
            "started_at": None,
            "finished_at": None,
            "summary": None,
            "record_path": None,
        }
        for stage_name in PIPELINE_STAGES
    }


def _find_book(state: dict[str, Any], book_id: str) -> dict[str, Any] | None:
    for book in state.get("books", []):
        if str(book.get("book_id")) == book_id:
            return book
    return None


def _reset_book_for_retry(book: dict[str, Any], *, from_stage: str) -> None:
    book["status"] = "queued"
    book["current_stage"] = None
    book["current_stage_status"] = "pending"
    book["stop_stage"] = None
    book["stop_reason"] = ""
    book["last_error_message"] = ""
    book["updated_at"] = _utc_now_iso()
    for stage_name in PIPELINE_STAGES:
        if _stage_index(stage_name) < _stage_index(from_stage):
            continue
        book["stages"][stage_name] = {
            "status": "pending",
            "started_at": None,
            "finished_at": None,
            "summary": None,
            "record_path": None,
        }


def _default_retry_stage(book: dict[str, Any]) -> str:
    for stage_name in PIPELINE_STAGES:
        if str(book["stages"][stage_name].get("status", "")).strip().lower() == "failed":
            return stage_name
    current_stage = _normalize_stage_name(book.get("current_stage"))
    return current_stage or "stage1"


def _require_stage_summary(book: dict[str, Any] | None, stage_name: str) -> dict[str, Any]:
    if book is None:
        raise RuntimeError("Missing book state.")
    summary = book["stages"][stage_name].get("summary")
    if not isinstance(summary, dict):
        raise RuntimeError(f"Missing persisted summary for {stage_name}.")
    return dict(summary)


def _resolve_book_name(stage1_manifest: dict[str, Any], manifest_path: Path) -> str:
    book_name = str(stage1_manifest.get("book_name", "")).strip()
    return book_name or manifest_path.parent.parent.name


def _resolve_doc_dir(
    *,
    book_root: Path,
    book_name: str,
    stage1_manifest: dict[str, Any],
    doc_kind: str,
    fallback_suffix: str,
) -> Path | None:
    docs = stage1_manifest.get("docs", [])
    if isinstance(docs, list):
        for item in docs:
            if not isinstance(item, dict):
                continue
            if str(item.get("doc_kind", "")).strip().lower() != doc_kind:
                continue
            doc_dir_raw = str(item.get("doc_dir", "")).strip()
            if doc_dir_raw:
                doc_dir = Path(doc_dir_raw).resolve()
                if doc_dir.exists():
                    return doc_dir
            break
    fallback = book_root / "00_cut_raw_image" / f"{book_name}_{fallback_suffix}"
    return fallback if fallback.exists() else None


def _resolve_skeleton_path(
    *,
    book_root: Path,
    book_name: str,
    stage2_summary: dict[str, Any],
) -> Path:
    summary_path = str(stage2_summary.get("skeleton_markdown_path", "")).strip()
    if summary_path:
        skeleton_md = Path(summary_path).resolve()
        if skeleton_md.exists():
            return skeleton_md
    fallback = book_root / "02_dictionary" / f"{book_name}_{SKELETON_MARKDOWN_SUFFIX}"
    if fallback.exists():
        return fallback.resolve()
    raise FileNotFoundError(f"Missing stage2 skeleton markdown for {book_name}: {fallback}")


def _combine_statuses(statuses: Iterable[object], *, treat_skipped_as_warning: bool = False) -> str:
    normalized = [str(status or "").strip().lower() for status in statuses if str(status or "").strip()]
    if any(status == "failed" for status in normalized):
        return "failed"
    warning_statuses = {"completed_with_warning"}
    if treat_skipped_as_warning:
        warning_statuses.add("skipped")
    if any(status in warning_statuses for status in normalized):
        return "completed_with_warning"
    if any(status in {"queued", "pending", "running"} for status in normalized):
        return "running"
    if any(status not in {"completed", "skipped"} for status in normalized):
        return "completed_with_warning"
    return "completed"


def _normalize_book_names(book_names: Iterable[str] | None) -> set[str]:
    if book_names is None:
        return set()
    return {str(book_name).strip() for book_name in book_names if str(book_name).strip()}


def _stage_index(stage_name: str) -> int:
    return PIPELINE_STAGES.index(stage_name)


def _normalize_stage_name(stage_name: object) -> str | None:
    normalized = str(stage_name or "").strip().lower()
    return normalized if normalized in PIPELINE_STAGES else None


def _build_run_id() -> str:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
    return f"run_{stamp}_{uuid.uuid4().hex[:8]}"


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _is_thread_alive(thread: threading.Thread | None) -> bool:
    return thread is not None and thread.is_alive()


def _json_ready(value: Any) -> Any:
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, dict):
        return {str(key): _json_ready(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_ready(item) for item in value]
    return value
