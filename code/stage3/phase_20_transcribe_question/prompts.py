from __future__ import annotations

from pathlib import Path
from typing import Sequence

from stage3.models import OutlineSlot


def render_transcription_prompt(
    *,
    book_name: str,
    book_summary: str,
    recent_topic_summary: str,
    previous_page_name: str | None,
    previous_page_markdown: str,
    previous_page_outline_path: str | None,
    active_outline: OutlineSlot,
    carryover_tail: str,
    current_page_path: Path,
) -> str:
    lines = [
        "You are transcribing one exercise-book page into markdown with strict local state control.",
        "Only transcribe the current page image for this step.",
        "Do not invent new top-level or peer outline headings.",
        "Headings are managed locally; return only body markdown for the current page.",
        "Use the active outline only as semantic context for continuity.",
        "The current page image is authoritative for this step.",
        "The previous page transcript is local continuity context only; do not treat it as permission to skip reading the current page image.",
        "Preserve formulas with LaTeX whenever the source is mathematical: use inline $...$ for short formulas and $$...$$ for standalone equations.",
        "Use LaTeX for fractions, roots, powers, subscripts, Greek letters, vectors, angles, and equation relations instead of plain-text approximations when feasible.",
        "Do not decide outline switching here.",
        "Do not emit figure anchors here.",
        "",
        f"Book: {book_name}",
        f"Book summary: {book_summary or '(empty)'}",
        f"Recent topic summary: {recent_topic_summary or '(empty)'}",
        f"Active transcription slot id: [{active_outline.outline_id}]",
        "Active outline path:",
    ]
    lines.extend(_render_breadcrumb_block(active_outline))
    lines.extend(["", "Previous page transcript:"])
    if previous_page_name is None:
        lines.append("(empty)")
    else:
        if previous_page_outline_path:
            lines.append(f"{previous_page_name} under {previous_page_outline_path}")
        else:
            lines.append(previous_page_name)
        lines.append(previous_page_markdown or "(empty)")

    lines.extend(
        [
            "",
            "Attached images for this step:",
            f"1. current: {current_page_path.name}",
            "",
            "Carryover tail from the previous page:",
            carryover_tail or "(empty)",
            "",
            "Return JSON only.",
            "Return only these fields: markdown_increment, carryover_tail, warnings.",
            "markdown_increment must be the current page body markdown only.",
            "carryover_tail should preserve the trailing local continuity text needed for the next page.",
        ]
    )
    return "\n".join(lines)


def render_structure_review_prompt(
    *,
    book_name: str,
    book_summary: str,
    recent_topic_summary: str,
    active_outline: OutlineSlot,
    next_outline: OutlineSlot | None,
    previous_page_name: str | None,
    previous_page_outline_path: str | None,
    transcription_markdown: str,
    labeled_paths: Sequence[tuple[str, Path]],
) -> str:
    lines = [
        "You are reviewing one already-transcribed exercise-book page for local structure control.",
        "Do not rewrite or expand the supplied markdown_increment.",
        "Use the current page image as the primary evidence.",
        "Use the next page image only as preview context when deciding whether the current page has already entered the next outline.",
        "Emit figure anchors for the current page only.",
        "Preserve the supplied markdown_increment as the single source of body text; nearby_text should align with that markdown when possible.",
        "",
        f"Book: {book_name}",
        f"Book summary: {book_summary or '(empty)'}",
        f"Recent topic summary: {recent_topic_summary or '(empty)'}",
        f"Active transcription slot id: [{active_outline.outline_id}]",
        "Active outline path:",
    ]
    lines.extend(_render_breadcrumb_block(active_outline))
    if next_outline is None:
        lines.extend(
            [
                "Next outline path: none",
                "There is no next outline for this step, so advance_outline must be false.",
            ]
        )
    else:
        lines.extend(
            [
                f"Next transcription slot id: [{next_outline.outline_id}]",
                "Next outline path:",
            ]
        )
        lines.extend(_render_breadcrumb_block(next_outline))
        lines.extend(
            [
                "If the current page itself has clearly entered the next outline, set advance_outline=true.",
                "advance_outline=true means the current page should be filed under the next outline immediately, not starting from the following page.",
                "If the current page still belongs to the active outline, keep advance_outline=false even if the next page may begin the next outline.",
                "Use semantic cues from the page body, local section flow, and the next-page preview; do not mechanically scan for a single repeated heading string.",
            ]
        )
    lines.extend(["", "Previous page context:"])
    if previous_page_name is None:
        lines.append("(empty)")
    else:
        if previous_page_outline_path:
            lines.append(f"{previous_page_name} under {previous_page_outline_path}")
        else:
            lines.append(previous_page_name)

    lines.extend(
        [
            "",
            "Current page markdown_increment:",
            transcription_markdown or "(empty)",
            "",
            "Attached images for this step:",
        ]
    )
    for idx, (label, page_path) in enumerate(labeled_paths, start=1):
        lines.append(f"{idx}. {label}: {page_path.name}")
    lines.extend(
        [
            "",
            "Return JSON only.",
            "Return only these fields: advance_outline, figure_anchors, warnings.",
            "If the page contains figures, emit figure anchors for the current page only.",
            "Each figure anchor must include: label, position_hint, size_hint, layout_hint, nearby_text, confidence.",
            "nearby_text should be a short quote-like snippet copied from the owner text on the current page when possible.",
            "Prefer text that can be searched directly in the supplied markdown_increment after normalization. Do not summarize or paraphrase nearby_text unless no quote-like snippet is available.",
            "Use only these position_hint values: top_left, top_center, top_right, middle_left, middle_center, middle_right, bottom_left, bottom_center, bottom_right, full_width_top, full_width_middle, full_width_bottom.",
            "Use only these size_hint values: small, medium, large, full_width.",
            "Use only these layout_hint values: single_figure, diagram_with_caption, multi_panel, table_like, formula_block.",
            "Do not output free-text values such as top-right, 宸︽爮涓婇儴, 灏忓浘, 涓浘, 闅忔枃鎻掑浘.",
            "Do not return pixel bbox values. Prefer real figures/diagrams/charts, not formula blocks or table-only regions.",
        ]
    )
    return "\n".join(lines)


def _render_breadcrumb_block(slot: OutlineSlot) -> list[str]:
    if slot.breadcrumb_heading_lines:
        return list(slot.breadcrumb_heading_lines)
    return [f"{'#' * slot.heading_level} {slot.title}"]
