from __future__ import annotations

import argparse
import json
from pathlib import Path

from _bootstrap import bootstrap

bootstrap()

from stage3.figure_cropping.folder_test import run_folder_crop_test
from stage3.models import FigureAnchorHint


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run the stage3 figure cropper on a single page-image folder.")
    parser.add_argument("--page-dir", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--doc-kind", type=str, default="question")
    parser.add_argument("--outline-id", type=str, default=None)
    parser.add_argument("--anchors-json", type=Path, default=None)
    parser.add_argument("--label", type=str, default="folder_test_figure")
    parser.add_argument("--position-hint", type=str, default="middle_right")
    parser.add_argument("--size-hint", type=str, default="medium")
    parser.add_argument("--layout-hint", type=str, default="single_figure")
    parser.add_argument("--nearby-text", type=str, default="")
    parser.add_argument("--confidence", type=float, default=0.85)
    parser.add_argument("--detector-backend", type=str, default="paddle_layout")
    parser.add_argument("--detector-device", type=str, default=None)
    return parser.parse_args()


def main() -> None:
    args = _parse_args()
    default_anchors = [
        FigureAnchorHint(
            label=args.label,
            position_hint=args.position_hint,
            size_hint=args.size_hint,
            layout_hint=args.layout_hint,
            nearby_text=args.nearby_text,
            confidence=args.confidence,
        )
    ]
    anchors_by_page = {}
    if args.anchors_json is not None:
        default_anchors, anchors_by_page = _load_anchors_json(args.anchors_json)

    summary = run_folder_crop_test(
        page_dir=args.page_dir,
        output_dir=args.output_dir,
        doc_kind=args.doc_kind,
        outline_id=args.outline_id,
        default_anchors=default_anchors,
        anchors_by_page=anchors_by_page,
        detector_backend=args.detector_backend,
        detector_device=args.detector_device,
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))


def _load_anchors_json(path: Path) -> tuple[list[FigureAnchorHint], dict[str, list[FigureAnchorHint]]]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    default_payload = []
    pages_payload = {}
    if isinstance(payload, dict):
        if isinstance(payload.get("default"), list):
            default_payload = payload.get("default", [])
        if isinstance(payload.get("pages"), dict):
            pages_payload = payload.get("pages", {})
        elif not pages_payload:
            pages_payload = {
                key: value
                for key, value in payload.items()
                if key != "default" and isinstance(value, list)
            }
    default_anchors = _normalize_anchor_list(default_payload)
    anchors_by_page = {
        str(page_name): _normalize_anchor_list(anchor_payloads)
        for page_name, anchor_payloads in dict(pages_payload).items()
    }
    return default_anchors, anchors_by_page


def _normalize_anchor_list(value: object) -> list[FigureAnchorHint]:
    if not isinstance(value, list):
        return []
    anchors: list[FigureAnchorHint] = []
    for item in value:
        anchor = FigureAnchorHint.from_payload(item)
        if anchor is not None:
            anchors.append(anchor)
    return anchors


if __name__ == "__main__":
    main()
