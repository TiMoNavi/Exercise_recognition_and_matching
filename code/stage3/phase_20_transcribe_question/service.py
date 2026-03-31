from __future__ import annotations

from collections.abc import Callable
import json
import time
from pathlib import Path
from typing import Any, Sequence

from GPT.client.responses_client import StructuredModelClient
from stage1.json_io import read_json, to_jsonable, write_json
from stage3.context_memory import preview_recent_topic_summary, update_recent_outline_titles
from stage3.figure_cropping.cropper import crop_figure_assets
from stage3.models import (
    FigureAnchorHint,
    FigureAsset,
    OutlineSlot,
    PendingFigureJob,
    PendingPlacementJob,
    QuestionCheckpoint,
    Stage3Context,
    Stage3RunRecord,
)
from stage3.placement_review.service import (
    PlacementReviewCoordinator,
    append_jsonl_row as append_placement_jsonl_row,
)
from stage3.performance.profiler import classify_model_request_failure, consume_last_call_metrics
from stage3.phase_50_finalize.renderers import render_question_markdown
from stage3.phase_20_transcribe_question.prompts import (
    render_structure_review_prompt,
    render_transcription_prompt,
)
from stage3.phase_20_transcribe_question.schemas import (
    QUESTION_STRUCTURE_REVIEW_SCHEMA,
    QUESTION_TRANSCRIPTION_SCHEMA,
)
from stage3.record import assert_signature_matches, finish_phase, start_phase
from stage3.sliding_window import build_previous_page_context, build_window_image_paths, measure_text_context_chars
from stage3.stop import StopChecker, Stage3StopRequested, raise_if_stop_requested

TRIMMED_TAIL_LIMIT = 800
QUESTION_TRANSCRIPTION_TASK_NAME = "stage3_transcribe_question_page_body"
QUESTION_TRANSCRIPTION_SCHEMA_NAME = "stage3_transcribe_question_page_body"
QUESTION_STRUCTURE_TASK_NAME = "stage3_review_question_page_structure"
QUESTION_STRUCTURE_SCHEMA_NAME = "stage3_review_question_page_structure"


