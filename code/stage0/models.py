from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Callable

from GPT.client import StructuredModelClient


class Stage0Status(str, Enum):
    PENDING = "pending"
    READY = "ready"
    MATCHED = "matched"
    UNMATCHED = "unmatched"
    NEEDS_SPLIT = "needs_split"
    MANUAL_REVIEW = "manual_review"
    COMPLETED = "completed"
    FAILED = "failed"


class DocRole(str, Enum):
    QUESTION = "question"
    ANSWER = "answer"
    QUESTION_AND_ANSWER = "question_and_answer"
    UNKNOWN = "unknown"

    @property
    def cn_suffix(self) -> str:
        if self is DocRole.QUESTION:
            return "习题"
        if self is DocRole.ANSWER:
            return "答案"
        return self.value


@dataclass(slots=True)
class FileConversionRecord:
    source_path: Path
    output_path: Path | None
    status: str
    strategy: str
    deleted_original: bool
    error: str | None = None


@dataclass(slots=True)
class PdfSample:
    pdf_path: Path
    page_count: int
    first_page_text: str
    last_page_text: str
    probe_page_no: int
    probe_page_text: str
    body_page_no: int
    body_page_text: str


@dataclass(slots=True)
class TopLevelUnit:
    unit_id: str
    source_path: Path
    unit_type: str
    original_name: str


@dataclass(slots=True)
class PreparedUnit:
    unit_id: str
    source_path: Path
    unit_type: str
    original_name: str
    pdf_paths: list[Path] = field(default_factory=list)
    samples: list[PdfSample] = field(default_factory=list)
    conversion_records: list[FileConversionRecord] = field(default_factory=list)
    status: Stage0Status = Stage0Status.PENDING
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


@dataclass(slots=True)
class ClassifiedUnit:
    unit_id: str
    source_path: Path
    unit_type: str
    original_name: str
    pdf_paths: list[Path] = field(default_factory=list)
    samples: list[PdfSample] = field(default_factory=list)
    conversion_records: list[FileConversionRecord] = field(default_factory=list)
    status: Stage0Status = Stage0Status.PENDING
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    canonical_name: str | None = None
    role: DocRole = DocRole.UNKNOWN
    confidence: float = 0.0
    classification_reason: str = ""
    detected_by_double_probe: bool = False
    alias_names: list[str] = field(default_factory=list)
    classification_source: str = ""


@dataclass(slots=True)
class MergePlan:
    canonical_name: str
    doc_role: DocRole
    input_pdfs: list[Path] = field(default_factory=list)
    ordered_pdfs: list[Path] = field(default_factory=list)
    output_pdf: Path | None = None
    status: str = "pending"
    reason: str = ""
    ordering_details: list[dict[str, Any]] = field(default_factory=list)


@dataclass(slots=True)
class SplitPlan:
    canonical_name: str
    source_pdf: Path
    question_output_pdf: Path | None = None
    answer_output_pdf: Path | None = None
    boundary_after_page: int | None = None
    status: str = "pending"
    reason: str = ""
    probe_front_page_no: int | None = None
    probe_tail_page_no: int | None = None
    boundary_steps: list[int] = field(default_factory=list)


@dataclass(slots=True)
class BookGroup:
    canonical_name: str
    alias_names: list[str] = field(default_factory=list)
    association_type: str = ""
    question_units: list[ClassifiedUnit] = field(default_factory=list)
    answer_units: list[ClassifiedUnit] = field(default_factory=list)
    question_and_answer_units: list[ClassifiedUnit] = field(default_factory=list)
    pairing_confidence: float = 0.0
    pairing_reason: str = ""
    status: Stage0Status = Stage0Status.PENDING
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    merge_plans: list[MergePlan] = field(default_factory=list)
    split_plans: list[SplitPlan] = field(default_factory=list)
    question_outputs: list[Path] = field(default_factory=list)
    answer_outputs: list[Path] = field(default_factory=list)
    final_question_pdf: Path | None = None
    final_answer_pdf: Path | None = None
    output_dir: Path | None = None

    def all_units(self) -> list[ClassifiedUnit]:
        return [
            *self.question_units,
            *self.answer_units,
            *self.question_and_answer_units,
        ]


@dataclass(slots=True)
class Stage0Context:
    input_root: Path
    workspace_root: Path
    run_root: Path
    temp_root: Path
    merge_root: Path
    split_root: Path
    trash_root: Path
    record_path: Path
    provider_profile: str | None
    model_client: StructuredModelClient
    model_client_factory: Callable[[], StructuredModelClient] | None = None
    workers: int = 1


@dataclass(slots=True)
class Stage0RunRecord:
    input_root: Path
    workspace_root: Path
    record_path: Path
    provider_profile: str | None
    started_at: str
    finished_at: str | None = None
    overall_status: str = "running"
    workers: int = 1
    current_phase: str = ""
    last_error_message: str = ""
    phase_results: dict[str, dict[str, Any]] = field(default_factory=dict)
    units: list[PreparedUnit | ClassifiedUnit] = field(default_factory=list)
    groups: list[BookGroup] = field(default_factory=list)
    progress: dict[str, Any] = field(default_factory=dict)
    summary: dict[str, Any] = field(default_factory=dict)
