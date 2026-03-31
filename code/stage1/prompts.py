from __future__ import annotations

from stage1.models import DocKind


def build_prefix_prompt(doc_kind: DocKind) -> str:
    return (
        f"你在做 stage1 页面预处理。当前文档类型是“{doc_kind.cn_suffix}”。"
        "请只根据这一整页图片判断它在文档前缀中的角色，并严格返回 JSON。"
        "允许的 page_role 只有 toc、irrelevant、exercise_start、unknown。"
        "toc 表示目录页；irrelevant 表示封面、版权、广告、空白页、前言等无关页；"
        "exercise_start 表示真正进入正文的第一页。"
        "如果能看出印刷页码，填写 printed_page_no，否则填 null。"
        "is_first_content_page 只在确认这是正文第一页时填 true。"
    )


def build_tail_prompt(doc_kind: DocKind) -> str:
    return (
        f"你在做 stage1 页面预处理。当前文档类型是“{doc_kind.cn_suffix}”。"
        "请只根据这一整页图片判断它在文档尾部中的角色，并严格返回 JSON。"
        "允许的 page_role 只有 normal_content、irrelevant_tail、mixed_tail、unknown。"
        "normal_content 表示仍属于正文；irrelevant_tail 表示封底、广告、附录、版权或空白尾页；"
        "mixed_tail 表示正文和尾部无关内容混在同一页。"
    )