def run(
    context: Stage3Context,
    record: Stage3RunRecord,
    *,
    document_title: str,
    outline_slots: Sequence[OutlineSlot],
    transcription_slots: Sequence[OutlineSlot],
    model_client: StructuredModelClient,
    placement_model_client_factory: Callable[[], StructuredModelClient],
    should_stop: StopChecker = None,
) -> QuestionCheckpoint:
    phase_name = "phase_20_transcribe_question"
    performance_model_requests_path = context.performance_model_requests_path_for("question")
    performance_page_steps_path = context.performance_page_steps_path_for("question")
    start_phase(record, phase_name, "transcribing question pages")
    checkpoint = _load_checkpoint(context)
    processed_before_resume = checkpoint.next_page_index
    step_count = 0
    outline_by_id = {slot.outline_id: slot for slot in outline_slots}
    placement_coordinator = PlacementReviewCoordinator(
        doc_kind="question",
        model_client_factory=placement_model_client_factory,
        model_request_output_path=performance_model_requests_path,
    )

    try:
        _write_question_markdown_snapshot(
            context=context,
            document_title=document_title,
            outline_slots=outline_slots,
            checkpoint=checkpoint,
        )
        _resubmit_pending_question_placement_jobs(context, checkpoint, placement_coordinator)
        while checkpoint.next_page_index < len(context.question_pages):
            raise_if_stop_requested(
                should_stop,
                location=f"question page index {checkpoint.next_page_index}",
            )
            page_started = time.perf_counter()
            flushed_figures = _flush_pending_figure_jobs(
                context,
                checkpoint,
                localization_model_client_factory=placement_model_client_factory,
                localization_model_request_output_path=performance_model_requests_path,
            )
            placement_scheduled = _schedule_question_placement_jobs(
                context=context,
                checkpoint=checkpoint,
                coordinator=placement_coordinator,
                page_names=flushed_figures["materialized_page_names"],
            )
            placement_completed = _collect_question_placement_results(
                context=context,
                checkpoint=checkpoint,
                coordinator=placement_coordinator,
            )
            if flushed_figures["changed"]:
                _write_checkpoint(context, checkpoint)
                _write_question_markdown_snapshot(
                    context=context,
                    document_title=document_title,
                    outline_slots=outline_slots,
                    checkpoint=checkpoint,
                )
            if placement_completed and not flushed_figures["changed"] and not placement_scheduled:
                _write_checkpoint(context, checkpoint)
                _write_question_markdown_snapshot(
                    context=context,
                    document_title=document_title,
                    outline_slots=outline_slots,
                    checkpoint=checkpoint,
                )
            raise_if_stop_requested(
                should_stop,
                location=f"before transcribing question page index {checkpoint.next_page_index}",
            )
            page_path = context.question_pages[checkpoint.next_page_index]
            page_no = _parse_page_no(page_path)
            active_outline = transcription_slots[checkpoint.outline_index]
            next_outline = (
                transcription_slots[checkpoint.outline_index + 1]
                if checkpoint.outline_index + 1 < len(transcription_slots)
                else None
            )
            recent_topic_summary = preview_recent_topic_summary(
                checkpoint.recent_outline_titles,
                active_outline.breadcrumb_text or active_outline.title,
            )
            step_payload = _run_single_step(
                context=context,
                checkpoint=checkpoint,
                model_client=model_client,
                page_path=page_path,
                page_no=page_no,
                recent_topic_summary=recent_topic_summary,
                outline_by_id=outline_by_id,
                active_outline=active_outline,
                next_outline=next_outline,
                page_started=page_started,
                flushed_figures=flushed_figures,
            )
            step_warnings = step_payload["warnings"]
            for warning in step_warnings:
                if warning not in checkpoint.warnings:
                    checkpoint.warnings.append(warning)
                if warning not in record.warnings:
                    record.warnings.append(warning)
            assigned_outline = step_payload["assigned_outline"]
            checkpoint.slot_chunks.setdefault(assigned_outline.outline_id, []).append(step_payload["chunk"])
            if step_payload["pending_figure_job"] is not None:
                checkpoint.pending_figure_jobs.append(step_payload["pending_figure_job"])
            checkpoint.carryover_tail = step_payload["carryover_tail"]
            checkpoint.recent_outline_titles = update_recent_outline_titles(
                checkpoint.recent_outline_titles,
                assigned_outline.breadcrumb_text or assigned_outline.title,
            )
            checkpoint.next_page_index += 1
            if step_payload["advance_outline"] and next_outline is not None:
                checkpoint.outline_index = min(checkpoint.outline_index + 1, len(transcription_slots) - 1)
            _write_checkpoint(context, checkpoint)
            _write_question_markdown_snapshot(
                context=context,
                document_title=document_title,
                outline_slots=outline_slots,
                checkpoint=checkpoint,
            )
            _append_jsonl_row(context.question_steps_path, step_payload["step_log"])
            _append_jsonl_row(performance_page_steps_path, step_payload["perf_step"])
            step_count += 1
            raise_if_stop_requested(
                should_stop,
                location=f"after transcribing question page index {checkpoint.next_page_index}",
            )

        raise_if_stop_requested(should_stop, location="before final question figure flush")
        final_flushed_figures = _flush_pending_figure_jobs(
            context,
            checkpoint,
            localization_model_client_factory=placement_model_client_factory,
            localization_model_request_output_path=performance_model_requests_path,
        )
        _schedule_question_placement_jobs(
            context=context,
            checkpoint=checkpoint,
            coordinator=placement_coordinator,
            page_names=final_flushed_figures["materialized_page_names"],
        )
        if final_flushed_figures["changed"]:
            _write_checkpoint(context, checkpoint)
            _write_question_markdown_snapshot(
                context=context,
                document_title=document_title,
                outline_slots=outline_slots,
                checkpoint=checkpoint,
            )
        final_placement_completed = _drain_question_placement_results(
            context=context,
            checkpoint=checkpoint,
            coordinator=placement_coordinator,
        )
        if final_placement_completed:
            _write_checkpoint(context, checkpoint)
            _write_question_markdown_snapshot(
                context=context,
                document_title=document_title,
                outline_slots=outline_slots,
                checkpoint=checkpoint,
            )
    except Stage3StopRequested as exc:
        finish_phase(
            record,
            phase_name,
            status="stopped",
            message=f"stopped on question page index {checkpoint.next_page_index}: {exc}",
            details={
                "processed_page_count": checkpoint.next_page_index,
                "warning_count": len(checkpoint.warnings),
                "step_count": step_count,
            },
        )
        raise
    except Exception as exc:
        finish_phase(
            record,
            phase_name,
            status="failed",
            message=f"failed on question page index {checkpoint.next_page_index}: {exc}",
            details={
                "processed_page_count": checkpoint.next_page_index,
                "warning_count": len(checkpoint.warnings),
                "step_count": step_count,
            },
        )
        raise
    finally:
        placement_coordinator.close()

    finish_phase(
        record,
        phase_name,
        status="completed_with_warning" if checkpoint.warnings else "completed",
        message=f"transcribed {checkpoint.next_page_index} question pages",
        details={
            "page_count": checkpoint.next_page_index,
            "resumed_from_page_index": processed_before_resume,
            "slot_count_with_content": sum(1 for items in checkpoint.slot_chunks.values() if items),
            "figure_count": len(checkpoint.figure_assets),
            "placement_page_count": len(checkpoint.placement_decisions),
            "warning_count": len(checkpoint.warnings),
            "step_count": step_count,
        },
    )
    return checkpoint


def _load_checkpoint(context: Stage3Context) -> QuestionCheckpoint:
    path = context.question_checkpoint_path
    if not path.exists():
        checkpoint = QuestionCheckpoint(run_signature=dict(context.run_signature))
        _write_checkpoint(context, checkpoint)
        return checkpoint
    payload = read_json(path)
    assert_signature_matches(payload.get("run_signature"), context.run_signature, label="Question checkpoint")
    return QuestionCheckpoint.from_payload(payload)


def _write_checkpoint(context: Stage3Context, checkpoint: QuestionCheckpoint) -> None:
    write_json(context.question_checkpoint_path, checkpoint)


def _write_question_markdown_snapshot(
    *,
    context: Stage3Context,
    document_title: str,
    outline_slots: Sequence[OutlineSlot],
    checkpoint: QuestionCheckpoint,
) -> None:
    figure_lookup = {asset.figure_id: asset for asset in checkpoint.figure_assets}
    context.question_markdown_path.write_text(
        render_question_markdown(
            document_title=document_title,
            outline_slots=outline_slots,
            slot_chunks=checkpoint.slot_chunks,
            figure_lookup=figure_lookup,
            placement_lookup=checkpoint.placement_decisions,
        ),
        encoding="utf-8",
    )


