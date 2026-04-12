from __future__ import annotations

import shutil
from pathlib import Path
from typing import Callable

from GPT.client import ResponsesClient, StructuredModelClient
from common.page_naming import page_sort_key
from common.settings import load_settings
from stage1.json_io import read_json
from stage3.models import (
    ANSWER_MARKDOWN_SUFFIX,
    QUESTION_MARKDOWN_SUFFIX,
    AnswerCheckpoint,
    QuestionCheckpoint,
    Stage3Context,
    Stage3RunRecord,
)
from stage3.performance.profiler import ProfilingModelClient
from stage3.performance.report import write_aggregated_logs, write_performance_summary
from stage3.placement_review.service import PLACEMENT_REVIEW_TIMEOUT_SECONDS
from stage3.phase_00_bootstrap.service import bootstrap_run
from stage3.phase_10_prepare_outline.service import run as run_phase_10
from stage3.phase_20_transcribe_question.service import run as run_phase_20
from stage3.phase_30_transcribe_answer.service import run as run_phase_30
from stage3.phase_50_finalize.service import run as run_phase_50
from stage3.record import assert_signature_matches, load_json_if_exists, utc_now_iso, write_record
from stage3.stop import StopChecker, Stage3StopRequested, raise_if_stop_requested

QUESTION_SLOT_MODE = "leaf_breadcrumb_v1"
STAGE3_MODES = {"all", "question", "answer", "finalize"}
TRANSCRIPTION_REQUEST_TIMEOUT_SECONDS = 320.0


def _build_model_client_factory(
    *,
    provider_profile: str | None,
    model: str,
    reasoning_effort: str,
    request_timeout_seconds: float | None = None,
    fixed_attempt_timeout_seconds: float | None = None,
) -> Callable[[], StructuredModelClient]:
    def factory() -> StructuredModelClient:
        settings = load_settings(profile_name=provider_profile)
        settings.model = model
        settings.reasoning_effort = reasoning_effort
        if request_timeout_seconds is not None:
            settings.request_timeout_seconds = max(settings.request_timeout_seconds, float(request_timeout_seconds))
        if fixed_attempt_timeout_seconds is not None:
            settings.fixed_attempt_timeout_seconds = max(1.0, float(fixed_attempt_timeout_seconds))
        return ResponsesClient(settings)

    return factory


