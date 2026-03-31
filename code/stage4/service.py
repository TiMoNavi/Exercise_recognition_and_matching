from __future__ import annotations

import json
import re
import shutil
import time
from pathlib import Path
from typing import Any, Callable

from GPT.client import ResponsesClient, StructuredModelClient
from common.settings import load_settings
from stage1.json_io import read_json
from stage3.models import ANSWER_MARKDOWN_SUFFIX, QUESTION_MARKDOWN_SUFFIX
from stage3.record import assert_signature_matches, utc_now_iso
from stage4.agents import locate_answer_unit, locate_question_start, match_question_window
from stage4.config import (
    ANSWER_PROMPT_VERSION,
    QUESTION_PROMPT_VERSION,
    QUESTION_START_PROMPT_VERSION,
    STAGE4_POLICY_VERSION,
    Stage4Config,
)
from stage4.models import (
    AnswerUnit,
    MatchCheckpoint,
    MatchEntry,
    MatchPayload,
    MatchRecord,
    MatchState,
    PendingAnswer,
    SourceRange,
    Stage4Context,
    UnresolvedAnswer,
)
from stage4.parser import load_figure_assets, parse_markdown_document, select_figure_relpaths
from stage4.render import render_matched_pairs, render_matched_preview
from stage4.state import atomic_write_json, atomic_write_jsonl, atomic_write_text, read_json_if_exists, read_jsonl_if_exists

BOLD_LINE_RE = re.compile(r"^\s*\*\*(.+?)\*\*\s*$")
QUESTION_START_HINT_RE = re.compile(r"^(?:例\b|例\s|变式\s*\d+|\d+(?:-\d+)?)", re.IGNORECASE)


def _build_model_client_factory(
    *,
    provider_profile: str | None,
    model: str,
    reasoning_effort: str,
) -> Callable[[], StructuredModelClient]:
    def factory() -> StructuredModelClient:
        settings = load_settings(profile_name=provider_profile)
        settings.model = model
        settings.reasoning_effort = reasoning_effort
        return ResponsesClient(settings)

    return factory


def run_stage4(
    *,
    output_dir: Path,
    provider_profile: str | None = None,
    model: str = "gpt-5.4",
    reasoning_effort: str = "high",
    resume: bool = True,
    model_client_factory: Callable[[], StructuredModelClient] | None = None,
) -> dict[str, object]:
    output_dir = output_dir.resolve()
    context = _build_context(output_dir)
    if not resume:
        _clear_stage4_outputs(context.match_dir)

    stage3_signature, stage3_status = _load_stage3_metadata(context.stage3_record_path)
    completed = _load_completed_summary(context=context, stage3_signature=stage3_signature)
    if completed is not None:
        return completed
    if resume:
        _assert_resume_compatibility(context, stage3_signature)

    snapshot_paths = _ensure_source_snapshot(
        context=context,
        stage3_signature=stage3_signature,
        stage3_status=stage3_status,
        resume=resume,
    )

    config = Stage4Config()
    prompt_versions = {
        "question_start_locator": QUESTION_START_PROMPT_VERSION,
        "answer_locator": ANSWER_PROMPT_VERSION,
        "question_matcher": QUESTION_PROMPT_VERSION,
    }
    question_doc = parse_markdown_document(
        snapshot_paths["question_markdown_path"],
        source_relpath=f"03_transcription/{context.question_markdown_path.name}",
    )
    answer_doc = parse_markdown_document(
        snapshot_paths["answer_markdown_path"],
        source_relpath=f"03_transcription/{context.answer_markdown_path.name}",
    )
    figure_assets = load_figure_assets(snapshot_paths.get("figure_assets_path"))

    record_payload = read_json_if_exists(context.match_record_path) if resume else None
    checkpoint_payload = read_json_if_exists(context.match_checkpoint_path) if resume else None
    resumed_from_checkpoint = record_payload is not None and checkpoint_payload is not None
    if record_payload is not None and checkpoint_payload is not None:
        record = MatchRecord.from_payload(record_payload)
        checkpoint = MatchCheckpoint.from_payload(checkpoint_payload)
        assert_signature_matches(record.stage3_run_signature, stage3_signature, label="match_record.json")
        assert_signature_matches(checkpoint.stage3_run_signature, stage3_signature, label="match_checkpoint.json")
        state = checkpoint.state
        record.state = state
        steps = read_jsonl_if_exists(context.match_steps_path)
    else:
        started_at = utc_now_iso()
        state = MatchState()
        record = MatchRecord(
            stage3_run_signature=stage3_signature,
            stage4_policy_version=STAGE4_POLICY_VERSION,
            prompt_versions=prompt_versions,
            state=state,
            started_at=started_at,
            updated_at=started_at,
        )
        checkpoint = MatchCheckpoint(
            stage3_run_signature=stage3_signature,
            stage4_policy_version=STAGE4_POLICY_VERSION,
            prompt_versions=prompt_versions,
            state=state,
            started_at=started_at,
            updated_at=started_at,
        )
        steps: list[dict[str, Any]] = []
        _persist_outputs(context=context, question_doc=question_doc, record=record, checkpoint=checkpoint, steps=steps)

    if model_client_factory is None:
        model_client_factory = _build_model_client_factory(
            provider_profile=provider_profile,
            model=model,
            reasoning_effort=reasoning_effort,
        )
    record.status = "running"
    record.last_error_message = ""
    record.finished_at = None
    if resumed_from_checkpoint:
        record.resume_count += 1
        record.last_resumed_at = utc_now_iso()
    _persist_outputs(context=context, question_doc=question_doc, record=record, checkpoint=checkpoint, steps=steps)
    model_client: StructuredModelClient | None = None

    try:
        model_client = model_client_factory()
        if resumed_from_checkpoint and steps:
            _append_step(
                steps,
                kind="resume_recovery",
                decision="resume_from_checkpoint",
                action="resume_main_loop",
                state=state,
                answer_window=(
                    {
                        "start_line": checkpoint.active_answer_unit.source_range.start_line,
                        "end_line": checkpoint.active_answer_unit.source_range.end_line,
                    }
                    if checkpoint.active_answer_unit is not None
                    else None
                ),
                question_window=None,
                extra={
                    "existing_match_count": len(record.matches),
                    "existing_pending_count": len(record.pending),
                    "existing_unresolved_count": len(record.unresolved),
                },
            )
            _persist_outputs(context=context, question_doc=question_doc, record=record, checkpoint=checkpoint, steps=steps)

        if not steps and checkpoint.state.question_cursor <= 1:
            _run_question_start_scan(
                context=context,
                question_doc=question_doc,
                record=record,
                checkpoint=checkpoint,
                steps=steps,
                model_client=model_client,
                config=config,
                reasoning_effort=reasoning_effort,
            )

        while not state.finished:
            if checkpoint.active_answer_unit is None:
                if state.answer_cursor > answer_doc.line_count:
                    state.finished = True
                    checkpoint.finished = True
                    break
                _run_answer_locate_step(
                    context=context,
                    answer_doc=answer_doc,
                    question_doc=question_doc,
                    record=record,
                    checkpoint=checkpoint,
                    steps=steps,
                    model_client=model_client,
                    config=config,
                    figure_assets=figure_assets,
                    reasoning_effort=reasoning_effort,
                )
                continue

            if state.question_cursor > question_doc.line_count:
                _move_active_answer_to_pending(
                    record=record,
                    checkpoint=checkpoint,
                    decision="overshot_suspected",
                    reason="question cursor reached document end",
                )
                _advance_after_soft_terminal(answer_doc=answer_doc, checkpoint=checkpoint)
                _persist_outputs(context=context, question_doc=question_doc, record=record, checkpoint=checkpoint, steps=steps)
                continue

            _run_question_match_step(
                context=context,
                answer_doc=answer_doc,
                question_doc=question_doc,
                record=record,
                checkpoint=checkpoint,
                steps=steps,
                model_client=model_client,
                config=config,
                figure_assets=figure_assets,
                reasoning_effort=reasoning_effort,
            )

        if record.pending:
            _run_pending_compensation_pass(
                context=context,
                answer_doc=answer_doc,
                question_doc=question_doc,
                record=record,
                checkpoint=checkpoint,
                steps=steps,
                model_client=model_client,
                figure_assets=figure_assets,
                reasoning_effort=reasoning_effort,
                final_pass=True,
            )

        finished_at = utc_now_iso()
        record.updated_at = finished_at
        record.finished_at = finished_at
        record.last_error_message = ""
        checkpoint.updated_at = finished_at
        checkpoint.finished = True
        record.status = _final_status(record)
        _persist_outputs(context=context, question_doc=question_doc, record=record, checkpoint=checkpoint, steps=steps)
        return _build_summary(context=context, record=record)
    except Exception as exc:
        record.status = "paused_for_resume"
        record.last_error_message = str(exc)[:400]
        record.finished_at = None
        checkpoint.finished = False
        _append_step(
            steps,
            kind="runtime_error",
            decision=exc.__class__.__name__,
            action="pause_for_resume",
            state=state,
            answer_window=(
                {
                    "start_line": checkpoint.active_answer_unit.source_range.start_line,
                    "end_line": checkpoint.active_answer_unit.source_range.end_line,
                }
                if checkpoint.active_answer_unit is not None
                else None
            ),
            question_window=None,
            extra={"error_message": str(exc)[:400]},
        )
        _persist_outputs(context=context, question_doc=question_doc, record=record, checkpoint=checkpoint, steps=steps)
        raise
    finally:
        if model_client is not None and hasattr(model_client, "close"):
            model_client.close()


