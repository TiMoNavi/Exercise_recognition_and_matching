from __future__ import annotations

from collections.abc import Callable
import json
import re
import time
from pathlib import Path
from typing import Any, Sequence

from GPT.client.responses_client import StructuredModelClient
from stage1.json_io import read_json, read_jsonl, to_jsonable, write_json, write_jsonl
from stage3.context_memory import build_recent_answer_flow_summary
from stage3.figure_cropping.cropper import crop_figure_assets
from stage3.models import (
    AnswerCheckpoint,
    FigureAnchorHint,
    FigureAsset,
    PendingFigureJob,
    PendingPlacementJob,
    Stage3Context,
    Stage3RunRecord,
)
from stage3.placement_review.service import (
    PlacementReviewCoordinator,
    append_jsonl_row as append_placement_jsonl_row,
)
from stage3.performance.profiler import classify_model_request_failure, consume_last_call_metrics
from stage3.phase_50_finalize.renderers import render_answer_markdown
from stage3.phase_30_transcribe_answer.prompts import (
    render_prompt,
    render_transcription_prompt,
    render_window_review_prompt,
)
from stage3.phase_30_transcribe_answer.schemas import (
    ANSWER_TRANSCRIPTION_SCHEMA,
    ANSWER_WINDOW_REVIEW_SCHEMA,
    ANSWER_WINDOW_SCHEMA,
)
from stage3.record import assert_signature_matches, finish_phase, start_phase
from stage3.sliding_window import build_previous_page_context, build_window_image_paths, measure_text_context_chars
from stage3.stop import StopChecker, Stage3StopRequested, raise_if_stop_requested

TRIMMED_TAIL_LIMIT = 800
ANSWER_PREVIOUS_PAGE_CONTEXT_LIMIT = 400
PAGE_FILENAME_LINE_RE = re.compile(r"^page_\d+\.(?:png|jpe?g|webp)$", re.IGNORECASE)
ANSWER_WINDOW_TASK_NAME = "stage3_transcribe_answer_window"
ANSWER_WINDOW_SCHEMA_NAME = "stage3_transcribe_answer_window"
ANSWER_TRANSCRIPTION_TASK_NAME = "stage3_transcribe_answer_page_body"
ANSWER_TRANSCRIPTION_SCHEMA_NAME = "stage3_transcribe_answer_page_body"
ANSWER_WINDOW_REVIEW_TASK_NAME = "stage3_review_answer_window"
ANSWER_WINDOW_REVIEW_SCHEMA_NAME = "stage3_review_answer_window"


def run(
    context: Stage3Context,
    record: Stage3RunRecord,
    *,
    document_title: str,
    model_client: StructuredModelClient,
    placement_model_client_factory: Callable[[], StructuredModelClient],
    two_pass_mode: bool = False,
    should_stop: StopChecker = None,
) -> AnswerCheckpoint:
    phase_name = "phase_30_transcribe_answer"
    performance_model_requests_path = context.performance_model_requests_path_for("answer")
    performance_page_steps_path = context.performance_page_steps_path_for("answer")
    start_phase(record, phase_name, "transcribing answer pages")
    checkpoint = _load_checkpoint(context)
    checkpoint_was_prepared = _prepare_checkpoint_for_resume(context, checkpoint)
    if checkpoint_was_prepared:
        _write_checkpoint(context, checkpoint)
    processed_before_resume = checkpoint.next_page_index
    step_count = 0
    placement_coordinator = PlacementReviewCoordinator(
        doc_kind="answer",
        model_client_factory=placement_model_client_factory,
        model_request_output_path=performance_model_requests_path,
    )

    try:
        _write_answer_markdown_snapshot(
            context=context,
            document_title=document_title,
            checkpoint=checkpoint,
        )
        _resubmit_pending_answer_placement_jobs(context, checkpoint, placement_coordinator)
        while checkpoint.next_page_index < len(context.answer_pages):
            raise_if_stop_requested(
                should_stop,
                location=f"answer page index {checkpoint.next_page_index}",
            )
            page_started = time.perf_counter()
            flushed_figures = _flush_pending_figure_jobs(
                context,
                checkpoint,
                localization_model_client_factory=placement_model_client_factory,
                localization_model_request_output_path=performance_model_requests_path,
            )
            placement_scheduled = _schedule_answer_placement_jobs(
                context=context,
                checkpoint=checkpoint,
                coordinator=placement_coordinator,
                page_names=flushed_figures["materialized_page_names"],
            )
            placement_completed = _collect_answer_placement_results(
                context=context,
                checkpoint=checkpoint,
                coordinator=placement_coordinator,
            )
            if flushed_figures["changed"]:
                _write_checkpoint(context, checkpoint)
                _write_answer_markdown_snapshot(
                    context=context,
                    document_title=document_title,
                    checkpoint=checkpoint,
                )
            if placement_completed and not flushed_figures["changed"] and not placement_scheduled:
                _write_checkpoint(context, checkpoint)
                _write_answer_markdown_snapshot(
                    context=context,
                    document_title=document_title,
                    checkpoint=checkpoint,
                )
            raise_if_stop_requested(
                should_stop,
                location=f"before transcribing answer page index {checkpoint.next_page_index}",
            )
            page_path = context.answer_pages[checkpoint.next_page_index]
            page_no = _parse_page_no(page_path)
            recent_flow_summary = build_recent_answer_flow_summary(checkpoint.chunks)
            step_payload = _run_single_step(
                context=context,
                checkpoint=checkpoint,
                model_client=model_client,
                page_path=page_path,
                page_no=page_no,
                recent_flow_summary=recent_flow_summary,
                page_started=page_started,
                flushed_figures=flushed_figures,
                two_pass_mode=two_pass_mode,
            )
            step_warnings = step_payload["warnings"]
            for warning in step_warnings:
                if warning not in checkpoint.warnings:
                    checkpoint.warnings.append(warning)
                if warning not in record.warnings:
                    record.warnings.append(warning)
            checkpoint.chunks.append(step_payload["chunk"])
            if step_payload["pending_figure_job"] is not None:
                checkpoint.pending_figure_jobs.append(step_payload["pending_figure_job"])
            checkpoint.carryover_tail = step_payload["carryover_tail"]
            checkpoint.next_page_index += 1
            _write_checkpoint(context, checkpoint)
            _write_answer_markdown_snapshot(
                context=context,
                document_title=document_title,
                checkpoint=checkpoint,
            )
            _append_jsonl_row(context.answer_steps_path, step_payload["step_log"])
            _append_jsonl_row(performance_page_steps_path, step_payload["perf_step"])
            step_count += 1
            raise_if_stop_requested(
                should_stop,
                location=f"after transcribing answer page index {checkpoint.next_page_index}",
            )

        raise_if_stop_requested(should_stop, location="before final answer figure flush")
        final_flushed_figures = _flush_pending_figure_jobs(
            context,
            checkpoint,
            localization_model_client_factory=placement_model_client_factory,
            localization_model_request_output_path=performance_model_requests_path,
        )
        _schedule_answer_placement_jobs(
            context=context,
            checkpoint=checkpoint,
            coordinator=placement_coordinator,
            page_names=final_flushed_figures["materialized_page_names"],
        )
        if final_flushed_figures["changed"]:
            _write_checkpoint(context, checkpoint)
            _write_answer_markdown_snapshot(
                context=context,
                document_title=document_title,
                checkpoint=checkpoint,
            )
        final_placement_completed = _drain_answer_placement_results(
            context=context,
            checkpoint=checkpoint,
            coordinator=placement_coordinator,
        )
        if final_placement_completed:
            _write_checkpoint(context, checkpoint)
            _write_answer_markdown_snapshot(
                context=context,
                document_title=document_title,
                checkpoint=checkpoint,
            )
    except Stage3StopRequested as exc:
        finish_phase(
            record,
            phase_name,
            status="stopped",
            message=f"stopped on answer page index {checkpoint.next_page_index}: {exc}",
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
            message=f"failed on answer page index {checkpoint.next_page_index}: {exc}",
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
        message=f"transcribed {checkpoint.next_page_index} answer pages",
        details={
            "page_count": checkpoint.next_page_index,
            "resumed_from_page_index": processed_before_resume,
            "figure_count": len(checkpoint.figure_assets),
            "placement_page_count": len(checkpoint.placement_decisions),
            "warning_count": len(checkpoint.warnings),
            "step_count": step_count,
        },
    )
    return checkpoint


