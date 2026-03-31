from __future__ import annotations

import json
from typing import Any, Sequence


def render_review_duplicate_views_prompt(
    *,
    book_name: str,
    candidate_branches: Sequence[dict[str, Any]],
    top_level_summaries: Sequence[dict[str, Any]],
    compressed_warnings: Sequence[str],
    tree_text_with_ids: str,
) -> str:
    return "\n".join(
        [
            f"你正在审核《{book_name}》的目录树。",
            "",
            "任务目标：",
            "1. 判断候选顶层分支中，是否存在“第二套视角目录 / 重复索引目录”。",
            "2. 只允许在候选顶层分支里建议删除整棵子树。",
            "3. 不允许改写任何节点文本、层级、页码引用，也不允许删除非候选分支。",
            "4. 一个候选分支即使内部题名不是逐字重复，只要它主要通过回链引用去重新组织已存在的主目录内容，也仍然可能是应删除的重复视角目录。",
            "",
            "删除标准：",
            "1. 如果该分支只是附录、答案、前言、独有模块、专题训练或主目录的必要补充，不要删除。",
            "2. 如果该分支明显是同一本书的另一套导航视角，与主目录大量重复，且覆盖更不完整、更多是索引入口，可以建议删除。",
            "3. 若候选分支主要由 Pxxx、Txx、（Txx）等回链引用组成，并配合“新视角 / 新趋势 / 总览 / 索引 / 觉醒”等元标签来重新组织内容，这通常是强烈的重复视角信号。",
            "4. 该类分支下出现的案例题名、清单名、趋势名，不自动代表它是独立主目录；如果它们本质上只是对已有内容的另一种导航包装，仍可删除整棵候选分支。",
            "5. 只有在删除整棵候选分支会明显丢失主目录中不存在的独立内容时，才应保留。",
            "6. 只有证据充分时才返回 medium 或 high；证据不足时保留并写 warnings。",
            "",
            "输出要求：",
            "1. should_prune 表示是否建议删除至少一个候选分支。",
            "2. removals 里的 node_id 必须来自候选顶层分支。",
            "3. duplicate_with_titles 只写与其重复最明显的主目录标题或分支标题。",
            "4. 只返回 JSON，不要输出额外解释。",
            "",
            "候选顶层分支：",
            _render_json(candidate_branches),
            "",
            "全书顶层分支摘要：",
            _render_json(top_level_summaries),
            "",
            "第一轮识别提示（已压缩）：",
            _render_warnings(compressed_warnings),
            "",
            "带 node_id 的全局目录树：",
            tree_text_with_ids or "(empty)",
        ]
    )


def _render_json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2)


def _render_warnings(warnings: Sequence[str]) -> str:
    if not warnings:
        return "(none)"
    return "\n".join(f"- {warning}" for warning in warnings)