def _run_single_step(
    *,
    context: Stage3Context,
    checkpoint: QuestionCheckpoint,
    model_client: StructuredModelClient,
    page_path: Path,
    page_no: int,
    recent_topic_summary: str,
    outline_by_id: dict[str, OutlineSlot],
    active_outline: OutlineSlot,
    next_outline: OutlineSlot | None,
    page_started: float,
    flushed_figures: dict[str, Any],
) -> dict[str, Any]:
    page_paths = list(context.question_pages)
    labeled_paths = build_window_image_paths(page_paths, checkpoint.next_page_index)
    transcription_labeled_paths = labeled_paths[:1]
    previous_page_context = build_previous_page_context(
        page_paths=page_paths,
        page_index=checkpoint.next_page_index,
        chunks=_collect_question_chunks(checkpoint),
    )
    previous_page_name = previous_page_context["previous_page_name"]
    previous_page_markdown = str(previous_page_context["previous_page_markdown"] or "")
    previous_page_outline_id = previous_page_context["previous_page_outline_id"]
    previous_page_outline = outline_by_id.get(str(previous_page_outline_id or "").strip())
    previous_page_outline_title = previous_page_outline.title if previous_page_outline is not None else None
    previous_page_outline_path = (
        previous_page_outline.breadcrumb_text if previous_page_outline is not None else None
    )
    text_context_total_chars = measure_text_context_chars(
        context.book_summary,
        recent_topic_summary,
        active_outline.breadcrumb_text or active_outline.title,
        next_outline.breadcrumb_text if next_outline else "",
        previous_page_outline_path,
        previous_page_markdown,
        checkpoint.carryover_tail,
    )
    request_image_paths = [path for _, path in labeled_paths]
    request_file_sizes = [_safe_file_size(path) for path in request_image_paths]
    transcription_image_paths = [path for _, path in transcription_labeled_paths]
    base_request_metadata = {
        "page_index": checkpoint.next_page_index,
        "current_page_name": page_path.name,
        "current_page_no": page_no,
        "outline_id": active_outline.outline_id,
        "outline_title": active_outline.title,
        "outline_path": active_outline.breadcrumb_text or active_outline.title,
        "next_outline_id": next_outline.outline_id if next_outline else None,
        "next_outline_title": next_outline.title if next_outline else None,
        "next_outline_path": next_outline.breadcrumb_text if next_outline else None,
        "previous_page_name": previous_page_name,
        "previous_page_outline_id": previous_page_outline_id,
        "previous_page_outline_path": previous_page_outline_path,
    }

    transcription_prompt_started = time.perf_counter()
    transcription_prompt_text = render_transcription_prompt(
        book_name=context.book_name,
        book_summary=context.book_summary,
        recent_topic_summary=recent_topic_summary,
        previous_page_name=previous_page_name,
        previous_page_markdown=previous_page_markdown,
        previous_page_outline_path=previous_page_outline_path,
        active_outline=active_outline,
        carryover_tail=checkpoint.carryover_tail,
        current_page_path=page_path,
    )
    transcription_prompt_build_seconds = time.perf_counter() - transcription_prompt_started
    transcription_model_started = time.perf_counter()
    try:
        transcription_parsed = model_client.create_structured(
            task_name=QUESTION_TRANSCRIPTION_TASK_NAME,
            prompt_text=transcription_prompt_text,
            schema_name=QUESTION_TRANSCRIPTION_SCHEMA_NAME,
            schema=QUESTION_TRANSCRIPTION_SCHEMA,
            image_paths=transcription_image_paths,
            metadata={
                **base_request_metadata,
                "request_role": "question_transcription",
            },
        )
    except Exception as exc:
        transcription_model_call_seconds = time.perf_counter() - transcription_model_started
        transcription_request_metrics = consume_last_call_metrics(model_client)
        failure_analysis = classify_model_request_failure(
            status="failed",
            error_message=str(exc),
            client_metrics=transcription_request_metrics,
        )
        _append_jsonl_row(
            context.performance_page_steps_path_for("question"),
            _build_question_failure_perf_row(
                error=str(exc),
                failure_analysis=failure_analysis,
                page_index=checkpoint.next_page_index,
                page_path=page_path,
                page_no=page_no,
                labeled_paths=labeled_paths,
                previous_page_name=previous_page_name,
                previous_page_markdown=previous_page_markdown,
                text_context_total_chars=text_context_total_chars,
                prompt_chars=len(transcription_prompt_text),
                prompt_build_seconds=transcription_prompt_build_seconds,
                model_call_seconds=transcription_model_call_seconds,
                page_total_seconds=time.perf_counter() - page_started,
                figure_crop_seconds=float(flushed_figures["crop_seconds"]),
                figure_count=int(flushed_figures["materialized_figure_count"]),
                window_image_total_bytes=sum(request_file_sizes),
                subrequests=[
                    _build_question_subrequest_log(
                        name="transcription",
                        task_name=QUESTION_TRANSCRIPTION_TASK_NAME,
                        schema_name=QUESTION_TRANSCRIPTION_SCHEMA_NAME,
                        status="failed",
                        prompt_text=transcription_prompt_text,
                        prompt_build_seconds=transcription_prompt_build_seconds,
                        model_call_seconds=transcription_model_call_seconds,
                        image_paths=transcription_image_paths,
                        warning_count=0,
                        model_request=transcription_request_metrics,
                        include_model_request=True,
                    )
                ],
                failed_subrequest_name="transcription",
                model_request=transcription_request_metrics,
            ),
        )
        raise
    transcription_model_call_seconds = time.perf_counter() - transcription_model_started
    transcription_request_metrics = consume_last_call_metrics(model_client)
    markdown_increment = (
        str(transcription_parsed.get("markdown_increment", "")).strip()
        or f"(empty transcription for {page_path.name})"
    )
    transcription_warnings = _normalize_warning_list(transcription_parsed.get("warnings", []))
    carryover_tail = _trim_tail(
        str(transcription_parsed.get("carryover_tail", "")).strip() or markdown_increment
    )

    structure_prompt_started = time.perf_counter()
    structure_prompt_text = render_structure_review_prompt(
        book_name=context.book_name,
        book_summary=context.book_summary,
        recent_topic_summary=recent_topic_summary,
        active_outline=active_outline,
        next_outline=next_outline,
        previous_page_name=previous_page_name,
        previous_page_outline_path=previous_page_outline_path,
        transcription_markdown=markdown_increment,
        labeled_paths=labeled_paths,
    )
    structure_prompt_build_seconds = time.perf_counter() - structure_prompt_started
    structure_model_started = time.perf_counter()
    try:
        structure_parsed = model_client.create_structured(
            task_name=QUESTION_STRUCTURE_TASK_NAME,
            prompt_text=structure_prompt_text,
            schema_name=QUESTION_STRUCTURE_SCHEMA_NAME,
            schema=QUESTION_STRUCTURE_REVIEW_SCHEMA,
            image_paths=request_image_paths,
            metadata={
                **base_request_metadata,
                "request_role": "question_structure_review",
                "transcription_chars": len(markdown_increment),
            },
        )
    except Exception as exc:
        structure_model_call_seconds = time.perf_counter() - structure_model_started
        structure_request_metrics = consume_last_call_metrics(model_client)
        failure_analysis = classify_model_request_failure(
            status="failed",
            error_message=str(exc),
            client_metrics=structure_request_metrics,
        )
        _append_jsonl_row(
            context.performance_page_steps_path_for("question"),
            _build_question_failure_perf_row(
                error=str(exc),
                failure_analysis=failure_analysis,
                page_index=checkpoint.next_page_index,
                page_path=page_path,
                page_no=page_no,
                labeled_paths=labeled_paths,
                previous_page_name=previous_page_name,
                previous_page_markdown=previous_page_markdown,
                text_context_total_chars=text_context_total_chars,
                prompt_chars=len(transcription_prompt_text) + len(structure_prompt_text),
                prompt_build_seconds=transcription_prompt_build_seconds + structure_prompt_build_seconds,
                model_call_seconds=transcription_model_call_seconds + structure_model_call_seconds,
                page_total_seconds=time.perf_counter() - page_started,
                figure_crop_seconds=float(flushed_figures["crop_seconds"]),
                figure_count=int(flushed_figures["materialized_figure_count"]),
                window_image_total_bytes=sum(request_file_sizes),
                subrequests=[
                    _build_question_subrequest_log(
                        name="transcription",
                        task_name=QUESTION_TRANSCRIPTION_TASK_NAME,
                        schema_name=QUESTION_TRANSCRIPTION_SCHEMA_NAME,
                        status="completed",
                        prompt_text=transcription_prompt_text,
                        prompt_build_seconds=transcription_prompt_build_seconds,
                        model_call_seconds=transcription_model_call_seconds,
                        image_paths=transcription_image_paths,
                        warning_count=len(transcription_warnings),
                        model_request=transcription_request_metrics,
                        include_model_request=True,
                    ),
                    _build_question_subrequest_log(
                        name="structure_review",
                        task_name=QUESTION_STRUCTURE_TASK_NAME,
                        schema_name=QUESTION_STRUCTURE_SCHEMA_NAME,
                        status="failed",
                        prompt_text=structure_prompt_text,
                        prompt_build_seconds=structure_prompt_build_seconds,
                        model_call_seconds=structure_model_call_seconds,
                        image_paths=request_image_paths,
                        warning_count=0,
                        model_request=structure_request_metrics,
                        include_model_request=True,
                    ),
                ],
                failed_subrequest_name="structure_review",
                model_request=structure_request_metrics,
            ),
        )
        raise
    structure_model_call_seconds = time.perf_counter() - structure_model_started
    structure_request_metrics = consume_last_call_metrics(model_client)
    advance_outline = bool(structure_parsed.get("advance_outline", False))
    assigned_outline = next_outline if advance_outline and next_outline is not None else active_outline
    pending_figure_job = _build_pending_figure_job(
        page_path=page_path,
        page_no=page_no,
        outline_id=assigned_outline.outline_id,
        anchors=structure_parsed.get("figure_anchors", []),
    )
    structure_warnings = _normalize_warning_list(structure_parsed.get("warnings", []))
    step_warnings = _merge_warning_lists(transcription_warnings, structure_warnings)
    page_total_seconds = time.perf_counter() - page_started
    transcription_subrequest = _build_question_subrequest_log(
        name="transcription",
        task_name=QUESTION_TRANSCRIPTION_TASK_NAME,
        schema_name=QUESTION_TRANSCRIPTION_SCHEMA_NAME,
        status="completed",
        prompt_text=transcription_prompt_text,
        prompt_build_seconds=transcription_prompt_build_seconds,
        model_call_seconds=transcription_model_call_seconds,
        image_paths=transcription_image_paths,
        warning_count=len(transcription_warnings),
        model_request=transcription_request_metrics,
    )
    structure_subrequest = _build_question_subrequest_log(
        name="structure_review",
        task_name=QUESTION_STRUCTURE_TASK_NAME,
        schema_name=QUESTION_STRUCTURE_SCHEMA_NAME,
        status="completed",
        prompt_text=structure_prompt_text,
        prompt_build_seconds=structure_prompt_build_seconds,
        model_call_seconds=structure_model_call_seconds,
        image_paths=request_image_paths,
        warning_count=len(structure_warnings),
        model_request=structure_request_metrics,
    )
    return {
        "assigned_outline": assigned_outline,
        "chunk": {
            "page_name": page_path.name,
            "page_no": page_no,
            "outline_id": assigned_outline.outline_id,
            "markdown": markdown_increment,
            "figure_ids": [],
            "warnings": step_warnings,
        },
        "pending_figure_job": pending_figure_job,
        "carryover_tail": carryover_tail,
        "advance_outline": advance_outline,
        "warnings": step_warnings,
        "step_log": {
            "page_index": checkpoint.next_page_index,
            "page_name": page_path.name,
            "page_no": page_no,
            "window_page_names": [path.name for _, path in labeled_paths],
            "previous_page_name": previous_page_name,
            "previous_page_outline_id": previous_page_outline_id,
            "previous_page_outline_title": previous_page_outline_title,
            "previous_page_outline_path": previous_page_outline_path,
            "previous_page_markdown_chars": len(previous_page_markdown),
            "text_context_total_chars": text_context_total_chars,
            "book_summary": context.book_summary,
            "recent_topic_summary": recent_topic_summary,
            "active_outline_id": active_outline.outline_id,
            "active_outline_title": active_outline.title,
            "active_outline_path": active_outline.breadcrumb_text or active_outline.title,
            "assigned_outline_id": assigned_outline.outline_id,
            "assigned_outline_title": assigned_outline.title,
            "assigned_outline_path": assigned_outline.breadcrumb_text or assigned_outline.title,
            "next_outline_id": next_outline.outline_id if next_outline else None,
            "next_outline_title": next_outline.title if next_outline else None,
            "next_outline_path": next_outline.breadcrumb_text if next_outline else None,
            "model_advance_outline": bool(structure_parsed.get("advance_outline", False)),
            "accepted_advance_outline": advance_outline,
            "question_subrequest_count": 2,
            "question_subrequests": [transcription_subrequest, structure_subrequest],
            "transcription_prompt_chars": len(transcription_prompt_text),
            "transcription_model_call_seconds": transcription_model_call_seconds,
            "transcription_warning_count": len(transcription_warnings),
            "structure_prompt_chars": len(structure_prompt_text),
            "structure_model_call_seconds": structure_model_call_seconds,
            "structure_warning_count": len(structure_warnings),
            "materialized_page_names": list(flushed_figures["materialized_page_names"]),
            "materialized_figure_ids": list(flushed_figures["materialized_figure_ids"]),
            "pending_figure_page_name": pending_figure_job.page_name if pending_figure_job is not None else None,
            "pending_figure_anchor_count": len(pending_figure_job.anchors) if pending_figure_job is not None else 0,
            "warning_count": len(step_warnings),
        },
        "perf_step": {
            "phase_name": "phase_20_transcribe_question",
            "doc_kind": "question",
            "status": "completed",
            "error": "",
            "page_index": checkpoint.next_page_index,
            "page_name": page_path.name,
            "page_no": page_no,
            "window_page_names": [path.name for _, path in labeled_paths],
            "previous_page_name": previous_page_name,
            "previous_page_markdown_chars": len(previous_page_markdown),
            "text_context_total_chars": text_context_total_chars,
            "window_image_count": len(request_image_paths),
            "window_image_total_bytes": sum(request_file_sizes),
            "request_image_count_sum": len(transcription_image_paths) + len(request_image_paths),
            "request_image_total_bytes_sum": sum(_safe_file_size(path) for path in transcription_image_paths)
            + sum(request_file_sizes),
            "prompt_chars": len(transcription_prompt_text) + len(structure_prompt_text),
            "prompt_build_seconds": transcription_prompt_build_seconds + structure_prompt_build_seconds,
            "model_call_seconds": transcription_model_call_seconds + structure_model_call_seconds,
            "question_subrequest_count": 2,
            "question_subrequests": [
                _build_question_subrequest_log(
                    name="transcription",
                    task_name=QUESTION_TRANSCRIPTION_TASK_NAME,
                    schema_name=QUESTION_TRANSCRIPTION_SCHEMA_NAME,
                    status="completed",
                    prompt_text=transcription_prompt_text,
                    prompt_build_seconds=transcription_prompt_build_seconds,
                    model_call_seconds=transcription_model_call_seconds,
                    image_paths=transcription_image_paths,
                    warning_count=len(transcription_warnings),
                    model_request=transcription_request_metrics,
                    include_model_request=True,
                ),
                _build_question_subrequest_log(
                    name="structure_review",
                    task_name=QUESTION_STRUCTURE_TASK_NAME,
                    schema_name=QUESTION_STRUCTURE_SCHEMA_NAME,
                    status="completed",
                    prompt_text=structure_prompt_text,
                    prompt_build_seconds=structure_prompt_build_seconds,
                    model_call_seconds=structure_model_call_seconds,
                    image_paths=request_image_paths,
                    warning_count=len(structure_warnings),
                    model_request=structure_request_metrics,
                    include_model_request=True,
                ),
            ],
            "transcription_prompt_chars": len(transcription_prompt_text),
            "transcription_model_call_seconds": transcription_model_call_seconds,
            "structure_prompt_chars": len(structure_prompt_text),
            "structure_model_call_seconds": structure_model_call_seconds,
            "figure_crop_seconds": float(flushed_figures["crop_seconds"]),
            "page_total_seconds": page_total_seconds,
            "figure_count": int(flushed_figures["materialized_figure_count"]),
            "warning_count": len(step_warnings),
            "model_request": structure_request_metrics,
            "model_requests": {
                "transcription": transcription_request_metrics,
                "structure_review": structure_request_metrics,
            },
        },
    }


