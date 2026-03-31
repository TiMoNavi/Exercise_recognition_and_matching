from __future__ import annotations

import json
from typing import Mapping, Sequence

from stage3.models import FigureAsset, OutlineSlot, PlacementDecision
from stage3.placement_review.service import build_local_placement_decisions, split_markdown_blocks

ANSWER_TITLE_SUFFIX = "\u7b54\u6848"
FAILED_FIGURE_NOTE_TEMPLATE = "> [\u63d2\u56fe\u88c1\u5207\u5931\u8d25\u5360\u4f4d\uff1a{alt_text}\uff0c\u539f\u56e0\uff1a{reason}]"


def render_question_markdown(
    *,
    document_title: str,
    outline_slots: Sequence[OutlineSlot],
    slot_chunks: dict[str, list[dict[str, object]]],
    figure_lookup: dict[str, FigureAsset],
    placement_lookup: dict[str, dict[str, PlacementDecision]],
) -> str:
    lines = [f"# {document_title}", ""]
    for slot in outline_slots:
        lines.append(f"{'#' * slot.heading_level} {slot.title}")
        lines.append("")
        lines.append(
            _json_comment(
                {
                    "outline_id": slot.outline_id,
                    "refs": slot.refs,
                    "active_ref": slot.active_ref,
                    "start_page_no": slot.start_page_no,
                }
            )
        )
        lines.append("")
        for chunk in slot_chunks.get(slot.outline_id, []):
            lines.append(
                _json_comment(
                    {
                        "page_name": chunk.get("page_name"),
                        "page_no": chunk.get("page_no"),
                        "outline_id": chunk.get("outline_id"),
                    }
                )
            )
            lines.extend(
                _render_chunk_with_figures(
                    chunk=chunk,
                    figure_lookup=figure_lookup,
                    placement_lookup=placement_lookup,
                    include_outline_id=True,
                )
            )
        if lines[-1] != "":
            lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def render_answer_markdown(
    *,
    document_title: str,
    chunks: Sequence[dict[str, object]],
    figure_lookup: dict[str, FigureAsset],
    placement_lookup: dict[str, dict[str, PlacementDecision]],
) -> str:
    lines = [f"# {document_title} {ANSWER_TITLE_SUFFIX}", ""]
    for chunk in chunks:
        lines.append(
            _json_comment(
                {
                    "page_name": chunk.get("page_name"),
                    "page_no": chunk.get("page_no"),
                }
            )
        )
        lines.extend(
            _render_chunk_with_figures(
                chunk=chunk,
                figure_lookup=figure_lookup,
                placement_lookup=placement_lookup,
                include_outline_id=False,
            )
        )
    return "\n".join(lines).rstrip() + "\n"


def _render_chunk_with_figures(
    *,
    chunk: Mapping[str, object],
    figure_lookup: dict[str, FigureAsset],
    placement_lookup: dict[str, dict[str, PlacementDecision]],
    include_outline_id: bool,
) -> list[str]:
    markdown = str(chunk.get("markdown", "")).rstrip()
    page_name = str(chunk.get("page_name", "")).strip()
    page_no = int(chunk.get("page_no", 0) or 0)
    outline_id = str(chunk.get("outline_id", "")).strip() or None if include_outline_id else None
    figure_ids = [
        str(figure_id).strip()
        for figure_id in chunk.get("figure_ids", [])
        if str(figure_id).strip()
    ]
    figures = [figure_lookup[figure_id] for figure_id in figure_ids if figure_id in figure_lookup]
    if not figures:
        return [markdown, ""]

    decisions = _resolve_chunk_decisions(
        page_name=page_name,
        page_no=page_no,
        outline_id=outline_id,
        markdown=markdown,
        figures=figures,
        placement_lookup=placement_lookup.get(page_name, {}),
    )
    blocks = split_markdown_blocks(markdown)
    block_figures: dict[int, list[tuple[FigureAsset, PlacementDecision]]] = {}
    tail_figures: list[tuple[FigureAsset, PlacementDecision]] = []
    for figure in figures:
        decision = decisions.get(figure.figure_id)
        if decision is None:
            tail_figures.append((figure, _append_after_chunk_decision(figure, page_name, page_no, outline_id)))
            continue
        if (
            decision.placement_mode in {"llm_verified", "nearby_fallback"}
            and decision.target_block_index is not None
            and 0 <= decision.target_block_index < len(blocks)
        ):
            block_figures.setdefault(decision.target_block_index, []).append((figure, decision))
            continue
        tail_figures.append((figure, decision))

    lines: list[str] = []
    if not blocks:
        if markdown:
            lines.append(markdown)
            lines.append("")
    for block in blocks:
        lines.append(block.text.rstrip())
        lines.append("")
        for figure, decision in block_figures.get(block.block_index, []):
            lines.extend(_render_figure_block(figure, decision))
    for figure, decision in tail_figures:
        lines.extend(_render_figure_block(figure, decision))
    if not lines or lines[-1] != "":
        lines.append("")
    return lines