def _run_question_start_scan(
    *,
    context: Stage4Context,
    question_doc,
    record: MatchRecord,
    checkpoint: MatchCheckpoint,
    steps: list[dict[str, Any]],
    model_client: StructuredModelClient,
    config: Stage4Config,
    reasoning_effort: str,
) -> None:
    state = checkpoint.state
    window_size = config.question_start_scan_initial_lines
    scan_round = 0
    while True:
        scan_round += 1
        start_line, end_line = question_doc.window_bounds(cursor=1, size=window_size)
        response = locate_question_start(
            model_client=model_client,
            payload={
                "question_prefix_range": {"start_line": start_line, "end_line": end_line},
                "question_prefix_text": question_doc.numbered_model_window_text(start_line, end_line),
                "is_end_of_document": end_line >= question_doc.line_count,
            },
            metadata={
                "window_start_line": start_line,
                "window_end_line": end_line,
                "is_end_of_document": end_line >= question_doc.line_count,
                "window_lines": _window_lines(question_doc, start_line, end_line),
            },
            reasoning_effort=reasoning_effort,
        )
        decision = str(response.get("decision", "")).strip()
        located_start_line = 1

        if decision == "found_start":
            located_start_line = question_doc.clamp_line(int(response.get("start_line", 1) or 1))
            state.question_cursor = located_start_line
            action = "set_initial_question_cursor"
        elif (
            decision == "need_more_question_prefix"
            and window_size < question_doc.line_count
            and scan_round <= config.question_start_scan_max_expands
        ):
            action = "expand_question_start_scan"
            _append_step(
                steps,
                kind="question_start_scan",
                decision=decision,
                action=action,
                state=state,
                answer_window=None,
                question_window={"start_line": start_line, "end_line": end_line},
                extra={"located_start_line": None},
            )
            _persist_outputs(context=context, question_doc=question_doc, record=record, checkpoint=checkpoint, steps=steps)
            window_size = min(question_doc.line_count, window_size + config.question_start_scan_expand_lines)
            continue
        else:
            located_start_line = _local_question_start_fallback(question_doc=question_doc, max_line=end_line)
            state.question_cursor = located_start_line
            action = "set_initial_question_cursor_from_fallback" if located_start_line > 1 else "keep_document_start"

        _append_step(
            steps,
            kind="question_start_scan",
            decision=decision,
            action=action,
            state=state,
            answer_window=None,
            question_window={"start_line": start_line, "end_line": end_line},
            extra={"located_start_line": located_start_line},
        )
        _persist_outputs(context=context, question_doc=question_doc, record=record, checkpoint=checkpoint, steps=steps)
        return


