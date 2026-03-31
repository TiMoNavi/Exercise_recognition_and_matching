from __future__ import annotations

import sys
import subprocess
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

CODE_ROOT = Path(__file__).resolve().parents[1] / "code"
if str(CODE_ROOT) not in sys.path:
    sys.path.insert(0, str(CODE_ROOT))

from GPT.client import FakeResponsesClient
from stage1.json_io import read_json, read_jsonl
from stage3.figure_cropping.cropper import DetectorRun, crop_figure_assets
from stage3.figure_cropping.folder_test import run_folder_crop_test
from stage3.models import DetectedLayoutBox, FigureAnchorHint, FigureCandidate, PageLayout, Stage3Context
from stage3.service import process_explicit_inputs


def _rects_intersect(left: tuple[int, int, int, int], right: tuple[int, int, int, int]) -> bool:
    return not (left[2] <= right[0] or right[2] <= left[0] or left[3] <= right[1] or right[3] <= left[1])


def _draw_text_lines(
    draw: ImageDraw.ImageDraw,
    box: tuple[int, int, int, int],
    *,
    skip_boxes: list[tuple[int, int, int, int]] | None = None,
) -> None:
    skip_boxes = skip_boxes or []
    left, top, right, bottom = box
    y = top
    widths = [0.92, 0.80, 0.88, 0.76, 0.84]
    index = 0
    while y + 8 <= bottom:
        line_right = left + int((right - left) * widths[index % len(widths)])
        line_box = (left, y, line_right, y + 6)
        if not any(_rects_intersect(line_box, item) for item in skip_boxes):
            draw.rectangle(line_box, fill="black")
        y += 18
        index += 1