def process_explicit_inputs(
    *,
    book_name: str,
    question_dir: Path,
    answer_dir: Path,
    skeleton_md: Path,
    output_root: Path = Path("workspace_test2"),
    provider_profile: str | None = None,
    model: str = "gpt-5.4",
    reasoning_effort: str = "high",
    resume: bool = True,
    max_question_pages: int | None = None,
    max_answer_pages: int | None = None,
    answer_two_pass_mode: bool = True,
    mode: str = "all",
    model_client_factory: Callable[[], StructuredModelClient] | None = None,
    should_stop: StopChecker = None,
) -> dict[str, object]:
    normalized_mode = str(mode or "all").strip().lower()
    if normalized_mode not in STAGE3_MODES:
        raise ValueError(f"Unsupported stage3 mode: {mode!r}")

    book_name = str(book_name).strip()
    if not book_name:
        raise ValueError("book_name must not be empty.")

    question_dir = question_dir.resolve()
    answer_dir = answer_dir.resolve()
    skeleton_md = skeleton_md.resolve()
    output_root = output_root.resolve()
    run_signature = {
        "book_name": book_name,
        "question_dir": str(question_dir),
        "answer_dir": str(answer_dir),
        "skeleton_md": str(skeleton_md),
        "max_question_pages": max_question_pages,
        "max_answer_pages": max_answer_pages,
        "question_slot_mode": QUESTION_SLOT_MODE,
        "answer_two_pass_mode": bool(answer_two_pass_mode),
    }
    output_dir = output_root / book_name / "03_transcription"

    if normalized_mode == "all":
        if not resume:
            _clear_stage3_outputs(output_dir)
        existing = _load_completed_summary(output_dir / "stage3_record.json", run_signature)
        if existing is not None:
            return existing
        if resume and output_dir.exists():
            _assert_resume_compatibility(output_dir, run_signature)
    elif normalized_mode == "question":
        if resume:
            existing = _load_partial_completed_summary(
                mode="question",
                record_path=output_dir / "stage3_record.question.json",
                checkpoint_path=output_dir / "question_checkpoint.json",
                run_signature=run_signature,
                total_pages=_resolve_page_count(question_dir, max_question_pages),
            )
            if existing is not None:
                return existing
            if output_dir.exists():
                _assert_resume_compatibility(output_dir, run_signature)
        else:
            _clear_stage3_mode_outputs(output_dir, "question")
        _invalidate_stage3_aggregate_outputs(output_dir)
    elif normalized_mode == "answer":
        if resume:
            existing = _load_partial_completed_summary(
                mode="answer",
                record_path=output_dir / "stage3_record.answer.json",
                checkpoint_path=output_dir / "answer_checkpoint.json",
                run_signature=run_signature,
                total_pages=_resolve_page_count(answer_dir, max_answer_pages),
            )
            if existing is not None:
                return existing
            if output_dir.exists():
                _assert_resume_compatibility(output_dir, run_signature)
        else:
            _clear_stage3_mode_outputs(output_dir, "answer")
        _invalidate_stage3_aggregate_outputs(output_dir)
    else:
        if not resume:
            _invalidate_stage3_aggregate_outputs(output_dir)
        existing = _load_completed_summary(output_dir / "stage3_record.json", run_signature)
        if existing is not None:
            return existing
        if output_dir.exists():
            _assert_resume_compatibility(output_dir, run_signature)

    if normalized_mode != "finalize" and model_client_factory is None:
        model_client_factory = _build_model_client_factory(
            provider_profile=provider_profile,
            model=model,
            reasoning_effort=reasoning_effort,
            request_timeout_seconds=TRANSCRIPTION_REQUEST_TIMEOUT_SECONDS,
            fixed_attempt_timeout_seconds=TRANSCRIPTION_REQUEST_TIMEOUT_SECONDS,
        )
    placement_model_client_factory = None
    if normalized_mode != "finalize":
        placement_model_client_factory = _build_model_client_factory(
            provider_profile=provider_profile,
            model=model,
            reasoning_effort="high",
            request_timeout_seconds=PLACEMENT_REVIEW_TIMEOUT_SECONDS,
            fixed_attempt_timeout_seconds=PLACEMENT_REVIEW_TIMEOUT_SECONDS,
        )

    if normalized_mode == "all":
        return _run_all_mode(
            book_name=book_name,
            question_dir=question_dir,
            answer_dir=answer_dir,
            skeleton_md=skeleton_md,
            output_root=output_root,
            provider_profile=provider_profile,
            max_question_pages=max_question_pages,
            max_answer_pages=max_answer_pages,
            answer_two_pass_mode=answer_two_pass_mode,
            run_signature=run_signature,
            model_client_factory=model_client_factory,
            placement_model_client_factory=placement_model_client_factory,
            should_stop=should_stop,
        )
    if normalized_mode == "question":
        return _run_question_mode(
            book_name=book_name,
            question_dir=question_dir,
            answer_dir=answer_dir,
            skeleton_md=skeleton_md,
            output_root=output_root,
            provider_profile=provider_profile,
            max_question_pages=max_question_pages,
            max_answer_pages=max_answer_pages,
            answer_two_pass_mode=answer_two_pass_mode,
            run_signature=run_signature,
            model_client_factory=model_client_factory,
            placement_model_client_factory=placement_model_client_factory,
            should_stop=should_stop,
        )
    if normalized_mode == "answer":
        return _run_answer_mode(
            book_name=book_name,
            question_dir=question_dir,
            answer_dir=answer_dir,
            skeleton_md=skeleton_md,
            output_root=output_root,
            provider_profile=provider_profile,
            max_question_pages=max_question_pages,
            max_answer_pages=max_answer_pages,
            answer_two_pass_mode=answer_two_pass_mode,
            run_signature=run_signature,
            model_client_factory=model_client_factory,
            placement_model_client_factory=placement_model_client_factory,
            should_stop=should_stop,
        )
    return _run_finalize_mode(
        book_name=book_name,
        question_dir=question_dir,
        answer_dir=answer_dir,
        skeleton_md=skeleton_md,
        output_root=output_root,
        provider_profile=provider_profile,
        max_question_pages=max_question_pages,
        max_answer_pages=max_answer_pages,
        answer_two_pass_mode=answer_two_pass_mode,
        run_signature=run_signature,
        should_stop=should_stop,
    )


