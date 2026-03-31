from __future__ import annotations

import json
import shutil
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from shutil import copy2
from typing import Any, Sequence

import cv2
import numpy as np

from GPT.client.responses_client import StructuredModelClient
from stage3.figure_cropping.detection import (
    PreparedPage,
    detect_figure_candidates,
    detect_page_layout,
    map_detection_bbox_to_original,
    measure_candidate,
    prepare_page_for_detection,
)
from stage3.figure_cropping.localize import localize_anchors_with_model
from stage3.figure_cropping.paddle_layout import DEFAULT_PADDLE_DEVICE, PADDLE_LAYOUT_MODEL_NAME, detect_layout_boxes
from stage3.models import (
    CropDecision,
    DetectedLayoutBox,
    FigureAnchorHint,
    FigureAsset,
    FigureCandidate,
    PageLayout,
    Stage3Context,
)

DEFAULT_DETECTOR_BACKEND = "paddle_layout"
DETECTOR_BACKENDS = {DEFAULT_DETECTOR_BACKEND, "opencv_legacy"}
PADDLE_ACCEPT_THRESHOLD = 0.55
RESCUE_ACCEPT_THRESHOLD = 0.45
RESCUE_DETECTOR_SCORE_FLOOR = 0.30
STRICT_MISS_RESCUE_MIN_STRICT_IOF = 0.45
STRICT_MISS_RESCUE_MIN_CAPTION_IOF = 0.60
COARSE_BBOX_MIN_CONFIDENCE_FOR_HINT = 0.40
BALANCED_ACCEPT_THRESHOLD = 0.60
BALANCED_BORDERLINE_THRESHOLD = 0.52
PADDLE_PRIMARY_LABELS = {"figure", "image", "chart"}
PADDLE_CAPTION_LABELS = {"figure_caption", "figure_title"}
PADDLE_EXCLUDED_LABELS = {
    "table",
    "table_caption",
    "formula",
    "formula_number",
    "header_image",
    "footer_image",
    "header",
    "footer",
    "page_number",
    "seal",
    "sidebar_text",
}


@dataclass(slots=True)
class CandidateGateResult:
    is_eligible: bool
    reasons: list[str] = field(default_factory=list)
    iof_candidate: float = 0.0
    center_in_roi: bool = False


@dataclass(slots=True)
class CaptionMatch:
    box: DetectedLayoutBox | None = None
    score: float = 0.0
    horizontal_overlap: float = 0.0
    vertical_gap: int = 0


@dataclass(slots=True)
class DetectorRun:
    backend: str
    model_name: str = ""
    device: str | None = None
    raw_boxes: list[DetectedLayoutBox] = field(default_factory=list)
    primary_boxes: list[DetectedLayoutBox] = field(default_factory=list)
    caption_boxes: list[DetectedLayoutBox] = field(default_factory=list)
    candidates: list[FigureCandidate] = field(default_factory=list)
    excluded_boxes: list[dict[str, Any]] = field(default_factory=list)


@dataclass(slots=True)
class PaddleStageResult:
    stage_name: str
    roi_bbox: list[int]
    eligible_items: list[dict[str, Any]] = field(default_factory=list)
    excluded_boxes: list[dict[str, Any]] = field(default_factory=list)
    caption_matches: list[dict[str, Any]] = field(default_factory=list)
    best_item: dict[str, Any] | None = None


def crop_figure_assets(
    *,
    context: Stage3Context,
    page_path: Path,
    doc_kind: str,
    page_no: int,
    outline_id: str | None,
    figure_counter: int,
    anchors: object,
    detector_backend: str = DEFAULT_DETECTOR_BACKEND,
    detector_device: str | None = None,
    localization_model_client_factory: Callable[[], StructuredModelClient] | None = None,
    localization_model_request_output_path: Path | None = None,
) -> tuple[list[FigureAsset], list[str], int]:
    normalized_anchors = _normalize_anchors(anchors)
    if not normalized_anchors:
        return [], [], figure_counter
    normalized_anchors = localize_anchors_with_model(
        doc_kind=doc_kind,
        page_path=page_path,
        page_no=page_no,
        anchors=normalized_anchors,
        model_client_factory=localization_model_client_factory,
        model_request_output_path=localization_model_request_output_path,
    )

    page = prepare_page_for_detection(page_path)
    layout = detect_page_layout(page)
    normalized_backend = _normalize_detector_backend(detector_backend)
    detector_run = _prepare_detector_run(
        page,
        layout,
        detector_backend=normalized_backend,
        detector_device=detector_device,
    )

    figure_assets: list[FigureAsset] = []
    figure_ids: list[str] = []
    next_counter = figure_counter
    occupied_candidate_bboxes: list[list[int]] = []
    for anchor in normalized_anchors:
        next_counter += 1
        figure_id = f"{doc_kind}_fig_{next_counter:04d}"
        relative_path = f"figures/{doc_kind}/{page_path.stem}_{next_counter:04d}.png"
        target_path = context.output_dir / relative_path
        target_path.parent.mkdir(parents=True, exist_ok=True)

        decision = _select_crop_decision(
            page,
            layout,
            detector_run,
            anchor,
            occupied_candidate_bboxes=occupied_candidate_bboxes,
        )
        crop_strategy = decision.crop_strategy
        asset_kind = "page_placeholder"
        bbox_px: list[int] | None = None
        crop_confidence: float | None = None

        if decision.bbox_px is not None:
            if decision.candidate_bbox_px is not None:
                occupied_candidate_bboxes.append(list(decision.candidate_bbox_px))
            original_bbox = map_detection_bbox_to_original(page, decision.bbox_px)
            backend_strategy = _crop_with_backend(page_path, target_path, original_bbox)
            crop_strategy = "|".join(part for part in [crop_strategy, backend_strategy] if part)
            asset_kind = "cropped_from_page"
            bbox_px = original_bbox
            crop_confidence = decision.crop_confidence
        else:
            copy2(page_path, target_path)
            crop_strategy = crop_strategy or "page_copy_placeholder"

        figure_asset = FigureAsset(
            figure_id=figure_id,
            doc_kind=doc_kind,
            source_page_name=page_path.name,
            source_page_no=page_no,
            outline_id=outline_id,
            position_hint=anchor.position_hint,
            label=anchor.label,
            relative_path=relative_path,
            asset_kind=asset_kind,
            bbox_px=bbox_px,
            crop_confidence=crop_confidence,
            crop_strategy=crop_strategy,
            fallback_reason=decision.fallback_reason,
            anchor_payload=anchor.to_payload(),
        )
        figure_assets.append(figure_asset)
        figure_ids.append(figure_id)
        _write_debug_bundle(
            context=context,
            page=page,
            layout=layout,
            detector_run=detector_run,
            figure_id=figure_id,
            doc_kind=doc_kind,
            anchor=anchor,
            decision=decision,
            target_path=target_path,
        )

    return figure_assets, figure_ids, next_counter


def _normalize_anchors(anchors: object) -> list[FigureAnchorHint]:
    if not isinstance(anchors, Sequence) or isinstance(anchors, (str, bytes)):
        return []
    normalized: list[FigureAnchorHint] = []
    for raw_anchor in anchors:
        anchor = FigureAnchorHint.from_payload(raw_anchor)
        if anchor is None:
            continue
        if not anchor.position_hint:
            continue
        normalized.append(anchor)
    return normalized


def _normalize_detector_backend(value: object) -> str:
    normalized = str(value or DEFAULT_DETECTOR_BACKEND).strip().lower() or DEFAULT_DETECTOR_BACKEND
    if normalized not in DETECTOR_BACKENDS:
        raise ValueError(f"Unsupported detector backend: {value}")
    return normalized


def _prepare_detector_run(
    page: PreparedPage,
    layout: PageLayout,
    *,
    detector_backend: str,
    detector_device: str | None,
) -> DetectorRun:
    if detector_backend == "opencv_legacy":
        return DetectorRun(
            backend="opencv_legacy",
            candidates=detect_figure_candidates(page, layout),
        )
    return _build_paddle_detector_run(page, layout, detector_device=detector_device)


def _build_paddle_detector_run(
    page: PreparedPage,
    layout: PageLayout,
    *,
    detector_device: str | None,
) -> DetectorRun:
    raw_boxes, model_name, actual_device = detect_layout_boxes(page, device=detector_device)
    primary_boxes: list[DetectedLayoutBox] = []
    caption_boxes: list[DetectedLayoutBox] = []
    pending_primary_boxes: list[tuple[str, DetectedLayoutBox]] = []
    candidates: list[FigureCandidate] = []
    excluded_boxes: list[dict[str, Any]] = []

    for raw_box in raw_boxes:
        normalized_label = _normalize_layout_label(raw_box.label)
        if normalized_label in PADDLE_PRIMARY_LABELS:
            primary_boxes.append(raw_box)
            pending_primary_boxes.append((normalized_label, raw_box))
            continue
        if normalized_label in PADDLE_CAPTION_LABELS:
            caption_boxes.append(raw_box)
            continue
        if normalized_label in PADDLE_EXCLUDED_LABELS:
            _append_excluded_box(excluded_boxes, raw_box, "excluded_label")
            continue
        _append_excluded_box(excluded_boxes, raw_box, "non_target_label")

    for normalized_label, raw_box in pending_primary_boxes:
        candidate = measure_candidate(page, layout, raw_box.bbox_px, source_kind=f"paddle_{normalized_label}")
        if candidate is None:
            candidate = _retry_caption_attached_primary_candidate(
                page,
                layout,
                raw_box,
                caption_boxes,
                normalized_label=normalized_label,
            )
        if candidate is None:
            _append_excluded_box(excluded_boxes, raw_box, "invalid_candidate_metrics")
            continue
        candidate.detector_label = normalized_label
        candidate.detector_score = raw_box.score
        candidates.append(candidate)

    return DetectorRun(
        backend=DEFAULT_DETECTOR_BACKEND,
        model_name=model_name,
        device=actual_device,
        raw_boxes=raw_boxes,
        primary_boxes=primary_boxes,
        caption_boxes=caption_boxes,
        candidates=candidates,
        excluded_boxes=excluded_boxes,
    )


