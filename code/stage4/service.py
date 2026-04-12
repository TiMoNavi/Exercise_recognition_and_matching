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
from stage3.record import assert_signature_matches, backfill_signature_defaults, utc_now_iso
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
from stage4.parser import load_figure_assets, parse_markdown_document, select_figure_relpaths, tokenize_for_overlap
from stage4.render import render_matched_pairs, render_matched_preview
from stage4.state import atomic_write_json, atomic_write_jsonl, atomic_write_text, read_json_if_exists, read_jsonl_if_exists
from stage4.stop import Stage4StopRequested, StopChecker, raise_if_stop_requested

BOLD_LINE_RE = re.compile(r"^\s*\*\*(.+?)\*\*\s*$")
LEADING_BOLD_RE = re.compile(r"^\s*\*\*(.+?)\*\*(.*)$")
HEADING_LINE_RE = re.compile(r"^\s*#{1,6}\s+(.*\S)\s*$")
QUESTION_START_HINT_RE = re.compile(r"^(?:例\b|例\s|变式\s*\d+|\d+(?:-\d+)?)", re.IGNORECASE)
LOCAL_ANSWER_START_RE = re.compile(
    r"^(?:"
    r"(?:第\s*[\d一二三四五六七八九十百零两]+(?:题|例|讲))|"
    r"(?:例|变式)\s*[\d一二三四五六七八九十百零两]+|"
    r"(?:[\d一二三四五六七八九十百零两]+\s+[A-Z\u221a\u00d7])|"
    r"(?:[\d一二三四五六七八九十百零两]+)\s*(?:[\.．、]|[)）])|"
    r"(?:20\d{2}|19\d{2}).{0,24}(?:卷|高考|联考|统考|校考|模拟)"
    r")",
    re.IGNORECASE,
)
ANSWER_SECTION_TITLE_TERMS = (
    "答案解析",
    "解析",
    "答案",
    "解答",
    "详解",
    "参考答案",
)
NON_MATCHABLE_ANSWER_TERMS = (
    "题目反思",
    "你以为你会了吗",
    "考法",
    "方法讲解",
    "思路点拨",
    "规律总结",
    "易错提醒",
    "技巧总结",
    "方法总结",
    "解题方法",
    "别慌",
    "一般情况",
    "本题对应",
    "老师有招",
    "大招解题",
    "大招总结",
    "名师大招解析",
    "考向切片",
    "觉醒集训",
)
NON_MATCHABLE_ANSWER_SUFFIXES = ("讲解", "解析", "总结", "点拨", "技巧", "方法")
GUIDANCE_HEADING_TERMS = ("老师有招", "大招解题", "大招总结", "名师大招解析")
ANSWER_GROUP_TITLE_RE = re.compile(
    r"^\s*[一二三四五六七八九十百千]+\s*(?:[、.．])?"
    r"(?:\s*(?:[\(（]\s*\d+\s*(?:[-—–~～至]\s*\d+)?\s*[\)）]|\d+\s*(?:[-—–~～至]\s*\d+)))?\s*$"
)
BARE_NUMBER_LIST_LABEL_RE = re.compile(r"^\s*\d+\s*(?:[.．、]|[)\uff09])?\s*$")


QUESTION_ANCHOR_START_RE = re.compile(
    r"^\s*(?:(?:\u4f8b|\u53d8\u5f0f)\s*\d+|\d+(?:-\d+)?)"
    r"(?:\s*[\.．、]|[)）]|\s*【|\s*（|\s*\(|\s+|$)",
    re.IGNORECASE,
)
MATCH_LABEL_TOKEN_RE = re.compile(r"(?:\u4f8b|\u53d8\u5f0f)\s*\d+|\d+(?:-\d+)?", re.IGNORECASE)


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
    should_stop: StopChecker = None,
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
            raise_if_stop_requested(should_stop, location="before question start scan")
            _run_question_start_scan(
                context=context,
                question_doc=question_doc,
                record=record,
                checkpoint=checkpoint,
                steps=steps,
                model_client=model_client,
                config=config,
                reasoning_effort=reasoning_effort,
                should_stop=should_stop,
            )

        while not state.finished:
            raise_if_stop_requested(should_stop, location="stage4 main loop")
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
                    should_stop=should_stop,
                )
                continue

            if state.question_cursor > question_doc.line_count:
                # Clamp first so section-aware cursor rebasing inside question_match still has a chance to recover
                # answers that belong to an earlier chapter.
                state.question_cursor = question_doc.clamp_line(state.question_cursor)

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
                should_stop=should_stop,
            )

        if record.pending:
            raise_if_stop_requested(should_stop, location="before final pending compensation")
            try:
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
                    should_stop=should_stop,
                )
            except Stage4StopRequested:
                raise
            except Exception as exc:
                _record_pending_compensation_failure(
                    context=context,
                    question_doc=question_doc,
                    record=record,
                    checkpoint=checkpoint,
                    steps=steps,
                    action="final_compensation_runtime_error_skipped",
                    error_message=str(exc)[:400],
                    answer_window=None,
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
    except Stage4StopRequested as exc:
        stopped_at = utc_now_iso()
        record.updated_at = stopped_at
        record.finished_at = stopped_at
        record.last_error_message = ""
        record.status = "stopped"
        checkpoint.updated_at = stopped_at
        checkpoint.finished = False
        _append_step(
            steps,
            kind="stop_requested",
            decision="manual_stop",
            action="stop_stage4",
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
            extra={"message": str(exc)[:400]},
        )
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
    should_stop: StopChecker,
) -> None:
    state = checkpoint.state
    window_size = config.question_start_scan_initial_lines
    scan_round = 0
    while True:
        scan_round += 1
        raise_if_stop_requested(should_stop, location=f"question start scan round {scan_round}")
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