def _run_answer_locate_step(
    *,
    context: Stage4Context,
    answer_doc,
    question_doc,
    record: MatchRecord,
    checkpoint: MatchCheckpoint,
    steps: list[dict[str, Any]],
    model_client: StructuredModelClient,
    config: Stage4Config,
    figure_assets,
    reasoning_effort: str,
) -> None:
    state = checkpoint.state
    window_size = config.answer_window_initial_lines + state.answer_window_expands * config.answer_window_expand_lines
    start_line, end_line = answer_doc.window_bounds(cursor=state.answer_cursor, size=window_size)
    response = locate_answer_unit(
        model_client=model_client,
        payload={
            "window_range": {"start_line": start_line, "end_line": end_line},
            "window_text": answer_doc.numbered_model_window_text(start_line, end_line),
            "is_end_of_document": end_line >= answer_doc.line_count,
        },
        metadata={
            "window_start_line": start_line,
            "window_end_line": end_line,
            "is_end_of_document": end_line >= answer_doc.line_count,
            "window_lines": _window_lines(answer_doc, start_line, end_line),
        },
        reasoning_effort=reasoning_effort,
    )
    decision = str(response.get("decision", "")).strip()
    action = decision

    if decision == "candidate_ready":
        candidate = dict(response.get("candidate") or {})
        candidate_range = SourceRange.from_payload(candidate.get("source_range"))
        source_range = answer_doc.build_source_range(candidate_range.start_line, candidate_range.end_line)
        unit = AnswerUnit(
            answer_unit_id=f"answer_{state.next_answer_order_index:06d}",
            order_index=state.next_answer_order_index,
            raw_label=str(candidate.get("raw_label", "")).strip(),
            answer_excerpt=str(candidate.get("answer_excerpt", "")).strip(),
            analysis_excerpt=str(candidate.get("analysis_excerpt", "")).strip(),
            source_range=source_range,
            figure_relpaths=select_figure_relpaths(
                doc_kind="answer",
                source_range=source_range,
                content_text=answer_doc.raw_text(source_range.start_line, source_range.end_line),
                inline_paths=answer_doc.image_paths_in_range(source_range.start_line, source_range.end_line),
                figure_assets=figure_assets,
            ),
            unit_confidence=float(candidate.get("unit_confidence", 0.0) or 0.0),
            boundary_confidence=float(candidate.get("boundary_confidence", 0.0) or 0.0),
            raw_text=answer_doc.raw_text(source_range.start_line, source_range.end_line),
        )
        checkpoint.active_answer_unit = unit
        state.active_answer_unit_id = unit.answer_unit_id
        state.active_answer_status = "ready"
        state.question_window_expands = 0
        state.forward_scan_count = 0
        state.soft_failure_count = 0
        state.next_answer_order_index += 1
        _remember_answer_unit(record, unit)
        action = "lock_active_answer_unit"
    elif decision in {"need_more_answer_context", "weak_boundary"}:
        if state.answer_window_expands >= config.answer_window_max_expands:
            raise RuntimeError("stage4 answer locator exhausted max expansions without a stable answer unit.")
        state.answer_window_expands += 1
        state.active_answer_status = decision
        action = "expand_answer_window"
    elif decision == "at_end":
        state.finished = True
        checkpoint.finished = True
        action = "finish_at_answer_end"
    else:
        raise RuntimeError(f"Unsupported answer locator decision: {decision}")

    _append_step(
        steps,
        kind="answer_locate",
        decision=decision,
        action=action,
        state=state,
        answer_window={"start_line": start_line, "end_line": end_line},
        question_window=None,
    )
    _persist_outputs(context=context, question_doc=question_doc, record=record, checkpoint=checkpoint, steps=steps)