def _retry_caption_attached_primary_candidate(
    page: PreparedPage,
    layout: PageLayout,
    raw_box: DetectedLayoutBox,
    caption_boxes: Sequence[DetectedLayoutBox],
    *,
    normalized_label: str,
) -> FigureCandidate | None:
    if normalized_label != "image":
        return None
    if raw_box.score < 0.80:
        return None

    matched_caption = _find_nearby_caption_box(raw_box.bbox_px, caption_boxes, page_h=page.foreground_mask.shape[0])
    if matched_caption is None:
        return None

    expanded_bbox = _expand_bbox_for_caption_retry(
        raw_box.bbox_px,
        matched_caption.bbox_px,
        content_bbox=layout.content_bbox,
        page_w=page.foreground_mask.shape[1],
        page_h=page.foreground_mask.shape[0],
    )
    candidate = measure_candidate(
        page,
        layout,
        expanded_bbox,
        source_kind=f"paddle_{normalized_label}_caption_relaxed",
    )
    return candidate


def _find_nearby_caption_box(
    candidate_bbox: list[int],
    caption_boxes: Sequence[DetectedLayoutBox],
    *,
    page_h: int,
) -> DetectedLayoutBox | None:
    best_box: DetectedLayoutBox | None = None
    best_gap: int | None = None
    candidate_left, candidate_top, candidate_right, candidate_bottom = candidate_bbox
    max_gap = int(round(page_h * 0.08))
    for caption_box in caption_boxes:
        caption_left, caption_top, caption_right, caption_bottom = caption_box.bbox_px
        horizontal_overlap = _axis_overlap_ratio(candidate_left, candidate_right, caption_left, caption_right)
        if horizontal_overlap < 0.45:
            continue
        if caption_bottom <= candidate_top:
            vertical_gap = candidate_top - caption_bottom
        elif caption_top >= candidate_bottom:
            vertical_gap = caption_top - candidate_bottom
        else:
            vertical_gap = 0
        if vertical_gap > max_gap:
            continue
        if best_box is None or best_gap is None or vertical_gap < best_gap:
            best_box = caption_box
            best_gap = vertical_gap
    return best_box


def _expand_bbox_for_caption_retry(
    candidate_bbox: list[int],
    caption_bbox: list[int],
    *,
    content_bbox: list[int],
    page_w: int,
    page_h: int,
) -> list[int]:
    left, top, right, bottom = candidate_bbox
    content_left, content_top, content_right, content_bottom = content_bbox
    width = max(1, right - left)
    height = max(1, bottom - top)
    pad_x = max(12, int(round(width * 0.10)), int(round(page_w * 0.008)))
    pad_y = max(16, int(round(height * 0.25)), int(round(page_h * 0.012)))
    expanded = [
        max(content_left, left - pad_x),
        max(content_top, top - pad_y),
        min(content_right, right + pad_x),
        min(content_bottom, bottom + pad_y),
    ]
    if caption_bbox[1] >= bottom:
        expanded[3] = min(content_bottom, max(expanded[3], caption_bbox[1]))
    return expanded


def _select_crop_decision(
    page: PreparedPage,
    layout: PageLayout,
    detector_run: DetectorRun,
    anchor: FigureAnchorHint,
    *,
    occupied_candidate_bboxes: Sequence[list[int]] | None = None,
) -> CropDecision:
    if detector_run.backend == "opencv_legacy":
        return _select_crop_decision_legacy(
            page,
            layout,
            detector_run.candidates,
            anchor,
            occupied_candidate_bboxes=occupied_candidate_bboxes,
        )
    return _select_crop_decision_paddle(
        page,
        layout,
        detector_run,
        anchor,
        occupied_candidate_bboxes=occupied_candidate_bboxes,
    )


def _select_crop_decision_paddle(
    page: PreparedPage,
    layout: PageLayout,
    detector_run: DetectorRun,
    anchor: FigureAnchorHint,
    *,
    occupied_candidate_bboxes: Sequence[list[int]] | None = None,
) -> CropDecision:
    strict_roi_bbox = _build_anchor_roi(anchor, layout, rescue=False)
    rescue_roi_bbox = _build_anchor_roi(anchor, layout, rescue=True)
    if not detector_run.primary_boxes:
        strict_stage = PaddleStageResult(stage_name="strict", roi_bbox=strict_roi_bbox)
        rescue_stage = PaddleStageResult(stage_name="rescue", roi_bbox=rescue_roi_bbox)
        debug_payload = _build_paddle_debug_payload(
            layout=layout,
            anchor=anchor,
            detector_run=detector_run,
            strict_stage=strict_stage,
            rescue_stage=rescue_stage,
            selection_stage="fallback_placeholder",
            selected_stage_name="strict",
        )
        return CropDecision(
            crop_strategy="paddle_layout+anchor_roi+semantic_box_scoring",
            fallback_reason="no_paddle_figure_candidate",
            anchor_payload=anchor.to_payload(),
            debug_payload=debug_payload,
        )

    strict_stage = _evaluate_paddle_stage(
        page,
        layout,
        detector_run,
        anchor,
        roi_bbox=strict_roi_bbox,
        occupied_candidate_bboxes=occupied_candidate_bboxes,
        stage_name="strict",
        detector_score_floor=0.0,
        rescue=False,
    )
    strict_best_item = strict_stage.best_item
    if strict_best_item is not None and _is_paddle_candidate_accepted(strict_best_item["scores"]):
        best_candidate: FigureCandidate = strict_best_item["candidate"]
        best_scores: dict[str, float] = strict_best_item["scores"]
        best_caption_match: CaptionMatch = strict_best_item["caption_match"]
        refined_bbox, strategy_suffix = _refine_candidate_bbox(
            page,
            layout,
            best_candidate,
            anchor,
            matched_caption_box=best_caption_match.box,
        )
        selection_stage = "strict_accepted" if refined_bbox is not None else "fallback_placeholder"
        debug_payload = _build_paddle_debug_payload(
            layout=layout,
            anchor=anchor,
            detector_run=detector_run,
            strict_stage=strict_stage,
            rescue_stage=None,
            selection_stage=selection_stage,
            selected_stage_name="strict",
        )
        if refined_bbox is None:
            return CropDecision(
                crop_strategy="paddle_layout+anchor_roi+semantic_box_scoring",
                fallback_reason="bbox_refine_failed",
                anchor_payload=anchor.to_payload(),
                candidate_bbox_px=best_candidate.bbox_px,
                debug_payload=debug_payload,
            )
        return CropDecision(
            bbox_px=refined_bbox,
            crop_confidence=float(best_scores["total_score"]),
            crop_strategy="paddle_layout+anchor_roi+semantic_box_scoring" + strategy_suffix,
            fallback_reason="",
            anchor_payload=anchor.to_payload(),
            candidate_bbox_px=best_candidate.bbox_px,
            debug_payload=debug_payload,
        )

    rescue_stage = _evaluate_paddle_stage(
        page,
        layout,
        detector_run,
        anchor,
        roi_bbox=rescue_roi_bbox,
        occupied_candidate_bboxes=occupied_candidate_bboxes,
        stage_name="rescue",
        detector_score_floor=RESCUE_DETECTOR_SCORE_FLOOR,
        rescue=True,
    )
    rescue_best_item = rescue_stage.best_item
    rescue_blocked_by_guard = (
        rescue_best_item is not None
        and strict_best_item is None
        and not _is_safe_rescue_candidate_after_strict_miss(anchor, strict_stage, rescue_best_item)
    )
    if (
        rescue_best_item is not None
        and not rescue_blocked_by_guard
        and _is_paddle_candidate_rescue_accepted(rescue_best_item["scores"])
    ):
        best_candidate = rescue_best_item["candidate"]
        best_scores = rescue_best_item["scores"]
        best_caption_match = rescue_best_item["caption_match"]
        refined_bbox, strategy_suffix = _refine_candidate_bbox(
            page,
            layout,
            best_candidate,
            anchor,
            matched_caption_box=best_caption_match.box,
        )
        selection_stage = "rescue_accepted" if refined_bbox is not None else "fallback_placeholder"
        debug_payload = _build_paddle_debug_payload(
            layout=layout,
            anchor=anchor,
            detector_run=detector_run,
            strict_stage=strict_stage,
            rescue_stage=rescue_stage,
            selection_stage=selection_stage,
            selected_stage_name="rescue",
            rescue_blocked_by_guard=False,
        )
        if refined_bbox is None:
            return CropDecision(
                crop_strategy="paddle_layout+anchor_roi+semantic_box_scoring+rescue_roi+best_effort",
                fallback_reason="bbox_refine_failed",
                anchor_payload=anchor.to_payload(),
                candidate_bbox_px=best_candidate.bbox_px,
                debug_payload=debug_payload,
            )
        return CropDecision(
            bbox_px=refined_bbox,
            crop_confidence=float(best_scores["total_score"]),
            crop_strategy="paddle_layout+anchor_roi+semantic_box_scoring+rescue_roi+best_effort" + strategy_suffix,
            fallback_reason="",
            anchor_payload=anchor.to_payload(),
            candidate_bbox_px=best_candidate.bbox_px,
            debug_payload=debug_payload,
        )

    failed_candidate_bbox: list[int] | None = None
    selected_stage_name = "strict"
    if rescue_best_item is not None:
        failed_candidate_bbox = list(rescue_best_item["candidate"].bbox_px)
        selected_stage_name = "rescue"
    elif strict_best_item is not None:
        failed_candidate_bbox = list(strict_best_item["candidate"].bbox_px)
    elif rescue_stage.eligible_items or rescue_stage.excluded_boxes:
        selected_stage_name = "rescue"

    fallback_reason = _resolve_paddle_fallback_reason(
        strict_stage,
        rescue_stage,
        rescue_blocked_by_guard=rescue_blocked_by_guard,
    )
    debug_payload = _build_paddle_debug_payload(
        layout=layout,
        anchor=anchor,
        detector_run=detector_run,
        strict_stage=strict_stage,
        rescue_stage=rescue_stage,
        selection_stage="fallback_placeholder",
        selected_stage_name=selected_stage_name,
        rescue_blocked_by_guard=rescue_blocked_by_guard,
    )
    return CropDecision(
        crop_strategy="paddle_layout+anchor_roi+semantic_box_scoring+rescue_roi",
        fallback_reason=fallback_reason,
        anchor_payload=anchor.to_payload(),
        candidate_bbox_px=failed_candidate_bbox,
        debug_payload=debug_payload,
    )


