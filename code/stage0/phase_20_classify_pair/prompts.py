from __future__ import annotations

from pathlib import Path

from stage0.models import ClassifiedUnit, PreparedUnit


def build_classification_prompt(unit: PreparedUnit) -> str:
    sample_lines: list[str] = []
    for sample in unit.samples:
        sample_lines.extend(
            [
                f"PDF: {sample.pdf_path.name}",
                f"首页摘要: {sample.first_page_text}",
                f"末页摘要: {sample.last_page_text}",
                f"倒数第10页摘要: {sample.probe_page_text}",
                f"正文摘要: {sample.body_page_text}",
            ]
        )

    body = "\n".join(sample_lines)
    return (
        "你正在整理教辅文档。请判断这个顶层单元对应的教辅名和角色。\n"
        "高权重证据：顶层文件名、目录名、目录内 PDF 文件名。\n"
        "页内采样文本用于校验，不要忽略显式命名。\n"
        "角色只能是：question / answer / question_and_answer。\n"
        "如果是解析卷、答案册、答案及解析、详解，一律判为 answer。\n"
        "只有同一单元内部同时含有题侧和答案侧材料时，才判为 question_and_answer。\n"
        f"顶层单元名: {unit.original_name}\n"
        f"PDF 数量: {len(unit.pdf_paths)}\n"
        f"样本:\n{body}"
    )


def build_pairing_prompt(input_root: Path, units: list[ClassifiedUnit]) -> str:
    tree_lines: list[str] = []
    rows: list[str] = []
    for unit in units:
        relative_source = unit.source_path.relative_to(input_root)
        tree_lines.append(f"- [{unit.unit_type}] {relative_source}")
        for pdf_path in unit.pdf_paths:
            tree_lines.append(f"  - {pdf_path.relative_to(input_root)}")

        rows.extend(
            [
                f"unit_id: {unit.unit_id}",
                f"source_path: {relative_source}",
                f"original_name: {unit.original_name}",
                f"role: {unit.role.value}",
                f"canonical_name_hint: {unit.canonical_name or ''}",
                f"aliases: {', '.join(unit.alias_names)}",
                f"pdfs: {', '.join(path.name for path in unit.pdf_paths)}",
                f"reason: {unit.classification_reason}",
                "",
            ]
        )

    tree_body = "\n".join(tree_lines)
    unit_body = "\n".join(rows)
    return (
        "你现在不是判断单个 unit，而是要阅读整个目录层级树，做全局关联。\n"
        "请把所有 unit 放在一起比较，找出哪些 unit 属于同一套教辅，并给出关联类型。\n"
        "你必须综合目录树、文件名、目录名、子 PDF 名称和采样文本，而不是只看单个名称。\n"
        "association_type 建议使用以下值之一：\n"
        "- question_answer_pair\n"
        "- tree_level_pair\n"
        "- directory_internal_pair\n"
        "- mixed_single_pdf\n"
        "- unmatched_single\n"
        "强规则：\n"
        "1. 明显的“真题/解析”“主书/答案”“题目篇/解析篇”“主书 + 章节答案目录”应尽量归为同组。\n"
        "2. 如果一个目录内部已经同时含有题侧 PDF 和答案侧 PDF，可以直接放进 question_and_answer_unit_ids。\n"
        "3. 如果文件名像“合订本”，但目录树里同时存在独立答案册，不要武断地判成混合文档，要优先考虑它是题册加外部答案册。\n"
        "4. 只有确实无法关联时，才保留为 unmatched。\n"
        f"目录树:\n{tree_body}\n"
        f"待关联单元明细:\n{unit_body}"
    )
