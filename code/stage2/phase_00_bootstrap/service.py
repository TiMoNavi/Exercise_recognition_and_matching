from __future__ import annotations

from pathlib import Path

from stage1.json_io import read_json
from stage2.models import Stage2Context, Stage2RunRecord
from stage2.page_naming import catalogue_page_sort_key
from stage2.record import utc_now_iso, write_record


def bootstrap_run(
    *,
    book_root: Path,
    output_book_root: Path,
    provider_profile: str | None,
) -> tuple[Stage2Context, Stage2RunRecord]:
    book_root = book_root.resolve()
    output_book_root = output_book_root.resolve()
    book_name = book_root.name
    output_dir = output_book_root / "02_dictionary"
    raw_dir = output_dir / "raw_dictionary_md"
    output_dir.mkdir(parents=True, exist_ok=True)
    raw_dir.mkdir(parents=True, exist_ok=True)

    catalogue_dir = book_root / "00_cut_raw_image" / f"{book_name}_目录"
    if not catalogue_dir.exists():
        raise RuntimeError(f"Catalogue directory was not found: {catalogue_dir}")

    source_pages = sorted(catalogue_dir.glob("*.png"), key=catalogue_page_sort_key)
    if not source_pages:
        raise RuntimeError(f"No catalogue page images were found in: {catalogue_dir}")

    stage1_manifest_path = book_root / "01_manifest" / "stage1_manifest.json"
    stage1_manifest = read_json(stage1_manifest_path) if stage1_manifest_path.exists() else {}

    catalogue_manifest_path = catalogue_dir / "catalogue_manifest.json"
    catalogue_manifest = read_json(catalogue_manifest_path) if catalogue_manifest_path.exists() else {}
    raw_catalogue_page_count = catalogue_manifest.get("catalogue_page_count")
    if raw_catalogue_page_count is None:
        raw_catalogue_page_count = len(source_pages)
    catalogue_page_count = int(raw_catalogue_page_count)

    context = Stage2Context(
        book_root=book_root,
        output_book_root=output_book_root,
        output_dir=output_dir,
        raw_dir=raw_dir,
        record_path=output_dir / "stage2_record.json",
        book_name=book_name,
        catalogue_dir=catalogue_dir,
        catalogue_manifest_path=catalogue_manifest_path if catalogue_manifest_path.exists() else None,
        stage1_manifest_path=stage1_manifest_path if stage1_manifest_path.exists() else None,
        provider_profile=provider_profile,
        source_pages=source_pages,
        catalogue_page_count=catalogue_page_count,
        has_real_catalogue=catalogue_page_count > 0,
        stage1_manifest=stage1_manifest,
        catalogue_manifest=catalogue_manifest,
    )
    record = Stage2RunRecord(
        book_root=book_root,
        output_book_root=output_book_root,
        output_dir=output_dir,
        record_path=context.record_path,
        provider_profile=provider_profile,
        started_at=utc_now_iso(),
        source_pages=source_pages,
    )
    if not context.has_real_catalogue:
        record.warnings.append("No real catalogue pages were found; a single-level directory will be generated.")
    if context.stage1_manifest_path is not None:
        record.warnings.append(
            "Stage1 manifest absolute paths are treated as advisory only; stage2 resolves pages from the current book root."
        )
    write_record(record)
    return context, record