def _run_question_match_step(
    *,
    context: Stage4Context,
    answer_doc,
    question_doc,
    record: MatchRecord,
    checkpoint: MatchCheckpoint,
    steps: list[dict[str, Any]],
    model_client: StructuredModelClient,
    config: Stage4Config,
    figure_assets,
    reasoning_effort: str,
) -> None:
    state = checkpoint.state
    active = checkpoint.active_answer_unit
    if active is None:
        return

    window_size = config.question_window_initial_lines + state.question_window_expands * config.question_window_expand_lines
    start_line, end_line = question_doc.window_bounds(cursor=state.question_cursor, size=window_size)
    response = match_question_window(
        model_client=model_client,
        payload={
            "active_answer_unit": {
                "raw_label": active.raw_label,
                "answer_excerpt": active.answer_excerpt,
                "analysis_excerpt": active.analysis_excerpt,
                "source_range": active.source_range,
            },
            "question_window_range": {"start_line": start_line, "end_line": end_line},
            "question_window_text": question_doc.numbered_model_window_text(start_line, end_line),
            "is_end_of_document": end_line >= question_doc.line_count,
        },
        metadata={
            "answer_label": active.raw_label,
            "window_start_line": start_line,
            "window_end_line": end_line,
            "is_end_of_document": end_line >= question_doc.line_count,
            "window_lines": _window_lines(question_doc, start_line, end_line),
        },
        reasoning_effort=reasoning_effort,
    )
    decision = str(response.get("decision", "")).strip()
    action = decision
    accepted_exact: MatchEntry | None = None

    if decision == "accept_exact":
        matched_range_payload = SourceRange.from_payload(response.get("matched_range"))
        matched_range = question_doc.build_source_range(
            matched_range_payload.start_line,
            matched_range_payload.end_line,
        )
        question_text = question_doc.raw_text(matched_range.start_line, matched_range.end_line)
        accepted_exact = MatchEntry(
            pair_id=f"pair_{state.next_pair_index:06d}",
            order_index=active.order_index,
            status="exact",
            answer=active,
            question_source_range=matched_range,
            question_excerpt=matched_range.excerpt_head or question_text[:200],
            question_figure_relpaths=select_figure_relpaths(
                doc_kind="question",
                source_range=matched_range,
                content_text=question_text,
                inline_paths=question_doc.image_paths_in_range(matched_range.start_line, matched_range.end_line),
                figure_assets=figure_assets,
            ),
            match=MatchPayload.from_payload(response),
        )
        _store_match(record, accepted_exact)
        _remove_pending(record, active.answer_unit_id)
        _remove_unresolved(record, active.answer_unit_id)
        state.next_pair_index += 1
        state.question_cursor = matched_range.end_line + 1
        _advance_after_soft_terminal(answer_doc=answer_doc, checkpoint=checkpoint)
        action = "accept_exact_and_advance"
    elif decision in {"no_match_yet", "need_more_question_context"}:
        if decision == "need_more_question_context" and state.question_window_expands < config.question_window_max_expands:
            state.question_window_expands += 1
            action = "expand_question_window"
        else:
            next_cursor = min(question_doc.line_count, state.question_cursor + config.question_window_expand_lines)
            can_advance = next_cursor > state.question_cursor
            if state.forward_scan_count < config.max_forward_scans_per_answer and can_advance:
                state.question_cursor = next_cursor
                state.question_window_expands = 0
                state.forward_scan_count += 1
                action = "advance_question_cursor"
            else:
                _add_unresolved(
                    record,
                    UnresolvedAnswer(
                        answer_unit_id=active.answer_unit_id,
                        order_index=active.order_index,
                        decision=decision,
                        reason=str(response.get("reason", "")).strip() or "question search exhausted",
                    ),
                )
                _advance_after_soft_terminal(answer_doc=answer_doc, checkpoint=checkpoint)
                action = "mark_unresolved_after_exhaustion"
    elif decision == "accept_probable":
        matched_range_payload = SourceRange.from_payload(response.get("matched_range"))
        matched_range = question_doc.build_source_range(
            matched_range_payload.start_line,
            matched_range_payload.end_line,
        )
        question_text = question_doc.raw_text(matched_range.start_line, matched_range.end_line)
        _store_match(
            record,
            MatchEntry(
                pair_id=f"probable_{active.answer_unit_id}",
                order_index=active.order_index,
                status="probable",
                answer=active,
                question_source_range=matched_range,
                question_excerpt=matched_range.excerpt_head or question_text[:200],
                question_figure_relpaths=select_figure_relpaths(
                    doc_kind="question",
                    source_range=matched_range,
                    content_text=question_text,
                    inline_paths=question_doc.image_paths_in_range(matched_range.start_line, matched_range.end_line),
                    figure_assets=figure_assets,
                ),
                match=MatchPayload.from_payload(response),
            ),
        )
        _remove_pending(record, active.answer_unit_id)
        _remove_unresolved(record, active.answer_unit_id)
        _advance_after_soft_terminal(answer_doc=answer_doc, checkpoint=checkpoint)
        action = "record_probable_and_advance"
    elif decision == "overshot_suspected":
        _move_active_answer_to_pending(
            record=record,
            checkpoint=checkpoint,
            decision=decision,
            reason=str(response.get("reason", "")).strip(),
        )
        _advance_after_soft_terminal(answer_doc=answer_doc, checkpoint=checkpoint)
        action = "mark_pending_and_advance"
    elif decision in {"ambiguous", "wrong_candidate_kind"}:
        _add_unresolved(
            record,
            UnresolvedAnswer(
                answer_unit_id=active.answer_unit_id,
                order_index=active.order_index,
                decision=decision,
                reason=str(response.get("reason", "")).strip(),
            ),
        )
        _advance_after_soft_terminal(answer_doc=answer_doc, checkpoint=checkpoint)
        action = "mark_unresolved_and_advance"
    else:
        raise RuntimeError(f"Unsupported question matcher decision: {decision}")

    _append_step(
        steps,
        kind="question_match",
        decision=decision,
        action=action,
        state=state,
        answer_window={"start_line": active.source_range.start_line, "end_line": active.source_range.end_line},
        question_window={"start_line": start_line, "end_line": end_line},
    )
    _persist_outputs(context=context, question_doc=question_doc, record=record, checkpoint=checkpoint, steps=steps)
    if accepted_exact is not None and record.pending:
        _run_pending_compensation_pass(
            context=context,
            answer_doc=answer_doc,
            question_doc=question_doc,
            record=record,
            checkpoint=checkpoint,
            steps=steps,
            model_client=model_client,
            figure_assets=figure_assets,
            reasoning_effort=reasoning_effort,
            newly_confirmed_exact=accepted_exact,
            final_pass=False,
        )


def _advance_after_soft_terminal(*, answer_doc, checkpoint: MatchCheckpoint) -> None:
    state = checkpoint.state
    active = checkpoint.active_answer_unit
    if active is not None:
        state.answer_cursor = active.source_range.end_line + 1
    state.answer_window_expands = 0
    state.question_window_expands = 0
    state.forward_scan_count = 0
    state.soft_failure_count = 0
    state.active_answer_status = "idle"
    state.active_answer_unit_id = None
    checkpoint.active_answer_unit = None


