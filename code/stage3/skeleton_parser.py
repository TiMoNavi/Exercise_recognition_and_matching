from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from .models import OutlineSlot, ParsedSkeleton

HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
COMMENT_RE = re.compile(r"^<!--\s*(\{.*\})\s*-->$")


def parse_skeleton_markdown(path: Path, *, fallback_title: str) -> ParsedSkeleton:
    text = path.read_text(encoding="utf-8")
    lines = text.splitlines()
    document_title = fallback_title
    slots: list[OutlineSlot] = []
    index = 0

    while index < len(lines):
        raw_line = lines[index].rstrip()
        heading_match = HEADING_RE.match(raw_line)
        if heading_match is None:
            index += 1
            continue

        heading_level = len(heading_match.group(1))
        title = heading_match.group(2).strip()
        if heading_level == 1 and title:
            document_title = title

        comment_index = index + 1
        while comment_index < len(lines) and not lines[comment_index].strip():
            comment_index += 1

        if comment_index < len(lines):
            comment_match = COMMENT_RE.match(lines[comment_index].strip())
            if comment_match is not None:
                metadata = _parse_comment_json(comment_match.group(1), path=path, title=title)
                outline_id = str(metadata.get("outline_id", "")).strip()
                if not outline_id:
                    raise ValueError(f"Skeleton heading '{title}' in {path} is missing outline_id.")
                refs = _normalize_ref_map(metadata.get("refs", {}))
                active_ref = _normalize_ref_map(metadata.get("active_ref", {}))
                slots.append(
                    OutlineSlot(
                        outline_id=outline_id,
                        title=title,
                        heading_level=heading_level,
                        refs=refs,
                        active_ref=active_ref,
                        start_page_no=_select_start_page_no(title=title, refs=refs, active_ref=active_ref, path=path),
                    )
                )
                index = comment_index + 1
                continue

        index += 1

    if not slots:
        raise ValueError(f"No outline slots with metadata were found in {path}.")

    _enrich_outline_tree(slots)
    transcription_slots = [slot for slot in slots if not slot.has_children]
    if not transcription_slots:
        raise ValueError(f"No transcription slots could be derived from {path}.")
    return ParsedSkeleton(
        document_title=document_title,
        slots=slots,
        transcription_slots=transcription_slots,
    )


def _parse_comment_json(raw_json: str, *, path: Path, title: str) -> dict[str, Any]:
    try:
        payload = json.loads(raw_json)
    except ValueError as exc:
        raise ValueError(f"Invalid JSON comment under heading '{title}' in {path}: {exc}") from exc
    if not isinstance(payload, dict):
        raise ValueError(f"Skeleton comment under heading '{title}' in {path} must decode to an object.")
    return payload


def _normalize_ref_map(value: object) -> dict[str, int]:
    if not isinstance(value, dict):
        return {}
    refs: dict[str, int] = {}
    for key, raw_number in value.items():
        try:
            refs[str(key)] = int(raw_number)
        except (TypeError, ValueError):
            continue
    return refs


def _select_start_page_no(*, title: str, refs: dict[str, int], active_ref: dict[str, int], path: Path) -> int | None:
    if "讲解部分" in refs:
        return refs["讲解部分"]
    if active_ref:
        return min(active_ref.values())
    if refs:
        return min(refs.values())
    return None


def _enrich_outline_tree(slots: list[OutlineSlot]) -> None:
    stack: list[OutlineSlot] = []
    child_counts: dict[str, int] = {}

    for slot in slots:
        while stack and stack[-1].heading_level >= slot.heading_level:
            stack.pop()

        parent = stack[-1] if stack else None
        slot.parent_outline_id = parent.outline_id if parent is not None else None
        slot.ancestor_outline_ids = [item.outline_id for item in stack]
        slot.breadcrumb_titles = [item.title for item in stack] + [slot.title]
        slot.breadcrumb_text = " / ".join(slot.breadcrumb_titles)
        slot.breadcrumb_heading_lines = [f"{'#' * item.heading_level} {item.title}" for item in stack]
        slot.breadcrumb_heading_lines.append(f"{'#' * slot.heading_level} {slot.title}")
        if parent is not None:
            child_counts[parent.outline_id] = child_counts.get(parent.outline_id, 0) + 1
        stack.append(slot)

    for slot in slots:
        slot.has_children = child_counts.get(slot.outline_id, 0) > 0