def _build_paddle_debug_payload(
    *,
    layout: PageLayout,
    anchor: FigureAnchorHint,
    detector_run: DetectorRun,
    strict_stage: PaddleStageResult,
    rescue_stage: PaddleStageResult | None,
    selection_stage: str,
    selected_stage_name: str,
    rescue_blocked_by_guard: bool = False,
) -> dict[str, Any]:
    selected_stage = rescue_stage if selected_stage_name == "rescue" and rescue_stage is not None else strict_stage
    return {
        "layout": {
            "detection_size": layout.detection_size,
            "content_bbox": layout.content_bbox,
            "is_double_column": layout.is_double_column,
            "left_column_bbox": layout.left_column_bbox,
            "right_column_bbox": layout.right_column_bbox,
            "gutter_bbox": layout.gutter_bbox,
        },
        "anchor": anchor.to_payload(),
        "coarse_bbox_detection_px": _map_anchor_coarse_bbox_to_detection(anchor, layout),
        "anchor_roi": strict_stage.roi_bbox,
        "strict_anchor_roi": strict_stage.roi_bbox,
        "rescue_anchor_roi": rescue_stage.roi_bbox if rescue_stage is not None else None,
        "selection_stage": selection_stage,
        "rescue_blocked_by_guard": rescue_blocked_by_guard,
        "strict_best_score": _extract_stage_best_score(strict_stage),
        "rescue_best_score": _extract_stage_best_score(rescue_stage),
        "detector_backend": detector_run.backend,
        "detector_model_name": detector_run.model_name or PADDLE_LAYOUT_MODEL_NAME,
        "detector_device": detector_run.device or DEFAULT_PADDLE_DEVICE,
        "paddle_boxes": [_serialize_detected_box(box) for box in detector_run.raw_boxes],
        "eligible_boxes": _serialize_stage_eligible_items(selected_stage),
        "excluded_boxes": [dict(item) for item in selected_stage.excluded_boxes],
        "caption_matches": list(selected_stage.caption_matches),
        "strict_eligible_boxes": _serialize_stage_eligible_items(strict_stage),
        "strict_excluded_boxes": [dict(item) for item in strict_stage.excluded_boxes],
        "strict_caption_matches": list(strict_stage.caption_matches),
        "rescue_eligible_boxes": _serialize_stage_eligible_items(rescue_stage),
        "rescue_excluded_boxes": [dict(item) for item in rescue_stage.excluded_boxes] if rescue_stage is not None else [],
        "rescue_caption_matches": list(rescue_stage.caption_matches) if rescue_stage is not None else [],
        "candidate_count": len(detector_run.candidates),
    }


def _maybe_build_coarse_bbox_decision(
    page: PreparedPage,
    layout: PageLayout,
    anchor: FigureAnchorHint,
    *,
    crop_strategy: str,
    debug_payload: dict[str, Any],
) -> CropDecision | None:
    if anchor.coarse_bbox_confidence < COARSE_BBOX_MIN_CONFIDENCE_FOR_HINT:
        return None
    candidate = _build_coarse_bbox_candidate(page, layout, anchor)
    if candidate is None:
        return None
    refined_bbox, strategy_suffix = _refine_candidate_bbox(page, layout, candidate, anchor)
    if refined_bbox is None:
        return None
    coarse_debug_payload = dict(debug_payload)
    coarse_debug_payload["coarse_bbox_candidate_px"] = list(candidate.bbox_px)
    confidence = max(0.22, min(0.68, float(anchor.coarse_bbox_confidence)))
    return CropDecision(
        bbox_px=refined_bbox,
        crop_confidence=confidence,
        crop_strategy=crop_strategy + strategy_suffix,
        fallback_reason="",
        anchor_payload=anchor.to_payload(),
        candidate_bbox_px=list(candidate.bbox_px),
        debug_payload=coarse_debug_payload,
    )


def _evaluate_paddle_stage(
    page: PreparedPage,
    layout: PageLayout,
    detector_run: DetectorRun,
    anchor: FigureAnchorHint,
    *,
    roi_bbox: list[int],
    occupied_candidate_bboxes: Sequence[list[int]] | None,
    stage_name: str,
    detector_score_floor: float,
    rescue: bool,
) -> PaddleStageResult:
    candidate_pool = list(detector_run.candidates)
    if anchor.layout_hint == "multi_panel":
        candidate_pool.extend(_build_paddle_multi_panel_candidates(page, layout, detector_run.candidates, roi_bbox))

    eligible_items: list[dict[str, Any]] = []
    caption_matches: list[dict[str, Any]] = []
    excluded_boxes = [dict(item) for item in detector_run.excluded_boxes]

    for candidate in candidate_pool:
        if _candidate_overlaps_used_boxes(candidate.bbox_px, occupied_candidate_bboxes):
            excluded_boxes.append(
                {
                    "bbox_px": list(candidate.bbox_px),
                    "detector_label": candidate.detector_label,
                    "detector_score": candidate.detector_score,
                    "source_kind": candidate.source_kind,
                    "reason": "already_used_by_previous_anchor",
                }
            )
            continue
        if float(candidate.detector_score) < detector_score_floor:
            excluded_boxes.append(
                {
                    "bbox_px": list(candidate.bbox_px),
                    "detector_label": candidate.detector_label,
                    "detector_score": candidate.detector_score,
                    "source_kind": candidate.source_kind,
                    "reason": "below_rescue_detector_floor" if rescue else "below_detector_floor",
                }
            )
            continue

        gate_result = _evaluate_paddle_candidate_gate(candidate, anchor, roi_bbox, layout, rescue=rescue)
        caption_match = _match_caption_box(
            candidate,
            detector_run.caption_boxes,
            anchor=anchor,
            page_h=page.foreground_mask.shape[0],
        )
        caption_matches.append(
            {
                "candidate_bbox_px": list(candidate.bbox_px),
                "candidate_source_kind": candidate.source_kind,
                "matched": caption_match.score > 0.0,
                "match_score": caption_match.score,
                "caption_label": caption_match.box.label if caption_match.box is not None else "",
                "caption_bbox_px": list(caption_match.box.bbox_px) if caption_match.box is not None else None,
                "horizontal_overlap": caption_match.horizontal_overlap,
                "vertical_gap": caption_match.vertical_gap,
            }
        )

        if not gate_result.is_eligible:
            excluded_boxes.append(
                {
                    "bbox_px": list(candidate.bbox_px),
                    "detector_label": candidate.detector_label,
                    "detector_score": candidate.detector_score,
                    "source_kind": candidate.source_kind,
                    "reason": "|".join(gate_result.reasons) or "hard_filter_rejected",
                }
            )
            continue

        scores = _score_paddle_candidate(candidate, anchor, roi_bbox, caption_match, layout)
        eligible_items.append(
            {
                "candidate": candidate,
                "scores": scores,
                "caption_match": caption_match,
                "gate_result": gate_result,
                "stage_name": stage_name,
            }
        )

    eligible_items.sort(key=lambda item: float(item["scores"]["total_score"]), reverse=True)
    return PaddleStageResult(
        stage_name=stage_name,
        roi_bbox=list(roi_bbox),
        eligible_items=eligible_items,
        excluded_boxes=excluded_boxes,
        caption_matches=caption_matches,
        best_item=eligible_items[0] if eligible_items else None,
    )


def _serialize_stage_eligible_items(stage: PaddleStageResult | None) -> list[dict[str, Any]]:
    if stage is None:
        return []
    return [
        {
            **_serialize_candidate(item["candidate"]),
            "iof_candidate": float(item["gate_result"].iof_candidate),
            "center_in_roi": bool(item["gate_result"].center_in_roi),
            "caption_match": {
                "score": float(item["caption_match"].score),
                "label": item["caption_match"].box.label if item["caption_match"].box is not None else "",
                "bbox_px": list(item["caption_match"].box.bbox_px) if item["caption_match"].box is not None else None,
                "horizontal_overlap": float(item["caption_match"].horizontal_overlap),
                "vertical_gap": int(item["caption_match"].vertical_gap),
            },
            **item["scores"],
        }
        for item in stage.eligible_items[:16]
    ]


def _extract_stage_best_score(stage: PaddleStageResult | None) -> float | None:
    if stage is None or stage.best_item is None:
        return None
    return float(stage.best_item["scores"]["total_score"])