def _move_active_answer_to_pending(
    *,
    record: MatchRecord,
    checkpoint: MatchCheckpoint,
    decision: str,
    reason: str,
) -> None:
    active = checkpoint.active_answer_unit
    if active is None:
        return
    existing = next((item for item in record.pending if item.answer_unit_id == active.answer_unit_id), None)
    pending = PendingAnswer(
        answer_unit_id=active.answer_unit_id,
        order_index=active.order_index,
        pending_reason=reason or decision,
        retry_count=existing.retry_count if existing is not None else 0,
        left_anchor_order_index=existing.left_anchor_order_index if existing is not None else None,
        right_anchor_order_index=existing.right_anchor_order_index if existing is not None else None,
        last_window_start_line=existing.last_window_start_line if existing is not None else None,
        last_window_end_line=existing.last_window_end_line if existing is not None else None,
        last_retry_reason=existing.last_retry_reason if existing is not None else "",
    )
    record.pending = [item for item in record.pending if item.answer_unit_id != pending.answer_unit_id]
    record.pending.append(pending)


def _run_pending_compensation_pass(
    *,
    context: Stage4Context,
    answer_doc,
    question_doc,
    record: MatchRecord,
    checkpoint: MatchCheckpoint,
    steps: list[dict[str, Any]],
    model_client: StructuredModelClient,
    figure_assets,
    reasoning_effort: str,
    newly_confirmed_exact: MatchEntry | None = None,
    final_pass: bool,
) -> None:
    while record.pending:
        changed = False
        exact_matches = _sorted_exact_matches(record)
        pending_snapshot = sorted(list(record.pending), key=lambda item: item.order_index)
        for pending in pending_snapshot:
            if not any(item.answer_unit_id == pending.answer_unit_id for item in record.pending):
                continue
            if newly_confirmed_exact is not None:
                right_exact = _neighbor_exact_match(
                    exact_matches,
                    order_index=pending.order_index,
                    direction="right",
                )
                if right_exact is None or right_exact.answer.answer_unit_id != newly_confirmed_exact.answer.answer_unit_id:
                    continue
            changed_this_round = _attempt_pending_compensation(
                context=context,
                answer_doc=answer_doc,
                question_doc=question_doc,
                record=record,
                checkpoint=checkpoint,
                steps=steps,
                model_client=model_client,
                figure_assets=figure_assets,
                reasoning_effort=reasoning_effort,
                pending=pending,
                final_pass=final_pass,
            )
            if changed_this_round:
                changed = True
                break
        if not changed:
            break
        newly_confirmed_exact = None


def _attempt_pending_compensation(
    *,
    context: Stage4Context,
    answer_doc,
    question_doc,
    record: MatchRecord,
    checkpoint: MatchCheckpoint,
    steps: list[dict[str, Any]],
    model_client: StructuredModelClient,
    figure_assets,
    reasoning_effort: str,
    pending: PendingAnswer,
    final_pass: bool,
) -> bool:
    unit = _find_answer_unit(record, pending.answer_unit_id)
    if unit is None:
        _remove_pending(record, pending.answer_unit_id)
        return True

    compensation_window = _build_pending_compensation_window(
        record=record,
        pending=pending,
        question_doc=question_doc,
        steps=steps,
    )
    if compensation_window is None:
        return False

    pending.left_anchor_order_index = compensation_window["left_anchor_order_index"]
    pending.right_anchor_order_index = compensation_window["right_anchor_order_index"]
    pending.last_window_start_line = compensation_window["start_line"]
    pending.last_window_end_line = compensation_window["end_line"]

    start_line = compensation_window["start_line"]
    end_line = compensation_window["end_line"]
    response = match_question_window(
        model_client=model_client,
        payload={
            "active_answer_unit": {
                "raw_label": unit.raw_label,
                "answer_excerpt": unit.answer_excerpt,
                "analysis_excerpt": unit.analysis_excerpt,
                "source_range": unit.source_range,
            },
            "question_window_range": {"start_line": start_line, "end_line": end_line},
            "question_window_text": question_doc.numbered_model_window_text(start_line, end_line),
            "is_end_of_document": end_line >= question_doc.line_count,
        },
        metadata={
            "answer_label": unit.raw_label,
            "window_start_line": start_line,
            "window_end_line": end_line,
            "is_end_of_document": end_line >= question_doc.line_count,
            "window_lines": _window_lines(question_doc, start_line, end_line),
            "compensation_mode": True,
            "left_anchor_order_index": compensation_window["left_anchor_order_index"],
            "right_anchor_order_index": compensation_window["right_anchor_order_index"],
        },
        reasoning_effort=reasoning_effort,
    )
    decision = str(response.get("decision", "")).strip()
    action = "compensation_no_change"
    changed = False

    if decision == "accept_exact":
        matched_range_payload = SourceRange.from_payload(response.get("matched_range"))
        matched_range = question_doc.build_source_range(
            matched_range_payload.start_line,
            matched_range_payload.end_line,
        )
        question_text = question_doc.raw_text(matched_range.start_line, matched_range.end_line)
        match_entry = MatchEntry(
            pair_id=f"pair_{checkpoint.state.next_pair_index:06d}",
            order_index=unit.order_index,
            status="exact",
            answer=unit,
            question_source_range=matched_range,
            question_excerpt=matched_range.excerpt_head or question_text[:200],
            question_figure_relpaths=select_figure_relpaths(
                doc_kind="question",
                source_range=matched_range,
                content_text=question_text,
                inline_paths=question_doc.image_paths_in_range(matched_range.start_line, matched_range.end_line),
                figure_assets=figure_assets,
            ),
            match=MatchPayload.from_payload(response),
        )
        _store_match(record, match_entry)
        _remove_pending(record, unit.answer_unit_id)
        _remove_unresolved(record, unit.answer_unit_id)
        checkpoint.state.next_pair_index += 1
        action = "compensation_accept_exact"
        changed = True
    elif decision == "accept_probable":
        matched_range_payload = SourceRange.from_payload(response.get("matched_range"))
        matched_range = question_doc.build_source_range(
            matched_range_payload.start_line,
            matched_range_payload.end_line,
        )
        question_text = question_doc.raw_text(matched_range.start_line, matched_range.end_line)
        _store_match(
            record,
            MatchEntry(
                pair_id=f"probable_{unit.answer_unit_id}",
                order_index=unit.order_index,
                status="probable",
                answer=unit,
                question_source_range=matched_range,
                question_excerpt=matched_range.excerpt_head or question_text[:200],
                question_figure_relpaths=select_figure_relpaths(
                    doc_kind="question",
                    source_range=matched_range,
                    content_text=question_text,
                    inline_paths=question_doc.image_paths_in_range(matched_range.start_line, matched_range.end_line),
                    figure_assets=figure_assets,
                ),
                match=MatchPayload.from_payload(response),
            ),
        )
        _remove_pending(record, unit.answer_unit_id)
        _remove_unresolved(record, unit.answer_unit_id)
        action = "compensation_record_probable"
        changed = True
    elif final_pass:
        pending.retry_count += 1
        pending.last_retry_reason = str(response.get("reason", "")).strip() or "pending compensation exhausted"
        _add_unresolved(
            record,
            UnresolvedAnswer(
                answer_unit_id=unit.answer_unit_id,
                order_index=unit.order_index,
                decision=decision or "pending_compensation_failed",
                reason=pending.last_retry_reason,
            ),
        )
        _remove_pending(record, unit.answer_unit_id)
        action = "compensation_mark_unresolved"
        changed = True
    else:
        pending.retry_count += 1
        pending.last_retry_reason = str(response.get("reason", "")).strip() or decision

    _append_step(
        steps,
        kind="pending_compensation",
        decision=decision or "no_decision",
        action=action,
        state=checkpoint.state,
        answer_window={"start_line": unit.source_range.start_line, "end_line": unit.source_range.end_line},
        question_window={"start_line": start_line, "end_line": end_line},
        extra={
            "pending_answer_unit_id": unit.answer_unit_id,
            "left_anchor_order_index": compensation_window["left_anchor_order_index"],
            "right_anchor_order_index": compensation_window["right_anchor_order_index"],
        },
    )
    _persist_outputs(context=context, question_doc=question_doc, record=record, checkpoint=checkpoint, steps=steps)
    return changed


