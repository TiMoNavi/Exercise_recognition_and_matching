from __future__ import annotations

from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from GPT.client.responses_client import StructuredModelClient
from stage3.models import FigureAnchorHint
from stage3.performance.profiler import ProfilingModelClient

FIGURE_LOCALIZATION_SCHEMA: dict[str, object] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "localizations": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "anchor_index": {"type": "integer"},
                    "coarse_bbox_1000": {
                        "type": ["array", "null"],
                        "items": {"type": "integer"},
                        "minItems": 4,
                        "maxItems": 4,
                    },
                    "confidence": {"type": "number"},
                    "reason": {"type": "string"},
                },
                "required": ["anchor_index", "coarse_bbox_1000", "confidence", "reason"],
            },
        }
    },
    "required": ["localizations"],
}


def localize_anchors_with_model(
    *,
    doc_kind: str,
    page_path: Path,
    page_no: int,
    anchors: Sequence[FigureAnchorHint],
    model_client_factory: Callable[[], StructuredModelClient] | None,
    model_request_output_path: Path | None = None,
) -> list[FigureAnchorHint]:
    normalized_anchors = [anchor for anchor in anchors if isinstance(anchor, FigureAnchorHint)]
    if not normalized_anchors or model_client_factory is None:
        return list(normalized_anchors)
    if all(anchor.coarse_bbox_1000 is not None and anchor.coarse_bbox_confidence > 0.0 for anchor in normalized_anchors):
        return list(normalized_anchors)

    prompt_text = _render_localization_prompt(
        doc_kind=doc_kind,
        page_name=page_path.name,
        page_no=page_no,
        anchors=normalized_anchors,
    )
    base_client = model_client_factory()
    client: StructuredModelClient = base_client
    if model_request_output_path is not None:
        client = ProfilingModelClient(base_client, output_path=model_request_output_path)
    try:
        response = client.create_structured(
            task_name="stage3_figure_localize",
            prompt_text=prompt_text,
            schema_name="stage3_figure_localization",
            schema=FIGURE_LOCALIZATION_SCHEMA,
            image_paths=[page_path],
            metadata={
                "doc_kind": doc_kind,
                "current_page_name": page_path.name,
                "current_page_no": page_no,
                "anchor_count": len(normalized_anchors),
            },
            reasoning_effort="low",
            max_output_tokens=max(900, 160 * len(normalized_anchors)),
        )
    except Exception:
        return list(normalized_anchors)
    finally:
        if hasattr(client, "close"):
            getattr(client, "close")()

    best_by_index: dict[int, tuple[list[int], float, str]] = {}
    for row in _iter_localizations(response):
        anchor_index = _coerce_index(row.get("anchor_index"))
        if anchor_index is None or anchor_index < 0 or anchor_index >= len(normalized_anchors):
            continue
        bbox_1000 = _normalize_bbox_1000(row.get("coarse_bbox_1000"))
        confidence = _clamp_probability(row.get("confidence"))
        reason = str(row.get("reason", "")).strip()
        if bbox_1000 is None or confidence < 0.18:
            continue
        previous = best_by_index.get(anchor_index)
        if previous is not None and previous[1] >= confidence:
            continue
        best_by_index[anchor_index] = (bbox_1000, confidence, reason)

    localized_anchors: list[FigureAnchorHint] = []
    for index, anchor in enumerate(normalized_anchors):
        localized = best_by_index.get(index)
        if localized is None:
            localized_anchors.append(anchor)
            continue
        bbox_1000, coarse_bbox_confidence, coarse_bbox_reason = localized
        payload = anchor.to_payload()
        payload["coarse_bbox_1000"] = bbox_1000
        payload["coarse_bbox_confidence"] = coarse_bbox_confidence
        payload["coarse_bbox_reason"] = coarse_bbox_reason
        updated_anchor = FigureAnchorHint.from_payload(payload)
        localized_anchors.append(updated_anchor or anchor)
    return localized_anchors


def _render_localization_prompt(
    *,
    doc_kind: str,
    page_name: str,
    page_no: int,
    anchors: Sequence[FigureAnchorHint],
) -> str:
    doc_label = "question" if doc_kind == "question" else "answer"
    lines = [
        "You are localizing coarse figure boxes on a single textbook page.",
        "The attached image is the full page.",
        "Return one localization row for every anchor_index listed below.",
        "coarse_bbox_1000 must use normalized page coordinates [left, top, right, bottom] on a 0-1000 scale.",
        "Prefer the actual figure region and avoid grabbing surrounding body text when possible.",
        "position_hint and layout_hint are weak hints. nearby_text is the strongest ownership clue and is usually a quote-like snippet from the owner text.",
        "If you are unsure, return coarse_bbox_1000=null with a low confidence instead of guessing.",
        "Do not return the entire page unless the figure truly spans almost the whole content area.",
        "Do not force different anchors on the same page into different regions when the evidence is weak.",
        "If multiple anchors are ambiguous, prefer returning null for the uncertain ones instead of spreading boxes across lower sections of the page.",
        "Return JSON only.",
        "",
        f"Document kind: {doc_label}",
        f"Page: {page_name} (page_no={page_no})",
        "",
        "Anchors in reading order:",
    ]
    for index, anchor in enumerate(anchors):
        lines.append(
            (
                f"- anchor_index={index}; label={anchor.label}; position_hint={anchor.position_hint}; "
                f"size_hint={anchor.size_hint}; layout_hint={anchor.layout_hint}; nearby_text={anchor.nearby_text}"
            )
        )
    return "\n".join(lines)


def _iter_localizations(payload: object) -> list[dict[str, Any]]:
    if not isinstance(payload, dict):
        return []
    rows = payload.get("localizations")
    if not isinstance(rows, list):
        return []
    return [item for item in rows if isinstance(item, dict)]


def _coerce_index(value: object) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _normalize_bbox_1000(value: object) -> list[int] | None:
    if not isinstance(value, (list, tuple)) or len(value) != 4:
        return None
    coords: list[int] = []
    try:
        for item in value:
            coords.append(int(item))
    except (TypeError, ValueError):
        return None
    left, top, right, bottom = coords
    left = max(0, min(1000, left))
    top = max(0, min(1000, top))
    right = max(0, min(1000, right))
    bottom = max(0, min(1000, bottom))
    if right <= left or bottom <= top:
        return None
    width = right - left
    height = bottom - top
    area = width * height
    if width < 35 or height < 35:
        return None
    if area >= 930_000:
        return None
    return [left, top, right, bottom]


def _clamp_probability(value: object) -> float:
    try:
        numeric = float(value)
    except (TypeError, ValueError):
        return 0.0
    if numeric < 0.0:
        return 0.0
    if numeric > 1.0:
        return 1.0
    return numeric