def _resolve_paddle_fallback_reason(
    strict_stage: PaddleStageResult,
    rescue_stage: PaddleStageResult | None,
    *,
    rescue_blocked_by_guard: bool = False,
) -> str:
    if rescue_blocked_by_guard:
        return "strict_no_roi_candidate_rescue_blocked"
    if strict_stage.best_item is None:
        return "strict_no_roi_candidate_rescue_failed"
    return "strict_low_score_rescue_failed"


def _serialize_detected_box(box: DetectedLayoutBox) -> dict[str, Any]:
    return {
        "label": box.label,
        "score": box.score,
        "bbox_px": list(box.bbox_px),
        "raw_payload": dict(box.raw_payload),
    }


def _serialize_candidate(candidate: FigureCandidate) -> dict[str, Any]:
    return {
        "bbox_px": list(candidate.bbox_px),
        "source_kind": candidate.source_kind,
        "merged_count": candidate.merged_count,
        "detector_label": candidate.detector_label,
        "detector_score": candidate.detector_score,
        "area_ratio": candidate.area_ratio,
        "width_ratio": candidate.width_ratio,
        "height_ratio": candidate.height_ratio,
        "foreground_density": candidate.foreground_density,
        "text_density": candidate.text_density,
        "seed_density": candidate.seed_density,
        "edge_density": candidate.edge_density,
        "horizontal_line_density": candidate.horizontal_line_density,
        "vertical_line_density": candidate.vertical_line_density,
        "grid_density": candidate.grid_density,
        "whitespace_ratio": candidate.whitespace_ratio,
        "caption_density": candidate.caption_density,
    }


def _append_excluded_box(target: list[dict[str, Any]], box: DetectedLayoutBox, reason: str) -> None:
    target.append(
        {
            "label": box.label,
            "score": box.score,
            "bbox_px": list(box.bbox_px),
            "reason": reason,
        }
    )


def _normalize_layout_label(value: object) -> str:
    return str(value or "").strip().lower().replace(" ", "_")


def _build_paddle_multi_panel_candidates(
    page: PreparedPage,
    layout: PageLayout,
    candidates: list[FigureCandidate],
    roi_bbox: list[int],
) -> list[FigureCandidate]:
    inside_roi = [
        candidate
        for candidate in candidates
        if _intersection_area(candidate.bbox_px, roi_bbox) > 0
    ]
    inside_roi = sorted(inside_roi, key=lambda item: (item.detector_score, item.area_ratio), reverse=True)[:8]
    merged: list[FigureCandidate] = []
    page_h, page_w = page.foreground_mask.shape[:2]
    max_gap_x = int(round(page_w * 0.08))
    max_gap_y = int(round(page_h * 0.06))
    for left_index, left_candidate in enumerate(inside_roi):
        for right_candidate in inside_roi[left_index + 1 :]:
            left_bbox = left_candidate.bbox_px
            right_bbox = right_candidate.bbox_px
            if not _multi_panel_pair_is_mergeable(left_bbox, right_bbox, max_gap_x=max_gap_x, max_gap_y=max_gap_y):
                continue
            merged_bbox = [
                min(left_bbox[0], right_bbox[0]),
                min(left_bbox[1], right_bbox[1]),
                max(left_bbox[2], right_bbox[2]),
                max(left_bbox[3], right_bbox[3]),
            ]
            merged_candidate = measure_candidate(
                page,
                layout,
                merged_bbox,
                source_kind="paddle_multi_panel_merge",
                merged_count=left_candidate.merged_count + right_candidate.merged_count,
            )
            if merged_candidate is None:
                continue
            merged_candidate.detector_label = "figure" if "figure" in {left_candidate.detector_label, right_candidate.detector_label} else "image"
            merged_candidate.detector_score = max(left_candidate.detector_score, right_candidate.detector_score)
            merged.append(merged_candidate)
    return merged


def _evaluate_paddle_candidate_gate(
    candidate: FigureCandidate,
    anchor: FigureAnchorHint,
    roi_bbox: list[int],
    layout: PageLayout,
    *,
    rescue: bool = False,
) -> CandidateGateResult:
    iof_candidate = 0.0
    candidate_area = max(1, _bbox_area(candidate.bbox_px))
    intersection = _intersection_area(candidate.bbox_px, roi_bbox)
    if intersection > 0:
        iof_candidate = intersection / candidate_area
    center_in_roi = (
        roi_bbox[0] <= candidate.center_x <= roi_bbox[2]
        and roi_bbox[1] <= candidate.center_y <= roi_bbox[3]
    )
    reasons: list[str] = []
    is_full_width = anchor.position_hint.startswith("full_width")

    if is_full_width:
        if iof_candidate < 0.18:
            reasons.append("low_iof")
    else:
        if not center_in_roi:
            reasons.append("center_outside_roi")
        min_iof = 0.08 if rescue else 0.25
        if iof_candidate < min_iof:
            reasons.append("low_iof")
        if candidate.width_ratio > 0.78:
            reasons.append("too_wide")
        if candidate.area_ratio > 0.40:
            reasons.append("too_large")
        if layout.is_double_column and _bbox_crosses_gutter(candidate.bbox_px, layout.gutter_bbox):
            if not _allow_small_gutter_bleed(candidate, anchor, layout):
                reasons.append("crosses_gutter")

    return CandidateGateResult(
        is_eligible=not reasons,
        reasons=reasons,
        iof_candidate=iof_candidate,
        center_in_roi=center_in_roi,
    )


def _match_caption_box(
    candidate: FigureCandidate,
    caption_boxes: list[DetectedLayoutBox],
    *,
    anchor: FigureAnchorHint,
    page_h: int,
) -> CaptionMatch:
    if anchor.layout_hint != "diagram_with_caption":
        return CaptionMatch()

    best_match = CaptionMatch()
    max_gap = int(round(page_h * 0.08))
    candidate_left, candidate_top, candidate_right, candidate_bottom = candidate.bbox_px
    for caption_box in caption_boxes:
        caption_left, caption_top, caption_right, caption_bottom = caption_box.bbox_px
        horizontal_overlap = _axis_overlap_ratio(candidate_left, candidate_right, caption_left, caption_right)
        if horizontal_overlap < 0.60:
            continue
        if caption_bottom <= candidate_top:
            vertical_gap = candidate_top - caption_bottom
        elif caption_top >= candidate_bottom:
            vertical_gap = caption_top - candidate_bottom
        else:
            vertical_gap = 0
        if vertical_gap > max_gap:
            continue
        score = 1.0
        if score > best_match.score or (
            score == best_match.score
            and (best_match.box is None or vertical_gap < best_match.vertical_gap)
        ):
            best_match = CaptionMatch(
                box=caption_box,
                score=score,
                horizontal_overlap=horizontal_overlap,
                vertical_gap=vertical_gap,
            )
    return best_match


def _score_paddle_candidate(
    candidate: FigureCandidate,
    anchor: FigureAnchorHint,
    roi_bbox: list[int],
    caption_match: CaptionMatch,
    layout: PageLayout,
) -> dict[str, float]:
    position_score = _position_score(candidate.bbox_px, roi_bbox)
    detector_score = max(0.0, min(1.0, candidate.detector_score))
    size_score = _size_score(candidate, anchor)
    if candidate.detector_label == "figure":
        label_prior = 1.0
    elif candidate.detector_label == "chart":
        label_prior = 0.95
    elif candidate.detector_label == "image":
        label_prior = 0.8
    else:
        label_prior = 0.0
    caption_match_score = caption_match.score if anchor.layout_hint == "diagram_with_caption" else 0.0
    graphic_sanity = _graphic_sanity(candidate)
    page_penalty = _paddle_page_penalty(candidate, anchor, layout)
    position_weight = 0.40
    size_weight = 0.15
    if anchor.layout_hint == "diagram_with_caption" and anchor.size_hint == "small":
        position_weight = 0.50
        size_weight = 0.05
    total_score = (
        position_weight * position_score
        + 0.20 * detector_score
        + size_weight * size_score
        + 0.10 * label_prior
        + 0.10 * caption_match_score
        + 0.05 * graphic_sanity
        - 0.10 * page_penalty
    )
    total_score = max(0.0, min(1.0, total_score))
    return {
        "total_score": total_score,
        "position_score": position_score,
        "detector_score": detector_score,
        "size_score": size_score,
        "label_prior": label_prior,
        "caption_match": caption_match_score,
        "graphic_sanity": graphic_sanity,
        "page_penalty": page_penalty,
    }


def _is_paddle_candidate_accepted(scores: dict[str, float]) -> bool:
    return float(scores["total_score"]) >= PADDLE_ACCEPT_THRESHOLD


def _is_paddle_candidate_rescue_accepted(scores: dict[str, float]) -> bool:
    return float(scores["total_score"]) >= RESCUE_ACCEPT_THRESHOLD


def _is_safe_rescue_candidate_after_strict_miss(
    anchor: FigureAnchorHint,
    strict_stage: PaddleStageResult,
    rescue_item: dict[str, Any],
) -> bool:
    candidate: FigureCandidate = rescue_item["candidate"]
    strict_roi_bbox = strict_stage.roi_bbox
    if _bbox_center_in_bbox(candidate.bbox_px, strict_roi_bbox):
        return True
    if _bbox_iof(candidate.bbox_px, strict_roi_bbox) >= STRICT_MISS_RESCUE_MIN_STRICT_IOF:
        return True

    if anchor.layout_hint != "diagram_with_caption":
        return False

    caption_match: CaptionMatch = rescue_item["caption_match"]
    if caption_match.box is None:
        return False
    caption_bbox = caption_match.box.bbox_px
    if _bbox_center_in_bbox(caption_bbox, strict_roi_bbox):
        return True
    return _bbox_iof(caption_bbox, strict_roi_bbox) >= STRICT_MISS_RESCUE_MIN_CAPTION_IOF


