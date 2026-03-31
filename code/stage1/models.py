from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path


class DocKind(str, Enum):
    QUESTION = "question"
    ANSWER = "answer"

    @property
    def cn_suffix(self) -> str:
        return "习题" if self is DocKind.QUESTION else "答案"

    @classmethod
    def from_value(cls, value: str) -> "DocKind":
        normalized = value.strip().lower()
        if normalized == cls.QUESTION.value:
            return cls.QUESTION
        if normalized == cls.ANSWER.value:
            return cls.ANSWER
        raise ValueError(f"Unsupported doc kind: {value}")


@dataclass(slots=True)
class BookInput:
    book_name: str
    question_pdf: Path | None = None
    answer_pdf: Path | None = None
    warnings: list[str] = field(default_factory=list)

    @property
    def is_valid(self) -> bool:
        return self.question_pdf is not None or self.answer_pdf is not None

    def iter_docs(self) -> list["DocInput"]:
        docs: list[DocInput] = []
        if self.question_pdf is not None:
            docs.append(DocInput(book_name=self.book_name, doc_kind=DocKind.QUESTION, pdf_path=self.question_pdf))
        if self.answer_pdf is not None:
            docs.append(DocInput(book_name=self.book_name, doc_kind=DocKind.ANSWER, pdf_path=self.answer_pdf))
        return docs


@dataclass(slots=True)
class DocInput:
    book_name: str
    doc_kind: DocKind
    pdf_path: Path

    @property
    def doc_dir_name(self) -> str:
        return f"{self.book_name}_{self.doc_kind.cn_suffix}"


@dataclass(slots=True)
class RenderedPage:
    page_no: int
    image_path: Path
    rendered_pdf_page_no: int
    original_page_no: int
    image_width_px: int | None = None
    image_height_px: int | None = None
    render_dpi: int | None = None
    max_page_long_edge_px: int | None = None

    @property
    def page_name(self) -> str:
        return self.image_path.name


@dataclass(slots=True)
class FrontScanRecord:
    page_name: str
    page_no: int
    image_path: Path
    page_role: str
    is_first_content_page: bool
    printed_page_no: int | None
    short_title: str
    reason_codes: list[str] = field(default_factory=list)
    confidence: float = 0.0
    toc_entries: list[str] = field(default_factory=list)


@dataclass(slots=True)
class TailScanRecord:
    page_name: str
    page_no: int
    image_path: Path
    page_role: str
    short_title: str
    reason_codes: list[str] = field(default_factory=list)
    confidence: float = 0.0


@dataclass(slots=True)
class OffsetEvidence:
    page_name: str
    page_no: int
    page_role: str
    printed_page_no: int
    offset: int
    is_first_content_page: bool


@dataclass(slots=True)
class OffsetDecision:
    selected_offset: int | None
    status: str
    selected_reason: str
    evidence_pages: list[OffsetEvidence] = field(default_factory=list)


@dataclass(slots=True)
class CatalogueSplitResult:
    catalogue_manifest_path: Path
    catalogue_dir: Path
    catalogue_page_count: int
    moved_page_nos: list[int] = field(default_factory=list)


@dataclass(slots=True)
class ArchiveResult:
    archive_manifest_path: Path
    archive_dir: Path
    archived_page_count: int
    archived_page_nos: list[int] = field(default_factory=list)


@dataclass(slots=True)
class DocProcessResult:
    doc_kind: DocKind
    pdf_path: Path
    doc_dir: Path
    pages_manifest_path: Path
    prefix_scan_path: Path
    suffix_scan_path: Path
    page_no_offset_path: Path
    catalogue_split_path: Path | None = None
    irrelevant_pages_path: Path | None = None
    catalogue_page_count: int = 0
    irrelevant_page_count: int = 0
    page_no_offset: int | None = None
    renumbering_status: str = "pending"
    filename_page_no_is_corrected: bool = False
    render_dpi: int | None = None
    max_page_long_edge_px: int | None = None
    warnings: list[str] = field(default_factory=list)
    prefix_records: list[FrontScanRecord] = field(default_factory=list)
    suffix_records: list[TailScanRecord] = field(default_factory=list)
