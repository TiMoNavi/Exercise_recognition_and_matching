from __future__ import annotations

import os
from functools import lru_cache
from typing import Any

from stage3.figure_cropping.detection import PreparedPage
from stage3.models import DetectedLayoutBox

PADDLE_LAYOUT_MODEL_NAME = "PP-DocLayout-L"
DEFAULT_PADDLE_DEVICE = "gpu:0"
PADDLE_LAYOUT_THRESHOLD = 0.25

os.environ.setdefault("PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK", "True")
os.environ.setdefault("PADDLE_PDX_MODEL_SOURCE", "BOS")


def detect_layout_boxes(
    page: PreparedPage,
    *,
    device: str | None = None,
) -> tuple[list[DetectedLayoutBox], str, str]:
    preferred_device = (device or DEFAULT_PADDLE_DEVICE).strip() or DEFAULT_PADDLE_DEVICE
    tried_devices: list[str] = []
    for candidate_device in _device_fallback_order(preferred_device):
        tried_devices.append(candidate_device)
        try:
            predictor = _get_layout_detector(candidate_device)
            results = predictor.predict(page.detect_bgr)
            return _normalize_layout_results(results), PADDLE_LAYOUT_MODEL_NAME, candidate_device
        except Exception:
            continue
    tried = ", ".join(tried_devices) or preferred_device
    raise RuntimeError(f"Failed to run Paddle layout detection on devices: {tried}")


def _device_fallback_order(preferred_device: str) -> list[str]:
    if preferred_device == "cpu":
        return ["cpu"]
    return [preferred_device, "cpu"]


@lru_cache(maxsize=4)
def _get_layout_detector(device: str):
    from paddleocr import LayoutDetection

    return LayoutDetection(
        model_name=PADDLE_LAYOUT_MODEL_NAME,
        device=device,
        threshold=PADDLE_LAYOUT_THRESHOLD,
        layout_nms=True,
        layout_merge_bboxes_mode="union",
        layout_unclip_ratio=None,
    )


def _normalize_layout_results(results: object) -> list[DetectedLayoutBox]:
    if not isinstance(results, list) or not results:
        return []
    first_result = results[0]
    if not isinstance(first_result, dict):
        return []
    raw_boxes = first_result.get("boxes", [])
    if not isinstance(raw_boxes, list):
        return []

    normalized: list[DetectedLayoutBox] = []
    for raw_box in raw_boxes:
        box = _normalize_layout_box(raw_box)
        if box is not None:
            normalized.append(box)
    return normalized


def _normalize_layout_box(payload: object) -> DetectedLayoutBox | None:
    if not isinstance(payload, dict):
        return None
    label = str(payload.get("label", "")).strip()
    bbox_px = _normalize_coordinate(payload.get("coordinate"))
    if not label or bbox_px is None:
        return None
    return DetectedLayoutBox(
        label=label,
        score=payload.get("score", 0.0),
        bbox_px=bbox_px,
        raw_payload=_to_builtin_dict(payload),
    )


def _normalize_coordinate(value: object) -> list[int] | None:
    if not isinstance(value, (list, tuple)):
        return None
    if len(value) == 4:
        try:
            left, top, right, bottom = (int(round(float(item))) for item in value)
        except (TypeError, ValueError):
            return None
        if right <= left or bottom <= top:
            return None
        return [left, top, right, bottom]
    if len(value) == 8:
        try:
            points = [float(item) for item in value]
        except (TypeError, ValueError):
            return None
        xs = points[0::2]
        ys = points[1::2]
        left = int(round(min(xs)))
        top = int(round(min(ys)))
        right = int(round(max(xs)))
        bottom = int(round(max(ys)))
        if right <= left or bottom <= top:
            return None
        return [left, top, right, bottom]
    return None


def _to_builtin_dict(payload: dict[str, Any]) -> dict[str, Any]:
    return {str(key): _to_builtin(value) for key, value in payload.items()}


def _to_builtin(value: Any) -> Any:
    if isinstance(value, dict):
        return _to_builtin_dict(value)
    if isinstance(value, (list, tuple)):
        return [_to_builtin(item) for item in value]
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return int(value)
    if isinstance(value, float):
        return float(value)
    try:
        return int(value)
    except (TypeError, ValueError):
        pass
    try:
        return float(value)
    except (TypeError, ValueError):
        pass
    return str(value)