def _build_pending_compensation_window(
    *,
    record: MatchRecord,
    pending: PendingAnswer,
    question_doc,
    steps: list[dict[str, Any]],
) -> dict[str, int | None] | None:
    exact_matches = _sorted_exact_matches(record)
    if not exact_matches:
        return None

    left_exact = _neighbor_exact_match(exact_matches, order_index=pending.order_index, direction="left")
    right_exact = _neighbor_exact_match(exact_matches, order_index=pending.order_index, direction="right")
    initial_question_cursor = _initial_question_cursor(steps)
    explored_question_end = _explored_question_upper_bound(steps, question_doc=question_doc)

    if left_exact is None and right_exact is None:
        return None

    start_line = (
        left_exact.question_source_range.end_line + 1
        if left_exact is not None
        else initial_question_cursor
    )
    end_line = (
        right_exact.question_source_range.start_line - 1
        if right_exact is not None
        else explored_question_end
    )
    start_line = question_doc.clamp_line(start_line)
    end_line = question_doc.clamp_line(end_line)
    if end_line < start_line:
        return None

    return {
        "start_line": start_line,
        "end_line": end_line,
        "left_anchor_order_index": left_exact.order_index if left_exact is not None else None,
        "right_anchor_order_index": right_exact.order_index if right_exact is not None else None,
    }


def _sorted_exact_matches(record: MatchRecord) -> list[MatchEntry]:
    return sorted(
        [match for match in record.matches if match.status == "exact"],
        key=lambda item: item.order_index,
    )


def _neighbor_exact_match(
    exact_matches: list[MatchEntry],
    *,
    order_index: int,
    direction: str,
) -> MatchEntry | None:
    if direction == "left":
        candidates = [match for match in exact_matches if match.order_index < order_index]
        return candidates[-1] if candidates else None
    candidates = [match for match in exact_matches if match.order_index > order_index]
    return candidates[0] if candidates else None


def _add_unresolved(record: MatchRecord, item: UnresolvedAnswer) -> None:
    record.unresolved = [existing for existing in record.unresolved if existing.answer_unit_id != item.answer_unit_id]
    record.unresolved.append(item)


def _remove_unresolved(record: MatchRecord, answer_unit_id: str) -> None:
    record.unresolved = [existing for existing in record.unresolved if existing.answer_unit_id != answer_unit_id]


def _remove_pending(record: MatchRecord, answer_unit_id: str) -> None:
    record.pending = [item for item in record.pending if item.answer_unit_id != answer_unit_id]


def _find_answer_unit(record: MatchRecord, answer_unit_id: str) -> AnswerUnit | None:
    return next((item for item in record.answer_units if item.answer_unit_id == answer_unit_id), None)


def _store_match(record: MatchRecord, item: MatchEntry) -> None:
    record.matches = [
        existing
        for existing in record.matches
        if existing.answer.answer_unit_id != item.answer.answer_unit_id and existing.pair_id != item.pair_id
    ]
    record.matches.append(item)


def _remember_answer_unit(record: MatchRecord, unit: AnswerUnit) -> None:
    record.answer_units = [item for item in record.answer_units if item.answer_unit_id != unit.answer_unit_id]
    record.answer_units.append(unit)


def _append_step(
    steps: list[dict[str, Any]],
    *,
    kind: str,
    decision: str,
    action: str,
    state: MatchState,
    answer_window: dict[str, int] | None,
    question_window: dict[str, int] | None,
    extra: dict[str, Any] | None = None,
) -> None:
    row = {
        "step_index": len(steps) + 1,
        "at": utc_now_iso(),
        "kind": kind,
        "decision": decision,
        "action": action,
        "answer_cursor": state.answer_cursor,
        "question_cursor": state.question_cursor,
        "active_answer_unit_id": state.active_answer_unit_id,
        "active_answer_status": state.active_answer_status,
        "answer_window_expands": state.answer_window_expands,
        "question_window_expands": state.question_window_expands,
        "forward_scan_count": state.forward_scan_count,
        "answer_window": answer_window,
        "question_window": question_window,
    }
    if extra:
        row.update(extra)
    steps.append(row)


