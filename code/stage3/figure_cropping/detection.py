from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

from stage3.models import FigureCandidate, PageLayout

TARGET_LONG_EDGE = 2200


@dataclass(slots=True)
class PreparedPage:
    page_path: Path
    original_bgr: np.ndarray
    detect_bgr: np.ndarray
    gray: np.ndarray
    foreground_mask: np.ndarray
    edge_mask: np.ndarray
    text_mask: np.ndarray
    horizontal_lines: np.ndarray
    vertical_lines: np.ndarray
    table_grid_mask: np.ndarray
    figure_seed_mask: np.ndarray
    scale_x: float
    scale_y: float


def prepare_page_for_detection(page_path: Path) -> PreparedPage:
    original_bgr = _read_image_bgr(page_path)
    detect_bgr, scale_x, scale_y = _resize_for_detection(original_bgr)
    gray = cv2.cvtColor(detect_bgr, cv2.COLOR_BGR2GRAY)
    gray = cv2.GaussianBlur(gray, (5, 5), 0)
    foreground_mask = _build_foreground_mask(gray)
    text_mask = _build_text_mask(foreground_mask)
    horizontal_lines, vertical_lines, table_grid_mask = _build_line_masks(foreground_mask)
    figure_seed_mask = _build_figure_seed_mask(
        foreground_mask=foreground_mask,
        text_mask=text_mask,
        table_grid_mask=table_grid_mask,
    )
    edge_mask = cv2.Canny(gray, 80, 180)
    return PreparedPage(
        page_path=page_path,
        original_bgr=original_bgr,
        detect_bgr=detect_bgr,
        gray=gray,
        foreground_mask=foreground_mask,
        edge_mask=edge_mask,
        text_mask=text_mask,
        horizontal_lines=horizontal_lines,
        vertical_lines=vertical_lines,
        table_grid_mask=table_grid_mask,
        figure_seed_mask=figure_seed_mask,
        scale_x=original_bgr.shape[1] / detect_bgr.shape[1],
        scale_y=original_bgr.shape[0] / detect_bgr.shape[0],
    )