def _run_all_mode(
    *,
    book_name: str,
    question_dir: Path,
    answer_dir: Path,
    skeleton_md: Path,
    output_root: Path,
    provider_profile: str | None,
    max_question_pages: int | None,
    max_answer_pages: int | None,
    answer_two_pass_mode: bool,
    run_signature: dict[str, object],
    model_client_factory: Callable[[], StructuredModelClient] | None,
    placement_model_client_factory: Callable[[], StructuredModelClient] | None,
    should_stop: StopChecker,
) -> dict[str, object]:
    context: Stage3Context | None = None
    record: Stage3RunRecord | None = None
    question_model_client: StructuredModelClient | None = None
    answer_model_client: StructuredModelClient | None = None
    try:
        context, record = bootstrap_run(
            book_name=book_name,
            question_dir=question_dir,
            answer_dir=answer_dir,
            skeleton_md=skeleton_md,
            output_root=output_root,
            provider_profile=provider_profile,
            max_question_pages=max_question_pages,
            max_answer_pages=max_answer_pages,
            run_signature=run_signature,
        )
        parsed_skeleton = run_phase_10(context, record)
        raise_if_stop_requested(should_stop, location="before question transcription")
        question_model_client = ProfilingModelClient(
            model_client_factory(),
            output_path=context.performance_model_requests_path_for("question"),
        )
        question_checkpoint = run_phase_20(
            context,
            record,
            document_title=parsed_skeleton.document_title,
            outline_slots=parsed_skeleton.slots,
            transcription_slots=parsed_skeleton.transcription_slots,
            model_client=question_model_client,
            placement_model_client_factory=placement_model_client_factory,
            should_stop=should_stop,
        )
        raise_if_stop_requested(should_stop, location="before answer transcription")
        answer_model_client = ProfilingModelClient(
            model_client_factory(),
            output_path=context.performance_model_requests_path_for("answer"),
        )
        answer_checkpoint = run_phase_30(
            context,
            record,
            document_title=parsed_skeleton.document_title,
            model_client=answer_model_client,
            placement_model_client_factory=placement_model_client_factory,
            two_pass_mode=answer_two_pass_mode,
            should_stop=should_stop,
        )
        raise_if_stop_requested(should_stop, location="before finalize")
        summary = run_phase_50(
            context,
            record,
            document_title=parsed_skeleton.document_title,
            outline_slots=parsed_skeleton.slots,
            question_checkpoint=question_checkpoint,
            answer_checkpoint=answer_checkpoint,
        )
        _finish_record(record, summary)
        return summary
    except Stage3StopRequested:
        _stop_record(record, mode="all")
        raise
    except Exception:
        _fail_record(record)
        raise
    finally:
        _write_performance_artifacts(context, mode="all")
        _close_model_client(question_model_client)
        _close_model_client(answer_model_client)


