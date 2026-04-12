from __future__ import annotations

import json
from typing import Any

from stage1.json_io import to_jsonable


def render_question_start_prompt(payload: dict[str, Any]) -> str:
    return "\n".join(
        [
            "You are the stage4 question-book prefix scanner.",
            "Inspect only the provided leading section of the exercise-book markdown.",
            "Ignore front matter such as formula tables, catalogue pages, prefaces, notices, and literacy summaries.",
            "Find the earliest line where real solvable exercise content starts.",
            "Good start markers include examples, numbered exercises, variant exercises, or grouped exercise blocks.",
            "Return need_more_question_prefix only when the prefix still looks like front matter and more lines are required.",
            "Return use_document_start only when the document appears to start with exercises already.",
            "Output must strictly follow the JSON schema.",
            "",
            "Input:",
            json.dumps(to_jsonable(payload), ensure_ascii=False, indent=2),
        ]
    )


def render_answer_locator_prompt(payload: dict[str, Any]) -> str:
    return "\n".join(
        [
            "你是 stage4 的答案窗口定位器。",
            "你的任务不是全书搜索，也不是自由移动指针。",
            "你要判断：当前窗口里离起点最近的内容，是否已经形成一个真正可匹配的答案单元。",
            "这里的可匹配答案单元，指正在回答某一道具体习题的答案/解析块。",
            "题号、年份、卷别、变式号、例题号、对象名只是判断信号，不是唯一标准。",
            "没有固定题号格式，也可以判成 matchable_answer_unit。",
            "如果当前更像题目反思、方法讲解、规律总结、栏目页、过渡标题、图示讲解，返回 skip_non_answer_block。",
            "如果当前只有“答案解析”“解析”“讲解”这类泛标题，而真正题块还在后面，也返回 skip_non_answer_block。",
            "只有当边界足够稳定、且它确实像在回答一道具体题时，才返回 candidate_ready。",
            "如果边界不稳定或上下文不足，返回 need_more_answer_context 或 weak_boundary。",
            "如果已经到达答案文档末尾且没有新答案，返回 at_end。",
            "输出必须严格符合 JSON schema。",
            "",
            "输入：",
            json.dumps(to_jsonable(payload), ensure_ascii=False, indent=2),
        ]
    )


def render_question_match_prompt(payload: dict[str, Any]) -> str:
    return "\n".join(
        [
            "你是 stage4 的习题窗口匹配器。",
            "你只能根据当前答案单元和当前习题窗口，判断窗口内是否存在真正被该答案回答的题。",
            "你判断的不是知识点相似，而是是否在回答同一道具体题。",
            "如果还没找到，返回 no_match_yet。",
            "如果需要更多习题上下文，返回 need_more_question_context。",
            "如果当前最佳候选并不是真正习题，返回 wrong_candidate_kind。",
            "如果多个候选都像，返回 ambiguous 或 accept_probable。",
            "如果更像已经找过头，返回 overshot_suspected。",
            "只有唯一稳定命中时才返回 accept_exact。",
            "输出必须严格符合 JSON schema。",
            "",
            "输入：",
            json.dumps(to_jsonable(payload), ensure_ascii=False, indent=2),
        ]
    )
