from __future__ import annotations

from pathlib import Path
from typing import Sequence

from common.page_naming import page_sort_key, try_parse_page_number
from stage1.json_io import write_json
from stage3.figure_cropping.cropper import crop_figure_assets
from stage3.models import FigureAnchorHint, Stage3Context


def run_folder_crop_test(
    *,
    page_dir: Path,
    output_dir: Path,
    doc_kind: str = "question",
    outline_id: str | None = None,
    default_anchors: Sequence[FigureAnchorHint] | None = None,
    anchors_by_page: dict[str, Sequence[FigureAnchorHint]] | None = None,
    detector_backend: str = "paddle_layout",
    detector_device: str | None = None,
) -> dict[str, object]:
    page_dir = page_dir.resolve()
    output_dir = output_dir.resolve()
    if not page_dir.is_dir():
        raise FileNotFoundError(f"Page directory not found: {page_dir}")

    page_paths = sorted(page_dir.glob("*.png"), key=page_sort_key)
    if not page_paths:
        raise FileNotFoundError(f"No png pages found in {page_dir}")

    output_dir.mkdir(parents=True, exist_ok=True)
    context = _build_test_context(page_dir=page_dir, output_dir=output_dir, doc_kind=doc_kind)
    normalized_default = [anchor for anchor in (default_anchors or []) if isinstance(anchor, FigureAnchorHint)]
    normalized_by_page = {
        str(page_name): [anchor for anchor in anchors if isinstance(anchor, FigureAnchorHint)]
        for page_name, anchors in dict(anchors_by_page or {}).items()
    }

    figure_assets = []
    page_results: list[dict[str, object]] = []
    figure_counter = 0
    for index, page_path in enumerate(page_paths, start=1):
        page_no = try_parse_page_number(page_path.name)
        if page_no is None:
            page_no = index
        page_anchors = normalized_by_page.get(page_path.name)
        if page_anchors is None:
            page_anchors = normalized_default
        if not page_anchors:
            page_results.append(
                {
                    "page_name": page_path.name,
                    "page_no": page_no,
                    "anchor_count": 0,
                    "figure_ids": [],
                }
            )
            continue
        assets, figure_ids, figure_counter = crop_figure_assets(
            context=context,
            page_path=page_path,
            doc_kind=doc_kind,
            page_no=page_no,
            outline_id=outline_id,
            figure_counter=figure_counter,
            anchors=[anchor.to_payload() for anchor in page_anchors],
            detector_backend=detector_backend,
            detector_device=detector_device,
        )
        figure_assets.extend(assets)
        page_results.append(
            {
                "page_name": page_path.name,
                "page_no": page_no,
                "anchor_count": len(page_anchors),
                "figure_ids": figure_ids,
            }
        )

    write_json(context.figure_assets_path, figure_assets)
    summary = {
        "status": "completed",
        "doc_kind": doc_kind,
        "detector_backend": detector_backend,
        "detector_device": detector_device,
        "page_dir": str(page_dir),
        "output_dir": str(output_dir),
        "page_count": len(page_paths),
        "figure_count": len(figure_assets),
        "figure_assets_path": str(context.figure_assets_path),
        "page_results": page_results,
    }
    write_json(output_dir / "crop_test_summary.json", summary)
    return summary


def _build_test_context(*, page_dir: Path, output_dir: Path, doc_kind: str) -> Stage3Context:
    placeholder = output_dir / "_crop_test_placeholder.md"
    return Stage3Context(
        book_name=f"{page_dir.name}_{doc_kind}_crop_test",
        question_dir=page_dir,
        answer_dir=page_dir,
        skeleton_md=placeholder,
        output_root=output_dir.parent,
        output_book_root=output_dir.parent,
        output_dir=output_dir,
        record_path=output_dir / "crop_test_record.json",
        provider_profile=None,
        question_pages=[],
        answer_pages=[],
        book_summary="Standalone figure crop test run.",
        run_signature={
            "page_dir": str(page_dir),
            "output_dir": str(output_dir),
            "doc_kind": doc_kind,
        },
    )
