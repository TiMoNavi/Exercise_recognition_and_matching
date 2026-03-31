from __future__ import annotations

from typing import Sequence


def render_prompt(
    *,
    doc_kind: str,
    page_name: str,
    page_no: int,
    page_image_label: str,
    block_payloads: Sequence[dict[str, object]],
    figure_payloads: Sequence[dict[str, object]],
) -> str:
    doc_label = "question" if doc_kind == "question" else "answer"
    lines = [
        "You are reviewing where cropped figures should be inserted into already-transcribed markdown text spans for one page.",
        "Only reason about the current page. Never assign a figure to another page.",
        "The page image is the sole authority for visual order, distance, and which text is actually adjacent to which figure.",
        "Each cropped figure image is attached separately and matches one figure entry below.",
        "nearby_text should usually be a directly searchable quote-like text anchor from the owner text on this page, not a summary.",
        "Prefer spans where nearby_text matches exactly or nearly exactly after normalization.",
        "Do not assign a figure to an earlier question just because the same words also appear there.",
        "If the figure sits between two questions, prefer the question it visually belongs to on the page, even if an earlier question also has a partial nearby_text match.",
        "If you are not confident about the association, return append_after_chunk for that figure.",
        "Return JSON only.",
        "",
        f"Document kind: {doc_label}",
        f"Page: {page_name} (page_no={page_no})",
        f"Attached image 1 is the full page image: {page_image_label}",
        "",
        "Markdown text spans in reading order:",
    ]
    for block in block_payloads:
        lines.append(
            f"- block_index={block['block_index']}; summary={block['summary']}; text={block['text']}"
        )
    lines.extend(["", "Figures to review in reading order:"])
    for figure in figure_payloads:
        lines.append(
            (
                f"- figure_id={figure['figure_id']}; attached_image_index={figure['attached_image_index']}; "
                f"label={figure['label']}; position_hint={figure['position_hint']}; nearby_text={figure['nearby_text']}; "
                f"candidate_blocks={figure['candidate_blocks']}"
            )
        )
    lines.extend(
        [
            "",
            "For every listed figure, return exactly one placement row.",
            "placement_mode=llm_verified requires a valid target_block_index for the current page.",
            "placement_mode=append_after_chunk requires target_block_index=null.",
            "matched_excerpt should quote or paraphrase the block fragment that best justifies the decision.",
        ]
    )
    return "\n".join(lines)
