from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Sequence

from GPT.client import StructuredModelClient
from stage1.json_io import write_json
from stage2.models import Stage2Context, Stage2RunRecord
from stage2.phase_40_review_tree.prompts import render_label_entries_prompt
from stage2.phase_40_review_tree.schemas import LABEL_CATALOGUE_ENTRIES_SCHEMA
from stage2.record import finish_phase, start_phase

MAX_LINES_PER_CHUNK = 80
HISTORY_CONTEXT_SIZE = 8
SOURCE_MARKER_RE = re.compile(r"<!--\s*source:\s*(.+?)\s*-->")
REF_TOKEN_RE = re.compile(r"(P\d+|T\d+|大考\d+|大招\d+|\d{1,4})\s*$")
PLACEHOLDER_VALUE_RE = re.compile(r"x|X|\d+|[一二三四五六七八九十百千万零两]+")


@dataclass(slots=True)
class ChunkLine:
    order_in_source: int
    raw_text: str


@dataclass(slots=True)
class CatalogueChunk:
    source_page: str
    chunk_index: int
    lines: list[ChunkLine]


def run(
    context: Stage2Context,
    record: Stage2RunRecord,
    *,
    model_client: StructuredModelClient,
    merged_path: Path,
    rules_payload: dict[str, Any],
) -> dict[str, Any]:
    phase_name = "phase_40_label_catalogue_entries"
    start_phase(record, phase_name, "labeling catalogue entries")

    merged_text = merged_path.read_text(encoding="utf-8")
    chunks = split_merged_markdown_into_chunks(merged_text)
    total_chunks = len(chunks)
    all_entries: list[dict[str, Any]] = []
    warnings: list[str] = []

    for chunk in chunks:
        prompt_text = render_label_entries_prompt(
            book_name=context.book_name,
            level_patterns=rules_payload.get("level_patterns", []),
            page_ref_rules=rules_payload.get("page_ref_rules", []),
            source_page=chunk.source_page,
            chunk_index=chunk.chunk_index,
            total_chunks=total_chunks,
            lines=[{"order_in_source": line.order_in_source, "raw_text": line.raw_text} for line in chunk.lines],
            previous_entries=all_entries[-HISTORY_CONTEXT_SIZE:],
        )
        parsed = model_client.create_structured(
            task_name="stage2_label_catalogue_entries",
            prompt_text=prompt_text,
            schema_name="stage2_label_catalogue_entries",
            schema=LABEL_CATALOGUE_ENTRIES_SCHEMA,
            metadata={
                "book_name": context.book_name,
                "source_page": chunk.source_page,
                "chunk_index": chunk.chunk_index,
                "total_chunks": total_chunks,
                "line_count": len(chunk.lines),
            },
        )
        chunk_entries, chunk_warnings = _normalize_chunk_entries(
            parsed.get("entries", []),
            chunk=chunk,
            level_patterns=rules_payload.get("level_patterns", []),
            prior_entries=all_entries,
        )
        _extend_unique(warnings, _normalize_warning_list(parsed.get("warnings", [])))
        _extend_unique(warnings, chunk_warnings)
        for entry in chunk_entries:
            _extend_unique(warnings, entry.get("warnings", []))
        all_entries.extend(chunk_entries)

    for warning in warnings:
        if warning not in record.warnings:
            record.warnings.append(warning)

    entries_payload = {
        "document_title": context.book_name,
        "source_markdown": str(merged_path),
        "level_patterns": rules_payload.get("level_patterns", []),
        "entries": all_entries,
        "warnings": warnings,
    }
    entries_path = context.output_dir / "question_dictionary_entries.json"
    write_json(entries_path, entries_payload)

    finish_phase(
        record,
        phase_name,
        status="completed",
        message="labeled catalogue entries",
        details={
            "entries_path": str(entries_path),
            "chunk_count": total_chunks,
            "entry_count": len(all_entries),
            "warning_count": len(warnings),
        },
    )
    return entries_payload


def split_merged_markdown_into_chunks(merged_text: str) -> list[CatalogueChunk]:
    blocks: list[tuple[str, list[ChunkLine]]] = []
    current_source = "merged_raw_dictionary.md"
    current_lines: list[ChunkLine] = []
    current_order = 0

    for raw_line in merged_text.splitlines():
        stripped = raw_line.strip()
        marker = SOURCE_MARKER_RE.fullmatch(stripped)
        if marker is not None:
            if current_lines or not blocks:
                blocks.append((current_source, current_lines))
            current_source = marker.group(1).strip() or current_source
            current_lines = []
            current_order = 0
            continue
        if not stripped or stripped.startswith("<!--"):
            continue
        current_order += 1
        current_lines.append(ChunkLine(order_in_source=current_order, raw_text=stripped))

    if current_lines or not blocks:
        blocks.append((current_source, current_lines))

    chunks: list[CatalogueChunk] = []
    for source_page, lines in blocks:
        if not lines:
            continue
        chunk_index = 1
        for start in range(0, len(lines), MAX_LINES_PER_CHUNK):
            chunk_lines = lines[start : start + MAX_LINES_PER_CHUNK]
            chunks.append(CatalogueChunk(source_page=source_page, chunk_index=chunk_index, lines=chunk_lines))
            chunk_index += 1
    return chunks