def _parse_page_no(path: Path) -> int:
    return int(path.stem.split("_", 1)[1])


def _safe_file_size(path: Path) -> int:
    try:
        return int(path.stat().st_size)
    except OSError:
        return 0


def _normalize_warning_list(value: object) -> list[str]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        return []
    warnings: list[str] = []
    for item in value:
        text = str(item).strip()
        if text and text not in warnings:
            warnings.append(text)
    return warnings


def _merge_warning_lists(*values: object) -> list[str]:
    merged: list[str] = []
    for value in values:
        for warning in _normalize_warning_list(value):
            if warning not in merged:
                merged.append(warning)
    return merged


def _build_question_subrequest_log(
    *,
    name: str,
    task_name: str,
    schema_name: str,
    status: str,
    prompt_text: str,
    prompt_build_seconds: float,
    model_call_seconds: float,
    image_paths: Sequence[Path],
    warning_count: int,
    model_request: dict[str, Any] | None,
    include_model_request: bool = False,
) -> dict[str, Any]:
    image_list = [Path(path) for path in image_paths]
    row = {
        "name": name,
        "task_name": task_name,
        "schema_name": schema_name,
        "status": status,
        "prompt_chars": len(prompt_text),
        "prompt_build_seconds": float(prompt_build_seconds),
        "model_call_seconds": float(model_call_seconds),
        "image_count": len(image_list),
        "image_total_bytes": sum(_safe_file_size(path) for path in image_list),
        "image_page_names": [path.name for path in image_list],
        "warning_count": int(warning_count or 0),
    }
    if include_model_request:
        row["model_request"] = dict(model_request or {})
    return row


