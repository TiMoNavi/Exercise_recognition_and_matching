from __future__ import annotations

import re
from pathlib import Path

from stage1.models import BookInput, DocKind

QUESTION_TOKENS = (
    "习题",
    DocKind.QUESTION.cn_suffix,
    "question",
    "questions",
    "exercise",
    "exercises",
)
ANSWER_TOKENS = (
    "答案",
    DocKind.ANSWER.cn_suffix,
    "answer",
    "answers",
    "solution",
    "solutions",
)
ROLE_TOKEN_PATTERN = "|".join(re.escape(token) for token in [*QUESTION_TOKENS, *ANSWER_TOKENS])
ROLE_SUFFIX_RE = re.compile(rf"(.*?)(?:[ _+\-]*)?(?:{ROLE_TOKEN_PATTERN})(?:[ _+\-]*)$", re.IGNORECASE)
TRAILING_SEPARATORS_RE = re.compile(r"[ _+\-]+$")


def discover_books(source_root: Path) -> list[BookInput]:
    grouped: dict[str, BookInput] = {}
    for pdf_path in sorted(source_root.rglob("*.pdf")):
        doc_kind = detect_doc_kind(pdf_path.stem)
        if doc_kind is None:
            continue
        book_name = derive_book_name(pdf_path.stem)
        book = grouped.setdefault(book_name, BookInput(book_name=book_name))
        current_path = book.question_pdf if doc_kind is DocKind.QUESTION else book.answer_pdf
        if current_path is not None:
            book.warnings.append(
                f"Multiple {doc_kind.value} PDFs discovered; keeping {current_path.name} and ignoring {pdf_path.name}."
            )
            continue
        if doc_kind is DocKind.QUESTION:
            book.question_pdf = pdf_path.resolve()
        else:
            book.answer_pdf = pdf_path.resolve()
    return [book for book in sorted(grouped.values(), key=lambda item: item.book_name) if book.is_valid]


def discover_book_dir(book_dir: Path) -> BookInput | None:
    if not book_dir.is_dir():
        return None
    grouped: dict[str, BookInput] = {}
    for pdf_path in sorted(book_dir.glob("*.pdf")):
        doc_kind = detect_doc_kind(pdf_path.stem)
        if doc_kind is None:
            continue
        book_name = derive_book_name(pdf_path.stem)
        if book_name != book_dir.name:
            continue
        book = grouped.setdefault(book_name, BookInput(book_name=book_name))
        current_path = book.question_pdf if doc_kind is DocKind.QUESTION else book.answer_pdf
        if current_path is not None:
            book.warnings.append(
                f"Multiple {doc_kind.value} PDFs discovered; keeping {current_path.name} and ignoring {pdf_path.name}."
            )
            continue
        if doc_kind is DocKind.QUESTION:
            book.question_pdf = pdf_path.resolve()
        else:
            book.answer_pdf = pdf_path.resolve()
    return grouped.get(book_dir.name)


def detect_doc_kind(stem: str) -> DocKind | None:
    positions: list[tuple[int, DocKind]] = []
    lowered = stem.lower()
    for token in QUESTION_TOKENS:
        token_lower = token.lower()
        position = lowered.rfind(token_lower)
        if position >= 0:
            positions.append((position, DocKind.QUESTION))
    for token in ANSWER_TOKENS:
        token_lower = token.lower()
        position = lowered.rfind(token_lower)
        if position >= 0:
            positions.append((position, DocKind.ANSWER))
    if not positions:
        return None
    positions.sort(key=lambda item: item[0])
    return positions[-1][1]


def derive_book_name(stem: str) -> str:
    candidate = stem.strip()
    suffix_match = ROLE_SUFFIX_RE.fullmatch(candidate)
    if suffix_match is not None:
        candidate = suffix_match.group(1).strip()
    else:
        for token in [*QUESTION_TOKENS, *ANSWER_TOKENS]:
            candidate = re.sub(re.escape(token), "", candidate, flags=re.IGNORECASE)
        candidate = candidate.strip()
    candidate = TRAILING_SEPARATORS_RE.sub("", candidate).strip()
    return candidate or stem.strip()