def _run_question_mode(
    *,
    book_name: str,
    question_dir: Path,
    answer_dir: Path,
    skeleton_md: Path,
    output_root: Path,
    provider_profile: str | None,
    max_question_pages: int | None,
    max_answer_pages: int | None,
    answer_two_pass_mode: bool,
    run_signature: dict[str, object],
    model_client_factory: Callable[[], StructuredModelClient] | None,
    placement_model_client_factory: Callable[[], StructuredModelClient] | None,
    should_stop: StopChecker,
) -> dict[str, object]:
    context: Stage3Context | None = None
    record: Stage3RunRecord | None = None
    model_client: StructuredModelClient | None = None
    try:
        context, record = bootstrap_run(
            book_name=book_name,
            question_dir=question_dir,
            answer_dir=answer_dir,
            skeleton_md=skeleton_md,
            output_root=output_root,
            provider_profile=provider_profile,
            max_question_pages=max_question_pages,
            max_answer_pages=max_answer_pages,
            run_signature=run_signature,
            record_path=output_root / book_name / "03_transcription" / "stage3_record.question.json",
        )
        parsed_skeleton = run_phase_10(context, record)
        raise_if_stop_requested(should_stop, location="before question transcription")
        model_client = ProfilingModelClient(
            model_client_factory(),
            output_path=context.performance_model_requests_path_for("question"),
        )
        question_checkpoint = run_phase_20(
            context,
            record,
            document_title=parsed_skeleton.document_title,
            outline_slots=parsed_skeleton.slots,
            transcription_slots=parsed_skeleton.transcription_slots,
            model_client=model_client,
            placement_model_client_factory=placement_model_client_factory,
            should_stop=should_stop,
        )
        summary = _build_question_mode_summary(context, record, question_checkpoint)
        _finish_record(record, summary)
        return summary
    except Stage3StopRequested:
        _stop_record(record, mode="question")
        raise
    except Exception:
        _fail_record(record)
        raise
    finally:
        _write_performance_artifacts(context, mode="question")
        _close_model_client(model_client)


def _run_answer_mode(
    *,
    book_name: str,
    question_dir: Path,
    answer_dir: Path,
    skeleton_md: Path,
    output_root: Path,
    provider_profile: str | None,
    max_question_pages: int | None,
    max_answer_pages: int | None,
    answer_two_pass_mode: bool,
    run_signature: dict[str, object],
    model_client_factory: Callable[[], StructuredModelClient] | None,
    placement_model_client_factory: Callable[[], StructuredModelClient] | None,
    should_stop: StopChecker,
) -> dict[str, object]:
    context: Stage3Context | None = None
    record: Stage3RunRecord | None = None
    model_client: StructuredModelClient | None = None
    try:
        context, record = bootstrap_run(
            book_name=book_name,
            question_dir=question_dir,
            answer_dir=answer_dir,
            skeleton_md=skeleton_md,
            output_root=output_root,
            provider_profile=provider_profile,
            max_question_pages=max_question_pages,
            max_answer_pages=max_answer_pages,
            run_signature=run_signature,
            record_path=output_root / book_name / "03_transcription" / "stage3_record.answer.json",
        )
        parsed_skeleton = run_phase_10(context, record)
        raise_if_stop_requested(should_stop, location="before answer transcription")
        model_client = ProfilingModelClient(
            model_client_factory(),
            output_path=context.performance_model_requests_path_for("answer"),
        )
        answer_checkpoint = run_phase_30(
            context,
            record,
            document_title=parsed_skeleton.document_title,
            model_client=model_client,
            placement_model_client_factory=placement_model_client_factory,
            two_pass_mode=answer_two_pass_mode,
            should_stop=should_stop,
        )
        summary = _build_answer_mode_summary(context, record, answer_checkpoint)
        _finish_record(record, summary)
        return summary
    except Stage3StopRequested:
        _stop_record(record, mode="answer")
        raise
    except Exception:
        _fail_record(record)
        raise
    finally:
        _write_performance_artifacts(context, mode="answer")
        _close_model_client(model_client)