def _normalize_answer_locate_response(
    *,
    response: dict[str, Any] | None,
    answer_doc,
    window_start_line: int,
    window_end_line: int,
    is_end_of_document: bool,
    record: MatchRecord,
) -> dict[str, Any]:
    normalized = dict(response or {})
    normalized["block_kind"] = str(normalized.get("block_kind", "unknown") or "unknown").strip() or "unknown"
    decision = str(normalized.get("decision", "")).strip()
    if decision in {"need_more_answer_context", "weak_boundary", "skip_non_answer_block"}:
        local_candidate = _build_local_answer_candidate_from_window(
            answer_doc=answer_doc,
            window_start_line=window_start_line,
            window_end_line=window_end_line,
            is_end_of_document=is_end_of_document,
        )
        if local_candidate is not None:
            return local_candidate
        if decision in {"need_more_answer_context", "weak_boundary"}:
            return normalized
    if decision != "candidate_ready":
        if decision == "skip_non_answer_block" and normalized.get("consumed_range") is None:
            normalized["consumed_range"] = {
                "start_line": window_start_line,
                "end_line": window_start_line,
            }
        return normalized

    candidate_payload = normalized.get("candidate")
    if not isinstance(candidate_payload, dict):
        raise RuntimeError("stage4 answer locator returned candidate_ready without candidate payload.")
    candidate = dict(candidate_payload)
    candidate_range = SourceRange.from_payload(candidate.get("source_range"))
    if candidate_range.end_line < candidate_range.start_line:
        _add_record_warning(
            record,
            (
                "answer_locate returned candidate_ready with reversed source_range "
                f"[{candidate_range.start_line}, {candidate_range.end_line}]."
            ),
        )
        return {
            "decision": "need_more_answer_context",
            "candidate": None,
            "consumed_range": None,
            "block_kind": "unknown",
            "reason": "candidate source_range is reversed",
            "warnings": list(normalized.get("warnings", []) or []),
        }
    if candidate_range.start_line < window_start_line or candidate_range.end_line > window_end_line:
        _add_record_warning(
            record,
            (
                "answer_locate returned candidate_ready with source_range "
                f"[{candidate_range.start_line}, {candidate_range.end_line}] outside current "
                f"answer window [{window_start_line}, {window_end_line}]."
            ),
        )
        return {
            "decision": "need_more_answer_context",
            "candidate": None,
            "consumed_range": None,
            "block_kind": "unknown",
            "reason": "candidate source_range is outside current answer window",
            "warnings": list(normalized.get("warnings", []) or []),
        }

    commentary_boundary = _find_answer_commentary_boundary_line(
        answer_doc=answer_doc,
        start_line=candidate_range.start_line + 1,
        end_line=candidate_range.end_line,
    )
    if commentary_boundary is not None and commentary_boundary <= candidate_range.end_line:
        if commentary_boundary <= candidate_range.start_line:
            return _build_skip_non_answer_response(
                start_line=candidate_range.start_line,
                end_line=candidate_range.end_line,
                block_kind="non_matchable_commentary",
                reason="candidate starts at a non-matchable answer commentary block",
                warnings=normalized.get("warnings", []),
            )
        trimmed_end_line = commentary_boundary - 1
        candidate["source_range"] = {
            "start_line": candidate_range.start_line,
            "end_line": trimmed_end_line,
        }
        normalized["candidate"] = candidate
        normalized["consumed_range"] = {
            "start_line": candidate_range.start_line,
            "end_line": trimmed_end_line,
        }
        candidate_range = SourceRange.from_payload(candidate["source_range"])

    signal_texts = _candidate_signal_texts(
        answer_doc=answer_doc,
        start_line=candidate_range.start_line,
        end_line=candidate_range.end_line,
        raw_label=str(candidate.get("raw_label", "")).strip(),
    )
    if any(_is_non_matchable_answer_text(text) for text in signal_texts):
        return _build_skip_non_answer_response(
            start_line=candidate_range.start_line,
            end_line=candidate_range.end_line,
            block_kind="non_matchable_commentary",
            reason="candidate matches a non-matchable answer commentary block",
            warnings=normalized.get("warnings", []),
        )

    generic_heading_text = next((text for text in signal_texts if _is_generic_answer_section_title(text)), "")
    if generic_heading_text:
        next_anchor = _find_next_answer_anchor_in_range(
            answer_doc,
            start_line=candidate_range.start_line + 1,
            end_line=min(answer_doc.line_count, candidate_range.start_line + 80),
        )
        consumed_end_line = max(candidate_range.start_line, next_anchor - 1) if next_anchor is not None else candidate_range.start_line
        return _build_skip_non_answer_response(
            start_line=candidate_range.start_line,
            end_line=consumed_end_line,
            block_kind="section_heading",
            reason=f"candidate is only a generic answer section heading: {generic_heading_text}",
            warnings=normalized.get("warnings", []),
        )

    if _candidate_needs_more_answer_context(
        answer_doc=answer_doc,
        candidate_end_line=candidate_range.end_line,
        window_end_line=window_end_line,
        is_end_of_document=is_end_of_document,
    ):
        return {
            "decision": "need_more_answer_context",
            "candidate": None,
            "consumed_range": None,
            "block_kind": "unknown",
            "reason": "candidate boundary reaches the window tail without a stable downstream anchor",
            "warnings": list(normalized.get("warnings", []) or []),
        }

    normalized["block_kind"] = "matchable_answer_unit"
    normalized["consumed_range"] = {
        "start_line": candidate_range.start_line,
        "end_line": candidate_range.end_line,
    }
    return normalized


def _build_skip_non_answer_response(
    *,
    start_line: int,
    end_line: int,
    block_kind: str,
    reason: str,
    warnings: object,
) -> dict[str, Any]:
    return {
        "decision": "skip_non_answer_block",
        "candidate": None,
        "consumed_range": {
            "start_line": int(start_line),
            "end_line": int(max(start_line, end_line)),
        },
        "block_kind": block_kind,
        "reason": str(reason).strip(),
        "warnings": [str(item) for item in warnings if str(item).strip()] if isinstance(warnings, list) else [],
    }


def _candidate_signal_texts(*, answer_doc, start_line: int, end_line: int, raw_label: str) -> list[str]:
    texts: list[str] = []
    if raw_label.strip():
        texts.append(raw_label.strip())
    start_index = answer_doc.clamp_line(start_line)
    end_index = answer_doc.clamp_line(end_line)
    for line in answer_doc.lines[start_index - 1 : end_index]:
        signal = _line_signal_text(line.text)
        if signal and signal not in texts:
            texts.append(signal)
        if len(texts) >= 8:
            break
    return texts


def _build_local_answer_candidate_from_window(
    *,
    answer_doc,
    window_start_line: int,
    window_end_line: int,
    is_end_of_document: bool = False,
) -> dict[str, Any] | None:
    candidate_start_line = _find_next_answer_anchor_in_range(
        answer_doc,
        start_line=window_start_line,
        end_line=window_end_line,
    )
    if candidate_start_line is None:
        return None
    commentary_boundary = _find_answer_commentary_boundary_line(
        answer_doc=answer_doc,
        start_line=candidate_start_line + 1,
        end_line=window_end_line,
    )
    next_anchor = _find_next_answer_anchor_in_range(
        answer_doc,
        start_line=candidate_start_line + 1,
        end_line=window_end_line,
    )
    boundaries = [
        boundary
        for boundary in [commentary_boundary, next_anchor]
        if boundary is not None and boundary > candidate_start_line
    ]
    if boundaries:
        candidate_end_line = min(boundaries) - 1
    elif not is_end_of_document:
        return {
            "decision": "need_more_answer_context",
            "block_kind": "unknown",
            "candidate": None,
            "consumed_range": None,
            "reason": "local anchor found but the answer unit boundary is not yet visible",
            "warnings": [],
        }
    else:
        candidate_end_line = window_end_line
    if candidate_end_line < candidate_start_line:
        return None
    raw_label_text = answer_doc.raw_text(candidate_start_line, candidate_start_line).splitlines()[0]
    raw_label, answer_excerpt = _split_local_answer_label_text(raw_label_text)
    analysis_excerpt = _first_visible_answer_excerpt(
        answer_doc=answer_doc,
        start_line=candidate_start_line + 1,
        end_line=candidate_end_line,
    )
    return {
        "decision": "candidate_ready",
        "block_kind": "matchable_answer_unit",
        "candidate": {
            "raw_label": raw_label,
            "answer_excerpt": answer_excerpt,
            "analysis_excerpt": analysis_excerpt,
            "source_range": {
                "start_line": candidate_start_line,
                "end_line": candidate_end_line,
            },
            "unit_confidence": 0.76,
            "boundary_confidence": 0.84,
        },
        "consumed_range": {
            "start_line": candidate_start_line,
            "end_line": candidate_end_line,
        },
        "reason": "local fallback sealed the answer unit at the next stable boundary",
        "warnings": [],
    }


def _find_answer_commentary_boundary_line(*, answer_doc, start_line: int, end_line: int) -> int | None:
    start_index = answer_doc.clamp_line(start_line)
    end_index = answer_doc.clamp_line(end_line)
    if end_index < start_index:
        return None
    for line in answer_doc.lines[start_index - 1 : end_index]:
        if _is_non_matchable_answer_text(_line_signal_text(line.text)):
            return line.line_no
    return None


def _candidate_needs_more_answer_context(
    *,
    answer_doc,
    candidate_end_line: int,
    window_end_line: int,
    is_end_of_document: bool,
) -> bool:
    if is_end_of_document:
        return False
    if candidate_end_line < window_end_line - 6:
        return False
    next_anchor = _find_next_answer_anchor_in_range(
        answer_doc,
        start_line=candidate_end_line + 1,
        end_line=window_end_line,
    )
    return next_anchor is None