def _draw_chart(draw: ImageDraw.ImageDraw, box: tuple[int, int, int, int], *, caption: bool = False) -> tuple[int, int, int, int]:
    left, top, right, bottom = box
    margin_x = max(12, (right - left) // 10)
    margin_y = max(12, (bottom - top) // 10)
    origin_x = left + margin_x
    origin_y = bottom - margin_y
    draw.line((origin_x, top + margin_y, origin_x, origin_y), fill="black", width=4)
    draw.line((origin_x, origin_y, right - margin_x, origin_y), fill="black", width=4)
    x_step = max(20, (right - left - 2 * margin_x) // 5)
    points = [
        (origin_x + 0 * x_step, origin_y - margin_y // 2),
        (origin_x + 1 * x_step, origin_y - margin_y - 25),
        (origin_x + 2 * x_step, origin_y - margin_y // 2),
        (origin_x + 3 * x_step, origin_y - margin_y - 40),
        (origin_x + 4 * x_step, origin_y - margin_y - 10),
    ]
    draw.line(points, fill="black", width=4)
    for point_x, point_y in points:
        draw.ellipse((point_x - 4, point_y - 4, point_x + 4, point_y + 4), outline="black", width=3)
    for index in range(5):
        tick_x = origin_x + index * x_step
        draw.line((tick_x, origin_y - 6, tick_x, origin_y + 6), fill="black", width=2)
    for index in range(4):
        tick_y = origin_y - index * (max(16, (origin_y - top - margin_y) // 4))
        draw.line((origin_x - 6, tick_y, origin_x + 6, tick_y), fill="black", width=2)
    caption_box = box
    if caption:
        caption_top = bottom + 10
        caption_bottom = caption_top + 10
        caption_left = left + 20
        caption_right = right - 20
        draw.rectangle((caption_left, caption_top, caption_right, caption_bottom), fill="black")
        caption_box = (left, top, right, caption_bottom)
    return caption_box


def _draw_table(draw: ImageDraw.ImageDraw, box: tuple[int, int, int, int], *, rows: int = 4, cols: int = 4) -> None:
    left, top, right, bottom = box
    draw.rectangle(box, outline="black", width=3)
    row_height = (bottom - top) / rows
    col_width = (right - left) / cols
    for row in range(1, rows):
        y = top + int(round(row * row_height))
        draw.line((left, y, right, y), fill="black", width=3)
    for col in range(1, cols):
        x = left + int(round(col * col_width))
        draw.line((x, top, x, bottom), fill="black", width=3)


def _draw_formula_block(draw: ImageDraw.ImageDraw, box: tuple[int, int, int, int]) -> None:
    left, top, right, bottom = box
    y = top + 6
    for index in range(4):
        width_ratio = 0.72 if index % 2 == 0 else 0.82
        line_right = left + int((right - left) * width_ratio)
        draw.rectangle((left, y, line_right, y + 6), fill="black")
        y += 18
    draw.line((left + 40, top + 14, left + 52, top + 14), fill="white", width=2)
    draw.line((left + 46, top + 8, left + 46, top + 20), fill="white", width=2)


def _write_page(
    path: Path,
    *,
    right_chart_box: tuple[int, int, int, int] | None = None,
    top_panels: list[tuple[int, int, int, int]] | None = None,
    table_box: tuple[int, int, int, int] | None = None,
    formula_box: tuple[int, int, int, int] | None = None,
) -> dict[str, tuple[int, int, int, int]]:
    path.parent.mkdir(parents=True, exist_ok=True)
    image = Image.new("RGB", (1000, 1400), color="white")
    draw = ImageDraw.Draw(image)
    drawn: dict[str, tuple[int, int, int, int]] = {}

    skip_boxes: list[tuple[int, int, int, int]] = []
    if right_chart_box is not None:
        drawn["right_chart"] = _draw_chart(draw, right_chart_box, caption=True)
        skip_boxes.append(drawn["right_chart"])
    if top_panels:
        for index, panel_box in enumerate(top_panels, start=1):
            drawn[f"panel_{index}"] = _draw_chart(draw, panel_box, caption=False)
            skip_boxes.append(panel_box)
    if table_box is not None:
        _draw_table(draw, table_box)
        drawn["table"] = table_box
        skip_boxes.append(table_box)
    if formula_box is not None:
        _draw_formula_block(draw, formula_box)
        drawn["formula"] = formula_box
        skip_boxes.append(formula_box)

    left_column = (80, 110, 450, 1260)
    right_column = (560, 110, 920, 1260)
    _draw_text_lines(draw, left_column, skip_boxes=skip_boxes)
    _draw_text_lines(draw, right_column, skip_boxes=skip_boxes)
    image.save(path)
    return drawn


def _write_skeleton(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "\n".join(
            [
                "# DemoBook",
                "",
                "## 第一章",
                "",
                '<!-- {"outline_id": "outline_0001", "active_ref": {"练习部分": 1}} -->',
                "",
            ]
        )
        + "\n",
        encoding="utf-8",
    )


def _make_context(tmp_path: Path) -> Stage3Context:
    question_dir = tmp_path / "input" / "DemoBook_习题"
    answer_dir = tmp_path / "input" / "DemoBook_答案"
    skeleton_md = tmp_path / "input" / "DemoBook_目录文档骨架.md"
    question_dir.mkdir(parents=True, exist_ok=True)
    answer_dir.mkdir(parents=True, exist_ok=True)
    _write_skeleton(skeleton_md)
    output_root = tmp_path / "workspace_test2"
    output_book_root = output_root / "DemoBook"
    output_dir = output_book_root / "03_transcription"
    output_dir.mkdir(parents=True, exist_ok=True)
    return Stage3Context(
        book_name="DemoBook",
        question_dir=question_dir,
        answer_dir=answer_dir,
        skeleton_md=skeleton_md,
        output_root=output_root,
        output_book_root=output_book_root,
        output_dir=output_dir,
        record_path=output_dir / "stage3_record.json",
        provider_profile=None,
        run_signature={},
    )


def _figure_anchor(
    *,
    label: str,
    position_hint: str,
    size_hint: str,
    layout_hint: str,
    nearby_text: str = "",
    confidence: float = 0.9,
) -> list[dict[str, object]]:
    return [
        {
            "label": label,
            "position_hint": position_hint,
            "size_hint": size_hint,
            "layout_hint": layout_hint,
            "nearby_text": nearby_text,
            "confidence": confidence,
        }
    ]


def _patch_layout_detector(
    monkeypatch: pytest.MonkeyPatch,
    page_boxes: dict[str, list[dict[str, object]]],
) -> None:
    def fake_detect_layout_boxes(page, *, device=None):  # type: ignore[no-untyped-def]
        specs = page_boxes.get(page.page_path.name, [])
        boxes: list[DetectedLayoutBox] = []
        for spec in specs:
            left, top, right, bottom = spec["bbox_px"]  # type: ignore[index]
            detect_bbox = [
                int(round(int(left) / page.scale_x)),
                int(round(int(top) / page.scale_y)),
                int(round(int(right) / page.scale_x)),
                int(round(int(bottom) / page.scale_y)),
            ]
            boxes.append(
                DetectedLayoutBox(
                    label=str(spec.get("label", "")),
                    score=float(spec.get("score", 0.9)),
                    bbox_px=detect_bbox,
                    raw_payload={
                        "label": str(spec.get("label", "")),
                        "score": float(spec.get("score", 0.9)),
                        "coordinate": detect_bbox,
                    },
                )
            )
        return boxes, "PP-DocLayout-L", str(device or "gpu:0")

    monkeypatch.setattr("stage3.figure_cropping.cropper.detect_layout_boxes", fake_detect_layout_boxes)


def test_cropper_detects_right_column_chart_and_writes_debug_outputs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context = _make_context(tmp_path)
    page_path = context.question_dir / "page_0001.png"
    drawn = _write_page(page_path, right_chart_box=(620, 390, 900, 620))
    _patch_layout_detector(
        monkeypatch,
        {
            "page_0001.png": [
                {"label": "figure", "bbox_px": [620, 390, 900, 620], "score": 0.96},
                {"label": "figure_caption", "bbox_px": [640, 630, 880, 640], "score": 0.88},
            ]
        },
    )

    figure_assets, figure_ids, next_counter = crop_figure_assets(
        context=context,
        page_path=page_path,
        doc_kind="question",
        page_no=1,
        outline_id="outline_0001",
        figure_counter=0,
        anchors=_figure_anchor(
            label="右栏图表",
            position_hint="middle_right",
            size_hint="medium",
            layout_hint="diagram_with_caption",
            nearby_text="如图所示",
            confidence=0.92,
        ),
    )

    assert next_counter == 1
    assert figure_ids == ["question_fig_0001"]
    assert len(figure_assets) == 1
    asset = figure_assets[0]
    expected = drawn["right_chart"]
    assert asset.asset_kind == "cropped_from_page"
    assert asset.bbox_px is not None
    assert asset.bbox_px[0] <= expected[0] + 25
    assert asset.bbox_px[1] <= expected[1] + 25
    assert asset.bbox_px[2] >= expected[2] - 25
    assert asset.bbox_px[3] >= expected[3] - 10
    assert asset.crop_confidence is not None
    assert (context.output_dir / asset.relative_path).exists()
    debug_dir = context.figure_debug_dir("question")
    assert (debug_dir / "question_fig_0001_overlay.png").exists()
    assert (debug_dir / "question_fig_0001_debug.json").exists()


def test_cropper_full_width_multi_panel_anchor_merges_top_panels(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context = _make_context(tmp_path)
    page_path = context.question_dir / "page_0002.png"
    drawn = _write_page(
        page_path,
        top_panels=[
            (120, 120, 420, 360),
            (460, 120, 760, 360),
        ],
    )
    _patch_layout_detector(
        monkeypatch,
        {
            "page_0002.png": [
                {"label": "figure", "bbox_px": [120, 120, 420, 360], "score": 0.93},
                {"label": "figure", "bbox_px": [460, 120, 760, 360], "score": 0.91},
            ]
        },
    )

    figure_assets, _, _ = crop_figure_assets(
        context=context,
        page_path=page_path,
        doc_kind="question",
        page_no=2,
        outline_id="outline_0001",
        figure_counter=0,
        anchors=_figure_anchor(
            label="顶部双联图",
            position_hint="full_width_top",
            size_hint="full_width",
            layout_hint="multi_panel",
            confidence=0.88,
        ),
    )

    asset = figure_assets[0]
    assert asset.asset_kind == "cropped_from_page"
    assert asset.bbox_px is not None
    left_expected = drawn["panel_1"][0]
    right_expected = drawn["panel_2"][2]
    assert asset.bbox_px[0] <= left_expected + 30
    assert asset.bbox_px[2] >= right_expected - 30


@pytest.mark.parametrize("excluded_label", ["table", "formula", "header_image", "footer_image"])
def test_cropper_rejects_table_and_formula_like_regions(
    tmp_path: Path,
    excluded_label: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    context = _make_context(tmp_path)
    page_path = context.question_dir / "page_0003.png"
    _write_page(page_path)
    _patch_layout_detector(
        monkeypatch,
        {
            "page_0003.png": [
                {"label": excluded_label, "bbox_px": [620, 420, 900, 690], "score": 0.94},
            ]
        },
    )

    figure_assets, _, _ = crop_figure_assets(
        context=context,
        page_path=page_path,
        doc_kind="question",
        page_no=3,
        outline_id="outline_0001",
        figure_counter=0,
        anchors=_figure_anchor(
            label="疑似插图",
            position_hint="middle_right",
            size_hint="medium",
            layout_hint="single_figure",
            confidence=0.86,
        ),
    )

    asset = figure_assets[0]
    assert asset.asset_kind == "page_placeholder"
    assert asset.bbox_px is None
    assert asset.fallback_reason == "no_paddle_figure_candidate"
    assert (context.output_dir / asset.relative_path).exists()


def test_cropper_falls_back_to_cv2_when_magick_crop_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context = _make_context(tmp_path)
    page_path = context.question_dir / "page_0004.png"
    _write_page(page_path, right_chart_box=(620, 390, 900, 620))
    _patch_layout_detector(
        monkeypatch,
        {
            "page_0004.png": [
                {"label": "figure", "bbox_px": [620, 390, 900, 620], "score": 0.95},
            ]
        },
    )

    def fake_magick_failure(*args, **kwargs):  # type: ignore[no-untyped-def]
        raise subprocess.CalledProcessError(returncode=1, cmd=["magick"])

    monkeypatch.setattr("stage3.figure_cropping.cropper._run_magick_crop", fake_magick_failure)

    figure_assets, _, _ = crop_figure_assets(
        context=context,
        page_path=page_path,
        doc_kind="question",
        page_no=4,
        outline_id="outline_0001",
        figure_counter=0,
        anchors=_figure_anchor(
            label="右栏图表",
            position_hint="middle_right",
            size_hint="medium",
            layout_hint="single_figure",
            confidence=0.91,
        ),
    )

    asset = figure_assets[0]
    assert asset.asset_kind == "cropped_from_page"
    assert "magick_fallback_cv2" in asset.crop_strategy
    assert (context.output_dir / asset.relative_path).exists()


def test_cropper_rejects_oversized_non_full_width_image_candidate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context = _make_context(tmp_path)
    page_path = context.question_dir / "page_0005.png"
    _write_page(page_path)
    _patch_layout_detector(
        monkeypatch,
        {
            "page_0005.png": [
                {"label": "image", "bbox_px": [520, 140, 970, 1180], "score": 0.97},
            ]
        },
    )

    figure_assets, _, _ = crop_figure_assets(
        context=context,
        page_path=page_path,
        doc_kind="question",
        page_no=5,
        outline_id="outline_0001",
        figure_counter=0,
        anchors=_figure_anchor(
            label="杩囧ぇ鎻掑浘",
            position_hint="middle_right",
            size_hint="medium",
            layout_hint="single_figure",
            confidence=0.9,
        ),
    )

    asset = figure_assets[0]
    assert asset.asset_kind == "page_placeholder"
    assert asset.fallback_reason in {"low_paddle_score", "strict_no_roi_candidate_rescue_failed"}


def test_cropper_blocks_cross_figure_rescue_when_strict_anchor_misses(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    context = _make_context(tmp_path)
    page_path = context.question_dir / "page_0006.png"
    _write_page(page_path)

    def fake_detect_page_layout(page):  # type: ignore[no-untyped-def]
        page_h, page_w = page.foreground_mask.shape[:2]
        return PageLayout(detection_size=[page_w, page_h], content_bbox=[0, 0, page_w, page_h])

    def fake_prepare_detector_run(page, layout, *, detector_backend, detector_device):  # type: ignore[no-untyped-def]
        candidate_bbox = [120, 1810, 360, 1970]
        raw_box = DetectedLayoutBox(
            label="image",
            score=0.95,
            bbox_px=candidate_bbox,
            raw_payload={"label": "image", "score": 0.95, "coordinate": candidate_bbox},
        )
        caption_bbox = [150, 1985, 330, 2005]
        caption_box = DetectedLayoutBox(
            label="figure_title",
            score=0.91,
            bbox_px=caption_bbox,
            raw_payload={"label": "figure_title", "score": 0.91, "coordinate": caption_bbox},
        )
        page_h, page_w = page.foreground_mask.shape[:2]
        width = candidate_bbox[2] - candidate_bbox[0]
        height = candidate_bbox[3] - candidate_bbox[1]
        candidate = FigureCandidate(
            bbox_px=list(candidate_bbox),
            source_kind="paddle_image",
            detector_label="image",
            detector_score=0.95,
            area_ratio=(width * height) / (page_w * page_h),
            width_ratio=width / page_w,
            height_ratio=height / page_h,
            foreground_density=0.22,
            text_density=0.10,
            seed_density=0.06,
            edge_density=0.13,
            horizontal_line_density=0.02,
            vertical_line_density=0.01,
            grid_density=0.0,
            whitespace_ratio=0.50,
            caption_density=0.06,
            center_x=(candidate_bbox[0] + candidate_bbox[2]) / 2,
            center_y=(candidate_bbox[1] + candidate_bbox[3]) / 2,
        )
        return DetectorRun(
            backend="paddle_layout",
            model_name="PP-DocLayout-L",
            device="gpu:0",
            raw_boxes=[raw_box, caption_box],
            primary_boxes=[raw_box],
            caption_boxes=[caption_box],
            candidates=[candidate],
            excluded_boxes=[],
        )

    monkeypatch.setattr("stage3.figure_cropping.cropper.detect_page_layout", fake_detect_page_layout)
    monkeypatch.setattr("stage3.figure_cropping.cropper._prepare_detector_run", fake_prepare_detector_run)

    figure_assets, _, _ = crop_figure_assets(
        context=context,
        page_path=page_path,
        doc_kind="question",
        page_no=6,
        outline_id="outline_0001",
        figure_counter=0,
        anchors=_figure_anchor(
            label="锚点图",
            position_hint="middle_left",
            size_hint="medium",
            layout_hint="diagram_with_caption",
            nearby_text="如图所示",
            confidence=0.9,
        ),
    )

    asset = figure_assets[0]
    assert asset.asset_kind == "page_placeholder"
    assert asset.fallback_reason == "strict_no_roi_candidate_rescue_blocked"


def test_run_folder_crop_test_processes_png_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    page_dir = tmp_path / "folder_pages"
    output_dir = tmp_path / "folder_output"
    _write_page(page_dir / "page_0001.png", right_chart_box=(620, 390, 900, 620))
    _write_page(page_dir / "page_0002.png", right_chart_box=(610, 400, 880, 640))
    _patch_layout_detector(
        monkeypatch,
        {
            "page_0001.png": [
                {"label": "figure", "bbox_px": [620, 390, 900, 620], "score": 0.94},
            ],
            "page_0002.png": [
                {"label": "figure", "bbox_px": [610, 400, 880, 640], "score": 0.92},
            ],
        },
    )

    summary = run_folder_crop_test(
        page_dir=page_dir,
        output_dir=output_dir,
        doc_kind="question",
        default_anchors=[
            FigureAnchorHint(
                label="右栏图表",
                position_hint="middle_right",
                size_hint="medium",
                layout_hint="single_figure",
                confidence=0.9,
            )
        ],
    )

    assets = read_json(output_dir / "figure_assets.json")
    assert summary["page_count"] == 2
    assert summary["figure_count"] == 2
    assert summary["detector_backend"] == "paddle_layout"
    assert len(assets) == 2
    assert all(item["asset_kind"] == "cropped_from_page" for item in assets)
    assert (output_dir / "crop_test_summary.json").exists()
    assert (output_dir / "figures_debug" / "question" / "question_fig_0001_debug.json").exists()


class FigureResponsesClient(FakeResponsesClient):
    def create_structured(self, **kwargs):  # type: ignore[override]
        payload = super().create_structured(**kwargs)
        if kwargs["task_name"] == "stage3_review_question_page_structure":
            payload["figure_anchors"] = _figure_anchor(
                label="右栏图表",
                position_hint="middle_right",
                size_hint="medium",
                layout_hint="diagram_with_caption",
                nearby_text="如图所示",
                confidence=0.93,
            )
        elif kwargs["task_name"] == "stage3_transcribe_answer_window":
            payload["figure_anchors"] = _figure_anchor(
                label="答案图表",
                position_hint="middle_right",
                size_hint="medium",
                layout_hint="single_figure",
                nearby_text="见图",
                confidence=0.89,
            )
        return payload


def test_stage3_processes_figure_anchors_into_cropped_assets_and_markdown(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    question_dir = tmp_path / "input" / "DemoBook_习题"
    answer_dir = tmp_path / "input" / "DemoBook_答案"
    skeleton_md = tmp_path / "input" / "DemoBook_目录文档骨架.md"
    output_root = tmp_path / "workspace_test2"

    _write_page(question_dir / "page_0001.png", right_chart_box=(620, 390, 900, 620))
    _write_page(answer_dir / "page_0101.png", right_chart_box=(610, 420, 900, 650))
    _write_skeleton(skeleton_md)
    _patch_layout_detector(
        monkeypatch,
        {
            "page_0001.png": [
                {"label": "figure", "bbox_px": [620, 390, 900, 620], "score": 0.95},
                {"label": "figure_caption", "bbox_px": [640, 630, 880, 640], "score": 0.85},
            ],
            "page_0101.png": [
                {"label": "figure", "bbox_px": [610, 420, 900, 650], "score": 0.94},
            ],
        },
    )

    summary = process_explicit_inputs(
        book_name="DemoBook",
        question_dir=question_dir,
        answer_dir=answer_dir,
        skeleton_md=skeleton_md,
        output_root=output_root,
        resume=False,
        max_question_pages=1,
        max_answer_pages=1,
        model_client_factory=lambda: FigureResponsesClient(),
    )

    output_dir = output_root / "DemoBook" / "03_transcription"
    figure_assets = read_json(output_dir / "figure_assets.json")
    question_md = (output_dir / "DemoBook_习题_完整转录.md").read_text(encoding="utf-8")
    answer_md = (output_dir / "DemoBook_答案_完整转录.md").read_text(encoding="utf-8")

    assert summary["status"] in {"completed", "completed_with_warning"}
    assert len(figure_assets) == 2
    assert all(item["asset_kind"] == "cropped_from_page" for item in figure_assets)
    assert all(item["bbox_px"] for item in figure_assets)
    assert "figures/question/page_0001_0001.png" in question_md
    assert "figures/answer/page_0101_0001.png" in answer_md
    assert (output_dir / "figures" / "question" / "page_0001_0001.png").exists()
    assert (output_dir / "figures" / "answer" / "page_0101_0001.png").exists()
    assert (output_dir / "figures_debug" / "question" / "question_fig_0001_debug.json").exists()
    assert (output_dir / "figures_debug" / "answer" / "answer_fig_0001_debug.json").exists()


def test_stage3_materializes_previous_page_figures_after_window_advances(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    question_dir = tmp_path / "input" / "DemoBook_习题"
    answer_dir = tmp_path / "input" / "DemoBook_答案"
    skeleton_md = tmp_path / "input" / "DemoBook_目录文档骨架.md"
    output_root = tmp_path / "workspace_test2"

    _write_page(question_dir / "page_0001.png", right_chart_box=(620, 390, 900, 620))
    _write_page(question_dir / "page_0002.png", right_chart_box=(610, 410, 900, 650))
    _write_page(answer_dir / "page_0101.png", right_chart_box=(610, 420, 900, 650))
    _write_skeleton(skeleton_md)
    _patch_layout_detector(
        monkeypatch,
        {
            "page_0001.png": [
                {"label": "figure", "bbox_px": [620, 390, 900, 620], "score": 0.95},
                {"label": "figure_caption", "bbox_px": [640, 630, 880, 640], "score": 0.85},
            ],
            "page_0002.png": [
                {"label": "figure", "bbox_px": [610, 410, 900, 650], "score": 0.94},
                {"label": "figure_caption", "bbox_px": [630, 660, 880, 670], "score": 0.82},
            ],
            "page_0101.png": [
                {"label": "figure", "bbox_px": [610, 420, 900, 650], "score": 0.94},
            ],
        },
    )

    process_explicit_inputs(
        book_name="DemoBook",
        question_dir=question_dir,
        answer_dir=answer_dir,
        skeleton_md=skeleton_md,
        output_root=output_root,
        resume=False,
        max_question_pages=2,
        max_answer_pages=1,
        model_client_factory=lambda: FigureResponsesClient(),
    )

    output_dir = output_root / "DemoBook" / "03_transcription"
    question_steps = read_jsonl(output_dir / "question_steps.jsonl")
    question_checkpoint = read_json(output_dir / "question_checkpoint.json")
    question_md = (output_dir / "DemoBook_习题_完整转录.md").read_text(encoding="utf-8")

    assert question_steps[0]["pending_figure_page_name"] == "page_0001.png"
    assert question_steps[0]["pending_figure_anchor_count"] == 1
    assert question_steps[0]["materialized_figure_ids"] == []
    assert question_steps[1]["pending_figure_page_name"] == "page_0002.png"
    assert question_steps[1]["pending_figure_anchor_count"] == 1
    assert question_steps[1]["materialized_page_names"] == ["page_0001.png"]
    assert question_steps[1]["materialized_figure_ids"] == ["question_fig_0001"]
    assert question_checkpoint["pending_figure_jobs"] == []
    first_chunk = question_checkpoint["slot_chunks"]["outline_0001"][0]
    second_chunk = question_checkpoint["slot_chunks"]["outline_0001"][1]
    assert first_chunk["figure_ids"] == ["question_fig_0001"]
    assert second_chunk["figure_ids"] == ["question_fig_0002"]
    assert "figures/question/page_0001_0001.png" in question_md
    assert "figures/question/page_0002_0002.png" in question_md