def _run_finalize_mode(
    *,
    book_name: str,
    question_dir: Path,
    answer_dir: Path,
    skeleton_md: Path,
    output_root: Path,
    provider_profile: str | None,
    max_question_pages: int | None,
    max_answer_pages: int | None,
    answer_two_pass_mode: bool,
    run_signature: dict[str, object],
    should_stop: StopChecker,
) -> dict[str, object]:
    del answer_two_pass_mode
    context: Stage3Context | None = None
    record: Stage3RunRecord | None = None
    try:
        context, record = bootstrap_run(
            book_name=book_name,
            question_dir=question_dir,
            answer_dir=answer_dir,
            skeleton_md=skeleton_md,
            output_root=output_root,
            provider_profile=provider_profile,
            max_question_pages=max_question_pages,
            max_answer_pages=max_answer_pages,
            run_signature=run_signature,
        )
        parsed_skeleton = run_phase_10(context, record)
        raise_if_stop_requested(should_stop, location="before finalize")
        question_checkpoint = _load_question_checkpoint(context, run_signature)
        answer_checkpoint = _load_answer_checkpoint(context, run_signature)
        _assert_ready_for_finalize(context, question_checkpoint, answer_checkpoint)
        summary = run_phase_50(
            context,
            record,
            document_title=parsed_skeleton.document_title,
            outline_slots=parsed_skeleton.slots,
            question_checkpoint=question_checkpoint,
            answer_checkpoint=answer_checkpoint,
        )
        _finish_record(record, summary)
        return summary
    except Stage3StopRequested:
        _stop_record(record, mode="finalize")
        raise
    except Exception:
        _fail_record(record)
        raise
    finally:
        _write_performance_artifacts(context, mode="finalize")


def _build_question_mode_summary(
    context: Stage3Context,
    record: Stage3RunRecord,
    checkpoint: QuestionCheckpoint,
) -> dict[str, object]:
    status = "completed_with_warning" if record.warnings else "completed"
    return {
        "status": status,
        "mode": "question",
        "requires_finalize": True,
        "book_name": context.book_name,
        "output_dir": str(context.output_dir),
        "record_path": str(record.record_path),
        "question_markdown_path": str(context.question_markdown_path),
        "question_page_count": len(context.question_pages),
        "question_step_count": checkpoint.next_page_index,
        "question_page_limit": context.max_question_pages,
        "warning_count": len(record.warnings),
    }


def _build_answer_mode_summary(
    context: Stage3Context,
    record: Stage3RunRecord,
    checkpoint: AnswerCheckpoint,
) -> dict[str, object]:
    status = "completed_with_warning" if record.warnings else "completed"
    return {
        "status": status,
        "mode": "answer",
        "requires_finalize": True,
        "book_name": context.book_name,
        "output_dir": str(context.output_dir),
        "record_path": str(record.record_path),
        "answer_markdown_path": str(context.answer_markdown_path),
        "answer_page_count": len(context.answer_pages),
        "answer_step_count": checkpoint.next_page_index,
        "answer_page_limit": context.max_answer_pages,
        "warning_count": len(record.warnings),
    }


def _finish_record(record: Stage3RunRecord | None, summary: dict[str, object]) -> None:
    if record is None:
        return
    record.finished_at = utc_now_iso()
    record.overall_status = str(summary.get("status", "completed"))
    record.summary = dict(summary)
    write_record(record)


def _fail_record(record: Stage3RunRecord | None) -> None:
    if record is None:
        return
    record.finished_at = utc_now_iso()
    record.overall_status = "failed"
    write_record(record)


def _stop_record(record: Stage3RunRecord | None, *, mode: str) -> None:
    if record is None:
        return
    record.finished_at = utc_now_iso()
    record.overall_status = "stopped"
    record.summary = {
        "status": "stopped",
        "mode": mode,
        "book_name": record.book_name,
        "output_dir": str(record.output_dir),
        "record_path": str(record.record_path),
        "warning_count": len(record.warnings),
    }
    write_record(record)


def _close_model_client(model_client: StructuredModelClient | None) -> None:
    if model_client is not None and hasattr(model_client, "close"):
        model_client.close()