def _resolve_answer_consumed_range(
    *,
    answer_doc,
    response: dict[str, Any],
    default_start_line: int,
    default_end_line: int,
) -> tuple[int, int]:
    consumed_payload = response.get("consumed_range")
    if isinstance(consumed_payload, dict):
        consumed_range = SourceRange.from_payload(consumed_payload)
        start_line = answer_doc.clamp_line(consumed_range.start_line)
        end_line = answer_doc.clamp_line(consumed_range.end_line)
        if end_line >= start_line:
            return start_line, end_line
    if isinstance(response.get("candidate"), dict):
        candidate_range = SourceRange.from_payload(dict(response["candidate"]).get("source_range"))
        start_line = answer_doc.clamp_line(candidate_range.start_line)
        end_line = answer_doc.clamp_line(candidate_range.end_line)
        if end_line >= start_line:
            return start_line, end_line
    start_line = answer_doc.clamp_line(default_start_line)
    end_line = answer_doc.clamp_line(default_end_line)
    return start_line, max(start_line, end_line)


def _find_next_answer_rescue_cursor(
    answer_doc,
    *,
    current_cursor: int,
    after_line: int,
    fallback_line: int,
) -> int:
    search_start_line = min(answer_doc.line_count, max(answer_doc.clamp_line(after_line), answer_doc.clamp_line(current_cursor) + 1))
    next_heading = _find_next_generic_answer_section_title(answer_doc, start_line=search_start_line)
    next_anchor = _find_next_answer_anchor_in_range(
        answer_doc,
        start_line=search_start_line,
        end_line=answer_doc.line_count,
    )
    viable_candidates = sorted(
        candidate for candidate in [next_heading, next_anchor] if candidate is not None and candidate > current_cursor
    )
    if viable_candidates:
        return viable_candidates[0]
    return min(answer_doc.line_count + 1, max(current_cursor + 1, fallback_line + 1))


def _find_next_generic_answer_section_title(answer_doc, *, start_line: int) -> int | None:
    start_index = answer_doc.clamp_line(start_line)
    for line in answer_doc.lines[start_index - 1 :]:
        if _is_generic_answer_section_title(_line_signal_text(line.text)):
            return line.line_no
    return None


def _find_next_answer_anchor_in_range(answer_doc, *, start_line: int, end_line: int) -> int | None:
    if end_line < start_line:
        return None
    start_index = answer_doc.clamp_line(start_line)
    end_index = answer_doc.clamp_line(end_line)
    for line in answer_doc.lines[start_index - 1 : end_index]:
        if _is_local_answer_anchor_line(line.text, heading_path=line.heading_path):
            return line.line_no
    return None


def _line_signal_text(text: str) -> str:
    bold_inner = _extract_bold_inner_text(text)
    if bold_inner:
        return bold_inner
    heading_match = HEADING_LINE_RE.match(str(text or "").strip())
    if heading_match is not None:
        return heading_match.group(1).strip()
    return str(text or "").strip()


def _split_local_answer_label_text(text: str) -> tuple[str, str]:
    leading_bold_match = LEADING_BOLD_RE.match(str(text or ""))
    if leading_bold_match is not None:
        return leading_bold_match.group(1).strip(), leading_bold_match.group(2).strip()
    signal = _line_signal_text(text)
    if not signal:
        return "", ""
    match = re.match(r"^\s*([^\s　]+)\s*[　 ]*(.*)\s*$", signal)
    if match is None:
        return signal, ""
    return match.group(1).strip(), match.group(2).strip()


def _first_visible_answer_excerpt(*, answer_doc, start_line: int, end_line: int) -> str:
    if end_line < start_line:
        return ""
    for line in answer_doc.lines[answer_doc.clamp_line(start_line) - 1 : answer_doc.clamp_line(end_line)]:
        text = str(line.text or "").strip()
        if not text or text.startswith("<!--") or text.startswith("!["):
            continue
        return text.replace("【解析】", "", 1).strip()
    return ""


def _normalize_signal_text(text: str) -> str:
    normalized = str(text or "").strip()
    normalized = normalized.strip("*#>：:[]()（）【】 ")
    return re.sub(r"\s+", "", normalized)


def _is_answer_group_title(text: str) -> bool:
    signal = _extract_bold_inner_text(text) or str(text or "").strip()
    if not signal:
        return False
    return bool(ANSWER_GROUP_TITLE_RE.fullmatch(signal))


def _heading_path_contains_guidance_terms(heading_path: list[str] | None) -> bool:
    if not heading_path:
        return False
    normalized_headings = [_normalize_signal_text(item) for item in heading_path if str(item or "").strip()]
    return any(term in heading for heading in normalized_headings for term in GUIDANCE_HEADING_TERMS)


def _is_guidance_step_anchor(*, text: str, heading_path: list[str] | None) -> bool:
    if not _heading_path_contains_guidance_terms(heading_path):
        return False
    signal = _extract_bold_inner_text(text) or str(text or "").strip()
    if not signal:
        return False
    return bool(BARE_NUMBER_LIST_LABEL_RE.fullmatch(signal))


def _looks_like_decimal_answer_data(text: str) -> bool:
    return bool(re.fullmatch(r"\d+\.\d+", str(text or "").strip()))


def _looks_like_answer_label(text: str, *, original_text: str) -> bool:
    signal = str(text or "").strip()
    leading_bold_match = LEADING_BOLD_RE.match(str(original_text or ""))
    candidates = [signal]
    if leading_bold_match is not None:
        candidates.insert(0, leading_bold_match.group(1).strip())

    if not any(candidates):
        return False

    for candidate in candidates:
        if not candidate or _looks_like_decimal_answer_data(candidate):
            continue
        if re.fullmatch(r"\d+\s*[.．、]?\s*[A-Z\u221a\u00d7]\s*(?:【[^】]{0,24}】)?", candidate):
            return True
        if re.fullmatch(r"\d+\s*[.．、]?\s*(?:参考答案|答案示例|答案|解析(?:第.*问)?)(?:.*)?", candidate):
            return True
        if re.fullmatch(r"\d+\s*[.．、]?\s*(?:\([^)]{0,24}\)|（[^）]{0,24}）)(?:.*)?", candidate):
            return True
        if re.fullmatch(r"\d+\s*[.．、]?\s*(?:【[^】]{0,24}】)(?:.*)?", candidate):
            return True
        if re.fullmatch(r"第[\d一二三四五六七八九十百零两]+(?:题|例题|变式题?)", candidate):
            return True
        if re.fullmatch(r"(?:例题|变式)\s*[\d一二三四五六七八九十百零两]+", candidate):
            return True
        if re.fullmatch(r"\d+\s*[.．、]?", candidate) and (BOLD_LINE_RE.match(original_text) or HEADING_LINE_RE.match(original_text)):
            return True
    return False


def _is_generic_answer_section_title(text: str) -> bool:
    normalized = _normalize_signal_text(text)
    if not normalized:
        return False
    if normalized in ANSWER_SECTION_TITLE_TERMS:
        return True
    if any(ch.isdigit() for ch in normalized):
        return False
    return len(normalized) <= 8 and normalized.endswith(("解析", "答案", "详解"))


def _is_non_matchable_answer_text(text: str) -> bool:
    normalized = _normalize_signal_text(text)
    if not normalized:
        return False
    if _is_answer_group_title(text):
        return True
    if any(term in normalized for term in NON_MATCHABLE_ANSWER_TERMS):
        return True
    if _is_generic_answer_section_title(normalized):
        return True
    if any(ch.isdigit() for ch in normalized):
        return False
    return len(normalized) <= 12 and normalized.endswith(NON_MATCHABLE_ANSWER_SUFFIXES)