def _resolve_chunk_decisions(
    *,
    page_name: str,
    page_no: int,
    outline_id: str | None,
    markdown: str,
    figures: Sequence[FigureAsset],
    placement_lookup: Mapping[str, PlacementDecision],
) -> dict[str, PlacementDecision]:
    decisions = build_local_placement_decisions(
        page_name=page_name,
        page_no=page_no,
        outline_id=outline_id,
        figures=figures,
        markdown=markdown,
    )
    for figure_id, raw_decision in placement_lookup.items():
        normalized = _normalize_decision(raw_decision)
        if normalized is None:
            continue
        decisions[figure_id] = normalized
    return decisions


def _normalize_decision(value: object) -> PlacementDecision | None:
    if isinstance(value, PlacementDecision):
        return value
    return PlacementDecision.from_payload(value)


def _append_after_chunk_decision(
    figure: FigureAsset,
    page_name: str,
    page_no: int,
    outline_id: str | None,
) -> PlacementDecision:
    return PlacementDecision(
        figure_id=figure.figure_id,
        page_name=page_name,
        page_no=page_no,
        outline_id=outline_id,
        target_block_index=None,
        placement_mode="append_after_chunk",
        confidence=0.0,
        reason="missing placement decision",
        matched_excerpt="",
    )


def _render_figure_block(figure: FigureAsset, decision: PlacementDecision) -> list[str]:
    lines = [
        _json_comment(
            {
                "figure_id": figure.figure_id,
                "doc_kind": figure.doc_kind,
                "source_page_name": figure.source_page_name,
                "source_page_no": figure.source_page_no,
                "outline_id": figure.outline_id,
                "position_hint": figure.position_hint,
                "label": figure.label,
                "relative_path": figure.relative_path,
                "asset_kind": figure.asset_kind,
                "bbox_px": figure.bbox_px,
                "crop_confidence": figure.crop_confidence,
                "crop_strategy": figure.crop_strategy,
                "fallback_reason": figure.fallback_reason,
                "anchor_payload": figure.anchor_payload,
                "placement_mode": decision.placement_mode,
                "placement_match_excerpt": decision.matched_excerpt,
                "placement_confidence": decision.confidence,
                "placement_reason": decision.reason,
                "placement_target_block_index": decision.target_block_index,
                "placement_target_span_index": decision.target_block_index,
            }
        )
    ]
    alt_text = figure.label or figure.figure_id
    if figure.asset_kind == "page_placeholder":
        reason = figure.fallback_reason or decision.reason or "unknown"
        lines.append(FAILED_FIGURE_NOTE_TEMPLATE.format(alt_text=alt_text, reason=reason))
        lines.append("")
        return lines
    if figure.relative_path:
        lines.append(f"![{alt_text}]({figure.relative_path})")
    lines.append("")
    return lines


def _json_comment(payload: dict[str, object]) -> str:
    return f"<!-- {json.dumps(payload, ensure_ascii=False)} -->"
