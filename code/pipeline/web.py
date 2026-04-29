from __future__ import annotations

import asyncio
import json
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from pipeline.task_manager import TaskBoardManager

APP_ROOT = Path(__file__).resolve().parents[2]
UI_ROOT = APP_ROOT / "UI"

app = FastAPI(title="Book Task Board", version="2.0")
task_manager = TaskBoardManager()


class Stage0RunRequest(BaseModel):
    source_root: str = "source_file"
    workspace_root: str = "workspace"
    provider_profile: str | None = None


class BulkTaskRunRequest(BaseModel):
    source_root: str = "source_file"
    workspace_root: str = "workspace"
    task_ids: list[str] = Field(default_factory=list)
    provider_profile: str | None = None
    model: str = "gpt-5.4"
    reasoning_effort: str = "high"
    dpi: int = 200
    prefix_limit: int = 12
    suffix_limit: int = 12
    move_catalogue_pages: bool = True
    strip_pages: bool = True
    resume: bool = True
    max_question_pages: int | None = None
    max_answer_pages: int | None = None
    answer_two_pass_mode: bool = True


class TaskRunRequest(BaseModel):
    source_root: str = "source_file"
    workspace_root: str = "workspace"
    mode: str = "full"
    stage: str | None = None
    provider_profile: str | None = None
    model: str = "gpt-5.4"
    reasoning_effort: str = "high"
    dpi: int = 200
    prefix_limit: int = 12
    suffix_limit: int = 12
    move_catalogue_pages: bool = True
    strip_pages: bool = True
    resume: bool = True
    max_question_pages: int | None = None
    max_answer_pages: int | None = None
    answer_two_pass_mode: bool = True


class RuntimeSettingsRequest(BaseModel):
    source_root: str = "source_file"
    workspace_root: str = "workspace"
    task_parallelism: int = Field(default=40, ge=1)


class TaskStageActionRequest(BaseModel):
    source_root: str = "source_file"
    workspace_root: str = "workspace"
    stage: str


class TaskTimeoutAutoContinueRequest(BaseModel):
    source_root: str = "source_file"
    workspace_root: str = "workspace"
    enabled: bool = False


if UI_ROOT.exists():
    app.mount("/static", StaticFiles(directory=UI_ROOT), name="static")


@app.get("/")
def index() -> FileResponse:
    index_path = UI_ROOT / "index.html"
    if not index_path.exists():
        raise HTTPException(status_code=404, detail="UI assets are missing.")
    return FileResponse(index_path)


@app.post("/api/stage0/run")
def run_stage0(payload: Stage0RunRequest) -> dict[str, object]:
    try:
        return task_manager.run_stage0(
            source_root=Path(payload.source_root),
            workspace_root=Path(payload.workspace_root),
            provider_profile=payload.provider_profile,
            workers=1,
        )
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@app.get("/api/tasks")
def get_task_board(source_root: str = "source_file", workspace_root: str = "workspace") -> dict[str, object]:
    return task_manager.get_board(source_root=Path(source_root), workspace_root=Path(workspace_root))


@app.post("/api/runtime-settings")
def update_runtime_settings(payload: RuntimeSettingsRequest) -> dict[str, object]:
    task_manager.update_runtime_settings(task_parallelism=payload.task_parallelism)
    return task_manager.get_board(source_root=Path(payload.source_root), workspace_root=Path(payload.workspace_root))


@app.get("/api/tasks/events")
async def board_events(
    request: Request,
    source_root: str = "source_file",
    workspace_root: str = "workspace",
    once: bool = False,
) -> StreamingResponse:
    async def event_stream():
        last_payload = ""
        while True:
            if await request.is_disconnected():
                return
            payload = task_manager.get_board(source_root=Path(source_root), workspace_root=Path(workspace_root))
            encoded = json.dumps(payload, ensure_ascii=False)
            if encoded != last_payload:
                last_payload = encoded
                yield f"data: {encoded}\n\n"
                if once:
                    return
            await asyncio.sleep(1.0)

    return StreamingResponse(event_stream(), media_type="text/event-stream")


