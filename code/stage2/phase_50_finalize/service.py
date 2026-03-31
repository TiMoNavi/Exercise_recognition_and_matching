from __future__ import annotations

from copy import deepcopy
from typing import Any, Sequence

from stage1.json_io import write_json
from stage2.models import PageExtraction, Stage2Context, Stage2RunRecord
from stage2.phase_50_finalize.renderers import render_question_dictionary_markdown, render_skeleton_markdown
from stage2.record import finish_phase, write_record

INTERNAL_ENTRY_ID_KEY = "__entry_id"
INTERNAL_SOURCE_ENTRY_IDS_KEY = "__source_entry_ids"


def build_draft_payload(
    context: Stage2Context,
    *,
    record_warnings: object,
    rules_payload: dict[str, Any] | None,
    entries_payload: dict[str, Any] | None,
) -> dict[str, Any]:
    source_markdown = str(context.raw_dir / "merged_raw_dictionary.md") if context.has_real_catalogue else ""
    if not context.has_real_catalogue:
        warnings = _merge_unique(record_warnings, ["No real catalogue pages were found; generated a single-level directory."])
        tree = [_make_node(text=context.book_name, level=1, page_refs=[], source_entry_ids=[])]
        _assign_node_ids(tree)
        final_entries: list[dict[str, Any]] = []
        level_patterns: list[dict[str, Any]] = []
    else:
        if rules_payload is None or entries_payload is None:
            raise RuntimeError("Rules payload and entries payload are required when real catalogue pages are present.")
        warnings = _merge_unique(record_warnings, rules_payload.get("warnings", []))
        warnings = _merge_unique(warnings, entries_payload.get("warnings", []))
        level_patterns = _normalize_level_patterns(rules_payload.get("level_patterns", []))
        final_entries, tree_warnings = _build_resolved_entries(entries_payload.get("entries", []))
        warnings = _merge_unique(warnings, tree_warnings)
        tree = _merge_duplicate_siblings(entries_to_tree(final_entries), parent_path=context.book_name, warnings=warnings)
        _assign_node_ids(tree)

    return {
        "document_title": context.book_name,
        "source_markdown": source_markdown,
        "level_patterns": level_patterns,
        "entries": final_entries,
        "tree": tree,
        "warnings": warnings,
    }


def run(
    context: Stage2Context,
    record: Stage2RunRecord,
    *,
    page_extractions: list[PageExtraction],
    draft_payload: dict[str, Any],
) -> dict[str, Any]:
    phase_name = "phase_50_finalize"
    record.phase_results[phase_name] = {
        "status": "running",
        "message": "finalizing stage2 outputs",
        "started_at": record.phase_results.get(phase_name, {}).get("started_at"),
        "finished_at": None,
    }
    write_record(record)

    final_payload = _strip_internal_payload(draft_payload)
    final_payload["warnings"] = _compress_final_warnings(_merge_unique([], final_payload.get("warnings", [])))

    final_json_path = context.output_dir / "question_dictionary.json"
    final_md_path = context.output_dir / f"{context.book_name}_习题_question_dictionary.md"
    skeleton_md_path = context.output_dir / f"{context.book_name}_习题_目录文档骨架.md"
    prune_review_path = context.output_dir / "question_dictionary_prune_review.json"

    write_json(final_json_path, final_payload)
    final_md_path.write_text(render_question_dictionary_markdown(final_payload), encoding="utf-8")
    skeleton_md_path.write_text(render_skeleton_markdown(final_payload), encoding="utf-8")

    status = "completed_with_warning" if final_payload["warnings"] else "completed"
    summary = {
        "status": status,
        "book_root": str(context.book_root),
        "output_book_root": str(context.output_book_root),
        "output_dir": str(context.output_dir),
        "record_path": str(context.record_path),
        "catalogue_page_count": context.catalogue_page_count,
        "source_page_count": len(context.source_pages),
        "warning_count": len(final_payload["warnings"]),
        "question_dictionary_path": str(final_json_path),
        "question_dictionary_markdown_path": str(final_md_path),
        "skeleton_markdown_path": str(skeleton_md_path),
        "raw_page_markdown_count": len(page_extractions),
    }
    if prune_review_path.exists():
        summary["prune_review_path"] = str(prune_review_path)

    finish_phase(
        record,
        phase_name,
        status=status,
        message="finalized stage2 outputs",
        details=summary,
    )
    return summary


def _strip_internal_payload(payload: dict[str, Any]) -> dict[str, Any]:
    stripped = deepcopy(payload)
    stripped["entries"] = [_strip_internal_entry(item) for item in payload.get("entries", []) if isinstance(item, dict)]
    stripped["tree"] = [_strip_internal_node(item) for item in payload.get("tree", []) if isinstance(item, dict)]
    return stripped


