from __future__ import annotations

import json
import re

from stage1.json_io import to_jsonable
from stage4.models import MatchEntry, MarkdownDocument
from stage4.parser import preview_relpath_from_canonical, question_markdown_relpath_for_preview

HTML_COMMENT_RE = re.compile(r"^\s*<!--\s*(\{.*\})\s*-->\s*$")
IMAGE_RE = re.compile(r"!\[(.*?)\]\((.*?)\)")


def render_matched_pairs(matches: list[MatchEntry]) -> list[dict]:
    exact_only = [match for match in matches if match.status == "exact"]
    exact_only.sort(key=lambda item: item.order_index)
    payload: list[dict] = []
    for match in exact_only:
        payload.append(
            to_jsonable(
                {
                    "pair_id": match.pair_id,
                    "order_index": match.order_index,
                    "status": match.status,
                    "answer": {
                        "answer_unit_id": match.answer.answer_unit_id,
                        "raw_label": match.answer.raw_label,
                        "answer_excerpt": match.answer.answer_excerpt,
                        "analysis_excerpt": match.answer.analysis_excerpt,
                        "source_range": match.answer.source_range,
                        "figure_relpaths": match.answer.figure_relpaths,
                    },
                    "question": {
                        "catalog_path": list(match.question_source_range.heading_path),
                        "catalog_path_text": " > ".join(match.question_source_range.heading_path),
                        "source_range": match.question_source_range,
                        "question_excerpt": match.question_excerpt,
                        "figure_relpaths": match.question_figure_relpaths,
                    },
                    "match": match.match,
                }
            )
        )
    return payload


def render_matched_preview(*, question_doc: MarkdownDocument, matches: list[MatchEntry]) -> str:
    exact_only = [match for match in matches if match.status == "exact"]
    insertions: dict[int, list[str]] = {}
    for match in sorted(exact_only, key=lambda item: (item.question_source_range.end_line, item.order_index)):
        insertions.setdefault(match.question_source_range.end_line, []).append(_render_answer_block(match))

    lines: list[str] = []
    for line in question_doc.lines:
        lines.append(_rewrite_question_line_for_preview(line.text))
        for block in insertions.get(line.line_no, []):
            lines.append("")
            lines.extend(block.splitlines())
    return "\n".join(lines).rstrip() + "\n"


def _render_answer_block(match: MatchEntry) -> str:
    header = {
        "pair_id": match.pair_id,
        "status": match.status,
        "confidence": match.match.confidence,
        "order_index": match.order_index,
    }
    lines = [
        f"<!-- stage4_match: {json.dumps(header, ensure_ascii=False)} -->",
        "> [答案匹配]",
        f"> 状态：{match.status}",
        f"> 题号：{match.answer.raw_label}",
        f"> 答案：{match.answer.answer_excerpt or '（空）'}",
    ]
    if match.answer.analysis_excerpt:
        lines.append(f"> 解析摘要：{match.answer.analysis_excerpt}")
    if match.answer.figure_relpaths:
        lines.append("> 图片：")
        for relpath in match.answer.figure_relpaths:
            preview_relpath = preview_relpath_from_canonical(relpath)
            alt_text = match.answer.raw_label or match.answer.answer_unit_id
            lines.append(f"> ![{alt_text}]({preview_relpath})")
    return "\n".join(lines)


def _rewrite_question_line_for_preview(raw_line: str) -> str:
    comment_match = HTML_COMMENT_RE.match(raw_line)
    if comment_match is not None:
        try:
            payload = json.loads(comment_match.group(1))
        except json.JSONDecodeError:
            return raw_line
        if isinstance(payload, dict) and isinstance(payload.get("relative_path"), str):
            payload["relative_path"] = question_markdown_relpath_for_preview(str(payload["relative_path"]))
            return f"<!-- {json.dumps(payload, ensure_ascii=False)} -->"

    image_match = IMAGE_RE.search(raw_line)
    if image_match is None:
        return raw_line
    image_path = image_match.group(2).strip()
    rewritten_path = question_markdown_relpath_for_preview(image_path)
    return raw_line.replace(f"({image_path})", f"({rewritten_path})", 1)