def _build_question_failure_perf_row(
    *,
    error: str,
    failure_analysis: dict[str, Any],
    page_index: int,
    page_path: Path,
    page_no: int,
    labeled_paths: Sequence[tuple[str, Path]],
    previous_page_name: str | None,
    previous_page_markdown: str,
    text_context_total_chars: int,
    prompt_chars: int,
    prompt_build_seconds: float,
    model_call_seconds: float,
    page_total_seconds: float,
    figure_crop_seconds: float,
    figure_count: int,
    window_image_total_bytes: int,
    subrequests: Sequence[dict[str, Any]],
    failed_subrequest_name: str,
    model_request: dict[str, Any] | None,
) -> dict[str, Any]:
    return {
        "phase_name": "phase_20_transcribe_question",
        "doc_kind": "question",
        "status": "failed",
        "error": error,
        "failure_category": failure_analysis["category"],
        "failure_reason": failure_analysis["reason"],
        "failure_analysis": failure_analysis,
        "page_index": page_index,
        "page_name": page_path.name,
        "page_no": page_no,
        "window_page_names": [path.name for _, path in labeled_paths],
        "previous_page_name": previous_page_name,
        "previous_page_markdown_chars": len(previous_page_markdown),
        "text_context_total_chars": text_context_total_chars,
        "window_image_count": len(labeled_paths),
        "window_image_total_bytes": int(window_image_total_bytes),
        "request_image_count_sum": sum(int(item.get("image_count", 0) or 0) for item in subrequests),
        "request_image_total_bytes_sum": sum(int(item.get("image_total_bytes", 0) or 0) for item in subrequests),
        "prompt_chars": int(prompt_chars),
        "prompt_build_seconds": float(prompt_build_seconds),
        "model_call_seconds": float(model_call_seconds),
        "question_subrequest_count": 2,
        "completed_subrequest_count": sum(1 for item in subrequests if item.get("status") == "completed"),
        "failed_subrequest_name": failed_subrequest_name,
        "question_subrequests": list(subrequests),
        "figure_crop_seconds": float(figure_crop_seconds),
        "page_total_seconds": float(page_total_seconds),
        "figure_count": int(figure_count),
        "warning_count": 0,
        "model_request": dict(model_request or {}),
        "model_requests": {
            str(item.get("name", "")): dict(item.get("model_request", {}) or {})
            for item in subrequests
            if isinstance(item, dict)
        },
    }