def _load_checkpoint(context: Stage3Context) -> AnswerCheckpoint:
    path = context.answer_checkpoint_path
    if not path.exists():
        checkpoint = AnswerCheckpoint(run_signature=dict(context.run_signature))
        _write_checkpoint(context, checkpoint)
        return checkpoint
    payload = read_json(path)
    assert_signature_matches(payload.get("run_signature"), context.run_signature, label="Answer checkpoint")
    return AnswerCheckpoint.from_payload(payload)


def _write_checkpoint(context: Stage3Context, checkpoint: AnswerCheckpoint) -> None:
    write_json(context.answer_checkpoint_path, checkpoint)


def _write_answer_markdown_snapshot(
    *,
    context: Stage3Context,
    document_title: str,
    checkpoint: AnswerCheckpoint,
) -> None:
    figure_lookup = {asset.figure_id: asset for asset in checkpoint.figure_assets}
    context.answer_markdown_path.write_text(
        render_answer_markdown(
            document_title=document_title,
            chunks=checkpoint.chunks,
            figure_lookup=figure_lookup,
            placement_lookup=checkpoint.placement_decisions,
        ),
        encoding="utf-8",
    )


def _run_single_step(
    *,
    context: Stage3Context,
    checkpoint: AnswerCheckpoint,
    model_client: StructuredModelClient,
    page_path: Path,
    page_no: int,
    recent_flow_summary: str,
    page_started: float,
    flushed_figures: dict[str, Any],
    two_pass_mode: bool,
) -> dict[str, Any]:
    page_paths = list(context.answer_pages)
    labeled_paths = build_window_image_paths(page_paths, checkpoint.next_page_index)
    previous_page_context = build_previous_page_context(
        page_paths=page_paths,
        page_index=checkpoint.next_page_index,
        chunks=checkpoint.chunks,
    )
    previous_page_name = previous_page_context["previous_page_name"]
    previous_page_markdown = str(previous_page_context["previous_page_markdown"] or "")
    previous_page_prompt_context = _build_answer_previous_page_context(
        previous_page_name=previous_page_name,
        previous_page_markdown=previous_page_markdown,
        carryover_tail=checkpoint.carryover_tail,
    )
    text_context_total_chars = measure_text_context_chars(
        context.book_summary,
        recent_flow_summary,
        previous_page_prompt_context,
        checkpoint.carryover_tail,
    )
    request_metadata = {
        "page_index": checkpoint.next_page_index,
        "current_page_name": page_path.name,
        "current_page_no": page_no,
        "previous_page_name": previous_page_name,
    }
    request_image_paths = [path for _, path in labeled_paths]
    request_file_sizes = [_safe_file_size(path) for path in request_image_paths]
    if two_pass_mode:
        return _run_two_pass_step(
            context=context,
            checkpoint=checkpoint,
            model_client=model_client,
            page_path=page_path,
            page_no=page_no,
            recent_flow_summary=recent_flow_summary,
            page_started=page_started,
            flushed_figures=flushed_figures,
            labeled_paths=labeled_paths,
            previous_page_name=previous_page_name,
            previous_page_prompt_context=previous_page_prompt_context,
            text_context_total_chars=text_context_total_chars,
            request_metadata=request_metadata,
            request_image_paths=request_image_paths,
            request_file_sizes=request_file_sizes,
        )
    return _run_legacy_single_pass_step(
        context=context,
        checkpoint=checkpoint,
        model_client=model_client,
        page_path=page_path,
        page_no=page_no,
        recent_flow_summary=recent_flow_summary,
        page_started=page_started,
        flushed_figures=flushed_figures,
        labeled_paths=labeled_paths,
        previous_page_name=previous_page_name,
        previous_page_prompt_context=previous_page_prompt_context,
        text_context_total_chars=text_context_total_chars,
        request_metadata=request_metadata,
        request_image_paths=request_image_paths,
        request_file_sizes=request_file_sizes,
    )