def _write_performance_artifacts(context: Stage3Context | None, *, mode: str) -> None:
    if context is None:
        return
    try:
        if mode in {"question", "all", "finalize"}:
            write_performance_summary(context.performance_dir, doc_kind="question")
    except Exception:
        pass
    try:
        if mode in {"answer", "all", "finalize"}:
            write_performance_summary(context.performance_dir, doc_kind="answer")
    except Exception:
        pass
    if mode in {"all", "finalize"}:
        try:
            write_aggregated_logs(context.performance_dir)
        except Exception:
            pass


def _load_completed_summary(record_path: Path, run_signature: dict[str, object]) -> dict[str, object] | None:
    if not record_path.exists():
        return None
    payload = load_json_if_exists(record_path)
    if payload is None:
        return None
    assert_signature_matches(payload.get("run_signature"), run_signature, label="Existing stage3 record")
    status = str(payload.get("overall_status", "")).strip().lower()
    if status not in {"completed", "completed_with_warning"}:
        return None
    summary = payload.get("summary")
    if isinstance(summary, dict):
        return dict(summary)
    return None


def _load_partial_completed_summary(
    *,
    mode: str,
    record_path: Path,
    checkpoint_path: Path,
    run_signature: dict[str, object],
    total_pages: int,
) -> dict[str, object] | None:
    summary = _load_completed_summary(record_path, run_signature)
    if summary is None or not checkpoint_path.exists():
        return None
    payload = read_json(checkpoint_path)
    assert_signature_matches(payload.get("run_signature"), run_signature, label=checkpoint_path.name)
    if mode == "question":
        checkpoint = QuestionCheckpoint.from_payload(payload)
        if not _is_question_checkpoint_complete(checkpoint, total_pages=total_pages):
            return None
    else:
        checkpoint = AnswerCheckpoint.from_payload(payload)
        if not _is_answer_checkpoint_complete(checkpoint, total_pages=total_pages):
            return None
    return summary


def _load_question_checkpoint(context: Stage3Context, run_signature: dict[str, object]) -> QuestionCheckpoint:
    payload = load_json_if_exists(context.question_checkpoint_path)
    if payload is None:
        raise FileNotFoundError(f"Missing question checkpoint: {context.question_checkpoint_path}")
    assert_signature_matches(payload.get("run_signature"), run_signature, label=context.question_checkpoint_path.name)
    return QuestionCheckpoint.from_payload(payload)


def _load_answer_checkpoint(context: Stage3Context, run_signature: dict[str, object]) -> AnswerCheckpoint:
    payload = load_json_if_exists(context.answer_checkpoint_path)
    if payload is None:
        raise FileNotFoundError(f"Missing answer checkpoint: {context.answer_checkpoint_path}")
    assert_signature_matches(payload.get("run_signature"), run_signature, label=context.answer_checkpoint_path.name)
    return AnswerCheckpoint.from_payload(payload)


def _assert_ready_for_finalize(
    context: Stage3Context,
    question_checkpoint: QuestionCheckpoint,
    answer_checkpoint: AnswerCheckpoint,
) -> None:
    errors: list[str] = []
    if not _is_question_checkpoint_complete(question_checkpoint, total_pages=len(context.question_pages)):
        errors.append(
            "question checkpoint is not complete "
            f"({question_checkpoint.next_page_index}/{len(context.question_pages)} pages, "
            f"{len(question_checkpoint.pending_figure_jobs)} pending figure jobs, "
            f"{len(question_checkpoint.pending_placement_jobs)} pending placement jobs)"
        )
    if not _is_answer_checkpoint_complete(answer_checkpoint, total_pages=len(context.answer_pages)):
        errors.append(
            "answer checkpoint is not complete "
            f"({answer_checkpoint.next_page_index}/{len(context.answer_pages)} pages, "
            f"{len(answer_checkpoint.pending_figure_jobs)} pending figure jobs, "
            f"{len(answer_checkpoint.pending_placement_jobs)} pending placement jobs)"
        )
    if errors:
        raise RuntimeError("Cannot finalize stage3: " + "; ".join(errors))


