from __future__ import annotations

import json
from typing import Any, Sequence


def render_label_entries_prompt(
    *,
    book_name: str,
    level_patterns: object,
    page_ref_rules: object,
    source_page: str,
    chunk_index: int,
    total_chunks: int,
    lines: Sequence[dict[str, Any]],
    previous_entries: Sequence[dict[str, Any]],
) -> str:
    return "\n".join(
        [
            f"你正在标注《{book_name}》目录中的一个分段。",
            f"当前来源页：{source_page}",
            f"当前分段：{chunk_index}/{total_chunks}",
            "",
            "任务：",
            "1. 对当前分段里的每一条目录行都返回一个 entry。",
            "2. 只判断 level、title 和 page_refs，不要输出父子关系。",
            "3. source_page 和 order_in_source 必须与输入一致。",
            "",
            "要求：",
            "1. raw_text 必须忠实保留原始目录行。",
            "2. title 只保留条目标题，不要把页码或附加引用塞进 title。",
            "3. page_refs 必须保留原始引用顺序，例如 P066、090、大考17、T7。",
            "4. 如果条目像“具体方法/思路题名类条目”，并且明确依附最近的 level_3，可以标为 level_4。",
            "5. 如果深层归属不稳定，不要强行标成 level_4，优先标成独立 level_2 或 level_3。",
            "6. 只返回 JSON，不要输出解释。",
            "",
            "整本目录归纳出的层级模式：",
            _render_json_block(level_patterns),
            "",
            "页码与附加引用保留示例：",
            _render_json_block(page_ref_rules),
            "",
            "上一段末尾的只读上下文：",
            _render_previous_entries(previous_entries),
            "",
            "当前分段原始目录行：",
            _render_lines(lines),
        ]
    )


def _render_json_block(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2)


def _render_previous_entries(previous_entries: Sequence[dict[str, Any]]) -> str:
    if not previous_entries:
        return "(none)"
    lines: list[str] = []
    for entry in previous_entries:
        refs = " | ".join(str(item) for item in entry.get("page_refs", []) if str(item).strip())
        suffix = f" [{refs}]" if refs else ""
        lines.append(
            f"- {entry.get('level_name', 'level_1')} #{entry.get('order_in_source', '?')}: "
            f"{entry.get('title', '')}{suffix}"
        )
    return "\n".join(lines)


def _render_lines(lines: Sequence[dict[str, Any]]) -> str:
    rendered: list[str] = []
    for item in lines:
        rendered.append(f"{item['order_in_source']}. {item['raw_text']}")
    return "\n".join(rendered)