def _collect_question_chunks(checkpoint: QuestionCheckpoint) -> list[dict[str, Any]]:
    chunks: list[dict[str, Any]] = []
    for items in checkpoint.slot_chunks.values():
        for item in items:
            if isinstance(item, dict):
                chunks.append(item)
    return chunks


def _trim_tail(text: str) -> str:
    if len(text) <= TRIMMED_TAIL_LIMIT:
        return text
    return text[-TRIMMED_TAIL_LIMIT:]


def _build_pending_figure_job(
    *,
    page_path: Path,
    page_no: int,
    outline_id: str | None,
    anchors: object,
) -> PendingFigureJob | None:
    normalized_anchor_payloads = _normalize_anchor_payloads(anchors)
    if not normalized_anchor_payloads:
        return None
    return PendingFigureJob(
        page_name=page_path.name,
        page_no=page_no,
        outline_id=outline_id,
        anchors=normalized_anchor_payloads,
    )


def _normalize_anchor_payloads(anchors: object) -> list[dict[str, Any]]:
    if not isinstance(anchors, Sequence) or isinstance(anchors, (str, bytes)):
        return []
    normalized: list[dict[str, Any]] = []
    for raw_anchor in anchors:
        anchor = FigureAnchorHint.from_payload(raw_anchor)
        if anchor is None or not anchor.position_hint:
            continue
        normalized.append(anchor.to_payload())
    return normalized


