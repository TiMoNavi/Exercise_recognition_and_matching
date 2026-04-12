from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(slots=True)
class Stage5Context:
    output_dir: Path
    book_root: Path
    match_dir: Path
    source_snapshot_dir: Path
    result_dir: Path

    @property
    def book_name(self) -> str:
        return self.book_root.name

    @property
    def matched_pairs_path(self) -> Path:
        return self.match_dir / "matched_pairs.json"

    @property
    def aggregated_json_path(self) -> Path:
        return self.result_dir / f"{self.book_name}-习题合集.json"

    @property
    def preview_path(self) -> Path:
        return self.result_dir / f"{self.book_name}-md预览.md"

    @property
    def record_path(self) -> Path:
        return self.result_dir / "stage5_record.json"

    @property
    def source_snapshot_manifest_path(self) -> Path:
        return self.match_dir / "source_snapshot_manifest.json"

    @property
    def full_transcription_dir(self) -> Path:
        return self.result_dir / "整本书转录"
