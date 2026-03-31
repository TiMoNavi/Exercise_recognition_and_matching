from __future__ import annotations

from pathlib import Path

from stage2.models import PageExtraction, Stage2Context, Stage2RunRecord
from stage2.record import finish_phase, start_phase


def run(
    context: Stage2Context,
    record: Stage2RunRecord,
    *,
    page_extractions: list[PageExtraction],
) -> Path:
    phase_name = "phase_20_merge_raw_dictionary"
    start_phase(record, phase_name, "merging raw catalogue markdown")

    merged_path = context.raw_dir / "merged_raw_dictionary.md"
    lines: list[str] = []
    for extraction in page_extractions:
        lines.append(f"<!-- source: {extraction.page_name} -->")
        lines.append(extraction.markdown.rstrip())
        lines.append("")

    merged_text = "\n".join(lines).rstrip()
    if merged_text:
        merged_text = f"{merged_text}\n"
    merged_path.write_text(merged_text, encoding="utf-8")

    finish_phase(
        record,
        phase_name,
        status="completed",
        message="merged raw catalogue markdown",
        details={"merged_path": str(merged_path), "page_count": len(page_extractions)},
    )
    return merged_path