def _flush_pending_figure_jobs(
    context: Stage3Context,
    checkpoint: QuestionCheckpoint,
    *,
    localization_model_client_factory: Callable[[], StructuredModelClient] | None = None,
    localization_model_request_output_path: Path | None = None,
) -> dict[str, Any]:
    if not checkpoint.pending_figure_jobs:
        return {
            "changed": False,
            "crop_seconds": 0.0,
            "materialized_page_names": [],
            "materialized_figure_ids": [],
            "materialized_figure_count": 0,
        }

    page_lookup = {path.name: path for path in context.question_pages}
    crop_started = time.perf_counter()
    materialized_page_names: list[str] = []
    materialized_figure_ids: list[str] = []
    for job in checkpoint.pending_figure_jobs:
        page_path = page_lookup.get(job.page_name)
        if page_path is None:
            raise FileNotFoundError(f"Pending question figure page not found: {job.page_name}")
        figure_assets, figure_ids, next_figure_counter = _materialize_figures(
            context=context,
            page_path=page_path,
            page_no=job.page_no,
            outline_id=job.outline_id,
            doc_kind="question",
            figure_counter=checkpoint.figure_counter,
            anchors=job.anchors,
            localization_model_client_factory=localization_model_client_factory,
            localization_model_request_output_path=localization_model_request_output_path,
        )
        checkpoint.figure_assets.extend(figure_assets)
        checkpoint.figure_counter = next_figure_counter
        _attach_figure_ids_to_question_chunk(
            checkpoint=checkpoint,
            page_name=job.page_name,
            outline_id=job.outline_id,
            figure_ids=figure_ids,
        )
        materialized_page_names.append(job.page_name)
        materialized_figure_ids.extend(figure_ids)
    checkpoint.pending_figure_jobs.clear()
    return {
        "changed": True,
        "crop_seconds": time.perf_counter() - crop_started,
        "materialized_page_names": materialized_page_names,
        "materialized_figure_ids": materialized_figure_ids,
        "materialized_figure_count": len(materialized_figure_ids),
    }


def _attach_figure_ids_to_question_chunk(
    *,
    checkpoint: QuestionCheckpoint,
    page_name: str,
    outline_id: str | None,
    figure_ids: Sequence[str],
) -> None:
    if not figure_ids:
        return
    for slot_id, items in checkpoint.slot_chunks.items():
        if outline_id is not None and slot_id != outline_id:
            continue
        for chunk in items:
            if str(chunk.get("page_name", "")).strip() != page_name:
                continue
            chunk_figure_ids = chunk.setdefault("figure_ids", [])
            if not isinstance(chunk_figure_ids, list):
                chunk_figure_ids = []
                chunk["figure_ids"] = chunk_figure_ids
            for figure_id in figure_ids:
                if figure_id not in chunk_figure_ids:
                    chunk_figure_ids.append(figure_id)
            return
    raise KeyError(f"Question chunk not found for pending figure page: {page_name}")


def _resubmit_pending_question_placement_jobs(
    context: Stage3Context,
    checkpoint: QuestionCheckpoint,
    coordinator: PlacementReviewCoordinator,
) -> None:
    for job in checkpoint.pending_placement_jobs:
        payload = _build_question_placement_payload(context, checkpoint, job)
        if payload is None:
            continue
        coordinator.submit(**payload)


def _schedule_question_placement_jobs(
    *,
    context: Stage3Context,
    checkpoint: QuestionCheckpoint,
    coordinator: PlacementReviewCoordinator,
    page_names: Sequence[str],
) -> bool:
    pending_payloads = _collect_question_placement_payloads(context, checkpoint, page_names)
    if not pending_payloads:
        return False
    for payload in pending_payloads:
        checkpoint.pending_placement_jobs.append(payload["job"])
    _write_checkpoint(context, checkpoint)
    for payload in pending_payloads:
        coordinator.submit(**payload)
    return True


def _collect_question_placement_results(
    *,
    context: Stage3Context,
    checkpoint: QuestionCheckpoint,
    coordinator: PlacementReviewCoordinator,
) -> bool:
    completed = coordinator.collect_completed()
    return _apply_question_placement_results(context, checkpoint, completed)


