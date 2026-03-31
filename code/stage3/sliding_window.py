from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping, Sequence


def build_window_image_paths(page_paths: Sequence[str | Path], page_index: int) -> list[tuple[str, Path]]:
    labeled_paths: list[tuple[str, Path]] = []
    labeled_paths.append(("current", Path(page_paths[page_index])))
    if page_index + 1 < len(page_paths):
        labeled_paths.append(("next", Path(page_paths[page_index + 1])))
    return labeled_paths


def build_previous_page_context(
    *,
    page_paths: Sequence[str | Path],
    page_index: int,
    chunks: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    if page_index <= 0:
        return {
            "previous_page_name": None,
            "previous_page_markdown": "",
            "previous_page_outline_id": None,
        }

    previous_page_name = Path(page_paths[page_index - 1]).name
    for chunk in chunks:
        if str(chunk.get("page_name", "")).strip() != previous_page_name:
            continue
        previous_page_outline_id = str(chunk.get("outline_id", "")).strip() or None
        return {
            "previous_page_name": previous_page_name,
            "previous_page_markdown": str(chunk.get("markdown", "")).rstrip(),
            "previous_page_outline_id": previous_page_outline_id,
        }

    return {
        "previous_page_name": previous_page_name,
        "previous_page_markdown": "",
        "previous_page_outline_id": None,
    }


def measure_text_context_chars(*values: object) -> int:
    total = 0
    for value in values:
        text = str(value or "")
        if text:
            total += len(text)
    return total