def _normalize_chunk_entries(
    value: object,
    *,
    chunk: CatalogueChunk,
    level_patterns: object,
    prior_entries: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[str]]:
    warnings: list[str] = []
    valid_lines = {line.order_in_source: line.raw_text for line in chunk.lines}
    normalized_by_order: dict[int, dict[str, Any]] = {}

    if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
        for item in value:
            if not isinstance(item, dict):
                continue
            try:
                order_in_source = int(item.get("order_in_source", 0))
            except (TypeError, ValueError):
                continue
            if order_in_source not in valid_lines or order_in_source in normalized_by_order:
                continue
            raw_text = valid_lines[order_in_source]
            title = str(item.get("title", "")).strip() or _split_title_and_refs(raw_text)[0] or raw_text
            try:
                level = int(item.get("level", 1))
            except (TypeError, ValueError):
                level = 1
            level = min(max(level, 1), 4)
            level_name = str(item.get("level_name", "")).strip()
            if level_name != f"level_{level}":
                level_name = f"level_{level}"
            page_refs = _normalize_page_refs(item.get("page_refs", []))
            entry_warnings = _normalize_warning_list(item.get("warnings", []))
            normalized_by_order[order_in_source] = {
                "source_page": chunk.source_page,
                "order_in_source": order_in_source,
                "raw_text": raw_text,
                "title": title,
                "level": level,
                "level_name": level_name,
                "page_refs": page_refs,
                "warnings": entry_warnings,
            }

    current_last_level = int(prior_entries[-1]["level"]) if prior_entries else 1
    normalized_entries: list[dict[str, Any]] = []
    for line in chunk.lines:
        entry = normalized_by_order.get(line.order_in_source)
        if entry is None:
            entry = _build_fallback_entry(
                source_page=chunk.source_page,
                order_in_source=line.order_in_source,
                raw_text=line.raw_text,
                level_patterns=level_patterns,
                fallback_level=current_last_level,
            )
            entry["warnings"].append("Missing model annotation; generated fallback entry from raw catalogue line.")
            warnings.append(
                f"Chunk {chunk.source_page}#{chunk.chunk_index} line {line.order_in_source} was backfilled locally."
            )
        current_last_level = int(entry["level"])
        normalized_entries.append(entry)
    return normalized_entries, warnings


def _build_fallback_entry(
    *,
    source_page: str,
    order_in_source: int,
    raw_text: str,
    level_patterns: object,
    fallback_level: int,
) -> dict[str, Any]:
    title, page_refs = _split_title_and_refs(raw_text)
    guessed_level = _guess_level_from_patterns(raw_text, level_patterns)
    level = guessed_level or min(max(fallback_level, 1), 4)
    return {
        "source_page": source_page,
        "order_in_source": order_in_source,
        "raw_text": raw_text,
        "title": title or raw_text,
        "level": level,
        "level_name": f"level_{level}",
        "page_refs": page_refs,
        "warnings": [],
    }


def _guess_level_from_patterns(raw_text: str, level_patterns: object) -> int | None:
    if not isinstance(level_patterns, Sequence) or isinstance(level_patterns, (str, bytes)):
        return None
    for item in level_patterns:
        if not isinstance(item, dict):
            continue
        try:
            level = int(item.get("level", 0))
        except (TypeError, ValueError):
            continue
        patterns = item.get("patterns", [])
        if not isinstance(patterns, Sequence) or isinstance(patterns, (str, bytes)):
            continue
        for pattern in patterns:
            text = str(pattern).strip()
            if not text:
                continue
            if _matches_pattern(raw_text, text):
                return min(max(level, 1), 4)
    return None


def _matches_pattern(raw_text: str, pattern: str) -> bool:
    regex_parts: list[str] = []
    for char in pattern.strip():
        if PLACEHOLDER_VALUE_RE.fullmatch(char):
            regex_parts.append(r"(?:\d+|[一二三四五六七八九十百千万零两]+)?")
        elif char.isspace():
            regex_parts.append(r"\s*")
        else:
            regex_parts.append(re.escape(char))
    regex = "^" + "".join(regex_parts)
    try:
        return re.match(regex, raw_text) is not None
    except re.error:
        return raw_text.startswith(pattern)


def _split_title_and_refs(raw_text: str) -> tuple[str, list[str]]:
    working = raw_text.rstrip()
    refs_reversed: list[str] = []
    while True:
        match = REF_TOKEN_RE.search(working)
        if match is None:
            break
        refs_reversed.append(match.group(1))
        working = working[: match.start()].rstrip()
        working = re.sub(r"[\s\u3000]*(?:→|\+|/|、|，|,|;|；)?\s*$", "", working)
    refs = list(reversed(refs_reversed))
    return working.strip(), refs


def _normalize_page_refs(value: object) -> list[str]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        return []
    refs: list[str] = []
    for item in value:
        text = str(item).strip()
        if text.startswith("→"):
            text = text[1:].strip()
        if text and text not in refs:
            refs.append(text)
    return refs


def _normalize_warning_list(value: object) -> list[str]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        return []
    warnings: list[str] = []
    for item in value:
        text = str(item).strip()
        if text and text not in warnings:
            warnings.append(text)
    return warnings


def _extend_unique(target: list[str], items: object) -> None:
    if not isinstance(items, Sequence) or isinstance(items, (str, bytes)):
        return
    for item in items:
        text = str(item).strip()
        if text and text not in target:
            target.append(text)