def _drain_question_placement_results(
    *,
    context: Stage3Context,
    checkpoint: QuestionCheckpoint,
    coordinator: PlacementReviewCoordinator,
) -> bool:
    completed = coordinator.drain()
    return _apply_question_placement_results(context, checkpoint, completed)


def _apply_question_placement_results(
    context: Stage3Context,
    checkpoint: QuestionCheckpoint,
    results: Sequence[object],
) -> bool:
    performance_page_steps_path = context.performance_page_steps_path_for("question")
    changed = False
    for result in results:
        page_bucket = checkpoint.placement_decisions.setdefault(result.job.page_name, {})
        for figure_id, decision in result.decisions.items():
            page_bucket[figure_id] = decision
            changed = True
        checkpoint.pending_placement_jobs = [
            job
            for job in checkpoint.pending_placement_jobs
            if not _same_question_placement_job(job, result.job)
        ]
        append_placement_jsonl_row(performance_page_steps_path, result.log_row)
        changed = True
    return changed


def _collect_question_placement_payloads(
    context: Stage3Context,
    checkpoint: QuestionCheckpoint,
    page_names: Sequence[str],
) -> list[dict[str, object]]:
    payloads: list[dict[str, object]] = []
    existing_pending_keys = {
        (job.doc_kind, job.page_name, job.outline_id or "")
        for job in checkpoint.pending_placement_jobs
    }
    for page_name in page_names:
        chunk = _find_question_chunk(checkpoint, page_name=page_name, outline_id=None)
        if chunk is None:
            continue
        outline_id = str(chunk.get("outline_id", "")).strip() or None
        chunk = _find_question_chunk(checkpoint, page_name=page_name, outline_id=outline_id)
        if chunk is None:
            continue
        figure_ids = [
            str(figure_id).strip()
            for figure_id in chunk.get("figure_ids", [])
            if str(figure_id).strip()
        ]
        if not figure_ids:
            continue
        page_decisions = checkpoint.placement_decisions.get(page_name, {})
        if all(figure_id in page_decisions for figure_id in figure_ids):
            continue
        job = PendingPlacementJob(
            doc_kind="question",
            page_name=page_name,
            page_no=int(chunk.get("page_no", 0) or 0),
            outline_id=outline_id,
        )
        job_key = (job.doc_kind, job.page_name, job.outline_id or "")
        if job_key in existing_pending_keys:
            continue
        payload = _build_question_placement_payload(context, checkpoint, job)
        if payload is None:
            continue
        payloads.append(payload)
        existing_pending_keys.add(job_key)
    return payloads


def _build_question_placement_payload(
    context: Stage3Context,
    checkpoint: QuestionCheckpoint,
    job: PendingPlacementJob,
) -> dict[str, object] | None:
    chunk = _find_question_chunk(checkpoint, page_name=job.page_name, outline_id=job.outline_id)
    if chunk is None:
        return None
    figure_ids = [
        str(figure_id).strip()
        for figure_id in chunk.get("figure_ids", [])
        if str(figure_id).strip()
    ]
    if not figure_ids:
        return None
    figure_lookup = {asset.figure_id: asset for asset in checkpoint.figure_assets if asset.source_page_name == job.page_name}
    figures = [figure_lookup[figure_id] for figure_id in figure_ids if figure_id in figure_lookup]
    if not figures:
        return None
    page_path = next((path for path in context.question_pages if path.name == job.page_name), None)
    if page_path is None:
        raise FileNotFoundError(f"Question placement page not found: {job.page_name}")
    return {
        "job": job,
        "page_path": page_path,
        "markdown": str(chunk.get("markdown", "")),
        "figures": figures,
        "output_dir": context.output_dir,
    }


def _find_question_chunk(
    checkpoint: QuestionCheckpoint,
    *,
    page_name: str,
    outline_id: str | None,
) -> dict[str, Any] | None:
    for slot_id, items in checkpoint.slot_chunks.items():
        if outline_id is not None and slot_id != outline_id:
            continue
        for chunk in items:
            if str(chunk.get("page_name", "")).strip() != page_name:
                continue
            return chunk
    return None


def _same_question_placement_job(left: PendingPlacementJob, right: PendingPlacementJob) -> bool:
    return (
        left.doc_kind == right.doc_kind
        and left.page_name == right.page_name
        and (left.outline_id or "") == (right.outline_id or "")
    )


def _materialize_figures(
    *,
    context: Stage3Context,
    page_path: Path,
    page_no: int,
    outline_id: str | None,
    doc_kind: str,
    figure_counter: int,
    anchors: object,
    localization_model_client_factory: Callable[[], StructuredModelClient] | None = None,
    localization_model_request_output_path: Path | None = None,
) -> tuple[list[FigureAsset], list[str], int]:
    return crop_figure_assets(
        context=context,
        page_path=page_path,
        page_no=page_no,
        outline_id=outline_id,
        doc_kind=doc_kind,
        figure_counter=figure_counter,
        anchors=anchors,
        detector_backend="paddle_layout",
        localization_model_client_factory=localization_model_client_factory,
        localization_model_request_output_path=localization_model_request_output_path,
    )


def _append_jsonl_row(path: Path, row: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(to_jsonable(row), ensure_ascii=False))
        handle.write("\n")
