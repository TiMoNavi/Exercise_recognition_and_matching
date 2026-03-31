from __future__ import annotations


def render_detect_level_patterns_prompt(*, book_name: str, merged_raw_markdown: str) -> str:
    return "\n".join(
        [
            f"你正在分析《{book_name}》的整本目录 Markdown。",
            "",
            "目标：",
            "1. 只总结这本书目录的层级模式，写入 level_patterns。",
            "2. 只总结页码或附加引用的保留方式，写入 page_ref_rules。",
            "3. 不要输出目录树，不要输出逐行条目。",
            "",
            "要求：",
            "1. level_name 只能使用 level_1、level_2、level_3、level_4。",
            "2. level_4 只用于“具体方法/思路题名类条目”。",
            "3. 如果某类深层条目不稳定，不要强行归入 level_4，可以说明它更适合作为独立 level_2 或 level_3。",
            "4. patterns 只写能帮助后续识别的标题模式或前缀模式。",
            "5. page_ref_rules 要给出原始引用的保留示例，例如 P066、090、大考17、T7。",
            "6. 只返回 JSON，不要输出额外解释。",
            "",
            "整本目录 Markdown：",
            merged_raw_markdown,
        ]
    )