def _select_crop_decision_legacy(
    page: PreparedPage,
    layout: PageLayout,
    candidates: list[FigureCandidate],
    anchor: FigureAnchorHint,
    *,
    occupied_candidate_bboxes: Sequence[list[int]] | None = None,
) -> CropDecision:
    roi_bbox = _build_anchor_roi(anchor, layout)
    candidate_pool = list(candidates)
    if anchor.layout_hint == "multi_panel":
        candidate_pool.extend(_build_multi_panel_candidates(page, layout, candidates, roi_bbox))

    scored_candidates: list[dict[str, Any]] = []
    for candidate in candidate_pool:
        if _candidate_overlaps_used_boxes(candidate.bbox_px, occupied_candidate_bboxes):
            continue
        scores = _score_candidate(candidate, anchor, roi_bbox, layout)
        scored_candidates.append(
            {
                "candidate": candidate,
                "scores": scores,
            }
        )
    scored_candidates.sort(key=lambda item: float(item["scores"]["total_score"]), reverse=True)

    debug_payload = {
        "layout": {
            "detection_size": layout.detection_size,
            "content_bbox": layout.content_bbox,
            "is_double_column": layout.is_double_column,
            "left_column_bbox": layout.left_column_bbox,
            "right_column_bbox": layout.right_column_bbox,
            "gutter_bbox": layout.gutter_bbox,
        },
        "anchor_roi": roi_bbox,
        "detector_backend": "opencv_legacy",
        "detector_model_name": "",
        "detector_device": "",
        "candidate_count": len(candidate_pool),
        "scores": [
            {
                "bbox_px": item["candidate"].bbox_px,
                "source_kind": item["candidate"].source_kind,
                "merged_count": item["candidate"].merged_count,
                **item["scores"],
            }
            for item in scored_candidates[:16]
        ],
    }

    if not scored_candidates:
        return CropDecision(
            crop_strategy="opencv_legacy+anchor_roi+candidate_scoring",
            fallback_reason="no_candidate",
            anchor_payload=anchor.to_payload(),
            debug_payload=debug_payload,
        )

    best = scored_candidates[0]
    best_candidate: FigureCandidate = best["candidate"]
    best_scores: dict[str, float] = best["scores"]

    if not _is_candidate_accepted(best_scores):
        return CropDecision(
            crop_strategy="opencv_legacy+anchor_roi+candidate_scoring",
            fallback_reason="low_score",
            anchor_payload=anchor.to_payload(),
            candidate_bbox_px=best_candidate.bbox_px,
            debug_payload=debug_payload,
        )

    formula_penalty = float(best_scores["formula_penalty"])
    table_penalty = float(best_scores["table_penalty"])
    if table_penalty >= 0.45:
        return CropDecision(
            crop_strategy="opencv_legacy+anchor_roi+candidate_scoring",
            fallback_reason="looks_like_table",
            anchor_payload=anchor.to_payload(),
            candidate_bbox_px=best_candidate.bbox_px,
            debug_payload=debug_payload,
        )
    if formula_penalty >= 0.50:
        return CropDecision(
            crop_strategy="opencv_legacy+anchor_roi+candidate_scoring",
            fallback_reason="looks_like_formula_block",
            anchor_payload=anchor.to_payload(),
            candidate_bbox_px=best_candidate.bbox_px,
            debug_payload=debug_payload,
        )

    refined_bbox, strategy_suffix = _refine_candidate_bbox(page, layout, best_candidate, anchor)
    if refined_bbox is None:
        return CropDecision(
            crop_strategy="opencv_legacy+anchor_roi+candidate_scoring",
            fallback_reason="bbox_refine_failed",
            anchor_payload=anchor.to_payload(),
            candidate_bbox_px=best_candidate.bbox_px,
            debug_payload=debug_payload,
        )

    return CropDecision(
        bbox_px=refined_bbox,
        crop_confidence=float(best_scores["total_score"]),
        crop_strategy="opencv_legacy+anchor_roi+candidate_scoring" + strategy_suffix,
        fallback_reason="",
        anchor_payload=anchor.to_payload(),
        candidate_bbox_px=best_candidate.bbox_px,
        debug_payload=debug_payload,
    )


def _build_multi_panel_candidates(
    page: PreparedPage,
    layout: PageLayout,
    candidates: list[FigureCandidate],
    roi_bbox: list[int],
) -> list[FigureCandidate]:
    inside_roi = [
        candidate
        for candidate in candidates
        if _intersection_area(candidate.bbox_px, roi_bbox) > 0
    ]
    inside_roi = sorted(inside_roi, key=lambda item: (item.area_ratio, item.seed_density), reverse=True)[:8]
    merged: list[FigureCandidate] = []
    page_h, page_w = page.foreground_mask.shape[:2]
    max_gap_x = int(round(page_w * 0.06))
    max_gap_y = int(round(page_h * 0.05))
    for left_index, left_candidate in enumerate(inside_roi):
        for right_candidate in inside_roi[left_index + 1 :]:
            left_bbox = left_candidate.bbox_px
            right_bbox = right_candidate.bbox_px
            if not _multi_panel_pair_is_mergeable(left_bbox, right_bbox, max_gap_x=max_gap_x, max_gap_y=max_gap_y):
                continue
            merged_bbox = [
                min(left_bbox[0], right_bbox[0]),
                min(left_bbox[1], right_bbox[1]),
                max(left_bbox[2], right_bbox[2]),
                max(left_bbox[3], right_bbox[3]),
            ]
            merged_candidate = measure_candidate(
                page,
                layout,
                merged_bbox,
                source_kind="multi_panel_merge",
                merged_count=left_candidate.merged_count + right_candidate.merged_count,
            )
            if merged_candidate is not None:
                merged.append(merged_candidate)
    return merged


def _score_candidate(
    candidate: FigureCandidate,
    anchor: FigureAnchorHint,
    roi_bbox: list[int],
    layout: PageLayout,
) -> dict[str, float]:
    position_score = _position_score(candidate.bbox_px, roi_bbox)
    size_score = _size_score(candidate, anchor)
    graphic_score = _graphic_score(candidate)
    whitespace_score = min(1.0, candidate.whitespace_ratio / 0.75)
    caption_bonus = _caption_bonus(candidate, anchor)
    table_penalty = _table_penalty(candidate, anchor)
    formula_penalty = _formula_penalty(candidate, anchor)
    page_penalty = _page_penalty(candidate, anchor, layout)
    total_score = (
        0.30 * position_score
        + 0.20 * size_score
        + 0.20 * graphic_score
        + 0.10 * whitespace_score
        + 0.10 * caption_bonus
        + 0.05 * anchor.confidence
        - 0.20 * table_penalty
        - 0.15 * formula_penalty
        - 0.10 * page_penalty
    )
    total_score = max(0.0, min(1.0, total_score))
    return {
        "total_score": total_score,
        "position_score": position_score,
        "size_score": size_score,
        "graphic_score": graphic_score,
        "whitespace_score": whitespace_score,
        "caption_bonus": caption_bonus,
        "table_penalty": table_penalty,
        "formula_penalty": formula_penalty,
        "page_penalty": page_penalty,
        "anchor_confidence": anchor.confidence,
    }


def _is_candidate_accepted(scores: dict[str, float]) -> bool:
    total_score = float(scores["total_score"])
    position_score = float(scores["position_score"])
    table_penalty = float(scores["table_penalty"])
    formula_penalty = float(scores["formula_penalty"])
    if total_score >= BALANCED_ACCEPT_THRESHOLD and position_score >= 0.14:
        return True
    if (
        total_score >= BALANCED_BORDERLINE_THRESHOLD
        and position_score >= 0.20
        and table_penalty < 0.25
        and formula_penalty < 0.25
    ):
        return True
    return False


def _position_score(candidate_bbox: list[int], roi_bbox: list[int]) -> float:
    candidate_area = max(1, _bbox_area(candidate_bbox))
    roi_area = max(1, _bbox_area(roi_bbox))
    intersection = _intersection_area(candidate_bbox, roi_bbox)
    iof_candidate = intersection / candidate_area
    iof_roi = intersection / roi_area
    candidate_center_x = (candidate_bbox[0] + candidate_bbox[2]) / 2
    candidate_center_y = (candidate_bbox[1] + candidate_bbox[3]) / 2
    roi_center_x = (roi_bbox[0] + roi_bbox[2]) / 2
    roi_center_y = (roi_bbox[1] + roi_bbox[3]) / 2
    roi_diag = max(1.0, ((roi_bbox[2] - roi_bbox[0]) ** 2 + (roi_bbox[3] - roi_bbox[1]) ** 2) ** 0.5)
    distance = ((candidate_center_x - roi_center_x) ** 2 + (candidate_center_y - roi_center_y) ** 2) ** 0.5
    center_score = max(0.0, 1.0 - (distance / roi_diag))
    return max(0.0, min(1.0, 0.45 * iof_candidate + 0.25 * iof_roi + 0.30 * center_score))


def _size_score(candidate: FigureCandidate, anchor: FigureAnchorHint) -> float:
    size_hint = anchor.size_hint or "medium"
    if anchor.position_hint.startswith("full_width"):
        size_hint = "full_width"
    if size_hint == "small":
        score = _triangular_score(candidate.area_ratio, low=0.0025, target=0.018, high=0.065)
    elif size_hint == "large":
        score = _triangular_score(candidate.area_ratio, low=0.08, target=0.18, high=0.35)
    elif size_hint == "full_width":
        score = 0.65 * _triangular_score(candidate.area_ratio, low=0.08, target=0.22, high=0.48) + 0.35 * min(
            1.0, candidate.width_ratio / 0.70
        )
    else:
        score = _triangular_score(candidate.area_ratio, low=0.005, target=0.045, high=0.16)
    if size_hint != "full_width" and candidate.width_ratio > 0.88:
        score *= 0.4
    return max(0.0, min(1.0, score))