def _strip_internal_entry(entry: dict[str, Any]) -> dict[str, Any]:
    stripped = deepcopy(entry)
    stripped.pop(INTERNAL_ENTRY_ID_KEY, None)
    return stripped


def _strip_internal_node(node: dict[str, Any]) -> dict[str, Any]:
    stripped = deepcopy(node)
    stripped.pop(INTERNAL_SOURCE_ENTRY_IDS_KEY, None)
    children = stripped.get("children", [])
    if isinstance(children, Sequence) and not isinstance(children, (str, bytes)):
        stripped["children"] = [_strip_internal_node(child) for child in children if isinstance(child, dict)]
    else:
        stripped["children"] = []
    return stripped


def _normalize_level_patterns(value: object) -> list[dict[str, Any]]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        return []
    normalized: list[dict[str, Any]] = []
    for item in value:
        if not isinstance(item, dict):
            continue
        try:
            level = int(item.get("level", 0))
        except (TypeError, ValueError):
            continue
        if level < 1 or level > 4:
            continue
        patterns = _merge_unique([], item.get("patterns", []))
        normalized.append(
            {
                "level": level,
                "level_name": str(item.get("level_name", f"level_{level}")).strip() or f"level_{level}",
                "patterns": patterns,
                "description": str(item.get("description", "")).strip(),
            }
        )
    normalized.sort(key=lambda item: int(item["level"]))
    return normalized


def _build_resolved_entries(entries_value: object) -> tuple[list[dict[str, Any]], list[str]]:
    if not isinstance(entries_value, Sequence) or isinstance(entries_value, (str, bytes)):
        return [], []
    resolved_entries: list[dict[str, Any]] = []
    stack_levels: list[int] = []
    local_warnings: list[str] = []
    entry_index = 1

    for item in entries_value:
        if not isinstance(item, dict):
            continue
        raw_entry = deepcopy(item)
        title = str(raw_entry.get("title", "")).strip() or str(raw_entry.get("raw_text", "")).strip()
        if not title:
            continue
        requested_level = _clamp_level(raw_entry.get("level", 1))
        while stack_levels and stack_levels[-1] >= requested_level:
            stack_levels.pop()

        parent_level = stack_levels[-1] if stack_levels else 0
        resolved_level = requested_level
        if resolved_level > parent_level + 1:
            resolved_level = parent_level + 1 if parent_level else 1
            _append_warning(
                local_warnings,
                f"Adjusted jump level for '{title}' from level_{requested_level} to level_{resolved_level}.",
            )

        if requested_level == 4 and parent_level != 3:
            downgraded_level = max(1, min(3, parent_level + 1))
            if downgraded_level != requested_level:
                resolved_level = downgraded_level
                _append_warning(
                    local_warnings,
                    f"Downgraded unstable level_4 entry '{title}' to level_{resolved_level} because no valid level_3 parent was active.",
                )
                while stack_levels and stack_levels[-1] >= resolved_level:
                    stack_levels.pop()

        entry_warnings = _merge_unique([], raw_entry.get("warnings", []))
        raw_entry["title"] = title
        raw_entry["level"] = resolved_level
        raw_entry["level_name"] = f"level_{resolved_level}"
        raw_entry["page_refs"] = _merge_unique([], raw_entry.get("page_refs", []))
        raw_entry["warnings"] = entry_warnings
        raw_entry[INTERNAL_ENTRY_ID_KEY] = f"entry_{entry_index:05d}"
        entry_index += 1
        resolved_entries.append(raw_entry)
        stack_levels.append(resolved_level)

    return resolved_entries, local_warnings