def _run_legacy_single_pass_step(
    *,
    context: Stage3Context,
    checkpoint: AnswerCheckpoint,
    model_client: StructuredModelClient,
    page_path: Path,
    page_no: int,
    recent_flow_summary: str,
    page_started: float,
    flushed_figures: dict[str, Any],
    labeled_paths: Sequence[tuple[str, Path]],
    previous_page_name: str | None,
    previous_page_prompt_context: str,
    text_context_total_chars: int,
    request_metadata: dict[str, Any],
    request_image_paths: Sequence[Path],
    request_file_sizes: Sequence[int],
) -> dict[str, Any]:
    prompt_started = time.perf_counter()
    prompt_text = render_prompt(
        book_name=context.book_name,
        book_summary=context.book_summary,
        recent_flow_summary=recent_flow_summary,
        previous_page_name=previous_page_name,
        previous_page_context=previous_page_prompt_context,
        carryover_tail=checkpoint.carryover_tail,
        labeled_paths=labeled_paths,
    )
    prompt_build_seconds = time.perf_counter() - prompt_started
    model_started = time.perf_counter()
    try:
        parsed = model_client.create_structured(
            task_name=ANSWER_WINDOW_TASK_NAME,
            prompt_text=prompt_text,
            schema_name=ANSWER_WINDOW_SCHEMA_NAME,
            schema=ANSWER_WINDOW_SCHEMA,
            image_paths=request_image_paths,
            metadata=request_metadata,
        )
    except Exception as exc:
        model_call_seconds = time.perf_counter() - model_started
        model_request_metrics = consume_last_call_metrics(model_client)
        failure_analysis = classify_model_request_failure(
            status="failed",
            error_message=str(exc),
            client_metrics=model_request_metrics,
        )
        _append_jsonl_row(
            context.performance_page_steps_path_for("answer"),
            {
                "phase_name": "phase_30_transcribe_answer",
                "doc_kind": "answer",
                "status": "failed",
                "error": str(exc),
                "failure_category": failure_analysis["category"],
                "failure_reason": failure_analysis["reason"],
                "failure_analysis": failure_analysis,
                "page_index": checkpoint.next_page_index,
                "page_name": page_path.name,
                "page_no": page_no,
                "window_page_names": [path.name for _, path in labeled_paths],
                "previous_page_name": previous_page_name,
                "previous_page_markdown_chars": len(previous_page_prompt_context),
                "text_context_total_chars": text_context_total_chars,
                "window_image_count": len(request_image_paths),
                "window_image_total_bytes": sum(request_file_sizes),
                "prompt_chars": len(prompt_text),
                "prompt_build_seconds": prompt_build_seconds,
                "model_call_seconds": model_call_seconds,
                "figure_crop_seconds": float(flushed_figures["crop_seconds"]),
                "page_total_seconds": time.perf_counter() - page_started,
                "figure_count": int(flushed_figures["materialized_figure_count"]),
                "warning_count": 0,
                "model_request": model_request_metrics,
            },
        )
        raise
    model_call_seconds = time.perf_counter() - model_started
    markdown_increment = _sanitize_answer_markdown_increment(
        str(parsed.get("markdown_increment", "")),
        current_page_name=page_path.name,
    )
    if not markdown_increment:
        markdown_increment = f"(empty transcription for {page_path.name})"
    pending_figure_job = _build_pending_figure_job(
        page_path=page_path,
        page_no=page_no,
        anchors=parsed.get("figure_anchors", []),
    )
    step_warnings = _normalize_warning_list(parsed.get("warnings", []))
    model_carryover_tail = _sanitize_answer_markdown_increment(
        str(parsed.get("carryover_tail", "")),
        current_page_name=page_path.name,
    )
    carryover_tail = _trim_tail(model_carryover_tail or markdown_increment)
    page_total_seconds = time.perf_counter() - page_started
    model_request_metrics = consume_last_call_metrics(model_client)
    return {
        "chunk": {
            "page_name": page_path.name,
            "page_no": page_no,
            "markdown": markdown_increment,
            "figure_ids": [],
            "warnings": step_warnings,
        },
        "pending_figure_job": pending_figure_job,
        "carryover_tail": carryover_tail,
        "warnings": step_warnings,
        "step_log": {
            "page_index": checkpoint.next_page_index,
            "page_name": page_path.name,
            "page_no": page_no,
            "window_page_names": [path.name for _, path in labeled_paths],
            "previous_page_name": previous_page_name,
            "previous_page_markdown_chars": len(previous_page_prompt_context),
            "text_context_total_chars": text_context_total_chars,
            "book_summary": context.book_summary,
            "recent_flow_summary": recent_flow_summary,
            "materialized_page_names": list(flushed_figures["materialized_page_names"]),
            "materialized_figure_ids": list(flushed_figures["materialized_figure_ids"]),
            "pending_figure_page_name": pending_figure_job.page_name if pending_figure_job is not None else None,
            "pending_figure_anchor_count": len(pending_figure_job.anchors) if pending_figure_job is not None else 0,
            "warning_count": len(step_warnings),
        },
        "perf_step": {
            "phase_name": "phase_30_transcribe_answer",
            "doc_kind": "answer",
            "status": "completed",
            "error": "",
            "page_index": checkpoint.next_page_index,
            "page_name": page_path.name,
            "page_no": page_no,
            "window_page_names": [path.name for _, path in labeled_paths],
            "previous_page_name": previous_page_name,
            "previous_page_markdown_chars": len(previous_page_prompt_context),
            "text_context_total_chars": text_context_total_chars,
            "window_image_count": len(request_image_paths),
            "window_image_total_bytes": sum(request_file_sizes),
            "prompt_chars": len(prompt_text),
            "prompt_build_seconds": prompt_build_seconds,
            "model_call_seconds": model_call_seconds,
            "figure_crop_seconds": float(flushed_figures["crop_seconds"]),
            "page_total_seconds": page_total_seconds,
            "figure_count": int(flushed_figures["materialized_figure_count"]),
            "warning_count": len(step_warnings),
            "model_request": model_request_metrics,
        },
    }