def _graphic_score(candidate: FigureCandidate) -> float:
    seed_component = min(1.0, candidate.seed_density / 0.04)
    edge_component = min(1.0, candidate.edge_density / 0.10)
    line_component = min(1.0, (candidate.horizontal_line_density + candidate.vertical_line_density) / 0.08)
    text_penalty = min(1.0, max(0.0, candidate.text_density - 0.25) / 0.45)
    score = 0.45 * seed_component + 0.30 * edge_component + 0.15 * line_component + 0.10 * (1.0 - text_penalty)
    return max(0.0, min(1.0, score))


def _graphic_sanity(candidate: FigureCandidate) -> float:
    seed_component = min(1.0, candidate.seed_density / 0.04)
    edge_component = min(1.0, candidate.edge_density / 0.10)
    return max(0.0, min(1.0, 0.55 * seed_component + 0.45 * edge_component))


def _caption_bonus(candidate: FigureCandidate, anchor: FigureAnchorHint) -> float:
    if anchor.layout_hint == "diagram_with_caption":
        return min(1.0, candidate.caption_density / 0.08)
    return min(1.0, candidate.caption_density / 0.20) * 0.60


def _table_penalty(candidate: FigureCandidate, anchor: FigureAnchorHint) -> float:
    line_balance = min(candidate.horizontal_line_density, candidate.vertical_line_density)
    grid_component = min(1.0, candidate.grid_density / 0.04)
    line_component = min(1.0, line_balance / 0.08)
    text_component = min(1.0, candidate.text_density / 0.45)
    line_presence = min(1.0, (candidate.horizontal_line_density + candidate.vertical_line_density) / 0.12)
    penalty = (
        0.55 * grid_component * max(0.20, text_component)
        + 0.25 * line_component * text_component
        + 0.20 * line_presence * text_component
    )
    penalty = min(1.0, penalty)
    if anchor.layout_hint == "table_like":
        penalty = min(1.0, penalty + 0.35)
    return penalty


def _formula_penalty(candidate: FigureCandidate, anchor: FigureAnchorHint) -> float:
    width = max(1, candidate.bbox_px[2] - candidate.bbox_px[0])
    height = max(1, candidate.bbox_px[3] - candidate.bbox_px[1])
    aspect = width / height
    flatness = min(1.0, max(0.0, aspect - 2.2) / 2.0) if candidate.height_ratio < 0.14 else 0.0
    textiness = min(1.0, max(0.0, candidate.text_density - 0.15) / 0.30)
    seed_lack = min(1.0, max(0.0, 0.03 - candidate.seed_density) / 0.03)
    penalty = 0.40 * flatness + 0.40 * textiness + 0.20 * seed_lack
    if anchor.layout_hint == "formula_block":
        penalty = min(1.0, penalty + 0.35)
    return max(0.0, min(1.0, penalty))


def _page_penalty(candidate: FigureCandidate, anchor: FigureAnchorHint, layout: PageLayout) -> float:
    penalty = 0.0
    if candidate.area_ratio > 0.40:
        penalty += min(0.6, (candidate.area_ratio - 0.40) / 0.20)
    if candidate.width_ratio > 0.90 and anchor.position_hint.startswith("full_width") is False:
        penalty += 0.25
    if candidate.height_ratio > 0.85:
        penalty += 0.25
    return max(0.0, min(1.0, penalty))


def _paddle_page_penalty(candidate: FigureCandidate, anchor: FigureAnchorHint, layout: PageLayout) -> float:
    if anchor.position_hint.startswith("full_width"):
        penalty = 0.0
        if candidate.height_ratio > 0.88:
            penalty += 0.20
        return max(0.0, min(1.0, penalty))

    penalty = 0.0
    if candidate.area_ratio > 0.28:
        penalty += min(0.5, (candidate.area_ratio - 0.28) / 0.12)
    if candidate.width_ratio > 0.68:
        penalty += min(0.3, (candidate.width_ratio - 0.68) / 0.15)
    if candidate.height_ratio > 0.72:
        penalty += min(0.2, (candidate.height_ratio - 0.72) / 0.18)
    if layout.is_double_column and _bbox_crosses_gutter(candidate.bbox_px, layout.gutter_bbox):
        penalty += 0.3
    return max(0.0, min(1.0, penalty))


def _build_anchor_roi(anchor: FigureAnchorHint, layout: PageLayout, *, rescue: bool = False) -> list[int]:
    semantic_roi_bbox = _build_semantic_anchor_roi(anchor, layout, rescue=rescue)
    if not rescue:
        return semantic_roi_bbox
    coarse_roi_bbox = _build_anchor_roi_from_coarse_bbox(anchor, layout, rescue=True)
    if coarse_roi_bbox is None:
        return semantic_roi_bbox
    return _union_bboxes(semantic_roi_bbox, coarse_roi_bbox)


def _build_semantic_anchor_roi(anchor: FigureAnchorHint, layout: PageLayout, *, rescue: bool = False) -> list[int]:
    content_left, content_top, content_right, content_bottom = layout.content_bbox
    content_w = content_right - content_left

    if anchor.position_hint.startswith("full_width"):
        horizontal_bbox = [content_left, content_top, content_right, content_bottom]
        vertical_region = anchor.position_hint.replace("full_width_", "")
        return _apply_vertical_band(horizontal_bbox, vertical_region, rescue=rescue)

    if layout.is_double_column:
        if anchor.position_hint.endswith("left") and layout.left_column_bbox is not None:
            return _apply_vertical_band(layout.left_column_bbox, anchor.position_hint.split("_", 1)[0], rescue=rescue)
        if anchor.position_hint.endswith("right") and layout.right_column_bbox is not None:
            return _apply_vertical_band(layout.right_column_bbox, anchor.position_hint.split("_", 1)[0], rescue=rescue)

    horizontal_region = "center"
    vertical_region = "middle"
    tokens = anchor.position_hint.split("_")
    if len(tokens) == 2:
        vertical_region, horizontal_region = tokens
    band_bbox = [content_left, content_top, content_right, content_bottom]
    band_bbox = _apply_vertical_band(band_bbox, vertical_region, rescue=rescue)
    if horizontal_region == "left":
        width_ratio = 0.60 if rescue else 0.45
        return [content_left, band_bbox[1], content_left + int(round(content_w * width_ratio)), band_bbox[3]]
    if horizontal_region == "right":
        width_ratio = 0.60 if rescue else 0.45
        return [content_right - int(round(content_w * width_ratio)), band_bbox[1], content_right, band_bbox[3]]
    center_margin_ratio = 0.15 if rescue else 0.22
    center_left = content_left + int(round(content_w * center_margin_ratio))
    center_right = content_right - int(round(content_w * center_margin_ratio))
    return [center_left, band_bbox[1], center_right, band_bbox[3]]


def _build_anchor_roi_from_coarse_bbox(
    anchor: FigureAnchorHint,
    layout: PageLayout,
    *,
    rescue: bool = False,
) -> list[int] | None:
    if anchor.coarse_bbox_confidence < COARSE_BBOX_MIN_CONFIDENCE_FOR_HINT:
        return None
    mapped_bbox = _map_anchor_coarse_bbox_to_detection(anchor, layout)
    if mapped_bbox is None:
        return None
    page_w, page_h = layout.detection_size
    expanded_bbox = _expand_bbox_by_ratio(
        mapped_bbox,
        page_w=page_w,
        page_h=page_h,
        pad_x_ratio=0.18 if rescue else 0.10,
        pad_y_ratio=0.16 if rescue else 0.10,
    )
    support_bbox = list(layout.content_bbox)
    content_w = max(1, layout.content_bbox[2] - layout.content_bbox[0])
    if not anchor.position_hint.startswith("full_width"):
        column_bbox = _resolve_column_constraint(anchor, layout, mapped_bbox)
        if column_bbox is not None and (mapped_bbox[2] - mapped_bbox[0]) <= int(round(content_w * 0.74)):
            support_bbox = list(column_bbox)
    return _clip_bbox_to_region(expanded_bbox, support_bbox)


def _build_coarse_bbox_candidate(
    page: PreparedPage,
    layout: PageLayout,
    anchor: FigureAnchorHint,
) -> FigureCandidate | None:
    mapped_bbox = _map_anchor_coarse_bbox_to_detection(anchor, layout)
    if mapped_bbox is None:
        return None
    page_h, page_w = page.foreground_mask.shape[:2]
    padded_bbox = _expand_bbox_by_ratio(
        mapped_bbox,
        page_w=page_w,
        page_h=page_h,
        pad_x_ratio=0.03,
        pad_y_ratio=0.03,
    )
    support_bbox = list(layout.content_bbox)
    content_w = max(1, layout.content_bbox[2] - layout.content_bbox[0])
    if not anchor.position_hint.startswith("full_width"):
        column_bbox = _resolve_column_constraint(anchor, layout, padded_bbox)
        if column_bbox is not None and (padded_bbox[2] - padded_bbox[0]) <= int(round(content_w * 0.74)):
            support_bbox = list(column_bbox)
    clipped_bbox = _clip_bbox_to_region(padded_bbox, support_bbox)
    if clipped_bbox is None:
        return None
    candidate = measure_candidate(page, layout, clipped_bbox, source_kind="coarse_bbox")
    if candidate is not None:
        return candidate
    return _build_loose_candidate_from_bbox(page, layout, clipped_bbox, source_kind="coarse_bbox")


