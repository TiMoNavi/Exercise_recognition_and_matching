from __future__ import annotations

from pathlib import Path

import fitz

from stage0.models import PdfSample


def sample_pdf(pdf_path: Path, *, max_chars: int = 600) -> PdfSample:
    document = fitz.open(pdf_path)
    try:
        page_count = document.page_count
        first_page_text = _page_text(document, 1, max_chars=max_chars)
        last_page_text = _page_text(document, page_count, max_chars=max_chars)
        probe_page_no = max(page_count - 10, 1)
        probe_page_text = _page_text(document, probe_page_no, max_chars=max_chars)
        body_page_no = min(max(page_count // 2, 1), page_count)
        body_page_text = _page_text(document, body_page_no, max_chars=max_chars)
    finally:
        document.close()

    return PdfSample(
        pdf_path=pdf_path,
        page_count=page_count,
        first_page_text=first_page_text,
        last_page_text=last_page_text,
        probe_page_no=probe_page_no,
        probe_page_text=probe_page_text,
        body_page_no=body_page_no,
        body_page_text=body_page_text,
    )


def read_page_text(pdf_path: Path, page_no: int, *, max_chars: int = 600) -> str:
    document = fitz.open(pdf_path)
    try:
        return _page_text(document, page_no, max_chars=max_chars)
    finally:
        document.close()


def read_page_count(pdf_path: Path) -> int:
    document = fitz.open(pdf_path)
    try:
        return document.page_count
    finally:
        document.close()


def _page_text(document: fitz.Document, page_no: int, *, max_chars: int) -> str:
    page_index = max(0, min(document.page_count - 1, page_no - 1))
    text = document.load_page(page_index).get_text("text")
    normalized = " ".join(text.split())
    return normalized[:max_chars]
