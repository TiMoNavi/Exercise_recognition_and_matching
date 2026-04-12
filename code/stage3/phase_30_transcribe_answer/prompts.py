from __future__ import annotations

from pathlib import Path
from typing import Sequence


def _render_shared_context_lines(
    *,
    book_name: str,
    book_summary: str,
    recent_flow_summary: str,
    previous_page_name: str | None,
    previous_page_context: str,
    carryover_tail: str,
) -> list[str]:
    lines = [
        f"Book: {book_name}",
        f"Book summary: {book_summary or '(empty)'}",
        f"Recent answer flow summary: {recent_flow_summary or '(empty)'}",
        "",
        "Previous page continuity context:",
    ]
    if previous_page_name is None:
        lines.append("(empty)")
    else:
        lines.append(previous_page_name)
        lines.append(previous_page_context or "(empty)")
    lines.extend(
        [
            "",
            "Carryover tail from the previous page:",
            carryover_tail or "(empty)",
        ]
    )
    return lines


def render_prompt(
    *,
    book_name: str,
    book_summary: str,
    recent_flow_summary: str,
    previous_page_name: str | None,
    previous_page_context: str,
    carryover_tail: str,
    labeled_paths: Sequence[tuple[str, Path]],
) -> str:
    lines = [
        "You are transcribing answer-book pages into markdown with strict local state control.",
        "Only transcribe the current page window. Headings are managed locally.",
        "The current page image is authoritative for this step. The next page image is preview context only.",
        "The previous page transcript is local continuity context only; do not treat it as permission to skip reading the current page image.",
        "If the current page begins mid-sentence, continue from the first visible current-page text only.",
        "Do not output bare page filenames such as page_0091.png.",
        "Preserve formulas with LaTeX whenever the source is mathematical: use inline $...$ for short formulas and $$...$$ for standalone equations.",
        "Use LaTeX for fractions, roots, powers, subscripts, Greek letters, vectors, angles, and equation relations instead of plain-text approximations when feasible.",
        "",
    ]
    lines.extend(
        _render_shared_context_lines(
            book_name=book_name,
            book_summary=book_summary,
            recent_flow_summary=recent_flow_summary,
            previous_page_name=previous_page_name,
            previous_page_context=previous_page_context,
            carryover_tail=carryover_tail,
        )
    )
    lines.extend(["", "Attached images for this step:"])
    for idx, (label, page_path) in enumerate(labeled_paths, start=1):
        lines.append(f"{idx}. {label}: {page_path.name}")
    lines.extend(
        [
            "Return JSON only.",
            "If the page contains figures, emit figure anchors for the current page only.",
            "Each figure anchor must include: label, position_hint, size_hint, layout_hint, nearby_text, confidence.",
            "nearby_text should be a short quote-like snippet copied from the owner text on the current page when possible.",
            "Prefer text that can be searched directly in your markdown output after normalization. Do not summarize or paraphrase nearby_text unless no quote-like snippet is available.",
            "Use only these position_hint values: top_left, top_center, top_right, middle_left, middle_center, middle_right, bottom_left, bottom_center, bottom_right, full_width_top, full_width_middle, full_width_bottom.",
            "Use only these size_hint values: small, medium, large, full_width.",
            "Use only these layout_hint values: single_figure, diagram_with_caption, multi_panel, table_like, formula_block.",
            "Do not output free-text values such as top-right, 左栏上部, 小图, 中图, 随文插图.",
            "Do not return pixel bbox values. Prefer real figures/diagrams/charts, not formula blocks or table-only regions.",
        ]
    )
    return "\n".join(lines)


def render_transcription_prompt(
    *,
    book_name: str,
    book_summary: str,
    recent_flow_summary: str,
    previous_page_name: str | None,
    previous_page_context: str,
    carryover_tail: str,
    current_page_path: Path,
) -> str:
    lines = [
        "You are transcribing the current answer-book page into markdown with strict local state control.",
        "Only transcribe the current page image in this step.",
        "Do not infer or preview content from the next page here.",
        "The previous page transcript is continuity context only; the current page image is authoritative.",
        "If the current page begins mid-sentence, continue from the first visible current-page text only.",
        "Do not output bare page filenames such as page_0091.png.",
        "Do not emit figure anchors in this step.",
        "Preserve formulas with LaTeX whenever the source is mathematical: use inline $...$ for short formulas and $$...$$ for standalone equations.",
        "Use LaTeX for fractions, roots, powers, subscripts, Greek letters, vectors, angles, and equation relations instead of plain-text approximations when feasible.",
        "",
    ]
    lines.extend(
        _render_shared_context_lines(
            book_name=book_name,
            book_summary=book_summary,
            recent_flow_summary=recent_flow_summary,
            previous_page_name=previous_page_name,
            previous_page_context=previous_page_context,
            carryover_tail=carryover_tail,
        )
    )
    lines.extend(
        [
            "",
            "Attached image for this step:",
            f"1. current page: {current_page_path.name}",
            "",
            "Return JSON only.",
        ]
    )
    return "\n".join(lines)


def render_window_review_prompt(
    *,
    book_name: str,
    book_summary: str,
    recent_flow_summary: str,
    previous_page_name: str | None,
    current_page_markdown: str,
    carryover_tail: str,
    labeled_paths: Sequence[tuple[str, Path]],
) -> str:
    lines = [
        "You are reviewing an answer-book transcription window with strict local state control.",
        "The supplied markdown_increment is already the page body transcription for the current page.",
        "Do not rewrite, expand, or paraphrase the supplied markdown_increment.",
        "Use the attached current-page image and optional next-page preview only to verify the page boundary, finalize carryover_tail, and extract figure anchors for the current page.",
        "Do not emit figure anchors for the preview page.",
        "Do not output bare page filenames such as page_0091.png.",
        "",
        f"Book: {book_name}",
        f"Book summary: {book_summary or '(empty)'}",
        f"Recent answer flow summary: {recent_flow_summary or '(empty)'}",
        "",
        "Previous page name:",
        previous_page_name or "(empty)",
        "",
        "Current page markdown_increment:",
        current_page_markdown or "(empty)",
        "",
        "Proposed carryover tail from transcription pass:",
        carryover_tail or "(empty)",
        "",
        "Attached images for this step:",
    ]
    for idx, (label, page_path) in enumerate(labeled_paths, start=1):
        lines.append(f"{idx}. {label}: {page_path.name}")
    lines.extend(
        [
            "",
            "Return JSON only.",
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