def _map_anchor_coarse_bbox_to_detection(anchor: FigureAnchorHint, layout: PageLayout) -> list[int] | None:
    bbox_1000 = anchor.coarse_bbox_1000
    if not bbox_1000:
        return None
    page_w, page_h = layout.detection_size
    left, top, right, bottom = bbox_1000
    mapped = [
        int(round(left * page_w / 1000.0)),
        int(round(top * page_h / 1000.0)),
        int(round(right * page_w / 1000.0)),
        int(round(bottom * page_h / 1000.0)),
    ]
    return _clip_bbox(mapped, page_w=page_w, page_h=page_h)


def _expand_bbox_by_ratio(
    bbox_px: list[int],
    *,
    page_w: int,
    page_h: int,
    pad_x_ratio: float,
    pad_y_ratio: float,
) -> list[int]:
    left, top, right, bottom = bbox_px
    width = max(1, right - left)
    height = max(1, bottom - top)
    pad_x = max(3, int(round(width * pad_x_ratio)))
    pad_y = max(3, int(round(height * pad_y_ratio)))
    return [
        max(0, left - pad_x),
        max(0, top - pad_y),
        min(page_w, right + pad_x),
        min(page_h, bottom + pad_y),
    ]


def _clip_bbox_to_region(bbox_px: list[int], region_bbox: list[int] | None) -> list[int] | None:
    if region_bbox is None:
        return list(bbox_px)
    clipped = [
        max(bbox_px[0], region_bbox[0]),
        max(bbox_px[1], region_bbox[1]),
        min(bbox_px[2], region_bbox[2]),
        min(bbox_px[3], region_bbox[3]),
    ]
    if clipped[2] <= clipped[0] or clipped[3] <= clipped[1]:
        return None
    return clipped


def _build_loose_candidate_from_bbox(
    page: PreparedPage,
    layout: PageLayout,
    bbox_px: list[int],
    *,
    source_kind: str,
) -> FigureCandidate | None:
    page_h, page_w = page.foreground_mask.shape[:2]
    left, top, right, bottom = bbox_px
    width = right - left
    height = bottom - top
    area = width * height
    content_left, content_top, content_right, content_bottom = layout.content_bbox
    content_w = max(1, content_right - content_left)
    content_h = max(1, content_bottom - content_top)
    content_area = max(1, content_w * content_h)
    if width < int(round(page_w * 0.045)):
        return None
    if height < int(round(page_h * 0.040)):
        return None
    if area <= int(round(page_w * page_h * 0.004)):
        return None
    if area >= int(round(content_area * 0.78)):
        return None
    return FigureCandidate(
        bbox_px=list(bbox_px),
        source_kind=source_kind,
        area_ratio=area / content_area,
        width_ratio=width / content_w,
        height_ratio=height / content_h,
        center_x=(left + right) / 2,
        center_y=(top + bottom) / 2,
    )


def _multi_panel_pair_is_mergeable(
    left_bbox: list[int],
    right_bbox: list[int],
    *,
    max_gap_x: int,
    max_gap_y: int,
) -> bool:
    horizontal_gap = _bbox_horizontal_gap(left_bbox, right_bbox)
    vertical_gap = _bbox_vertical_gap(left_bbox, right_bbox)
    vertical_overlap = _axis_overlap_ratio(left_bbox[1], left_bbox[3], right_bbox[1], right_bbox[3])
    horizontal_overlap = _axis_overlap_ratio(left_bbox[0], left_bbox[2], right_bbox[0], right_bbox[2])
    if horizontal_gap <= max_gap_x and vertical_overlap >= 0.30:
        return True
    if vertical_gap <= max_gap_y and horizontal_overlap >= 0.30:
        return True
    return False


def _candidate_overlaps_used_boxes(
    candidate_bbox: list[int],
    occupied_candidate_bboxes: Sequence[list[int]] | None,
) -> bool:
    if not occupied_candidate_bboxes:
        return False
    for used_bbox in occupied_candidate_bboxes:
        if _bbox_iou(candidate_bbox, used_bbox) >= 0.72:
            return True
        if _bbox_iof(candidate_bbox, used_bbox) >= 0.85:
            return True
        if _bbox_iof(used_bbox, candidate_bbox) >= 0.85:
            return True
    return False


def _bbox_center_in_bbox(candidate_bbox: list[int], roi_bbox: list[int]) -> bool:
    center_x = (candidate_bbox[0] + candidate_bbox[2]) / 2
    center_y = (candidate_bbox[1] + candidate_bbox[3]) / 2
    return roi_bbox[0] <= center_x <= roi_bbox[2] and roi_bbox[1] <= center_y <= roi_bbox[3]


def _apply_vertical_band(bbox_px: list[int], vertical_region: str, *, rescue: bool = False) -> list[int]:
    left, top, right, bottom = bbox_px
    height = bottom - top
    if rescue:
        if vertical_region == "top":
            return [left, top, right, top + int(round(height * 0.55))]
        if vertical_region == "bottom":
            return [left, bottom - int(round(height * 0.55)), right, bottom]
        return [left, top + int(round(height * 0.10)), right, bottom - int(round(height * 0.10))]
    if vertical_region == "top":
        return [left, top, right, top + int(round(height * 0.42))]
    if vertical_region == "bottom":
        return [left, bottom - int(round(height * 0.42)), right, bottom]
    return [left, top + int(round(height * 0.18)), right, bottom - int(round(height * 0.18))]


def _refine_candidate_bbox(
    page: PreparedPage,
    layout: PageLayout,
    candidate: FigureCandidate,
    anchor: FigureAnchorHint,
    *,
    matched_caption_box: DetectedLayoutBox | None = None,
) -> tuple[list[int] | None, str]:
    page_h, page_w = page.foreground_mask.shape[:2]
    bbox = list(candidate.bbox_px)
    pad_x = max(4, int(round(page_w * 0.012)))
    pad_y = max(4, int(round(page_h * 0.012)))
    bbox[0] -= pad_x
    bbox[1] -= pad_y
    bbox[2] += pad_x
    bbox[3] += pad_y

    strategy_suffix = "+pad"
    if anchor.layout_hint == "diagram_with_caption" and matched_caption_box is not None:
        caption_bbox = matched_caption_box.bbox_px
        bbox = [
            min(bbox[0], caption_bbox[0]),
            min(bbox[1], caption_bbox[1]),
            max(bbox[2], caption_bbox[2]),
            max(bbox[3], caption_bbox[3]),
        ]
        strategy_suffix += "+caption_box_union"
    elif anchor.layout_hint == "diagram_with_caption":
        extended_bottom = _extend_caption_bottom(page, bbox)
        if extended_bottom > bbox[3]:
            bbox[3] = extended_bottom
            strategy_suffix += "+caption_expand"

    column_bbox = _resolve_column_constraint(anchor, layout, candidate.bbox_px)
    if column_bbox is not None:
        bbox = [
            max(bbox[0], column_bbox[0]),
            max(bbox[1], column_bbox[1]),
            min(bbox[2], column_bbox[2]),
            min(bbox[3], column_bbox[3]),
        ]
        strategy_suffix += "+column_clip"

    clipped = _clip_bbox(bbox, page_w=page_w, page_h=page_h)
    return clipped, strategy_suffix


def _resolve_column_constraint(anchor: FigureAnchorHint, layout: PageLayout, candidate_bbox: list[int]) -> list[int] | None:
    if not layout.is_double_column or anchor.position_hint.startswith("full_width"):
        return None
    if anchor.position_hint.endswith("left"):
        return layout.left_column_bbox
    if anchor.position_hint.endswith("right"):
        return layout.right_column_bbox
    if layout.left_column_bbox is None or layout.right_column_bbox is None:
        return None
    center_x = (candidate_bbox[0] + candidate_bbox[2]) / 2
    left_column = layout.left_column_bbox
    right_column = layout.right_column_bbox
    if left_column[0] <= center_x <= left_column[2]:
        return left_column
    if right_column[0] <= center_x <= right_column[2]:
        return right_column
    return None


def _extend_caption_bottom(page: PreparedPage, bbox_px: list[int]) -> int:
    page_h, page_w = page.text_mask.shape[:2]
    left, _, right, bottom = bbox_px
    probe_height = max(1, int(round(page_h * 0.06)))
    probe_left = max(0, left - int(round((right - left) * 0.10)))
    probe_right = min(page_w, right + int(round((right - left) * 0.10)))
    probe_top = bottom
    probe_bottom = min(page_h, bottom + probe_height)
    region = page.text_mask[probe_top:probe_bottom, probe_left:probe_right]
    if region.size == 0:
        return bottom
    row_counts = np.count_nonzero(region > 0, axis=1)
    threshold = max(2, int(round(region.shape[1] * 0.02)))
    active_rows = np.flatnonzero(row_counts >= threshold)
    if len(active_rows) == 0:
        return bottom
    return min(page_h, probe_top + int(active_rows[-1]) + 1)


@lru_cache(maxsize=1)
def _resolve_magick_command() -> str | None:
    return shutil.which("magick")


def _crop_with_backend(source_path: Path, target_path: Path, bbox_px: list[int]) -> str:
    magick_command = _resolve_magick_command()
    if magick_command is not None:
        try:
            _run_magick_crop(magick_command, source_path, target_path, bbox_px)
            return "magick"
        except (subprocess.SubprocessError, OSError):
            _crop_with_cv2(source_path, target_path, bbox_px)
            return "magick_fallback_cv2"
    _crop_with_cv2(source_path, target_path, bbox_px)
    return "cv2"