def detect_page_layout(page: PreparedPage) -> PageLayout:
    page_h, page_w = page.foreground_mask.shape[:2]
    content_bbox = _detect_content_bbox(page.foreground_mask)
    content_left, content_top, content_right, content_bottom = content_bbox
    body_top = content_top + int(round((content_bottom - content_top) * 0.10))
    body_bottom = content_bottom - int(round((content_bottom - content_top) * 0.06))
    if body_bottom <= body_top:
        body_top = content_top
        body_bottom = content_bottom
    content = page.foreground_mask[body_top:body_bottom, content_left:content_right]
    content_h, content_w = content.shape[:2]

    if content_h <= 0 or content_w <= 0:
        return PageLayout(detection_size=[page_w, page_h], content_bbox=[0, 0, page_w, page_h])

    band_start = content_left + int(round(content_w * 0.30))
    band_end = content_left + int(round(content_w * 0.70))
    center_strip = page.foreground_mask[body_top:body_bottom, band_start:band_end]
    column_projection = np.count_nonzero(center_strip > 0, axis=0)
    low_density_threshold = max(1.0, content_h * 0.045)
    low_density = column_projection <= low_density_threshold
    gutter_start, gutter_end = _largest_true_run(low_density)
    if gutter_end > gutter_start:
        gutter_start += band_start
        gutter_end += band_start
        gutter_width = gutter_end - gutter_start
        gutter = page.foreground_mask[body_top:body_bottom, gutter_start:gutter_end]
        empty_row_ratio = float(np.mean(np.count_nonzero(gutter > 0, axis=1) <= max(1, gutter_width // 10)))
        if (
            gutter_width >= int(round(content_w * 0.03))
            and empty_row_ratio >= 0.45
            and (gutter_start - content_left) >= int(round(content_w * 0.20))
            and (content_right - gutter_end) >= int(round(content_w * 0.20))
        ):
            return PageLayout(
                detection_size=[page_w, page_h],
                content_bbox=content_bbox,
                is_double_column=True,
                left_column_bbox=[content_left, content_top, gutter_start, content_bottom],
                right_column_bbox=[gutter_end, content_top, content_right, content_bottom],
                gutter_bbox=[gutter_start, content_top, gutter_end, content_bottom],
            )

    return PageLayout(detection_size=[page_w, page_h], content_bbox=content_bbox)


def detect_figure_candidates(page: PreparedPage, layout: PageLayout) -> list[FigureCandidate]:
    page_h, page_w = page.foreground_mask.shape[:2]
    content_left, content_top, content_right, content_bottom = layout.content_bbox
    content_w = max(1, content_right - content_left)
    content_h = max(1, content_bottom - content_top)
    text_dilated = cv2.dilate(
        page.text_mask,
        cv2.getStructuringElement(
            cv2.MORPH_RECT,
            (
                max(3, int(round(page_w * 0.012))),
                max(3, int(round(page_h * 0.008))),
            ),
        ),
        iterations=1,
    )
    non_text_mask = cv2.bitwise_and(page.foreground_mask, cv2.bitwise_not(text_dilated))
    non_text_mask = cv2.bitwise_and(non_text_mask, cv2.bitwise_not(page.table_grid_mask))

    group_kernel = cv2.getStructuringElement(
        cv2.MORPH_RECT,
        (
            max(5, int(round(page_w * 0.018))),
            max(5, int(round(page_h * 0.014))),
        ),
    )
    grouped_seed = cv2.morphologyEx(page.figure_seed_mask, cv2.MORPH_CLOSE, group_kernel)
    grouped_non_text = cv2.morphologyEx(non_text_mask, cv2.MORPH_CLOSE, group_kernel)
    mixed_block_mask = cv2.bitwise_and(page.foreground_mask, cv2.bitwise_not(page.table_grid_mask))
    grouped_mixed = cv2.morphologyEx(mixed_block_mask, cv2.MORPH_CLOSE, group_kernel)

    candidates: list[FigureCandidate] = []
    candidates.extend(_extract_candidates_from_mask(grouped_seed, "figure_seed", page, layout))
    candidates.extend(_extract_candidates_from_mask(grouped_non_text, "non_text_block", page, layout))
    candidates.extend(_extract_candidates_from_mask(grouped_mixed, "mixed_block", page, layout))
    candidates.extend(_merge_close_candidates(candidates, page, layout))

    deduped: list[FigureCandidate] = []
    for candidate in sorted(candidates, key=lambda item: (item.area_ratio, item.seed_density, item.edge_density), reverse=True):
        if any(_bbox_iou(candidate.bbox_px, other.bbox_px) >= 0.85 for other in deduped):
            continue
        if _is_inside_bbox(candidate.bbox_px, layout.gutter_bbox):
            continue
        deduped.append(candidate)
    return deduped


def measure_candidate(page: PreparedPage, layout: PageLayout, bbox_px: list[int], *, source_kind: str, merged_count: int = 1) -> FigureCandidate | None:
    page_h, page_w = page.foreground_mask.shape[:2]
    clipped_bbox = _clip_bbox(bbox_px, page_w=page_w, page_h=page_h)
    if clipped_bbox is None:
        return None
    left, top, right, bottom = clipped_bbox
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
    if area < int(round(page_w * page_h * 0.004)):
        return None
    if area > int(round(page_w * page_h * 0.55)):
        return None

    foreground_density = _mask_density(page.foreground_mask, clipped_bbox)
    text_density = _mask_density(page.text_mask, clipped_bbox)
    seed_density = _mask_density(page.figure_seed_mask, clipped_bbox)
    edge_density = _mask_density(page.edge_mask, clipped_bbox)
    horizontal_line_density = _mask_density(page.horizontal_lines, clipped_bbox)
    vertical_line_density = _mask_density(page.vertical_lines, clipped_bbox)
    grid_density = _mask_density(page.table_grid_mask, clipped_bbox)
    whitespace_ratio = _whitespace_ring_ratio(page.foreground_mask, clipped_bbox)
    caption_density = _caption_density(page.text_mask, clipped_bbox, page_h=page_h)

    if text_density >= 0.82 and seed_density <= 0.005 and edge_density <= 0.08:
        return None
    if foreground_density <= 0.01:
        return None

    return FigureCandidate(
        bbox_px=clipped_bbox,
        source_kind=source_kind,
        merged_count=merged_count,
        area_ratio=area / content_area,
        width_ratio=width / content_w,
        height_ratio=height / content_h,
        foreground_density=foreground_density,
        text_density=text_density,
        seed_density=seed_density,
        edge_density=edge_density,
        horizontal_line_density=horizontal_line_density,
        vertical_line_density=vertical_line_density,
        grid_density=grid_density,
        whitespace_ratio=whitespace_ratio,
        caption_density=caption_density,
        center_x=(left + right) / 2,
        center_y=(top + bottom) / 2,
    )


def map_detection_bbox_to_original(page: PreparedPage, bbox_px: list[int]) -> list[int]:
    left, top, right, bottom = bbox_px
    original_h, original_w = page.original_bgr.shape[:2]
    mapped = [
        max(0, min(original_w, int(round(left * page.scale_x)))),
        max(0, min(original_h, int(round(top * page.scale_y)))),
        max(0, min(original_w, int(round(right * page.scale_x)))),
        max(0, min(original_h, int(round(bottom * page.scale_y)))),
    ]
    if mapped[2] <= mapped[0]:
        mapped[2] = min(original_w, mapped[0] + 1)
    if mapped[3] <= mapped[1]:
        mapped[3] = min(original_h, mapped[1] + 1)
    return mapped


def _read_image_bgr(path: Path) -> np.ndarray:
    payload = np.fromfile(str(path), dtype=np.uint8)
    image = cv2.imdecode(payload, cv2.IMREAD_COLOR)
    if image is None:
        raise FileNotFoundError(f"Failed to read image: {path}")
    return image


def _resize_for_detection(image: np.ndarray) -> tuple[np.ndarray, float, float]:
    height, width = image.shape[:2]
    long_edge = max(height, width)
    if long_edge == TARGET_LONG_EDGE:
        return image.copy(), 1.0, 1.0
    scale = TARGET_LONG_EDGE / long_edge
    new_width = max(1, int(round(width * scale)))
    new_height = max(1, int(round(height * scale)))
    interpolation = cv2.INTER_LINEAR if scale >= 1.0 else cv2.INTER_AREA
    resized = cv2.resize(image, (new_width, new_height), interpolation=interpolation)
    return resized, width / new_width, height / new_height


def _build_foreground_mask(gray: np.ndarray) -> np.ndarray:
    thresholded = cv2.adaptiveThreshold(
        gray,
        255,
        cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
        cv2.THRESH_BINARY_INV,
        31,
        11,
    )
    thresholded = cv2.medianBlur(thresholded, 3)
    return thresholded


def _build_text_mask(foreground_mask: np.ndarray) -> np.ndarray:
    page_h, page_w = foreground_mask.shape[:2]
    kernel = cv2.getStructuringElement(
        cv2.MORPH_RECT,
        (
            max(11, int(round(page_w * 0.018))),
            max(2, int(round(page_h * 0.004))),
        ),
    )
    merged_lines = cv2.morphologyEx(foreground_mask, cv2.MORPH_CLOSE, kernel)
    component_count, _, stats, _ = cv2.connectedComponentsWithStats(merged_lines, connectivity=8)
    text_mask = np.zeros_like(foreground_mask)
    page_area = page_w * page_h
    for index in range(1, component_count):
        x, y, width, height, area = stats[index]
        bbox_area = max(1, width * height)
        aspect = width / max(1, height)
        fill_ratio = area / bbox_area
        if area < page_area * 0.00012:
            continue
        is_text_line = (
            height <= int(round(page_h * 0.055))
            and width >= int(round(page_w * 0.028))
            and aspect >= 1.3
            and fill_ratio >= 0.05
        )
        compact_text = (
            height <= int(round(page_h * 0.025))
            and width >= int(round(page_w * 0.018))
            and fill_ratio >= 0.08
        )
        if is_text_line or compact_text:
            text_mask[y : y + height, x : x + width] = 255
    text_mask = cv2.dilate(text_mask, cv2.getStructuringElement(cv2.MORPH_RECT, (3, 3)), iterations=1)
    return text_mask


def _build_line_masks(foreground_mask: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    page_h, page_w = foreground_mask.shape[:2]
    horizontal_kernel = cv2.getStructuringElement(
        cv2.MORPH_RECT,
        (max(20, int(round(page_w * 0.045))), 1),
    )
    vertical_kernel = cv2.getStructuringElement(
        cv2.MORPH_RECT,
        (1, max(20, int(round(page_h * 0.045)))),
    )
    horizontal_lines = cv2.morphologyEx(foreground_mask, cv2.MORPH_OPEN, horizontal_kernel)
    vertical_lines = cv2.morphologyEx(foreground_mask, cv2.MORPH_OPEN, vertical_kernel)
    horizontal_lines = cv2.dilate(horizontal_lines, cv2.getStructuringElement(cv2.MORPH_RECT, (3, 1)), iterations=1)
    vertical_lines = cv2.dilate(vertical_lines, cv2.getStructuringElement(cv2.MORPH_RECT, (1, 3)), iterations=1)
    intersections = cv2.bitwise_and(
        cv2.dilate(horizontal_lines, cv2.getStructuringElement(cv2.MORPH_RECT, (3, 3)), iterations=1),
        cv2.dilate(vertical_lines, cv2.getStructuringElement(cv2.MORPH_RECT, (3, 3)), iterations=1),
    )
    table_grid_mask = cv2.dilate(
        intersections,
        cv2.getStructuringElement(
            cv2.MORPH_RECT,
            (
                max(5, int(round(page_w * 0.02))),
                max(5, int(round(page_h * 0.02))),
            ),
        ),
        iterations=1,
    )
    return horizontal_lines, vertical_lines, table_grid_mask


def _build_figure_seed_mask(
    *,
    foreground_mask: np.ndarray,
    text_mask: np.ndarray,
    table_grid_mask: np.ndarray,
) -> np.ndarray:
    page_h, page_w = foreground_mask.shape[:2]
    text_dilated = cv2.dilate(
        text_mask,
        cv2.getStructuringElement(
            cv2.MORPH_RECT,
            (
                max(3, int(round(page_w * 0.012))),
                max(3, int(round(page_h * 0.008))),
            ),
        ),
        iterations=1,
    )
    seed_mask = cv2.bitwise_and(foreground_mask, cv2.bitwise_not(text_dilated))
    seed_mask = cv2.bitwise_and(seed_mask, cv2.bitwise_not(table_grid_mask))
    close_kernel = cv2.getStructuringElement(
        cv2.MORPH_RECT,
        (
            max(5, int(round(page_w * 0.012))),
            max(5, int(round(page_h * 0.012))),
        ),
    )
    seed_mask = cv2.morphologyEx(seed_mask, cv2.MORPH_CLOSE, close_kernel)
    seed_mask = cv2.morphologyEx(seed_mask, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (3, 3)))
    return seed_mask


def _detect_content_bbox(foreground_mask: np.ndarray) -> list[int]:
    page_h, page_w = foreground_mask.shape[:2]
    row_projection = np.count_nonzero(foreground_mask > 0, axis=1)
    col_projection = np.count_nonzero(foreground_mask > 0, axis=0)
    row_threshold = max(2, int(round(page_w * 0.002)))
    col_threshold = max(2, int(round(page_h * 0.002)))
    rows = np.flatnonzero(row_projection >= row_threshold)
    cols = np.flatnonzero(col_projection >= col_threshold)
    if len(rows) == 0 or len(cols) == 0:
        return [0, 0, page_w, page_h]
    top = max(0, int(rows[0]) - int(round(page_h * 0.01)))
    bottom = min(page_h, int(rows[-1]) + int(round(page_h * 0.01)))
    left = max(0, int(cols[0]) - int(round(page_w * 0.01)))
    right = min(page_w, int(cols[-1]) + int(round(page_w * 0.01)))
    return [left, top, right, bottom]


def _extract_candidates_from_mask(mask: np.ndarray, source_kind: str, page: PreparedPage, layout: PageLayout) -> list[FigureCandidate]:
    component_count, _, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
    candidates: list[FigureCandidate] = []
    page_h, page_w = mask.shape[:2]
    expand_x = max(4, int(round(page_w * 0.016)))
    expand_y = max(4, int(round(page_h * 0.016)))
    for index in range(1, component_count):
        x, y, width, height, area = stats[index]
        if area <= 0:
            continue
        raw_bbox = [x, y, x + width, y + height]
        candidate = measure_candidate(page, layout, raw_bbox, source_kind=source_kind)
        if candidate is not None:
            candidates.append(candidate)
        expanded_bbox = [x - expand_x, y - expand_y, x + width + expand_x, y + height + expand_y]
        expanded_candidate = measure_candidate(page, layout, expanded_bbox, source_kind=f"{source_kind}_expanded")
        if expanded_candidate is not None:
            candidates.append(expanded_candidate)
    return candidates


def _merge_close_candidates(candidates: list[FigureCandidate], page: PreparedPage, layout: PageLayout) -> list[FigureCandidate]:
    merged: list[FigureCandidate] = []
    page_h, page_w = page.foreground_mask.shape[:2]
    max_x_gap = int(round(page_w * 0.05))
    max_y_gap = int(round(page_h * 0.04))
    for left_index, left_candidate in enumerate(candidates):
        left_bbox = left_candidate.bbox_px
        for right_candidate in candidates[left_index + 1 :]:
            right_bbox = right_candidate.bbox_px
            if _bbox_iou(left_bbox, right_bbox) > 0.1:
                continue
            horizontal_gap = _bbox_horizontal_gap(left_bbox, right_bbox)
            vertical_gap = _bbox_vertical_gap(left_bbox, right_bbox)
            vertical_overlap = _axis_overlap_ratio(left_bbox[1], left_bbox[3], right_bbox[1], right_bbox[3])
            horizontal_overlap = _axis_overlap_ratio(left_bbox[0], left_bbox[2], right_bbox[0], right_bbox[2])
            should_merge = (
                (horizontal_gap <= max_x_gap and vertical_overlap >= 0.45)
                or (vertical_gap <= max_y_gap and horizontal_overlap >= 0.45)
            )
            if not should_merge:
                continue
            merged_bbox = [
                min(left_bbox[0], right_bbox[0]),
                min(left_bbox[1], right_bbox[1]),
                max(left_bbox[2], right_bbox[2]),
                max(left_bbox[3], right_bbox[3]),
            ]
            candidate = measure_candidate(
                page,
                layout,
                merged_bbox,
                source_kind=f"{left_candidate.source_kind}+{right_candidate.source_kind}",
                merged_count=left_candidate.merged_count + right_candidate.merged_count,
            )
            if candidate is not None:
                merged.append(candidate)
    return merged


def _mask_density(mask: np.ndarray, bbox_px: list[int]) -> float:
    left, top, right, bottom = bbox_px
    region = mask[top:bottom, left:right]
    if region.size == 0:
        return 0.0
    return float(np.count_nonzero(region > 0) / region.size)


def _whitespace_ring_ratio(foreground_mask: np.ndarray, bbox_px: list[int]) -> float:
    page_h, page_w = foreground_mask.shape[:2]
    left, top, right, bottom = bbox_px
    expand_x = max(3, int(round(page_w * 0.012)))
    expand_y = max(3, int(round(page_h * 0.012)))
    outer = _clip_bbox([left - expand_x, top - expand_y, right + expand_x, bottom + expand_y], page_w=page_w, page_h=page_h)
    if outer is None:
        return 0.0
    ring_mask = np.zeros_like(foreground_mask)
    outer_left, outer_top, outer_right, outer_bottom = outer
    ring_mask[outer_top:outer_bottom, outer_left:outer_right] = 255
    ring_mask[top:bottom, left:right] = 0
    ring_pixels = np.count_nonzero(ring_mask > 0)
    if ring_pixels <= 0:
        return 0.0
    occupied_pixels = np.count_nonzero(cv2.bitwise_and(foreground_mask, ring_mask) > 0)
    return max(0.0, 1.0 - (occupied_pixels / ring_pixels))


def _caption_density(text_mask: np.ndarray, bbox_px: list[int], *, page_h: int) -> float:
    left, top, right, bottom = bbox_px
    probe_height = max(1, int(round(page_h * 0.06)))
    caption_top = bottom
    caption_bottom = min(page_h, bottom + probe_height)
    caption_left = max(0, left - int(round((right - left) * 0.10)))
    caption_right = min(text_mask.shape[1], right + int(round((right - left) * 0.10)))
    if caption_bottom <= caption_top or caption_right <= caption_left:
        return 0.0
    region = text_mask[caption_top:caption_bottom, caption_left:caption_right]
    if region.size == 0:
        return 0.0
    return float(np.count_nonzero(region > 0) / region.size)


def _clip_bbox(bbox_px: list[int], *, page_w: int, page_h: int) -> list[int] | None:
    left, top, right, bottom = bbox_px
    left = max(0, min(page_w, int(left)))
    top = max(0, min(page_h, int(top)))
    right = max(0, min(page_w, int(right)))
    bottom = max(0, min(page_h, int(bottom)))
    if right <= left or bottom <= top:
        return None
    return [left, top, right, bottom]


def _largest_true_run(values: np.ndarray) -> tuple[int, int]:
    best_start = 0
    best_end = 0
    current_start: int | None = None
    for index, value in enumerate(values.tolist()):
        if value and current_start is None:
            current_start = index
        elif not value and current_start is not None:
            if index - current_start > best_end - best_start:
                best_start, best_end = current_start, index
            current_start = None
    if current_start is not None and len(values) - current_start > best_end - best_start:
        best_start, best_end = current_start, len(values)
    return best_start, best_end


def _bbox_iou(left_bbox: list[int], right_bbox: list[int]) -> float:
    intersection = _intersection_area(left_bbox, right_bbox)
    if intersection <= 0:
        return 0.0
    left_area = max(1, (left_bbox[2] - left_bbox[0]) * (left_bbox[3] - left_bbox[1]))
    right_area = max(1, (right_bbox[2] - right_bbox[0]) * (right_bbox[3] - right_bbox[1]))
    union = left_area + right_area - intersection
    return intersection / union


def _intersection_area(left_bbox: list[int], right_bbox: list[int]) -> int:
    left = max(left_bbox[0], right_bbox[0])
    top = max(left_bbox[1], right_bbox[1])
    right = min(left_bbox[2], right_bbox[2])
    bottom = min(left_bbox[3], right_bbox[3])
    if right <= left or bottom <= top:
        return 0
    return (right - left) * (bottom - top)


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


def _is_inside_bbox(bbox_px: list[int], container_bbox: list[int] | None) -> bool:
    if container_bbox is None:
        return False
    return (
        bbox_px[0] >= container_bbox[0]
        and bbox_px[1] >= container_bbox[1]
        and bbox_px[2] <= container_bbox[2]
        and bbox_px[3] <= container_bbox[3]
    )