def entries_to_tree(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if not entries:
        return []
    tree: list[dict[str, Any]] = []
    stack: list[dict[str, Any]] = []
    for entry in entries:
        node = _make_node(
            text=str(entry.get("title", "")).strip(),
            level=int(entry.get("level", 1)),
            page_refs=entry.get("page_refs", []),
            source_entry_ids=[entry.get(INTERNAL_ENTRY_ID_KEY)],
        )
        while stack and int(stack[-1]["level"]) >= int(node["level"]):
            stack.pop()
        if stack:
            stack[-1].setdefault("children", []).append(node)
        else:
            tree.append(node)
        stack.append(node)
    return tree


def _make_node(*, text: str, level: int, page_refs: object, source_entry_ids: object) -> dict[str, Any]:
    return {
        "node_id": "",
        "text": text,
        "level": level,
        "page_refs": _merge_unique([], page_refs),
        "children": [],
        INTERNAL_SOURCE_ENTRY_IDS_KEY: _merge_unique([], source_entry_ids),
    }


def _assign_node_ids(nodes: list[dict[str, Any]], start: int = 1) -> int:
    current = start
    for node in nodes:
        node["node_id"] = f"node_{current:04d}"
        current += 1
        current = _assign_node_ids(node.get("children", []), current)
    return current


def _merge_duplicate_siblings(
    nodes: list[dict[str, Any]],
    *,
    parent_path: str,
    warnings: list[str],
) -> list[dict[str, Any]]:
    buckets: dict[tuple[int, str], list[dict[str, Any]]] = {}
    ordered_keys: list[tuple[int, str]] = []
    for node in nodes:
        key = (int(node.get("level", 0)), _normalize_key(str(node.get("text", ""))))
        if key not in buckets:
            buckets[key] = []
            ordered_keys.append(key)
        buckets[key].append(node)

    merged_nodes: list[dict[str, Any]] = []
    for key in ordered_keys:
        candidates = buckets[key]
        base = _select_preferred_node(candidates)
        for candidate in candidates:
            if candidate is base:
                continue
            _append_warning(warnings, f"Merged duplicate catalogue node under {parent_path}: {base.get('text', '')}")
            base["page_refs"] = _merge_unique(base.get("page_refs", []), candidate.get("page_refs", []))
            base[INTERNAL_SOURCE_ENTRY_IDS_KEY] = _merge_unique(
                base.get(INTERNAL_SOURCE_ENTRY_IDS_KEY, []),
                candidate.get(INTERNAL_SOURCE_ENTRY_IDS_KEY, []),
            )
            base.setdefault("children", []).extend(candidate.get("children", []))
        child_parent_path = f"{parent_path}/{base.get('text', '')}"
        base["children"] = _merge_duplicate_siblings(base.get("children", []), parent_path=child_parent_path, warnings=warnings)
        merged_nodes.append(base)
    return merged_nodes


def _select_preferred_node(candidates: list[dict[str, Any]]) -> dict[str, Any]:
    return max(
        candidates,
        key=lambda node: (
            len(node.get("children", [])),
            len(node.get("page_refs", [])),
            len(node.get(INTERNAL_SOURCE_ENTRY_IDS_KEY, [])),
        ),
    )


def _clamp_level(value: object) -> int:
    try:
        level = int(value)
    except (TypeError, ValueError):
        return 1
    return min(max(level, 1), 4)


def _normalize_key(text: str) -> str:
    return " ".join(text.split()).lower()


def _append_warning(warnings: list[str], message: str) -> None:
    if message not in warnings:
        warnings.append(message)


def _compress_final_warnings(warnings: list[str]) -> list[str]:
    compressed: list[str] = []
    downgraded_titles: list[str] = []
    adjusted_titles: list[str] = []
    merged_count = 0
    backfilled_count = 0

    for warning in warnings:
        text = str(warning).strip()
        if not text:
            continue
        if text.startswith("Stage1 manifest absolute paths are treated as advisory only;"):
            continue
        if text.startswith("用户示例中的"):
            continue
        if text.startswith("Downgraded unstable level_4 entry '"):
            title = text.split("'", 2)[1].strip()
            if title and title not in downgraded_titles:
                downgraded_titles.append(title)
            continue
        if text.startswith("Adjusted jump level for '"):
            title = text.split("'", 2)[1].strip()
            if title and title not in adjusted_titles:
                adjusted_titles.append(title)
            continue
        if text.startswith("Merged duplicate catalogue node under "):
            merged_count += 1
            continue
        if "backfilled locally" in text or text.startswith("Missing model annotation;"):
            backfilled_count += 1
            continue
        if text not in compressed:
            compressed.append(text)

    if downgraded_titles:
        examples = "、".join(downgraded_titles[:5])
        suffix = "等" if len(downgraded_titles) > 5 else ""
        compressed.append(
            f"{len(downgraded_titles)} 个候选 level_4 条目因缺少稳定的 level_3 父节点，被降级为更稳妥的层级，例如：{examples}{suffix}。"
        )
    if adjusted_titles:
        examples = "、".join(adjusted_titles[:5])
        suffix = "等" if len(adjusted_titles) > 5 else ""
        compressed.append(
            f"{len(adjusted_titles)} 个条目存在跳层，已按最近合法层级自动校正，例如：{examples}{suffix}。"
        )
    if merged_count:
        compressed.append(f"检测到 {merged_count} 处同父同名目录项，已自动合并页码与子节点。")
    if backfilled_count:
        compressed.append(f"{backfilled_count} 行目录未得到稳定模型标注，已根据本地规则回填。")
    return compressed


def _merge_unique(left_value: object, right_value: object) -> list[str]:
    merged: list[str] = []
    for value in (left_value, right_value):
        if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
            continue
        for item in value:
            text = str(item).strip()
            if text.startswith("→"):
                text = text[1:].strip()
            if text and text not in merged:
                merged.append(text)
    return merged
