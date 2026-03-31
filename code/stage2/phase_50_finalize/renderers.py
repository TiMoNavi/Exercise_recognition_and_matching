from __future__ import annotations

import json
from typing import Any, Sequence


def render_question_dictionary_markdown(payload: dict[str, Any]) -> str:
    document_title = str(payload.get("document_title", "")).strip() or "未命名目录"
    source_markdown = str(payload.get("source_markdown", "")).strip()
    warnings = [str(item) for item in payload.get("warnings", []) if str(item).strip()]
    level_patterns = payload.get("level_patterns", [])
    tree = payload.get("tree", [])

    lines = [f"# {document_title} 阶段2目录", "", "## 摘要", ""]
    if source_markdown:
        lines.append(f"- 源 markdown: `{source_markdown}`")
    else:
        lines.append("- 源 markdown: `(none)`")

    lines.extend(["", "## 树形图", "", "```text"])
    tree_text = render_tree_text(tree).rstrip()
    lines.append(tree_text or "(empty)")
    lines.extend(["```", "", "## 层级模式", ""])

    if isinstance(level_patterns, Sequence) and not isinstance(level_patterns, (str, bytes)) and level_patterns:
        for item in level_patterns:
            if not isinstance(item, dict):
                continue
            level_name = str(item.get("level_name", "")).strip() or f"level_{item.get('level', '?')}"
            patterns = [str(pattern) for pattern in item.get("patterns", []) if str(pattern).strip()]
            description = str(item.get("description", "")).strip()
            summary = ", ".join(patterns) if patterns else description or "(empty)"
            if description and patterns:
                summary = f"{summary}；{description}"
            lines.append(f"- `{level_name}`: {summary}")
    else:
        lines.append("- (empty)")

    if warnings:
        lines.extend(["", "## 识别提示", ""])
        for warning in warnings:
            lines.append(f"- {warning}")

    lines.append("")
    return "\n".join(lines)


def render_skeleton_markdown(payload: dict[str, Any]) -> str:
    document_title = str(payload.get("document_title", "")).strip() or "未命名目录"
    tree = payload.get("tree", [])
    lines = [f"# {document_title}", ""]
    if isinstance(tree, Sequence) and not isinstance(tree, (str, bytes)):
        for node in tree:
            if isinstance(node, dict):
                lines.extend(_render_heading_node(node))
    if len(lines) == 2:
        lines.append("(empty)")
        lines.append("")
    return "\n".join(lines)


def render_tree_text(nodes: object, *, prefix: str = "") -> str:
    if not isinstance(nodes, Sequence) or isinstance(nodes, (str, bytes)):
        return ""
    lines: list[str] = []
    node_list = [node for node in nodes if isinstance(node, dict)]
    for index, node in enumerate(node_list):
        is_last = index == len(node_list) - 1
        branch = "`-- " if is_last else "|-- "
        text = str(node.get("text", "")).strip()
        if not text:
            continue
        refs = _render_refs(node.get("page_refs", []))
        lines.append(f"{prefix}{branch}{text}{refs}")
        child_prefix = prefix + ("    " if is_last else "|   ")
        child_text = render_tree_text(node.get("children", []), prefix=child_prefix)
        if child_text:
            lines.append(child_text)
    return "\n".join(lines)


def _render_heading_node(node: dict[str, Any]) -> list[str]:
    lines: list[str] = []
    level = int(node.get("level", 1))
    heading_prefix = "#" * min(max(level + 1, 2), 6)
    lines.append(f"{heading_prefix} {node.get('text', '')}".rstrip())
    lines.append(_render_stage3_outline_metadata(node))
    refs = _refs_inline(node.get("page_refs", []))
    if refs:
        lines.append(f"> refs: {refs}")
    lines.append("")
    for child in node.get("children", []):
        if isinstance(child, dict):
            lines.extend(_render_heading_node(child))
    return lines


def _render_refs(value: object) -> str:
    refs = _refs_inline(value)
    return f" [{refs}]" if refs else ""


def _refs_inline(value: object) -> str:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        return ""
    refs = [str(item) for item in value if str(item).strip()]
    return " | ".join(refs)


def _render_stage3_outline_metadata(node: dict[str, Any]) -> str:
    page_refs = _raw_refs(node.get("page_refs", []))
    refs = _numeric_ref_map(page_refs)
    active_ref: dict[str, int] = {}
    if refs:
        first_key = next(iter(refs))
        active_ref[first_key] = refs[first_key]
    payload: dict[str, Any] = {
        "outline_id": str(node.get("node_id", "")).strip() or _fallback_outline_id(node),
        "refs": refs,
        "active_ref": active_ref,
        "raw_refs": page_refs,
    }
    if active_ref:
        payload["start_page_no"] = next(iter(active_ref.values()))
    return f"<!-- {json.dumps(payload, ensure_ascii=False, sort_keys=True)} -->"


def _raw_refs(value: object) -> list[str]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        return []
    return [str(item).strip() for item in value if str(item).strip()]


def _numeric_ref_map(page_refs: Sequence[str]) -> dict[str, int]:
    refs: dict[str, int] = {}
    for index, raw_ref in enumerate(page_refs, start=1):
        try:
            numeric_ref = int(str(raw_ref).strip())
        except (TypeError, ValueError):
            continue
        refs[f"ref_{index}"] = numeric_ref
    return refs


def _fallback_outline_id(node: dict[str, Any]) -> str:
    level = int(node.get("level", 1) or 1)
    text = str(node.get("text", "")).strip() or "untitled"
    slug = "".join(ch if ch.isalnum() else "_" for ch in text).strip("_") or "untitled"
    return f"stage2_level_{level}_{slug}"
