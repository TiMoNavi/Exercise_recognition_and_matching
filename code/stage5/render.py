from __future__ import annotations

from typing import Any


def build_export_payload(*, book_name: str, pairs: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "book_name": book_name,
        "pair_count": len(pairs),
        "pairs": pairs,
    }


def render_preview(*, book_name: str, pairs: list[dict[str, Any]]) -> str:
    lines = [
        f"# {book_name} 习题答案预览",
        "",
        f"共 {len(pairs)} 对习题-答案对。",
    ]
    for pair in pairs:
        title = str(pair.get("answer", {}).get("raw_label", "")).strip() or str(pair.get("pair_id", "")).strip()
        catalog_path_text = str(pair.get("catalog_path_text", "")).strip()
        question_markdown = str(pair.get("question", {}).get("markdown", "")).strip()
        answer_markdown = str(pair.get("answer", {}).get("markdown", "")).strip()

        lines.extend(
            [
                "",
                f"## {int(pair.get('order_index', 0) or 0)}. {title}",
                "",
                f"目录：{catalog_path_text}" if catalog_path_text else "目录：",
                "",
                "### 习题",
                "",
                question_markdown,
                "",
                "### 答案",
                "",
                answer_markdown,
            ]
        )
    return "\n".join(lines).rstrip() + "\n"