def _initial_question_cursor(steps: list[dict[str, Any]]) -> int:
    for step in steps:
        if step.get("kind") == "question_start_scan":
            located_start_line = step.get("located_start_line")
            if located_start_line not in (None, ""):
                return max(1, int(located_start_line))
    for step in steps:
        question_window = step.get("question_window")
        if isinstance(question_window, dict) and question_window.get("start_line") not in (None, ""):
            return max(1, int(question_window["start_line"]))
    return 1


def _explored_question_upper_bound(steps: list[dict[str, Any]], *, question_doc) -> int:
    explored_upper_bound = 1
    for step in steps:
        question_window = step.get("question_window")
        if isinstance(question_window, dict) and question_window.get("end_line") not in (None, ""):
            explored_upper_bound = max(explored_upper_bound, int(question_window["end_line"]))
    return question_doc.clamp_line(explored_upper_bound)


def _persist_outputs(
    *,
    context: Stage4Context,
    question_doc,
    record: MatchRecord,
    checkpoint: MatchCheckpoint,
    steps: list[dict[str, Any]],
) -> None:
    now = utc_now_iso()
    record.updated_at = now
    checkpoint.updated_at = now
    checkpoint.finished = checkpoint.state.finished
    atomic_write_json(context.match_record_path, record)
    atomic_write_json(context.match_checkpoint_path, checkpoint)
    atomic_write_json(context.matched_pairs_path, render_matched_pairs(record.matches))
    atomic_write_text(context.matched_preview_path, render_matched_preview(question_doc=question_doc, matches=record.matches))
    atomic_write_jsonl(context.match_steps_path, steps)


def _load_stage3_metadata(stage3_record_path: Path) -> tuple[dict[str, Any], str]:
    payload, _ = _read_stable_json(stage3_record_path)
    if not isinstance(payload, dict):
        raise RuntimeError("stage3_record.json does not contain a valid object payload.")
    status = str(payload.get("overall_status", "")).strip().lower()
    if status not in {"running", "completed", "completed_with_warning"}:
        raise RuntimeError(f"stage3 output dir is not in a runnable state: overall_status={status!r}")
    signature = payload.get("run_signature")
    if not isinstance(signature, dict):
        raise RuntimeError("stage3_record.json is missing a valid run signature.")
    return dict(signature), status


def _build_context(output_dir: Path) -> Stage4Context:
    if not output_dir.exists():
        raise FileNotFoundError(f"stage4 output_dir does not exist: {output_dir}")
    stage3_record_path = output_dir / "stage3_record.json"
    question_checkpoint_path = output_dir / "question_checkpoint.json"
    answer_checkpoint_path = output_dir / "answer_checkpoint.json"
    if not stage3_record_path.exists():
        raise FileNotFoundError(f"Missing stage3_record.json under {output_dir}")
    if not question_checkpoint_path.exists():
        raise FileNotFoundError(f"Missing question_checkpoint.json under {output_dir}")
    if not answer_checkpoint_path.exists():
        raise FileNotFoundError(f"Missing answer_checkpoint.json under {output_dir}")
    return Stage4Context(
        output_dir=output_dir,
        book_root=output_dir.parent,
        match_dir=output_dir.parent / "05_match",
        stage3_record_path=stage3_record_path,
        question_checkpoint_path=question_checkpoint_path,
        answer_checkpoint_path=answer_checkpoint_path,
        question_markdown_path=_resolve_markdown_path(output_dir, QUESTION_MARKDOWN_SUFFIX),
        answer_markdown_path=_resolve_markdown_path(output_dir, ANSWER_MARKDOWN_SUFFIX),
        figure_assets_path=(output_dir / "figure_assets.json") if (output_dir / "figure_assets.json").exists() else None,
    )


def _resolve_markdown_path(output_dir: Path, suffix: str) -> Path:
    candidates = sorted(output_dir.glob(f"*{suffix}"))
    if not candidates:
        raise FileNotFoundError(f"Missing stage3 markdown with suffix {suffix!r} under {output_dir}")
    return candidates[0]


def _clear_stage4_outputs(match_dir: Path) -> None:
    if match_dir.exists():
        shutil.rmtree(match_dir)


def _assert_resume_compatibility(context: Stage4Context, stage3_signature: dict[str, Any]) -> None:
    for path in [context.match_record_path, context.match_checkpoint_path]:
        payload = read_json_if_exists(path)
        if payload is None:
            continue
        assert_signature_matches(payload.get("stage3_run_signature"), stage3_signature, label=path.name)


def _load_completed_summary(*, context: Stage4Context, stage3_signature: dict[str, Any]) -> dict[str, object] | None:
    payload = read_json_if_exists(context.match_record_path)
    if payload is None:
        return None
    assert_signature_matches(payload.get("stage3_run_signature"), stage3_signature, label="match_record.json")
    record = MatchRecord.from_payload(payload)
    if record.status not in {"completed", "completed_with_warning"}:
        return None
    return _build_summary(context=context, record=record)