def _is_local_answer_anchor_line(text: str, *, heading_path: list[str] | None = None) -> bool:
    signal = _line_signal_text(text)
    if (
        not signal
        or _is_non_matchable_answer_text(signal)
        or _is_generic_answer_section_title(signal)
        or _is_answer_group_title(text)
        or _is_guidance_step_anchor(text=text, heading_path=heading_path)
    ):
        return False
    if _looks_like_answer_label(signal, original_text=str(text or "")):
        return True
    if _looks_like_decimal_answer_data(signal):
        return False
    if HEADING_LINE_RE.match(str(text or "").strip()):
        return False
    return bool(LOCAL_ANSWER_START_RE.match(signal))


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
    should_stop: StopChecker,
) -> None:
    state = checkpoint.state
    window_size = config.answer_window_initial_lines + state.answer_window_expands * config.answer_window_expand_lines
    start_line, end_line = answer_doc.window_bounds(cursor=state.answer_cursor, size=window_size)
    try:
        raise_if_stop_requested(should_stop, location=f"before answer locate at line {state.answer_cursor}")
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
        response = _normalize_answer_locate_response(
            response=response,
            answer_doc=answer_doc,
            window_start_line=start_line,
            window_end_line=end_line,
            is_end_of_document=end_line >= answer_doc.line_count,
            record=record,
        )
        decision = str(response.get("decision", "")).strip()
        action = decision
        block_kind = str(response.get("block_kind", "unknown") or "unknown").strip() or "unknown"
        step_extra: dict[str, Any] = {"block_kind": block_kind}

        if decision == "candidate_ready":
            candidate = dict(response.get("candidate") or {})
            candidate_range = SourceRange.from_payload(candidate.get("source_range"))
            source_range = answer_doc.build_source_range(candidate_range.start_line, candidate_range.end_line)
            question_lane_key = _assign_question_lane_key(
                record=record,
                state=state,
                raw_label=str(candidate.get("raw_label", "")).strip(),
            )
            unit = AnswerUnit(
                answer_unit_id=f"answer_{state.next_answer_order_index:06d}",
                order_index=state.next_answer_order_index,
                question_lane_key=question_lane_key,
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
            state.active_question_lane_key = question_lane_key
            state.active_answer_status = "ready"
            state.question_window_expands = 0
            state.forward_scan_count = 0
            state.soft_failure_count = 0
            state.next_answer_order_index += 1
            _remember_answer_unit(record, unit)
            step_extra["question_lane_key"] = question_lane_key
            lane_info = _restore_question_cursor_for_active_lane(state=state, steps=steps, active=unit)
            if lane_info:
                step_extra.update(lane_info)
            action = "lock_active_answer_unit"
        elif decision == "skip_non_answer_block":
            consumed_start_line, consumed_end_line = _resolve_answer_consumed_range(
                answer_doc=answer_doc,
                response=response,
                default_start_line=state.answer_cursor,
                default_end_line=end_line,
            )
            state.answer_cursor = _find_next_answer_rescue_cursor(
                answer_doc,
                current_cursor=state.answer_cursor,
                after_line=consumed_end_line,
                fallback_line=end_line,
            )
            state.answer_window_expands = 0
            state.question_window_expands = 0
            state.forward_scan_count = 0
            state.soft_failure_count = 0
            state.active_answer_status = "idle"
            state.active_answer_unit_id = None
            state.active_question_lane_key = None
            checkpoint.active_answer_unit = None
            action = "skip_non_answer_block"
            _append_step(
                steps,
                kind="answer_locate",
                decision=decision,
                action=action,
                state=state,
                answer_window={"start_line": start_line, "end_line": end_line},
                question_window=None,
                extra={
                    "block_kind": block_kind,
                    "consumed_range": {
                        "start_line": consumed_start_line,
                        "end_line": consumed_end_line,
                    },
                    "reason": str(response.get("reason", "")).strip(),
                },
            )
            _persist_outputs(context=context, question_doc=question_doc, record=record, checkpoint=checkpoint, steps=steps)
            return
        elif decision in {"need_more_answer_context", "weak_boundary"}:
            if state.answer_window_expands >= config.answer_window_max_expands:
                _recover_after_answer_locate_failure(
                    context=context,
                    answer_doc=answer_doc,
                    question_doc=question_doc,
                    record=record,
                    checkpoint=checkpoint,
                    steps=steps,
                    start_line=start_line,
                    end_line=end_line,
                    decision=decision,
                    error_message="stage4 answer locator exhausted max expansions without a stable answer unit.",
                )
                return
            state.answer_window_expands += 1
            state.active_answer_status = decision
            action = "expand_answer_window"
        elif decision == "at_end":
            state.finished = True
            checkpoint.finished = True
            action = "finish_at_answer_end"
        else:
            raise RuntimeError(f"Unsupported answer locator decision: {decision}")
    except Stage4StopRequested:
        raise
    except Exception as exc:
        _recover_after_answer_locate_failure(
            context=context,
            answer_doc=answer_doc,
            question_doc=question_doc,
            record=record,
            checkpoint=checkpoint,
            steps=steps,
            start_line=start_line,
            end_line=end_line,
            decision=exc.__class__.__name__,
            error_message=str(exc)[:400],
        )
        return

    _append_step(
        steps,
        kind="answer_locate",
        decision=decision,
        action=action,
        state=state,
        answer_window={"start_line": start_line, "end_line": end_line},
        question_window=None,
        extra=step_extra,
    )
    _persist_outputs(context=context, question_doc=question_doc, record=record, checkpoint=checkpoint, steps=steps)


def _recover_after_answer_locate_failure(
    *,
    context: Stage4Context,
    answer_doc,
    question_doc,
    record: MatchRecord,
    checkpoint: MatchCheckpoint,
    steps: list[dict[str, Any]],
    start_line: int,
    end_line: int,
    decision: str,
    error_message: str,
) -> None:
    state = checkpoint.state
    message = str(error_message).strip() or "answer locate failed"
    _add_record_warning(record, f"stage4 answer locate skipped near line {state.answer_cursor}: {message}")
    state.answer_cursor = _find_next_answer_rescue_cursor(
        answer_doc,
        current_cursor=state.answer_cursor,
        after_line=end_line,
        fallback_line=end_line,
    )
    state.answer_window_expands = 0
    state.question_window_expands = 0
    state.forward_scan_count = 0
    state.soft_failure_count = 0
    state.active_answer_status = "idle"
    state.active_answer_unit_id = None
    state.active_question_lane_key = None
    checkpoint.active_answer_unit = None
    _append_step(
        steps,
        kind="answer_locate",
        decision=str(decision).strip() or "runtime_error_skipped",
        action="recover_after_answer_locate_failure",
        state=state,
        answer_window={"start_line": start_line, "end_line": end_line},
        question_window=None,
        extra={
            "error_message": message[:400],
            "recovery_cursor": state.answer_cursor,
        },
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
    should_stop: StopChecker,
) -> None:
    state = checkpoint.state
    active = checkpoint.active_answer_unit
    if active is None:
        return

    lane_info = _restore_question_cursor_for_active_lane(state=state, steps=steps, active=active)
    window_size = config.question_window_initial_lines + state.question_window_expands * config.question_window_expand_lines
    start_line, end_line = question_doc.window_bounds(cursor=state.question_cursor, size=window_size)
    logged_question_window = {"start_line": start_line, "end_line": end_line}
    step_extra = dict(lane_info or {})
    try:
        raise_if_stop_requested(should_stop, location=f"before question match for {active.answer_unit_id}")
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
        response = _normalize_match_response_to_window(
            response=response,
            window_start_line=start_line,
            window_end_line=end_line,
            record=record,
            context_label="question_match",
        )
        decision = str(response.get("decision", "")).strip()
        action = decision
        accepted_exact: MatchEntry | None = None
        rescue_result: dict[str, Any] | None = None

        if decision == "accept_exact":
            accepted_exact = _build_match_entry(
                state=state,
                active=active,
                question_doc=question_doc,
                figure_assets=figure_assets,
                response=response,
                status="exact",
            )
            _store_match(record, accepted_exact)
            _remove_pending(record, active.answer_unit_id)
            _remove_unresolved(record, active.answer_unit_id)
            state.next_pair_index += 1
            state.question_cursor = accepted_exact.question_source_range.end_line + 1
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
                    _remember_question_lane_cursor(state=state, lane_key=active.question_lane_key, line_no=state.question_cursor)
                    state.question_window_expands = 0
                    state.forward_scan_count += 1
                    action = "advance_question_cursor"
                else:
                    rescue_result = _try_label_window_rescue(
                        active=active,
                        question_doc=question_doc,
                        record=record,
                        state=state,
                        steps=steps,
                        model_client=model_client,
                        figure_assets=figure_assets,
                        reasoning_effort=reasoning_effort,
                        config=config,
                        allow_backward=True,
                        context_label="question_match_rescue",
                        should_stop=should_stop,
                    )
                    if rescue_result is not None:
                        decision = str(rescue_result["decision"])
                        logged_question_window = dict(rescue_result["question_window"])
                        step_extra.update(dict(rescue_result.get("step_extra", {}) or {}))
                        match_entry = rescue_result["match_entry"]
                        _store_match(record, match_entry)
                        _remove_pending(record, active.answer_unit_id)
                        _remove_unresolved(record, active.answer_unit_id)
                        state.question_cursor = match_entry.question_source_range.end_line + 1
                        if match_entry.status == "exact":
                            accepted_exact = match_entry
                            state.next_pair_index += 1
                            action = "accept_exact_via_label_rescue"
                        else:
                            action = "record_probable_via_label_rescue"
                        _advance_after_soft_terminal(answer_doc=answer_doc, checkpoint=checkpoint)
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
            probable_entry = _build_match_entry(
                state=state,
                active=active,
                question_doc=question_doc,
                figure_assets=figure_assets,
                response=response,
                status="probable",
            )
            _store_match(record, probable_entry)
            _remove_pending(record, active.answer_unit_id)
            _remove_unresolved(record, active.answer_unit_id)
            state.question_cursor = probable_entry.question_source_range.end_line + 1
            _advance_after_soft_terminal(answer_doc=answer_doc, checkpoint=checkpoint)
            action = "record_probable_and_advance"
        elif decision == "overshot_suspected":
            rescue_result = _try_label_window_rescue(
                active=active,
                question_doc=question_doc,
                record=record,
                state=state,
                steps=steps,
                model_client=model_client,
                figure_assets=figure_assets,
                reasoning_effort=reasoning_effort,
                config=config,
                allow_backward=True,
                context_label="question_match_rescue",
                should_stop=should_stop,
            )
            if rescue_result is not None:
                decision = str(rescue_result["decision"])
                logged_question_window = dict(rescue_result["question_window"])
                step_extra.update(dict(rescue_result.get("step_extra", {}) or {}))
                match_entry = rescue_result["match_entry"]
                _store_match(record, match_entry)
                _remove_pending(record, active.answer_unit_id)
                _remove_unresolved(record, active.answer_unit_id)
                state.question_cursor = match_entry.question_source_range.end_line + 1
                if match_entry.status == "exact":
                    accepted_exact = match_entry
                    state.next_pair_index += 1
                    action = "accept_exact_via_label_rescue"
                else:
                    action = "record_probable_via_label_rescue"
                _advance_after_soft_terminal(answer_doc=answer_doc, checkpoint=checkpoint)
            else:
                _move_active_answer_to_pending(
                    record=record,
                    checkpoint=checkpoint,
                    decision=decision,
                    reason=str(response.get("reason", "")).strip(),
                )
                _advance_after_soft_terminal(answer_doc=answer_doc, checkpoint=checkpoint)
                action = "mark_pending_and_advance"
        elif decision in {"ambiguous", "wrong_candidate_kind"}:
            rescue_result = _try_label_window_rescue(
                active=active,
                question_doc=question_doc,
                record=record,
                state=state,
                steps=steps,
                model_client=model_client,
                figure_assets=figure_assets,
                reasoning_effort=reasoning_effort,
                config=config,
                allow_backward=True,
                context_label="question_match_rescue",
                should_stop=should_stop,
            )
            if rescue_result is not None:
                decision = str(rescue_result["decision"])
                logged_question_window = dict(rescue_result["question_window"])
                step_extra.update(dict(rescue_result.get("step_extra", {}) or {}))
                match_entry = rescue_result["match_entry"]
                _store_match(record, match_entry)
                _remove_pending(record, active.answer_unit_id)
                _remove_unresolved(record, active.answer_unit_id)
                state.question_cursor = match_entry.question_source_range.end_line + 1
                if match_entry.status == "exact":
                    accepted_exact = match_entry
                    state.next_pair_index += 1
                    action = "accept_exact_via_label_rescue"
                else:
                    action = "record_probable_via_label_rescue"
                _advance_after_soft_terminal(answer_doc=answer_doc, checkpoint=checkpoint)
            else:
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
    except Stage4StopRequested:
        raise
    except Exception as exc:
        _skip_active_answer_on_runtime_error(
            context=context,
            answer_doc=answer_doc,
            question_doc=question_doc,
            record=record,
            checkpoint=checkpoint,
            steps=steps,
            start_line=start_line,
            end_line=end_line,
            error_message=str(exc)[:400],
        )
        return

    _append_step(
        steps,
        kind="question_match",
        decision=decision,
        action=action,
        state=state,
        answer_window={"start_line": active.source_range.start_line, "end_line": active.source_range.end_line},
        question_window=logged_question_window,
        extra=step_extra or None,
    )
    _persist_outputs(context=context, question_doc=question_doc, record=record, checkpoint=checkpoint, steps=steps)
    if accepted_exact is not None and record.pending:
        try:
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
                should_stop=should_stop,
            )
        except Stage4StopRequested:
            raise
        except Exception as exc:
            _record_pending_compensation_failure(
                context=context,
                question_doc=question_doc,
                record=record,
                checkpoint=checkpoint,
                steps=steps,
                action="compensation_runtime_error_skipped",
                error_message=str(exc)[:400],
                answer_window={"start_line": active.source_range.start_line, "end_line": active.source_range.end_line},
            )


