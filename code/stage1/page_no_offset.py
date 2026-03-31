from __future__ import annotations

from collections import Counter
from pathlib import Path

from common.page_naming import build_page_filename
from stage1.json_io import write_json
from stage1.models import FrontScanRecord, OffsetDecision, OffsetEvidence, RenderedPage
from stage1.render import read_pages_manifest, write_pages_manifest

PAGE_NO_OFFSET_FILENAME = "page_no_offset.json"


def calculate_page_no_offset(records: list[FrontScanRecord]) -> OffsetDecision:
    evidence_pages = [
        OffsetEvidence(
            page_name=record.page_name,
            page_no=record.page_no,
            page_role=record.page_role,
            printed_page_no=int(record.printed_page_no),
            offset=record.page_no - int(record.printed_page_no),
            is_first_content_page=record.is_first_content_page,
        )
        for record in records
        if record.printed_page_no is not None and record.page_role in {"toc", "exercise_start"}
    ]
    if not evidence_pages:
        return OffsetDecision(
            selected_offset=None,
            status="no_evidence",
            selected_reason="No prefix page exposed both a usable role and printed page number.",
            evidence_pages=[],
        )

    first_content_candidates = sorted(
        [
            evidence
            for evidence in evidence_pages
            if evidence.page_role == "exercise_start" and evidence.is_first_content_page
        ],
        key=lambda item: item.page_no,
    )
    if first_content_candidates:
        selected = first_content_candidates[0]
        return OffsetDecision(
            selected_offset=selected.offset,
            status="selected",
            selected_reason="Selected earliest exercise_start page with is_first_content_page=true.",
            evidence_pages=evidence_pages,
        )

    exercise_start_candidates = sorted(
        [evidence for evidence in evidence_pages if evidence.page_role == "exercise_start"],
        key=lambda item: item.page_no,
    )
    if exercise_start_candidates:
        selected = exercise_start_candidates[0]
        return OffsetDecision(
            selected_offset=selected.offset,
            status="selected",
            selected_reason="Selected earliest exercise_start page.",
            evidence_pages=evidence_pages,
        )

    counts = Counter(evidence.offset for evidence in evidence_pages)
    most_common_count = counts.most_common(1)[0][1]
    tied_offsets = {offset for offset, count in counts.items() if count == most_common_count}
    selected = sorted(
        [evidence for evidence in evidence_pages if evidence.offset in tied_offsets],
        key=lambda item: (item.page_no, item.offset),
    )[0]
    return OffsetDecision(
        selected_offset=selected.offset,
        status="selected",
        selected_reason="Selected most common offset across toc/exercise_start evidence.",
        evidence_pages=evidence_pages,
    )


def apply_page_no_offset(doc_dir: Path, decision: OffsetDecision) -> tuple[list[RenderedPage], str]:
    output_path = doc_dir / PAGE_NO_OFFSET_FILENAME
    if decision.selected_offset is None:
        write_json(
            output_path,
            {
                "page_no_offset": None,
                "status": "skipped_no_evidence",
                "selected_reason": decision.selected_reason,
                "evidence_pages": decision.evidence_pages,
            },
        )
        return read_pages_manifest(doc_dir), "skipped_no_evidence"

    if decision.selected_offset == 0:
        pages = read_pages_manifest(doc_dir)
        write_json(
            output_path,
            {
                "page_no_offset": 0,
                "status": "already_aligned",
                "selected_reason": decision.selected_reason,
                "evidence_pages": decision.evidence_pages,
            },
        )
        return pages, "already_aligned"

    pages = read_pages_manifest(doc_dir)
    temp_paths: dict[Path, Path] = {}
    for page in pages:
        old_path = page.image_path
        temp_path = old_path.with_name(f"{old_path.name}.renaming")
        old_path.rename(temp_path)
        temp_paths[old_path] = temp_path

    renamed_pages: list[RenderedPage] = []
    for page in pages:
        old_path = page.image_path
        temp_path = temp_paths[old_path]
        new_page_no = page.page_no - decision.selected_offset
        new_path = doc_dir / build_page_filename(new_page_no)
        temp_path.rename(new_path)
        renamed_pages.append(
            RenderedPage(
                page_no=new_page_no,
                image_path=new_path.resolve(),
                rendered_pdf_page_no=page.rendered_pdf_page_no,
                original_page_no=page.original_page_no,
                image_width_px=page.image_width_px,
                image_height_px=page.image_height_px,
                render_dpi=page.render_dpi,
                max_page_long_edge_px=page.max_page_long_edge_px,
            )
        )

    write_pages_manifest(doc_dir, renamed_pages)
    write_json(
        output_path,
        {
            "page_no_offset": decision.selected_offset,
            "status": "renamed",
            "selected_reason": decision.selected_reason,
            "evidence_pages": decision.evidence_pages,
        },
    )
    return sorted(renamed_pages, key=lambda item: item.page_no), "renamed"