def _ensure_source_snapshot(
    *,
    context: Stage4Context,
    stage3_signature: dict[str, Any],
    stage3_status: str,
    resume: bool,
) -> dict[str, Path | None]:
    manifest_payload = read_json_if_exists(context.source_snapshot_manifest_path)
    if manifest_payload is not None:
        assert_signature_matches(
            manifest_payload.get("stage3_run_signature"),
            stage3_signature,
            label=context.source_snapshot_manifest_path.name,
        )
        return {
            "question_markdown_path": context.question_snapshot_path,
            "answer_markdown_path": context.answer_snapshot_path,
            "figure_assets_path": context.figure_assets_snapshot_path,
        }

    has_stage4_progress = any(
        path.exists()
        for path in [
            context.match_record_path,
            context.match_checkpoint_path,
            context.match_steps_path,
            context.matched_pairs_path,
            context.matched_preview_path,
        ]
    )
    if resume and has_stage4_progress:
        raise RuntimeError(
            "stage4 resume found existing progress but no source snapshot manifest. Re-run with --no-resume."
        )

    question_text, question_meta = _read_stable_text(context.question_markdown_path)
    answer_text, answer_meta = _read_stable_text(context.answer_markdown_path)
    atomic_write_text(context.question_snapshot_path, question_text)
    atomic_write_text(context.answer_snapshot_path, answer_text)

    figure_assets_meta: dict[str, Any] | None = None
    if context.figure_assets_path is not None and context.figure_assets_snapshot_path is not None:
        figure_assets_payload, figure_assets_meta = _read_stable_json(context.figure_assets_path)
        atomic_write_json(context.figure_assets_snapshot_path, figure_assets_payload)

    manifest = {
        "stage3_run_signature": stage3_signature,
        "stage3_overall_status_at_snapshot": stage3_status,
        "created_at": utc_now_iso(),
        "sources": {
            "question_markdown": {
                "source_path": str(context.question_markdown_path),
                **question_meta,
            },
            "answer_markdown": {
                "source_path": str(context.answer_markdown_path),
                **answer_meta,
            },
            "figure_assets": (
                {
                    "source_path": str(context.figure_assets_path),
                    **figure_assets_meta,
                }
                if context.figure_assets_path is not None and figure_assets_meta is not None
                else None
            ),
        },
    }
    atomic_write_json(context.source_snapshot_manifest_path, manifest)
    return {
        "question_markdown_path": context.question_snapshot_path,
        "answer_markdown_path": context.answer_snapshot_path,
        "figure_assets_path": context.figure_assets_snapshot_path,
    }


def _read_stable_json(path: Path) -> tuple[Any, dict[str, Any]]:
    text, metadata = _read_stable_text(path)
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"Failed to parse stable JSON snapshot from {path}: {exc}") from exc
    if not isinstance(payload, dict) and not isinstance(payload, list):
        raise RuntimeError(f"Unsupported JSON snapshot root from {path}: {type(payload).__name__}")
    return payload, metadata


def _read_stable_text(path: Path, *, attempts: int = 20, settle_seconds: float = 0.15) -> tuple[str, dict[str, Any]]:
    last_error: Exception | None = None
    for _ in range(attempts):
        try:
            before = _stat_signature(path)
            text = path.read_text(encoding="utf-8")
            after = _stat_signature(path)
        except OSError as exc:
            last_error = exc
            time.sleep(settle_seconds)
            continue
        if before is None or after is None or before != after:
            time.sleep(settle_seconds)
            continue
        time.sleep(settle_seconds)
        verify = _stat_signature(path)
        if verify != after:
            continue
        return text, {"size_bytes": after[0], "mtime_ns": after[1]}
    if last_error is not None:
        raise RuntimeError(f"Failed to read a stable snapshot from {path}: {last_error}") from last_error
    raise RuntimeError(f"Failed to read a stable snapshot from {path} after {attempts} attempts.")


def _stat_signature(path: Path) -> tuple[int, int] | None:
    try:
        stat = path.stat()
    except OSError:
        return None
    return int(stat.st_size), int(stat.st_mtime_ns)


def _local_question_start_fallback(*, question_doc, max_line: int) -> int:
    upper_bound = question_doc.clamp_line(max_line)
    for line in question_doc.lines[:upper_bound]:
        if _is_local_question_start_line(line.text):
            return line.line_no
    return 1


def _is_local_question_start_line(text: str) -> bool:
    inner = _extract_bold_inner_text(text)
    if not inner or inner.startswith("答"):
        return False
    return bool(QUESTION_START_HINT_RE.match(inner))


def _extract_bold_inner_text(text: str) -> str:
    match = BOLD_LINE_RE.match(str(text or ""))
    return match.group(1).strip() if match is not None else ""


def _build_summary(*, context: Stage4Context | None, record: MatchRecord) -> dict[str, object]:
    exact_count = len([match for match in record.matches if match.status == "exact"])
    probable_count = len([match for match in record.matches if match.status == "probable"])
    return {
        "status": record.status,
        "output_dir": str(context.match_dir if context is not None else ""),
        "record_path": str(context.match_record_path if context is not None else ""),
        "checkpoint_path": str(context.match_checkpoint_path if context is not None else ""),
        "matched_pairs_path": str(context.matched_pairs_path if context is not None else ""),
        "matched_preview_path": str(context.matched_preview_path if context is not None else ""),
        "match_steps_path": str(context.match_steps_path if context is not None else ""),
        "source_snapshot_dir": str(context.source_snapshot_dir if context is not None else ""),
        "source_snapshot_manifest_path": str(context.source_snapshot_manifest_path if context is not None else ""),
        "exact_count": exact_count,
        "probable_count": probable_count,
        "pending_count": len(record.pending),
        "unresolved_count": len(record.unresolved),
        "warning_count": len(record.warnings),
        "resume_count": record.resume_count,
        "last_resumed_at": record.last_resumed_at,
        "last_error_message": record.last_error_message,
    }


def _final_status(record: MatchRecord) -> str:
    if record.pending or record.unresolved or any(match.status != "exact" for match in record.matches) or record.warnings:
        return "completed_with_warning"
    return "completed"


def _window_lines(document, start_line: int, end_line: int) -> list[dict[str, Any]]:
    return [
        {
            "line_no": line.line_no,
            "text": line.text,
            "heading_path": list(line.heading_path),
            "page_name": line.page_name,
            "page_no": line.page_no,
            "outline_id": line.outline_id,
        }
        for line in document.lines[start_line - 1 : end_line]
    ]