def _run_two_pass_step(
    *,
    context: Stage3Context,
    checkpoint: AnswerCheckpoint,
    model_client: StructuredModelClient,
    page_path: Path,
    page_no: int,
    recent_flow_summary: str,
    page_started: float,
    flushed_figures: dict[str, Any],
    labeled_paths: Sequence[tuple[str, Path]],
    previous_page_name: str | None,
    previous_page_prompt_context: str,
    text_context_total_chars: int,
    request_metadata: dict[str, Any],
    request_image_paths: Sequence[Path],
    request_file_sizes: Sequence[int],
) -> dict[str, Any]:
    transcription_image_paths = [request_image_paths[0]] if request_image_paths else []
    transcription_prompt_started = time.perf_counter()
    transcription_prompt_text = render_transcription_prompt(
        book_name=context.book_name,
        book_summary=context.book_summary,
        recent_flow_summary=recent_flow_summary,
        previous_page_name=previous_page_name,
        previous_page_context=previous_page_prompt_context,
        carryover_tail=checkpoint.carryover_tail,
        current_page_path=page_path,
    )
    transcription_prompt_build_seconds = time.perf_counter() - transcription_prompt_started
    transcription_model_started = time.perf_counter()
    try:
        transcription_parsed = model_client.create_structured(
            task_name=ANSWER_TRANSCRIPTION_TASK_NAME,
            prompt_text=transcription_prompt_text,
            schema_name=ANSWER_TRANSCRIPTION_SCHEMA_NAME,
            schema=ANSWER_TRANSCRIPTION_SCHEMA,
            image_paths=transcription_image_paths,
            metadata={
                **request_metadata,
                "request_role": "answer_text_transcription",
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
        transcription_subrequest = _build_answer_subrequest_log(
            name="text_transcription",
            task_name=ANSWER_TRANSCRIPTION_TASK_NAME,
            schema_name=ANSWER_TRANSCRIPTION_SCHEMA_NAME,
            status="failed",
            prompt_text=transcription_prompt_text,
            prompt_build_seconds=transcription_prompt_build_seconds,
            model_call_seconds=transcription_model_call_seconds,
            image_paths=transcription_image_paths,
            warning_count=0,
            model_request=transcription_request_metrics,
            include_model_request=True,
        )
        _append_jsonl_row(
            context.performance_page_steps_path_for("answer"),
            _build_answer_failure_perf_row(
                error=str(exc),
                failure_analysis=failure_analysis,
                page_index=checkpoint.next_page_index,
                page_path=page_path,
                page_no=page_no,
                labeled_paths=labeled_paths,
                previous_page_name=previous_page_name,
                previous_page_markdown=previous_page_prompt_context,
                text_context_total_chars=text_context_total_chars,
                prompt_chars=len(transcription_prompt_text),
                prompt_build_seconds=transcription_prompt_build_seconds,
                model_call_seconds=transcription_model_call_seconds,
                page_total_seconds=time.perf_counter() - page_started,
                figure_crop_seconds=float(flushed_figures["crop_seconds"]),
                figure_count=int(flushed_figures["materialized_figure_count"]),
                window_image_total_bytes=sum(request_file_sizes),
                subrequests=[transcription_subrequest],
                failed_subrequest_name="text_transcription",
                model_request=transcription_request_metrics,
            ),
        )
        raise
    transcription_model_call_seconds = time.perf_counter() - transcription_model_started
    transcription_request_metrics = consume_last_call_metrics(model_client)
    markdown_increment = _sanitize_answer_markdown_increment(
        str(transcription_parsed.get("markdown_increment", "")),
        current_page_name=page_path.name,
    )
    if not markdown_increment:
        markdown_increment = f"(empty transcription for {page_path.name})"
    transcription_warnings = _normalize_warning_list(transcription_parsed.get("warnings", []))
    transcription_carryover_tail = _sanitize_answer_markdown_increment(
        str(transcription_parsed.get("carryover_tail", "")),
        current_page_name=page_path.name,
    )
    carryover_tail = _trim_tail(transcription_carryover_tail or markdown_increment)

    review_prompt_started = time.perf_counter()
    review_prompt_text = render_window_review_prompt(
        book_name=context.book_name,
        book_summary=context.book_summary,
        recent_flow_summary=recent_flow_summary,
        previous_page_name=previous_page_name,
        current_page_markdown=markdown_increment,
        carryover_tail=carryover_tail,
        labeled_paths=labeled_paths,
    )
    review_prompt_build_seconds = time.perf_counter() - review_prompt_started
    review_model_started = time.perf_counter()
    try:
        review_parsed = model_client.create_structured(
            task_name=ANSWER_WINDOW_REVIEW_TASK_NAME,
            prompt_text=review_prompt_text,
            schema_name=ANSWER_WINDOW_REVIEW_SCHEMA_NAME,
            schema=ANSWER_WINDOW_REVIEW_SCHEMA,
            image_paths=request_image_paths,
            metadata={
                **request_metadata,
                "request_role": "answer_window_review",
                "transcription_chars": len(markdown_increment),
            },
        )
    except Exception as exc:
        review_model_call_seconds = time.perf_counter() - review_model_started
        review_request_metrics = consume_last_call_metrics(model_client)
        failure_analysis = classify_model_request_failure(
            status="failed",
            error_message=str(exc),
            client_metrics=review_request_metrics,
        )
        _append_jsonl_row(
            context.performance_page_steps_path_for("answer"),
            _build_answer_failure_perf_row(
                error=str(exc),
                failure_analysis=failure_analysis,
                page_index=checkpoint.next_page_index,
                page_path=page_path,
                page_no=page_no,
                labeled_paths=labeled_paths,
                previous_page_name=previous_page_name,
                previous_page_markdown=previous_page_prompt_context,
                text_context_total_chars=text_context_total_chars,
                prompt_chars=len(transcription_prompt_text) + len(review_prompt_text),
                prompt_build_seconds=transcription_prompt_build_seconds + review_prompt_build_seconds,
                model_call_seconds=transcription_model_call_seconds + review_model_call_seconds,
                page_total_seconds=time.perf_counter() - page_started,
                figure_crop_seconds=float(flushed_figures["crop_seconds"]),
                figure_count=int(flushed_figures["materialized_figure_count"]),
                window_image_total_bytes=sum(request_file_sizes),
                subrequests=[
                    _build_answer_subrequest_log(
                        name="text_transcription",
                        task_name=ANSWER_TRANSCRIPTION_TASK_NAME,
                        schema_name=ANSWER_TRANSCRIPTION_SCHEMA_NAME,
                        status="completed",
                        prompt_text=transcription_prompt_text,
                        prompt_build_seconds=transcription_prompt_build_seconds,
                        model_call_seconds=transcription_model_call_seconds,
                        image_paths=transcription_image_paths,
                        warning_count=len(transcription_warnings),
                        model_request=transcription_request_metrics,
                        include_model_request=True,
                    ),
                    _build_answer_subrequest_log(
                        name="window_review",
                        task_name=ANSWER_WINDOW_REVIEW_TASK_NAME,
                        schema_name=ANSWER_WINDOW_REVIEW_SCHEMA_NAME,
                        status="failed",
                        prompt_text=review_prompt_text,
                        prompt_build_seconds=review_prompt_build_seconds,
                        model_call_seconds=review_model_call_seconds,
                        image_paths=request_image_paths,
                        warning_count=0,
                        model_request=review_request_metrics,
                        include_model_request=True,
                    ),
                ],
                failed_subrequest_name="window_review",
                model_request=review_request_metrics,
            ),
        )
        raise
    review_model_call_seconds = time.perf_counter() - review_model_started
    review_request_metrics = consume_last_call_metrics(model_client)
    review_warnings = _normalize_warning_list(review_parsed.get("warnings", []))
    final_carryover_tail = _sanitize_answer_markdown_increment(
        str(review_parsed.get("carryover_tail", "")),
        current_page_name=page_path.name,
    )
    carryover_tail = _trim_tail(final_carryover_tail or carryover_tail)
    pending_figure_job = _build_pending_figure_job(
        page_path=page_path,
        page_no=page_no,
        anchors=review_parsed.get("figure_anchors", []),
    )
    step_warnings = _merge_warning_lists(transcription_warnings, review_warnings)
    page_total_seconds = time.perf_counter() - page_started
    transcription_subrequest = _build_answer_subrequest_log(
        name="text_transcription",
        task_name=ANSWER_TRANSCRIPTION_TASK_NAME,
        schema_name=ANSWER_TRANSCRIPTION_SCHEMA_NAME,
        status="completed",
        prompt_text=transcription_prompt_text,
        prompt_build_seconds=transcription_prompt_build_seconds,
        model_call_seconds=transcription_model_call_seconds,
        image_paths=transcription_image_paths,
        warning_count=len(transcription_warnings),
        model_request=transcription_request_metrics,
    )
    review_subrequest = _build_answer_subrequest_log(
        name="window_review",
        task_name=ANSWER_WINDOW_REVIEW_TASK_NAME,
        schema_name=ANSWER_WINDOW_REVIEW_SCHEMA_NAME,
        status="completed",
        prompt_text=review_prompt_text,
        prompt_build_seconds=review_prompt_build_seconds,
        model_call_seconds=review_model_call_seconds,
        image_paths=request_image_paths,
        warning_count=len(review_warnings),
        model_request=review_request_metrics,
    )
    request_image_total_bytes_sum = sum(_safe_file_size(path) for path in transcription_image_paths) + sum(request_file_sizes)
    return {
        "chunk": {
            "page_name": page_path.name,
            "page_no": page_no,
            "markdown": markdown_increment,
            "figure_ids": [],
            "warnings": step_warnings,
        },
        "pending_figure_job": pending_figure_job,
        "carryover_tail": carryover_tail,
        "warnings": step_warnings,
        "step_log": {
            "page_index": checkpoint.next_page_index,
            "page_name": page_path.name,
            "page_no": page_no,
            "window_page_names": [path.name for _, path in labeled_paths],
            "previous_page_name": previous_page_name,
            "previous_page_markdown_chars": len(previous_page_prompt_context),
            "text_context_total_chars": text_context_total_chars,
            "book_summary": context.book_summary,
            "recent_flow_summary": recent_flow_summary,
            "answer_subrequest_count": 2,
            "answer_subrequests": [transcription_subrequest, review_subrequest],
            "transcription_prompt_chars": len(transcription_prompt_text),
            "transcription_model_call_seconds": transcription_model_call_seconds,
            "window_review_prompt_chars": len(review_prompt_text),
            "window_review_model_call_seconds": review_model_call_seconds,
            "materialized_page_names": list(flushed_figures["materialized_page_names"]),
            "materialized_figure_ids": list(flushed_figures["materialized_figure_ids"]),
            "pending_figure_page_name": pending_figure_job.page_name if pending_figure_job is not None else None,
            "pending_figure_anchor_count": len(pending_figure_job.anchors) if pending_figure_job is not None else 0,
            "warning_count": len(step_warnings),
        },
        "perf_step": {
            "phase_name": "phase_30_transcribe_answer",
            "doc_kind": "answer",
            "status": "completed",
            "error": "",
            "page_index": checkpoint.next_page_index,
            "page_name": page_path.name,
            "page_no": page_no,
            "window_page_names": [path.name for _, path in labeled_paths],
            "previous_page_name": previous_page_name,
            "previous_page_markdown_chars": len(previous_page_prompt_context),
            "text_context_total_chars": text_context_total_chars,
            "window_image_count": len(request_image_paths),
            "window_image_total_bytes": sum(request_file_sizes),
            "request_image_count_sum": len(transcription_image_paths) + len(request_image_paths),
            "request_image_total_bytes_sum": request_image_total_bytes_sum,
            "prompt_chars": len(transcription_prompt_text) + len(review_prompt_text),
            "prompt_build_seconds": transcription_prompt_build_seconds + review_prompt_build_seconds,
            "model_call_seconds": transcription_model_call_seconds + review_model_call_seconds,
            "answer_subrequest_count": 2,
            "answer_subrequests": [transcription_subrequest, review_subrequest],
            "transcription_prompt_chars": len(transcription_prompt_text),
            "transcription_model_call_seconds": transcription_model_call_seconds,
            "window_review_prompt_chars": len(review_prompt_text),
            "window_review_model_call_seconds": review_model_call_seconds,
            "figure_crop_seconds": float(flushed_figures["crop_seconds"]),
            "page_total_seconds": page_total_seconds,
            "figure_count": int(flushed_figures["materialized_figure_count"]),
            "warning_count": len(step_warnings),
            "model_request": review_request_metrics,
            "model_requests": {
                "text_transcription": transcription_request_metrics,
                "window_review": review_request_metrics,
            },
        },
    }


def _build_answer_subrequest_log(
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


def _build_answer_failure_perf_row(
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
        "phase_name": "phase_30_transcribe_answer",
        "doc_kind": "answer",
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
        "answer_subrequest_count": len(subrequests),
        "completed_subrequest_count": sum(1 for item in subrequests if item.get("status") == "completed"),
        "failed_subrequest_name": failed_subrequest_name,
        "answer_subrequests": list(subrequests),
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


def _prepare_checkpoint_for_resume(context: Stage3Context, checkpoint: AnswerCheckpoint) -> bool:
    total_pages = len(context.answer_pages)
    if checkpoint.next_page_index <= 0 or total_pages <= 0:
        return False
    checkpoint_is_complete = (
        checkpoint.next_page_index >= total_pages
        and not checkpoint.pending_figure_jobs
        and not checkpoint.pending_placement_jobs
    )
    if checkpoint_is_complete:
        return False

    rewind_page_index = min(checkpoint.next_page_index - 1, total_pages - 1)
    page_index_by_name = {path.name: index for index, path in enumerate(context.answer_pages)}
    rewind_page_names = {
        path.name
        for index, path in enumerate(context.answer_pages)
        if index >= rewind_page_index
    }
    if not rewind_page_names:
        return False

    changed = False
    kept_chunks: list[dict[str, Any]] = []
    for raw_chunk in checkpoint.chunks:
        chunk = dict(raw_chunk)
        chunk_page_name = str(chunk.get("page_name", "")).strip()
        chunk_page_index = page_index_by_name.get(chunk_page_name)
        if chunk_page_index is not None and chunk_page_index >= rewind_page_index:
            changed = True
            continue
        kept_chunks.append(chunk)
    checkpoint.chunks = kept_chunks

    kept_pending_figure_jobs = [
        job
        for job in checkpoint.pending_figure_jobs
        if job.page_name not in rewind_page_names
    ]
    if len(kept_pending_figure_jobs) != len(checkpoint.pending_figure_jobs):
        checkpoint.pending_figure_jobs = kept_pending_figure_jobs
        changed = True

    kept_pending_placement_jobs = [
        job
        for job in checkpoint.pending_placement_jobs
        if job.page_name not in rewind_page_names
    ]
    if len(kept_pending_placement_jobs) != len(checkpoint.pending_placement_jobs):
        checkpoint.pending_placement_jobs = kept_pending_placement_jobs
        changed = True

    kept_figure_assets = [
        asset
        for asset in checkpoint.figure_assets
        if asset.source_page_name not in rewind_page_names
    ]
    if len(kept_figure_assets) != len(checkpoint.figure_assets):
        checkpoint.figure_assets = kept_figure_assets
        changed = True

    kept_placement_decisions = {
        page_name: decisions
        for page_name, decisions in checkpoint.placement_decisions.items()
        if page_name not in rewind_page_names
    }
    if len(kept_placement_decisions) != len(checkpoint.placement_decisions):
        checkpoint.placement_decisions = kept_placement_decisions
        changed = True

    if checkpoint.next_page_index != rewind_page_index:
        checkpoint.next_page_index = rewind_page_index
        changed = True

    expected_carryover_tail = ""
    if checkpoint.chunks:
        expected_carryover_tail = _trim_tail(str(checkpoint.chunks[-1].get("markdown", "")))
    if checkpoint.carryover_tail != expected_carryover_tail:
        checkpoint.carryover_tail = expected_carryover_tail
        changed = True

    inferred_figure_counter = _infer_figure_counter(checkpoint.figure_assets)
    if checkpoint.figure_counter != inferred_figure_counter:
        checkpoint.figure_counter = inferred_figure_counter
        changed = True

    if _truncate_answer_resume_logs(
        context=context,
        rewind_page_index=rewind_page_index,
        rewind_page_names=rewind_page_names,
    ):
        changed = True

    return changed


def _sanitize_answer_markdown_increment(
    markdown: str,
    *,
    current_page_name: str,
) -> str:
    cleaned = str(markdown or "").strip()
    if not cleaned:
        return ""
    cleaned = _strip_leading_page_filename_lines(cleaned, current_page_name=current_page_name)
    return cleaned.strip()


def _strip_leading_page_filename_lines(text: str, *, current_page_name: str) -> str:
    lines = str(text or "").splitlines()
    current_name = str(current_page_name or "").strip().lower()
    while lines:
        first_line = lines[0].strip()
        first_lower = first_line.lower()
        if first_lower and (first_lower == current_name or PAGE_FILENAME_LINE_RE.fullmatch(first_line)):
            lines.pop(0)
            while lines and not lines[0].strip():
                lines.pop(0)
            continue
        break
    return "\n".join(lines).lstrip()


def _infer_figure_counter(figure_assets: Sequence[FigureAsset]) -> int:
    max_counter = 0
    for asset in figure_assets:
        figure_id = str(asset.figure_id or "").strip()
        suffix = figure_id.rsplit("_", 1)[-1]
        if suffix.isdigit():
            max_counter = max(max_counter, int(suffix))
    return max_counter


def _truncate_answer_resume_logs(
    *,
    context: Stage3Context,
    rewind_page_index: int,
    rewind_page_names: set[str],
) -> bool:
    changed = False
    for path in (
        context.answer_steps_path,
        context.performance_page_steps_path_for("answer"),
        context.performance_model_requests_path_for("answer"),
    ):
        if _truncate_jsonl_rows(path, rewind_page_index=rewind_page_index, rewind_page_names=rewind_page_names):
            changed = True
    return changed


def _truncate_jsonl_rows(path: Path, *, rewind_page_index: int, rewind_page_names: set[str]) -> bool:
    if not path.exists():
        return False
    rows = read_jsonl(path)
    kept_rows = [row for row in rows if _should_keep_resume_log_row(row, rewind_page_index, rewind_page_names)]
    if len(kept_rows) == len(rows):
        return False
    write_jsonl(path, kept_rows)
    return True


def _should_keep_resume_log_row(
    row: dict[str, Any],
    rewind_page_index: int,
    rewind_page_names: set[str],
) -> bool:
    for key in ("page_name", "current_page_name", "previous_page_name"):
        page_name = str(row.get(key, "")).strip()
        if page_name and page_name in rewind_page_names and key != "previous_page_name":
            return False
    page_index = row.get("page_index")
    if isinstance(page_index, bool):
        return True
    try:
        return int(page_index) < rewind_page_index
    except (TypeError, ValueError):
        return True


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


def _trim_tail(text: str) -> str:
    if len(text) <= TRIMMED_TAIL_LIMIT:
        return text
    return text[-TRIMMED_TAIL_LIMIT:]


def _build_answer_previous_page_context(
    *,
    previous_page_name: str | None,
    previous_page_markdown: str,
    carryover_tail: str,
) -> str:
    if previous_page_name is None:
        return ""
    if str(carryover_tail or "").strip():
        return "(full previous-page transcript omitted; rely on carryover tail below for continuity)"
    cleaned = str(previous_page_markdown or "").strip()
    if not cleaned:
        return ""
    if len(cleaned) <= ANSWER_PREVIOUS_PAGE_CONTEXT_LIMIT:
        return cleaned
    return f"(tail excerpt)\n{cleaned[-ANSWER_PREVIOUS_PAGE_CONTEXT_LIMIT:]}"


def _build_pending_figure_job(
    *,
    page_path: Path,
    page_no: int,
    anchors: object,
) -> PendingFigureJob | None:
    normalized_anchor_payloads = _normalize_anchor_payloads(anchors)
    if not normalized_anchor_payloads:
        return None
    return PendingFigureJob(
        page_name=page_path.name,
        page_no=page_no,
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
    checkpoint: AnswerCheckpoint,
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

    page_lookup = {path.name: path for path in context.answer_pages}
    crop_started = time.perf_counter()
    materialized_page_names: list[str] = []
    materialized_figure_ids: list[str] = []
    for job in checkpoint.pending_figure_jobs:
        page_path = page_lookup.get(job.page_name)
        if page_path is None:
            raise FileNotFoundError(f"Pending answer figure page not found: {job.page_name}")
        figure_assets, figure_ids, next_figure_counter = _materialize_figures(
            context=context,
            page_path=page_path,
            page_no=job.page_no,
            doc_kind="answer",
            figure_counter=checkpoint.figure_counter,
            anchors=job.anchors,
            localization_model_client_factory=localization_model_client_factory,
            localization_model_request_output_path=localization_model_request_output_path,
        )
        checkpoint.figure_assets.extend(figure_assets)
        checkpoint.figure_counter = next_figure_counter
        _attach_figure_ids_to_answer_chunk(
            checkpoint=checkpoint,
            page_name=job.page_name,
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


def _attach_figure_ids_to_answer_chunk(
    *,
    checkpoint: AnswerCheckpoint,
    page_name: str,
    figure_ids: Sequence[str],
) -> None:
    if not figure_ids:
        return
    for chunk in checkpoint.chunks:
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
    raise KeyError(f"Answer chunk not found for pending figure page: {page_name}")


def _resubmit_pending_answer_placement_jobs(
    context: Stage3Context,
    checkpoint: AnswerCheckpoint,
    coordinator: PlacementReviewCoordinator,
) -> None:
    for job in checkpoint.pending_placement_jobs:
        payload = _build_answer_placement_payload(context, checkpoint, job)
        if payload is None:
            continue
        coordinator.submit(**payload)


def _schedule_answer_placement_jobs(
    *,
    context: Stage3Context,
    checkpoint: AnswerCheckpoint,
    coordinator: PlacementReviewCoordinator,
    page_names: Sequence[str],
) -> bool:
    pending_payloads = _collect_answer_placement_payloads(context, checkpoint, page_names)
    if not pending_payloads:
        return False
    for payload in pending_payloads:
        checkpoint.pending_placement_jobs.append(payload["job"])
    _write_checkpoint(context, checkpoint)
    for payload in pending_payloads:
        coordinator.submit(**payload)
    return True


def _collect_answer_placement_results(
    *,
    context: Stage3Context,
    checkpoint: AnswerCheckpoint,
    coordinator: PlacementReviewCoordinator,
) -> bool:
    completed = coordinator.collect_completed()
    return _apply_answer_placement_results(context, checkpoint, completed)


def _drain_answer_placement_results(
    *,
    context: Stage3Context,
    checkpoint: AnswerCheckpoint,
    coordinator: PlacementReviewCoordinator,
) -> bool:
    completed = coordinator.drain()
    return _apply_answer_placement_results(context, checkpoint, completed)


def _apply_answer_placement_results(
    context: Stage3Context,
    checkpoint: AnswerCheckpoint,
    results: Sequence[object],
) -> bool:
    performance_page_steps_path = context.performance_page_steps_path_for("answer")
    changed = False
    for result in results:
        page_bucket = checkpoint.placement_decisions.setdefault(result.job.page_name, {})
        for figure_id, decision in result.decisions.items():
            page_bucket[figure_id] = decision
        checkpoint.pending_placement_jobs = [
            job
            for job in checkpoint.pending_placement_jobs
            if not _same_answer_placement_job(job, result.job)
        ]
        append_placement_jsonl_row(performance_page_steps_path, result.log_row)
        changed = True
    return changed


def _collect_answer_placement_payloads(
    context: Stage3Context,
    checkpoint: AnswerCheckpoint,
    page_names: Sequence[str],
) -> list[dict[str, object]]:
    payloads: list[dict[str, object]] = []
    existing_pending_keys = {
        (job.doc_kind, job.page_name, job.outline_id or "")
        for job in checkpoint.pending_placement_jobs
    }
    for page_name in page_names:
        chunk = _find_answer_chunk(checkpoint, page_name=page_name)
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
            doc_kind="answer",
            page_name=page_name,
            page_no=int(chunk.get("page_no", 0) or 0),
            outline_id=None,
        )
        job_key = (job.doc_kind, job.page_name, job.outline_id or "")
        if job_key in existing_pending_keys:
            continue
        payload = _build_answer_placement_payload(context, checkpoint, job)
        if payload is None:
            continue
        payloads.append(payload)
        existing_pending_keys.add(job_key)
    return payloads


def _build_answer_placement_payload(
    context: Stage3Context,
    checkpoint: AnswerCheckpoint,
    job: PendingPlacementJob,
) -> dict[str, object] | None:
    chunk = _find_answer_chunk(checkpoint, page_name=job.page_name)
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
    page_path = next((path for path in context.answer_pages if path.name == job.page_name), None)
    if page_path is None:
        raise FileNotFoundError(f"Answer placement page not found: {job.page_name}")
    return {
        "job": job,
        "page_path": page_path,
        "markdown": str(chunk.get("markdown", "")),
        "figures": figures,
        "output_dir": context.output_dir,
    }


def _find_answer_chunk(checkpoint: AnswerCheckpoint, *, page_name: str) -> dict[str, Any] | None:
    for chunk in checkpoint.chunks:
        if str(chunk.get("page_name", "")).strip() == page_name:
            return chunk
    return None


def _same_answer_placement_job(left: PendingPlacementJob, right: PendingPlacementJob) -> bool:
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
        outline_id=None,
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