def _advance_after_soft_terminal(*, answer_doc, checkpoint: MatchCheckpoint) -> None:
    state = checkpoint.state
    active = checkpoint.active_answer_unit
    if active is not None:
        _remember_question_lane_cursor(state=state, lane_key=active.question_lane_key, line_no=state.question_cursor)
    if active is not None:
        state.answer_cursor = active.source_range.end_line + 1
    state.answer_window_expands = 0
    state.question_window_expands = 0
    state.forward_scan_count = 0
    state.soft_failure_count = 0
    state.active_answer_status = "idle"
    state.active_answer_unit_id = None
    state.active_question_lane_key = None
    checkpoint.active_answer_unit = None


def _skip_active_answer_on_runtime_error(
    *,
    context: Stage4Context,
    answer_doc,
    question_doc,
    record: MatchRecord,
    checkpoint: MatchCheckpoint,
    steps: list[dict[str, Any]],
    start_line: int,
    end_line: int,
    error_message: str,
) -> None:
    active = checkpoint.active_answer_unit
    if active is None:
        return
    message = str(error_message).strip() or "question match failed"
    _add_record_warning(record, f"stage4 question match skipped for {active.answer_unit_id}: {message}")
    _add_unresolved(
        record,
        UnresolvedAnswer(
            answer_unit_id=active.answer_unit_id,
            order_index=active.order_index,
            decision="runtime_error_skipped",
            reason=message[:400],
        ),
    )
    _advance_after_soft_terminal(answer_doc=answer_doc, checkpoint=checkpoint)
    _append_step(
        steps,
        kind="question_match",
        decision="runtime_error_skipped",
        action="skip_active_answer_on_runtime_error",
        state=checkpoint.state,
        answer_window={"start_line": active.source_range.start_line, "end_line": active.source_range.end_line},
        question_window={"start_line": start_line, "end_line": end_line},
        extra={"error_message": message[:400]},
    )
    _persist_outputs(context=context, question_doc=question_doc, record=record, checkpoint=checkpoint, steps=steps)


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