@app.get("/api/tasks/{task_id}")
def get_task_detail(task_id: str, source_root: str = "source_file", workspace_root: str = "workspace") -> dict[str, object]:
    try:
        return task_manager.get_task(task_id, source_root=Path(source_root), workspace_root=Path(workspace_root))
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.post("/api/tasks/run-bulk")
def run_task_bulk(payload: BulkTaskRunRequest) -> dict[str, object]:
    try:
        return task_manager.run_tasks_bulk(
            source_root=Path(payload.source_root),
            workspace_root=Path(payload.workspace_root),
            task_ids=payload.task_ids,
            provider_profile=payload.provider_profile,
            model=payload.model,
            reasoning_effort=payload.reasoning_effort,
            dpi=payload.dpi,
            prefix_limit=payload.prefix_limit,
            suffix_limit=payload.suffix_limit,
            move_catalogue_pages=payload.move_catalogue_pages,
            strip_pages=payload.strip_pages,
            resume=payload.resume,
            max_question_pages=payload.max_question_pages,
            max_answer_pages=payload.max_answer_pages,
            answer_two_pass_mode=payload.answer_two_pass_mode,
        )
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@app.post("/api/tasks/{task_id}/run")
def run_single_task(task_id: str, payload: TaskRunRequest) -> dict[str, object]:
    try:
        return task_manager.run_task(
            task_id=task_id,
            source_root=Path(payload.source_root),
            workspace_root=Path(payload.workspace_root),
            action_mode=payload.mode,
            stage=payload.stage,
            provider_profile=payload.provider_profile,
            model=payload.model,
            reasoning_effort=payload.reasoning_effort,
            dpi=payload.dpi,
            prefix_limit=payload.prefix_limit,
            suffix_limit=payload.suffix_limit,
            move_catalogue_pages=payload.move_catalogue_pages,
            strip_pages=payload.strip_pages,
            resume=payload.resume,
            max_question_pages=payload.max_question_pages,
            max_answer_pages=payload.max_answer_pages,
            answer_two_pass_mode=payload.answer_two_pass_mode,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@app.post("/api/tasks/{task_id}/continue")
def continue_single_task(task_id: str, payload: TaskRunRequest) -> dict[str, object]:
    try:
        return task_manager.continue_task(
            task_id=task_id,
            source_root=Path(payload.source_root),
            workspace_root=Path(payload.workspace_root),
            provider_profile=payload.provider_profile,
            model=payload.model,
            reasoning_effort=payload.reasoning_effort,
            dpi=payload.dpi,
            prefix_limit=payload.prefix_limit,
            suffix_limit=payload.suffix_limit,
            move_catalogue_pages=payload.move_catalogue_pages,
            strip_pages=payload.strip_pages,
            max_question_pages=payload.max_question_pages,
            max_answer_pages=payload.max_answer_pages,
            answer_two_pass_mode=payload.answer_two_pass_mode,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@app.post("/api/tasks/{task_id}/timeout-auto-continue")
def update_task_timeout_auto_continue(task_id: str, payload: TaskTimeoutAutoContinueRequest) -> dict[str, object]:
    try:
        return task_manager.set_task_timeout_auto_continue(
            task_id=task_id,
            source_root=Path(payload.source_root),
            workspace_root=Path(payload.workspace_root),
            enabled=payload.enabled,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@app.post("/api/tasks/{task_id}/clear-stage")
def clear_task_stage(task_id: str, payload: TaskStageActionRequest) -> dict[str, object]:
    try:
        return task_manager.clear_task_stage(
            task_id=task_id,
            source_root=Path(payload.source_root),
            workspace_root=Path(payload.workspace_root),
            stage=payload.stage,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@app.post("/api/tasks/{task_id}/stop-stage")
def stop_task_stage(task_id: str, payload: TaskStageActionRequest) -> dict[str, object]:
    try:
        return task_manager.request_stop_task_stage(
            task_id=task_id,
            source_root=Path(payload.source_root),
            workspace_root=Path(payload.workspace_root),
            stage=payload.stage,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@app.get("/api/tasks/{task_id}/events")
async def task_events(
    task_id: str,
    request: Request,
    source_root: str = "source_file",
    workspace_root: str = "workspace",
    once: bool = False,
) -> StreamingResponse:
    async def event_stream():
        last_payload = ""
        while True:
            if await request.is_disconnected():
                return
            try:
                payload = task_manager.get_task(task_id, source_root=Path(source_root), workspace_root=Path(workspace_root))
            except KeyError:
                yield "event: error\ndata: {\"detail\": \"task not found\"}\n\n"
                return
            encoded = json.dumps(payload, ensure_ascii=False)
            if encoded != last_payload:
                last_payload = encoded
                yield f"data: {encoded}\n\n"
                if once:
                    return
            await asyncio.sleep(1.0)

    return StreamingResponse(event_stream(), media_type="text/event-stream")
