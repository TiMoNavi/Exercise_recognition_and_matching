from __future__ import annotations

from typing import Sequence


def infer_book_summary(*, book_name: str, question_page_count: int, answer_page_count: int) -> str:
    subject = _infer_subject(book_name)
    school_stage = "high-school" if "高中" in book_name else ""
    book_kind = f"{school_stage} {subject}".strip()
    if book_kind:
        book_kind = f"{book_kind} supplementary book"
    else:
        book_kind = "supplementary book"
    return (
        f"Likely a {book_kind} titled '{book_name}'. "
        f"Question pages: {question_page_count}. Answer pages: {answer_page_count}. "
        "Preserve formulas, figures, section continuity, and page-to-page transitions faithfully."
    )


def preview_recent_topic_summary(recent_titles: Sequence[str], active_title: str) -> str:
    titles = [str(item).strip() for item in recent_titles if str(item).strip()]
    if active_title.strip():
        if not titles or titles[-1] != active_title.strip():
            titles.append(active_title.strip())
    titles = _compress_recent_titles(titles)
    if not titles:
        return "No recent topic summary yet."
    if len(titles) == 1:
        return f"Recently focused on: {titles[0]}"
    return "Recently focused on: " + " -> ".join(titles)


def update_recent_outline_titles(recent_titles: Sequence[str], active_title: str, *, limit: int = 3) -> list[str]:
    titles = [str(item).strip() for item in recent_titles if str(item).strip()]
    active = active_title.strip()
    if active and (not titles or titles[-1] != active):
        titles.append(active)
    return _compress_recent_titles(titles, limit=limit)


def build_recent_answer_flow_summary(chunks: Sequence[dict[str, object]]) -> str:
    page_names = [str(chunk.get("page_name", "")).strip() for chunk in chunks[-2:] if str(chunk.get("page_name", "")).strip()]
    if not page_names:
        return "Starting sequential answer transcription."
    return "Recently transcribed answer pages: " + ", ".join(page_names)


def _compress_recent_titles(titles: Sequence[str], *, limit: int = 3) -> list[str]:
    deduped: list[str] = []
    for title in titles:
        if not title:
            continue
        if not deduped or deduped[-1] != title:
            deduped.append(title)
    return deduped[-limit:]


def _infer_subject(book_name: str) -> str:
    subject_map = {
        "物理": "physics",
        "生物": "biology",
        "化学": "chemistry",
        "数学": "mathematics",
        "英语": "English",
        "语文": "Chinese literature",
        "历史": "history",
        "地理": "geography",
        "政治": "politics",
    }
    for needle, subject in subject_map.items():
        if needle in book_name:
            return subject
    return ""