def _assign_question_lane_key(*, record: MatchRecord, state: MatchState, raw_label: str) -> str:
    previous = record.answer_units[-1] if record.answer_units else None
    if previous is None:
        lane_key = f"lane_{state.next_question_lane_index:04d}"
        state.next_question_lane_index += 1
        return lane_key
    previous_lane_key = previous.question_lane_key or "lane_0001"
    if _should_start_new_question_lane(previous_label=previous.raw_label, current_label=raw_label):
        lane_key = f"lane_{state.next_question_lane_index:04d}"
        state.next_question_lane_index += 1
        return lane_key
    return previous_lane_key


def _should_start_new_question_lane(*, previous_label: str, current_label: str) -> bool:
    previous_number = _leading_label_number(previous_label)
    current_number = _leading_label_number(current_label)
    if previous_number is None or current_number is None:
        return False
    return current_number < previous_number


def _normalized_question_lane_key(lane_key: str | None) -> str:
    key = str(lane_key or "").strip()
    return key or "lane_0001"


def _restore_question_cursor_for_active_lane(
    *,
    state: MatchState,
    steps: list[dict[str, Any]],
    active: AnswerUnit,
) -> dict[str, Any] | None:
    lane_key = _normalized_question_lane_key(active.question_lane_key)
    current_cursor = max(1, int(state.question_cursor or 1))
    fallback_cursor = state.question_lane_cursors.get(lane_key)
    if fallback_cursor is None:
        initial_cursor = _initial_question_cursor(steps)
        fallback_cursor = current_cursor if current_cursor > initial_cursor else initial_cursor
        state.question_lane_cursors[lane_key] = fallback_cursor
    state.question_cursor = max(1, int(fallback_cursor))
    state.active_question_lane_key = lane_key
    if state.question_cursor == current_cursor:
        return None
    return {
        "question_cursor_rebased_from": current_cursor,
        "question_cursor_rebased_to": state.question_cursor,
        "question_cursor_rebase_reason": f"restored question cursor for {lane_key}",
    }


def _remember_question_lane_cursor(*, state: MatchState, lane_key: str, line_no: int) -> None:
    key = _normalized_question_lane_key(lane_key)
    state.question_lane_cursors[key] = max(1, int(line_no or 1))


def _build_match_entry(
    *,
    state: MatchState,
    active: AnswerUnit,
    question_doc,
    figure_assets,
    response: dict[str, Any],
    status: str,
) -> MatchEntry:
    matched_range_payload = SourceRange.from_payload(response.get("matched_range"))
    matched_range = question_doc.build_source_range(
        matched_range_payload.start_line,
        matched_range_payload.end_line,
    )
    question_text = question_doc.raw_text(matched_range.start_line, matched_range.end_line)
    pair_id = f"pair_{state.next_pair_index:06d}" if status == "exact" else f"probable_{active.answer_unit_id}"
    return MatchEntry(
        pair_id=pair_id,
        order_index=active.order_index,
        status=status,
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


def _try_label_window_rescue(
    *,
    active: AnswerUnit,
    question_doc,
    record: MatchRecord,
    state: MatchState,
    steps: list[dict[str, Any]],
    model_client: StructuredModelClient,
    figure_assets,
    reasoning_effort: str,
    config: Stage4Config,
    allow_backward: bool,
    context_label: str,
    should_stop: StopChecker,
) -> dict[str, Any] | None:
    candidates = _build_question_label_rescue_candidates(
        active=active,
        question_doc=question_doc,
        record=record,
        state=state,
        steps=steps,
        config=config,
        allow_backward=allow_backward,
    )
    if not candidates:
        return None

    best_probable: dict[str, Any] | None = None
    for candidate in candidates:
        start_line = int(candidate["start_line"])
        end_line = int(candidate["end_line"])
        raise_if_stop_requested(
            should_stop,
            location=f"before label rescue for {active.answer_unit_id} near line {candidate['anchor_line']}",
        )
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
                "label_rescue_mode": True,
                "label_rescue_anchor_line": candidate["anchor_line"],
            },
            reasoning_effort=reasoning_effort,
        )
        response = _normalize_match_response_to_window(
            response=response,
            window_start_line=start_line,
            window_end_line=end_line,
            record=record,
            context_label=context_label,
        )
        decision = str(response.get("decision", "")).strip()
        if decision == "accept_exact":
            return {
                "decision": "accept_exact",
                "match_entry": _build_match_entry(
                    state=state,
                    active=active,
                    question_doc=question_doc,
                    figure_assets=figure_assets,
                    response=response,
                    status="exact",
                ),
                "question_window": {"start_line": start_line, "end_line": end_line},
                "step_extra": {
                    "label_rescue_anchor_line": candidate["anchor_line"],
                    "label_rescue_candidate_count": len(candidates),
                },
            }
        if decision == "accept_probable":
            probable = {
                "decision": "accept_probable",
                "match_entry": _build_match_entry(
                    state=state,
                    active=active,
                    question_doc=question_doc,
                    figure_assets=figure_assets,
                    response=response,
                    status="probable",
                ),
                "question_window": {"start_line": start_line, "end_line": end_line},
                "step_extra": {
                    "label_rescue_anchor_line": candidate["anchor_line"],
                    "label_rescue_candidate_count": len(candidates),
                },
            }
            if best_probable is None:
                best_probable = probable
            else:
                current_confidence = float(probable["match_entry"].match.confidence)
                best_confidence = float(best_probable["match_entry"].match.confidence)
                if current_confidence > best_confidence:
                    best_probable = probable
    return best_probable


def _build_question_label_rescue_candidates(
    *,
    active: AnswerUnit,
    question_doc,
    record: MatchRecord,
    state: MatchState,
    steps: list[dict[str, Any]],
    config: Stage4Config,
    allow_backward: bool,
) -> list[dict[str, int]]:
    label_token = _normalize_answer_match_token(active.raw_label)
    if not label_token:
        return []

    lane_key = _normalized_question_lane_key(active.question_lane_key)
    lane_anchor = state.question_lane_cursors.get(lane_key, _initial_question_cursor(steps))
    current_cursor = max(1, int(state.question_cursor or 1))
    answer_heading_tokens = tokenize_for_overlap(" ".join(active.source_range.heading_path))
    occupied_ranges = [
        (match.question_source_range.start_line, match.question_source_range.end_line)
        for match in record.matches
        if match.status == "exact"
    ]
    candidates: list[tuple[int, float, int, dict[str, int]]] = []
    for anchor_line, anchor_token in _question_anchor_candidate_lines(question_doc):
        if anchor_token != label_token:
            continue
        if any(start_line <= anchor_line <= end_line for start_line, end_line in occupied_ranges):
            continue
        if not allow_backward and anchor_line + 2 < lane_anchor:
            continue
        start_line, end_line = _question_rescue_window_bounds(
            question_doc=question_doc,
            anchor_line=anchor_line,
            config=config,
        )
        direction_penalty = 0 if anchor_line >= lane_anchor else 5000
        question_heading_tokens = tokenize_for_overlap(" ".join(question_doc.lines[anchor_line - 1].heading_path))
        heading_overlap = 0.0
        if answer_heading_tokens and question_heading_tokens:
            heading_overlap = len(answer_heading_tokens & question_heading_tokens) / max(
                len(answer_heading_tokens),
                len(question_heading_tokens),
            )
        distance = abs(anchor_line - current_cursor)
        candidates.append(
            (
                direction_penalty,
                -heading_overlap,
                distance,
                {
                    "anchor_line": anchor_line,
                    "start_line": start_line,
                    "end_line": end_line,
                },
            )
        )
    candidates.sort(key=lambda item: (item[0], item[1], item[2], item[3]["anchor_line"]))
    return [item[3] for item in candidates[: config.question_label_rescue_max_candidates]]


