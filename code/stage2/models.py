from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass(slots=True)
class Stage2Context:
    book_root: Path
    output_book_root: Path
    output_dir: Path
    raw_dir: Path
    record_path: Path
    book_name: str
    catalogue_dir: Path
    catalogue_manifest_path: Path | None
    stage1_manifest_path: Path | None
    provider_profile: str | None
    source_pages: list[Path] = field(default_factory=list)
    catalogue_page_count: int = 0
    has_real_catalogue: bool = False
    stage1_manifest: dict[str, Any] = field(default_factory=dict)
    catalogue_manifest: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class PageExtraction:
    page_name: str
    source_path: Path
    markdown_path: Path
    markdown: str
    warnings: list[str] = field(default_factory=list)


@dataclass(slots=True)
class Stage2RunRecord:
    book_root: Path
    output_book_root: Path
    output_dir: Path
    record_path: Path
    provider_profile: str | None
    started_at: str
    finished_at: str | None = None
    overall_status: str = "running"
    source_pages: list[Path] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    phase_results: dict[str, dict[str, Any]] = field(default_factory=dict)
    summary: dict[str, Any] = field(default_factory=dict)