def _run_magick_crop(magick_command: str, source_path: Path, target_path: Path, bbox_px: list[int]) -> None:
    left, top, right, bottom = bbox_px
    width = right - left
    height = bottom - top
    subprocess.run(
        [
            magick_command,
            str(source_path),
            "-crop",
            f"{width}x{height}+{left}+{top}",
            "+repage",
            "-strip",
            str(target_path),
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=15,
    )


def _crop_with_cv2(source_path: Path, target_path: Path, bbox_px: list[int]) -> None:
    source = np.fromfile(str(source_path), dtype=np.uint8)
    image = cv2.imdecode(source, cv2.IMREAD_COLOR)
    if image is None:
        raise FileNotFoundError(f"Failed to read image for local crop: {source_path}")
    left, top, right, bottom = bbox_px
    crop = image[top:bottom, left:right]
    if crop.size == 0:
        raise RuntimeError(f"Empty crop box: {bbox_px}")
    _write_png(target_path, crop)


def _write_debug_bundle(
    *,
    context: Stage3Context,
    page: PreparedPage,
    layout: PageLayout,
    detector_run: DetectorRun,
    figure_id: str,
    doc_kind: str,
    anchor: FigureAnchorHint,
    decision: CropDecision,
    target_path: Path,
) -> None:
    debug_dir = context.figure_debug_dir(doc_kind)
    debug_dir.mkdir(parents=True, exist_ok=True)

    overlay = page.detect_bgr.copy()
    _draw_bbox(overlay, layout.content_bbox, (255, 200, 0), 2)
    if layout.left_column_bbox is not None:
        _draw_bbox(overlay, layout.left_column_bbox, (140, 140, 255), 1)
    if layout.right_column_bbox is not None:
        _draw_bbox(overlay, layout.right_column_bbox, (140, 140, 255), 1)
    strict_anchor_roi = decision.debug_payload.get("strict_anchor_roi") or decision.debug_payload.get("anchor_roi")
    if isinstance(strict_anchor_roi, list) and len(strict_anchor_roi) == 4:
        _draw_bbox(overlay, [int(item) for item in strict_anchor_roi], (0, 255, 0), 2)
    rescue_anchor_roi = decision.debug_payload.get("rescue_anchor_roi")
    if isinstance(rescue_anchor_roi, list) and len(rescue_anchor_roi) == 4:
        _draw_bbox(overlay, [int(item) for item in rescue_anchor_roi], (255, 255, 0), 2)

    if detector_run.backend == DEFAULT_DETECTOR_BACKEND:
        for box in decision.debug_payload.get("paddle_boxes", []):
            bbox_px = box.get("bbox_px")
            if isinstance(bbox_px, list) and len(bbox_px) == 4:
                _draw_bbox(overlay, [int(item) for item in bbox_px], (255, 120, 0), 1)
        for box in decision.debug_payload.get("excluded_boxes", []):
            bbox_px = box.get("bbox_px")
            if isinstance(bbox_px, list) and len(bbox_px) == 4:
                _draw_bbox(overlay, [int(item) for item in bbox_px], (150, 150, 150), 1)
        for box in decision.debug_payload.get("eligible_boxes", []):
            bbox_px = box.get("bbox_px")
            if isinstance(bbox_px, list) and len(bbox_px) == 4:
                _draw_bbox(overlay, [int(item) for item in bbox_px], (0, 220, 220), 1)
    else:
        for score_payload in decision.debug_payload.get("scores", []):
            bbox_px = score_payload.get("bbox_px")
            if isinstance(bbox_px, list) and len(bbox_px) == 4:
                color = (0, 220, 220)
                if decision.candidate_bbox_px == bbox_px:
                    color = (0, 0, 255)
                _draw_bbox(overlay, [int(item) for item in bbox_px], color, 1)

    if decision.candidate_bbox_px is not None:
        _draw_bbox(overlay, decision.candidate_bbox_px, (0, 0, 255), 2)
    if decision.bbox_px is not None:
        _draw_bbox(overlay, decision.bbox_px, (255, 0, 255), 2)

    _write_png(debug_dir / f"{figure_id}_overlay.png", overlay)
    _write_png(debug_dir / f"{figure_id}_text_mask.png", page.text_mask)
    _write_png(debug_dir / f"{figure_id}_table_mask.png", page.table_grid_mask)
    _write_png(debug_dir / f"{figure_id}_seed_mask.png", page.figure_seed_mask)

    debug_payload = {
        "figure_id": figure_id,
        "doc_kind": doc_kind,
        "page_path": str(page.page_path),
        "target_path": str(target_path),
        "anchor": anchor.to_payload(),
        "decision": {
            "bbox_px": decision.bbox_px,
            "crop_confidence": decision.crop_confidence,
            "crop_strategy": decision.crop_strategy,
            "fallback_reason": decision.fallback_reason,
            "candidate_bbox_px": decision.candidate_bbox_px,
        },
        **decision.debug_payload,
    }
    (debug_dir / f"{figure_id}_debug.json").write_text(
        json.dumps(debug_payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def _write_png(path: Path, image: np.ndarray) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if image.dtype != np.uint8:
        image = np.clip(image, 0, 255).astype(np.uint8)
    ok, encoded = cv2.imencode(".png", image)
    if not ok:
        raise RuntimeError(f"Failed to encode png: {path}")
    encoded.tofile(str(path))


def _draw_bbox(image: np.ndarray, bbox_px: list[int], color: tuple[int, int, int], thickness: int) -> None:
    left, top, right, bottom = bbox_px
    cv2.rectangle(image, (left, top), (right, bottom), color, thickness)


def _triangular_score(value: float, *, low: float, target: float, high: float) -> float:
    if value <= low or value >= high:
        return 0.0
    if value == target:
        return 1.0
    if value < target:
        return (value - low) / max(1e-6, target - low)
    return (high - value) / max(1e-6, high - target)


def _clip_bbox(bbox_px: list[int], *, page_w: int, page_h: int) -> list[int] | None:
    left, top, right, bottom = bbox_px
    left = max(0, min(page_w, int(left)))
    top = max(0, min(page_h, int(top)))
    right = max(0, min(page_w, int(right)))
    bottom = max(0, min(page_h, int(bottom)))
    if right <= left or bottom <= top:
        return None
    return [left, top, right, bottom]


def _union_bboxes(left_bbox: list[int], right_bbox: list[int]) -> list[int]:
    return [
        min(left_bbox[0], right_bbox[0]),
        min(left_bbox[1], right_bbox[1]),
        max(left_bbox[2], right_bbox[2]),
        max(left_bbox[3], right_bbox[3]),
    ]


def _bbox_area(bbox_px: list[int]) -> int:
    return max(1, (bbox_px[2] - bbox_px[0]) * (bbox_px[3] - bbox_px[1]))


def _intersection_area(left_bbox: list[int], right_bbox: list[int]) -> int:
    left = max(left_bbox[0], right_bbox[0])
    top = max(left_bbox[1], right_bbox[1])
    right = min(left_bbox[2], right_bbox[2])
    bottom = min(left_bbox[3], right_bbox[3])
    if right <= left or bottom <= top:
        return 0
    return (right - left) * (bottom - top)


def _bbox_iof(left_bbox: list[int], right_bbox: list[int]) -> float:
    return _intersection_area(left_bbox, right_bbox) / max(1, _bbox_area(left_bbox))


def _bbox_iou(left_bbox: list[int], right_bbox: list[int]) -> float:
    intersection = _intersection_area(left_bbox, right_bbox)
    if intersection <= 0:
        return 0.0
    union = max(1, _bbox_area(left_bbox) + _bbox_area(right_bbox) - intersection)
    return intersection / union


def _bbox_horizontal_gap(left_bbox: list[int], right_bbox: list[int]) -> int:
    if left_bbox[2] < right_bbox[0]:
        return right_bbox[0] - left_bbox[2]
    if right_bbox[2] < left_bbox[0]:
        return left_bbox[0] - right_bbox[2]
    return 0


def _bbox_vertical_gap(left_bbox: list[int], right_bbox: list[int]) -> int:
    if left_bbox[3] < right_bbox[1]:
        return right_bbox[1] - left_bbox[3]
    if right_bbox[3] < left_bbox[1]:
        return left_bbox[1] - right_bbox[3]
    return 0


def _axis_overlap_ratio(left_start: int, left_end: int, right_start: int, right_end: int) -> float:
    overlap = max(0, min(left_end, right_end) - max(left_start, right_start))
    span = max(1, min(left_end - left_start, right_end - right_start))
    return overlap / span


def _bbox_crosses_gutter(bbox_px: list[int], gutter_bbox: list[int] | None) -> bool:
    if gutter_bbox is None:
        return False
    overlap = max(0, min(bbox_px[2], gutter_bbox[2]) - max(bbox_px[0], gutter_bbox[0]))
    if overlap <= 0:
        return False
    bbox_width = max(1, bbox_px[2] - bbox_px[0])
    tolerance = max(8, int(round(bbox_width * 0.03)))
    return overlap > tolerance


def _allow_small_gutter_bleed(candidate: FigureCandidate, anchor: FigureAnchorHint, layout: PageLayout) -> bool:
    if layout.gutter_bbox is None:
        return False
    if anchor.position_hint.startswith("full_width"):
        return False
    if anchor.size_hint not in {"small", "medium"}:
        return False
    column_bbox = _resolve_column_constraint(anchor, layout, candidate.bbox_px)
    if column_bbox is None:
        return False
    if not (column_bbox[0] <= candidate.center_x <= column_bbox[2]):
        return False
    overlap = max(0, min(candidate.bbox_px[2], layout.gutter_bbox[2]) - max(candidate.bbox_px[0], layout.gutter_bbox[0]))
    if overlap <= 0:
        return False
    gutter_width = max(1, layout.gutter_bbox[2] - layout.gutter_bbox[0])
    candidate_width = max(1, candidate.bbox_px[2] - candidate.bbox_px[0])
    max_allowed = min(int(round(gutter_width * 0.65)), int(round(candidate_width * 0.48)))
    return overlap <= max(14, max_allowed)