def _normalize_answer_match_token(text: str) -> str:
    match = MATCH_LABEL_TOKEN_RE.search(str(text or ""))
    if match is None:
        return ""
    return re.sub(r"\s+", "", match.group(0)).lower()


def _question_anchor_candidate_lines(question_doc) -> list[tuple[int, str]]:
    rows: list[tuple[int, str]] = []
    for line in question_doc.lines:
        token = _normalize_question_anchor_label(line.text)
        if token:
            rows.append((line.line_no, token))
    return rows


def _normalize_question_anchor_label(text: str) -> str:
    signal = _extract_bold_inner_text(text) or str(text or "").strip()
    if not signal or not QUESTION_ANCHOR_START_RE.match(signal):
        return ""
    match = MATCH_LABEL_TOKEN_RE.match(signal)
    if match is None:
        return ""
    return re.sub(r"\s+", "", match.group(0)).lower()


def _question_rescue_window_bounds(
    *,
    question_doc,
    anchor_line: int,
    config: Stage4Config,
) -> tuple[int, int]:
    start_line = question_doc.clamp_line(anchor_line)
    hard_end = question_doc.clamp_line(start_line + config.question_label_rescue_window_lines - 1)
    next_anchor = _find_next_question_anchor_line(question_doc, start_line=start_line + 1, end_line=hard_end)
    end_line = next_anchor - 1 if next_anchor is not None else hard_end
    end_line = max(start_line, question_doc.clamp_line(end_line))
    return start_line, end_line


def _find_next_question_anchor_line(question_doc, *, start_line: int, end_line: int) -> int | None:
    if end_line < start_line:
        return None
    start_index = question_doc.clamp_line(start_line)
    end_index = question_doc.clamp_line(end_line)
    for line in question_doc.lines[start_index - 1 : end_index]:
        if _normalize_question_anchor_label(line.text):
            return line.line_no
    return None


def _answer_label_number_regressed(*, record: MatchRecord, active: AnswerUnit) -> bool:
    if active.order_index <= 1:
        return False
    previous = next(
        (item for item in reversed(record.answer_units) if item.order_index < active.order_index),
        None,
    )
    if previous is None:
        return False
    current_number = _leading_label_number(active.raw_label)
    previous_number = _leading_label_number(previous.raw_label)
    return (
        current_number is not None
        and previous_number is not None
        and current_number < previous_number
    )


def _leading_label_number(text: str) -> int | None:
    match = re.match(r"\s*(\d+)", str(text or ""))
    if match is None:
        return None
    return int(match.group(1))


def _add_record_warning(record: MatchRecord, message: str) -> None:
    warning = str(message).strip()
    if warning and warning not in record.warnings:
        record.warnings.append(warning)


def _normalize_match_response_to_window(
    *,
    response: dict[str, Any] | None,
    window_start_line: int,
    window_end_line: int,
    record: MatchRecord,
    context_label: str,
) -> dict[str, Any]:
    normalized = dict(response or {})
    decision = str(normalized.get("decision", "")).strip()
    if decision not in {"accept_exact", "accept_probable"}:
        return normalized

    matched_range_payload = normalized.get("matched_range")
    invalid_reason = ""
    suspicion_flag = "invalid_matched_range"

    if not isinstance(matched_range_payload, dict):
        invalid_reason = f"{context_label} returned {decision} without matched_range."
        suspicion_flag = "missing_matched_range"
    else:
        matched_range = SourceRange.from_payload(matched_range_payload)
        if matched_range.end_line < matched_range.start_line:
            invalid_reason = (
                f"{context_label} returned {decision} with reversed matched_range "
                f"[{matched_range.start_line}, {matched_range.end_line}]."
            )
            suspicion_flag = "reversed_matched_range"
        elif matched_range.start_line < window_start_line or matched_range.end_line > window_end_line:
            invalid_reason = (
                f"{context_label} returned {decision} range "
                f"[{matched_range.start_line}, {matched_range.end_line}] outside current "
                f"question window [{window_start_line}, {window_end_line}]."
            )
            suspicion_flag = "matched_range_out_of_window"

    if not invalid_reason:
        return normalized

    original_reason = str(normalized.get("reason", "")).strip()
    evidence = [str(item) for item in normalized.get("evidence", []) if str(item).strip()]
    evidence.append(f"window=[{window_start_line},{window_end_line}]")
    suspicion_flags = [str(item) for item in normalized.get("suspicion_flags", []) if str(item).strip()]
    if suspicion_flag not in suspicion_flags:
        suspicion_flags.append(suspicion_flag)

    _add_record_warning(record, invalid_reason)

    normalized.update(
        {
            "decision": "need_more_question_context",
            "matched_range": None,
            "candidate_kind": "unknown",
            "confidence": 0.0,
            "score_gap": 0.0,
            "reason": f"{invalid_reason} Original reason: {original_reason}" if original_reason else invalid_reason,
            "evidence": evidence,
            "suspicion_flags": suspicion_flags,
        }
    )
    return normalized