def _is_question_checkpoint_complete(checkpoint: QuestionCheckpoint, *, total_pages: int) -> bool:
    return (
        checkpoint.next_page_index >= total_pages
        and not checkpoint.pending_figure_jobs
        and not checkpoint.pending_placement_jobs
    )


def _is_answer_checkpoint_complete(checkpoint: AnswerCheckpoint, *, total_pages: int) -> bool:
    return (
        checkpoint.next_page_index >= total_pages
        and not checkpoint.pending_figure_jobs
        and not checkpoint.pending_placement_jobs
    )


def _resolve_page_count(page_dir: Path, max_pages: int | None) -> int:
    pages = sorted(page_dir.glob("page_*.png"), key=page_sort_key)
    if max_pages is not None:
        pages = pages[:max_pages]
    return len(pages)


def _assert_resume_compatibility(output_dir: Path, run_signature: dict[str, object]) -> None:
    for path in [
        output_dir / "stage3_record.json",
        output_dir / "stage3_record.question.json",
        output_dir / "stage3_record.answer.json",
        output_dir / "question_checkpoint.json",
        output_dir / "answer_checkpoint.json",
    ]:
        payload = load_json_if_exists(path)
        if payload is None:
            continue
        assert_signature_matches(payload.get("run_signature"), run_signature, label=path.name)


def _clear_stage3_mode_outputs(output_dir: Path, mode: str) -> None:
    if not output_dir.exists():
        return
    normalized_mode = str(mode or "").strip().lower()
    if normalized_mode == "question":
        _remove_path(output_dir / "question_checkpoint.json")
        _remove_path(output_dir / "question_steps.jsonl")
        _remove_path(output_dir / "stage3_record.question.json")
        _remove_matching_markdown(output_dir, QUESTION_MARKDOWN_SUFFIX)
        _remove_path(output_dir / "figures" / "question")
        _remove_path(output_dir / "figures_debug" / "question")
        _remove_path(output_dir / "performance" / "question")
    elif normalized_mode == "answer":
        _remove_path(output_dir / "answer_checkpoint.json")
        _remove_path(output_dir / "answer_steps.jsonl")
        _remove_path(output_dir / "stage3_record.answer.json")
        _remove_matching_markdown(output_dir, ANSWER_MARKDOWN_SUFFIX)
        _remove_path(output_dir / "figures" / "answer")
        _remove_path(output_dir / "figures_debug" / "answer")
        _remove_path(output_dir / "performance" / "answer")
    else:
        raise ValueError(f"Unsupported stage3 mode for partial clear: {mode!r}")
    _invalidate_stage3_aggregate_outputs(output_dir)


def _invalidate_stage3_aggregate_outputs(output_dir: Path) -> None:
    _remove_path(output_dir / "stage3_record.json")
    _remove_path(output_dir / "figure_assets.json")
    _remove_path(output_dir / "performance" / "page_steps.jsonl")
    _remove_path(output_dir / "performance" / "model_requests.jsonl")
    _remove_path(output_dir / "performance" / "summary.json")


def _remove_matching_markdown(output_dir: Path, suffix: str) -> None:
    for path in output_dir.glob(f"*{suffix}"):
        _remove_path(path)


def _remove_path(path: Path) -> None:
    if not path.exists():
        return
    if path.is_dir():
        shutil.rmtree(path, ignore_errors=True)
        return
    try:
        path.unlink()
    except OSError:
        pass


def _clear_stage3_outputs(output_dir: Path) -> None:
    if not output_dir.exists():
        return
    for child in sorted(output_dir.rglob("*"), key=lambda path: len(path.parts), reverse=True):
        if child.is_file():
            child.unlink()
        elif child.is_dir():
            try:
                child.rmdir()
            except OSError:
                pass
    try:
        output_dir.rmdir()
    except OSError:
        pass