def _record_pending_compensation_failure(
    *,
    context: Stage4Context,
    question_doc,
    record: MatchRecord,
    checkpoint: MatchCheckpoint,
    steps: list[dict[str, Any]],
    action: str,
    error_message: str,
    answer_window: dict[str, int] | None,
) -> None:
    message = str(error_message).strip() or "pending compensation failed"
    _add_record_warning(record, f"stage4 pending compensation skipped: {message}")
    _append_step(
        steps,
        kind="pending_compensation",
        decision="runtime_error_skipped",
        action=action,
        state=checkpoint.state,
        answer_window=answer_window,
        question_window=None,
        extra={"error_message": message[:400]},
    )
    _persist_outputs(context=context, question_doc=question_doc, record=record, checkpoint=checkpoint, steps=steps)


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
    should_stop: StopChecker,
) -> None:
    while record.pending:
        raise_if_stop_requested(should_stop, location="pending compensation loop")
        changed = False
        pending_snapshot = sorted(list(record.pending), key=lambda item: item.order_index)
        for pending in pending_snapshot:
            raise_if_stop_requested(
                should_stop,
                location=f"before pending compensation for {pending.answer_unit_id}",
            )
            if not any(item.answer_unit_id == pending.answer_unit_id for item in record.pending):
                continue
            unit = _find_answer_unit(record, pending.answer_unit_id)
            if unit is None:
                _remove_pending(record, pending.answer_unit_id)
                changed = True
                break
            if newly_confirmed_exact is not None:
                pending_lane_key = _normalized_question_lane_key(unit.question_lane_key)
                exact_lane_key = _normalized_question_lane_key(newly_confirmed_exact.answer.question_lane_key)
                if pending_lane_key != exact_lane_key:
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
                unit=unit,
                final_pass=final_pass,
                should_stop=should_stop,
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
    unit: AnswerUnit | None,
    final_pass: bool,
    should_stop: StopChecker,
) -> bool:
    if unit is None:
        _remove_pending(record, pending.answer_unit_id)
        return True

    lane_key = _normalized_question_lane_key(unit.question_lane_key)
    compensation_window = _build_pending_compensation_window(
        record=record,
        pending=pending,
        unit=unit,
        question_doc=question_doc,
        steps=steps,
    )
    decision = ""
    action = "compensation_no_change"
    changed = False
    logged_question_window: dict[str, int] | None = None
    retry_reason = ""
    lane_cursor_line: int | None = None
    step_extra: dict[str, Any] = {
        "pending_answer_unit_id": unit.answer_unit_id,
        "question_lane_key": lane_key,
    }

    if compensation_window is not None:
        pending.left_anchor_order_index = compensation_window["left_anchor_order_index"]
        pending.right_anchor_order_index = compensation_window["right_anchor_order_index"]
        pending.last_window_start_line = compensation_window["start_line"]
        pending.last_window_end_line = compensation_window["end_line"]

        start_line = int(compensation_window["start_line"])
        end_line = int(compensation_window["end_line"])
        logged_question_window = {"start_line": start_line, "end_line": end_line}
        step_extra.update(
            {
                "left_anchor_order_index": compensation_window["left_anchor_order_index"],
                "right_anchor_order_index": compensation_window["right_anchor_order_index"],
                "compensation_window_mode": str(compensation_window.get("window_mode", "")),
            }
        )

        raise_if_stop_requested(
            should_stop,
            location=f"before pending compensation match for {unit.answer_unit_id}",
        )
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
                "question_lane_key": lane_key,
            },
            reasoning_effort=reasoning_effort,
        )
        response = _normalize_match_response_to_window(
            response=response,
            window_start_line=start_line,
            window_end_line=end_line,
            record=record,
            context_label="pending_compensation",
        )
        decision = str(response.get("decision", "")).strip()
        retry_reason = str(response.get("reason", "")).strip() or decision

        if decision == "accept_exact":
            match_entry = _build_match_entry(
                state=checkpoint.state,
                active=unit,
                question_doc=question_doc,
                figure_assets=figure_assets,
                response=response,
                status="exact",
            )
            _store_match(record, match_entry)
            _remove_pending(record, unit.answer_unit_id)
            _remove_unresolved(record, unit.answer_unit_id)
            checkpoint.state.next_pair_index += 1
            action = "compensation_accept_exact"
            changed = True
            lane_cursor_line = match_entry.question_source_range.end_line + 1
        elif decision == "accept_probable":
            match_entry = _build_match_entry(
                state=checkpoint.state,
                active=unit,
                question_doc=question_doc,
                figure_assets=figure_assets,
                response=response,
                status="probable",
            )
            _store_match(record, match_entry)
            _remove_pending(record, unit.answer_unit_id)
            _remove_unresolved(record, unit.answer_unit_id)
            action = "compensation_record_probable"
            changed = True
            lane_cursor_line = match_entry.question_source_range.end_line + 1

    if not changed:
        rescue_result = _try_label_window_rescue(
            active=unit,
            question_doc=question_doc,
            record=record,
            state=checkpoint.state,
            steps=steps,
            model_client=model_client,
            figure_assets=figure_assets,
            reasoning_effort=reasoning_effort,
            config=Stage4Config(),
            allow_backward=True,
            context_label="pending_compensation_rescue",
            should_stop=should_stop,
        )
        if rescue_result is not None:
            decision = str(rescue_result["decision"])
            logged_question_window = dict(rescue_result["question_window"])
            step_extra.update(dict(rescue_result.get("step_extra", {}) or {}))
            match_entry = rescue_result["match_entry"]
            _store_match(record, match_entry)
            _remove_pending(record, unit.answer_unit_id)
            _remove_unresolved(record, unit.answer_unit_id)
            if match_entry.status == "exact":
                checkpoint.state.next_pair_index += 1
                action = "compensation_accept_exact_via_label_rescue"
            else:
                action = "compensation_record_probable_via_label_rescue"
            changed = True
            lane_cursor_line = match_entry.question_source_range.end_line + 1

    if changed:
        _remember_question_lane_cursor(
            state=checkpoint.state,
            lane_key=unit.question_lane_key,
            line_no=lane_cursor_line or checkpoint.state.question_cursor,
        )
    elif final_pass:
        pending.retry_count += 1
        pending.last_retry_reason = retry_reason or decision or "pending compensation exhausted"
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
        action = "compensation_mark_unresolved" if logged_question_window is not None else "compensation_mark_unresolved_no_window"
        changed = True
    elif compensation_window is not None or logged_question_window is not None:
        pending.retry_count += 1
        pending.last_retry_reason = retry_reason or decision or "pending compensation deferred"

    if changed or compensation_window is not None or logged_question_window is not None:
        _append_step(
            steps,
            kind="pending_compensation",
            decision=decision or "no_decision",
            action=action,
            state=checkpoint.state,
            answer_window={"start_line": unit.source_range.start_line, "end_line": unit.source_range.end_line},
            question_window=logged_question_window,
            extra=step_extra,
        )
        _persist_outputs(context=context, question_doc=question_doc, record=record, checkpoint=checkpoint, steps=steps)
    return changed


def _build_pending_compensation_window(
    *,
    record: MatchRecord,
    pending: PendingAnswer,
    unit: AnswerUnit,
    question_doc,
    steps: list[dict[str, Any]],
) -> dict[str, int | None | str] | None:
    lane_key = _normalized_question_lane_key(unit.question_lane_key)
    exact_matches = _exact_matches_for_lane(record=record, lane_key=lane_key)
    left_exact = _neighbor_exact_match(exact_matches, order_index=pending.order_index, direction="left")
    right_exact = _neighbor_exact_match(exact_matches, order_index=pending.order_index, direction="right")
    initial_question_cursor = _initial_question_cursor(steps)
    lane_cursor = question_doc.clamp_line(
        max(
            initial_question_cursor,
            int(record.state.question_lane_cursors.get(lane_key, initial_question_cursor) or initial_question_cursor),
        )
    )
    if left_exact is None and right_exact is None and lane_cursor <= initial_question_cursor:
        return None

    start_line = left_exact.question_source_range.end_line + 1 if left_exact is not None else initial_question_cursor
    end_line = right_exact.question_source_range.start_line - 1 if right_exact is not None else lane_cursor
    start_line = question_doc.clamp_line(start_line)
    end_line = question_doc.clamp_line(end_line)
    if end_line < start_line:
        return None

    return {
        "start_line": start_line,
        "end_line": end_line,
        "left_anchor_order_index": left_exact.order_index if left_exact is not None else None,
        "right_anchor_order_index": right_exact.order_index if right_exact is not None else None,
        "window_mode": (
            "between_same_lane_exact_anchors"
            if left_exact is not None and right_exact is not None
            else "after_same_lane_left_exact"
            if left_exact is not None
            else "before_same_lane_right_exact"
            if right_exact is not None
            else "lane_cursor_replay"
        ),
    }


def _sorted_exact_matches(record: MatchRecord) -> list[MatchEntry]:
    return sorted(
        [match for match in record.matches if match.status == "exact"],
        key=lambda item: item.order_index,
    )


def _exact_matches_for_lane(*, record: MatchRecord, lane_key: str) -> list[MatchEntry]:
    normalized_lane_key = _normalized_question_lane_key(lane_key)
    return sorted(
        [
            match
            for match in record.matches
            if match.status == "exact"
            and _normalized_question_lane_key(match.answer.question_lane_key) == normalized_lane_key
        ],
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
    payload, changed = backfill_signature_defaults(payload)
    if changed:
        atomic_write_json(stage3_record_path, payload)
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
