from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


CANONICAL_POSITION_HINTS = {
    "top_left",
    "top_center",
    "top_right",
    "middle_left",
    "middle_center",
    "middle_right",
    "bottom_left",
    "bottom_center",
    "bottom_right",
    "full_width_top",
    "full_width_middle",
    "full_width_bottom",
}
CANONICAL_SIZE_HINTS = {"small", "medium", "large", "full_width"}
CANONICAL_LAYOUT_HINTS = {
    "single_figure",
    "diagram_with_caption",
    "multi_panel",
    "table_like",
    "formula_block",
}
QUESTION_MARKDOWN_SUFFIX = "\u4e60\u9898_\u5b8c\u6574\u8f6c\u5f55.md"
ANSWER_MARKDOWN_SUFFIX = "\u7b54\u6848_\u5b8c\u6574\u8f6c\u5f55.md"


def _normalize_bbox(value: object) -> list[int] | None:
    if not isinstance(value, (list, tuple)) or len(value) != 4:
        return None
    try:
        left, top, right, bottom = (int(item) for item in value)
    except (TypeError, ValueError):
        return None
    if right <= left or bottom <= top:
        return None
    return [left, top, right, bottom]


def _clamp_probability(value: object, *, default: float = 0.0) -> float:
    try:
        numeric = float(value)
    except (TypeError, ValueError):
        return default
    if numeric < 0.0:
        return 0.0
    if numeric > 1.0:
        return 1.0
    return numeric


def _normalize_hint_text(value: object) -> str:
    text = str(value or "").strip().lower()
    if not text:
        return ""
    normalized = text.replace("-", "_").replace(" ", "_").replace("/", "_")
    while "__" in normalized:
        normalized = normalized.replace("__", "_")
    return normalized.strip("_")


def _contains_any(text: str, terms: tuple[str, ...]) -> bool:
    return any(term in text for term in terms)


def _normalize_position_hint(value: object) -> str:
    raw = str(value or "").strip()
    if not raw:
        return ""
    normalized = _normalize_hint_text(raw)
    alias_map = {
        "topright": "top_right",
        "topleft": "top_left",
        "midright": "middle_right",
        "midleft": "middle_left",
        "middleright": "middle_right",
        "middleleft": "middle_left",
        "centerright": "middle_right",
        "centerleft": "middle_left",
        "lowerright": "bottom_right",
        "lowerleft": "bottom_left",
        "upperright": "top_right",
        "upperleft": "top_left",
        "top_right": "top_right",
        "top_left": "top_left",
        "top_center": "top_center",
        "mid_right": "middle_right",
        "mid_left": "middle_left",
        "mid_center": "middle_center",
        "middle_right": "middle_right",
        "middle_left": "middle_left",
        "middle_center": "middle_center",
        "center_right": "middle_right",
        "center_left": "middle_left",
        "center": "middle_center",
        "bottom_right": "bottom_right",
        "bottom_left": "bottom_left",
        "bottom_center": "bottom_center",
        "lower_right": "bottom_right",
        "lower_left": "bottom_left",
        "full_width_top": "full_width_top",
        "full_width_middle": "full_width_middle",
        "full_width_bottom": "full_width_bottom",
        "fullwidth_top": "full_width_top",
        "fullwidth_middle": "full_width_middle",
        "fullwidth_bottom": "full_width_bottom",
    }
    compact = normalized.replace("_", "")
    normalized = alias_map.get(normalized, alias_map.get(compact, normalized))
    if normalized in CANONICAL_POSITION_HINTS:
        return normalized

    full_width = _contains_any(raw, ("整页", "通栏", "全宽", "满宽", "跨栏", "通版")) or normalized.startswith("full_width")
    if full_width:
        horizontal = "full_width"
    else:
        left_index = raw.find("左")
        right_index = raw.find("右")
        if _contains_any(raw, ("左栏", "左侧", "左边")):
            horizontal = "left"
        elif _contains_any(raw, ("右栏", "右侧", "右边")):
            horizontal = "right"
        elif left_index != -1 and right_index != -1:
            horizontal = "left" if left_index < right_index else "right"
        elif left_index != -1 or _contains_any(normalized, ("left",)):
            horizontal = "left"
        elif right_index != -1 or _contains_any(normalized, ("right",)):
            horizontal = "right"
        else:
            horizontal = "center"

    if _contains_any(raw, ("顶部", "上部", "上方", "页首", "页眉")) or _contains_any(normalized, ("top", "upper")):
        vertical = "top"
    elif _contains_any(raw, ("底部", "下部", "下方", "页尾")) or _contains_any(normalized, ("bottom", "lower")):
        vertical = "bottom"
    elif _contains_any(raw, ("中部", "中间", "居中")) or _contains_any(normalized, ("middle", "mid", "center", "centre")):
        vertical = "middle"
    else:
        vertical = "middle"

    if horizontal == "full_width":
        return f"full_width_{vertical}"
    candidate = f"{vertical}_{horizontal}"
    if candidate in CANONICAL_POSITION_HINTS:
        return candidate
    return "middle_center"


def _normalize_size_hint(value: object) -> str:
    raw = str(value or "").strip()
    if not raw:
        return "medium"
    normalized = _normalize_hint_text(raw)
    alias_map = {
        "small": "small",
        "small_figure": "small",
        "medium": "medium",
        "mid": "medium",
        "middle": "medium",
        "large": "large",
        "full_width": "full_width",
        "fullwidth": "full_width",
    }
    normalized = alias_map.get(normalized, normalized)
    if normalized in CANONICAL_SIZE_HINTS:
        return normalized
    if _contains_any(raw, ("整页", "通栏", "全宽", "满宽")) or normalized.startswith("full_width"):
        return "full_width"
    if "小" in raw and "大" not in raw:
        return "small"
    if "大" in raw:
        return "large"
    if _contains_any(normalized, ("small", "tiny")):
        return "small"
    if _contains_any(normalized, ("large", "big")):
        return "large"
    return "medium"


def _normalize_layout_hint(value: object) -> str:
    raw = str(value or "").strip()
    if not raw:
        return "single_figure"
    normalized = _normalize_hint_text(raw)
    alias_map = {
        "single_figure": "single_figure",
        "singlefigure": "single_figure",
        "diagram": "single_figure",
        "figure": "single_figure",
        "image": "single_figure",
        "diagram_with_caption": "diagram_with_caption",
        "multi_panel": "multi_panel",
        "multipanel": "multi_panel",
        "table_like": "table_like",
        "tablelike": "table_like",
        "formula_block": "formula_block",
        "formulablock": "formula_block",
    }
    normalized = alias_map.get(normalized, normalized)
    if normalized in CANONICAL_LAYOUT_HINTS:
        return normalized
    if _contains_any(raw, ("表格",)) or "table" in normalized:
        return "table_like"
    if _contains_any(raw, ("公式",)) or "formula" in normalized:
        return "formula_block"
    if _contains_any(raw, ("组合图", "多图", "并列图", "组图", "双图")) or _contains_any(
        normalized,
        ("multi", "panel", "panelled"),
    ):
        return "multi_panel"
    if _contains_any(raw, ("图注", "带图注", "含图注", "附图注")) or "caption" in normalized:
        return "diagram_with_caption"
    return "single_figure"


@dataclass(slots=True)
class OutlineSlot:
    outline_id: str
    title: str
    heading_level: int
    refs: dict[str, int] = field(default_factory=dict)
    active_ref: dict[str, int] = field(default_factory=dict)
    start_page_no: int | None = None
    parent_outline_id: str | None = None
    ancestor_outline_ids: list[str] = field(default_factory=list)
    breadcrumb_titles: list[str] = field(default_factory=list)
    breadcrumb_text: str = ""
    breadcrumb_heading_lines: list[str] = field(default_factory=list)
    has_children: bool = False


@dataclass(slots=True)
class ParsedSkeleton:
    document_title: str
    slots: list[OutlineSlot] = field(default_factory=list)
    transcription_slots: list[OutlineSlot] = field(default_factory=list)


@dataclass(slots=True)
class FigureAnchorHint:
    label: str = ""
    position_hint: str = ""
    size_hint: str = "medium"
    layout_hint: str = "single_figure"
    nearby_text: str = ""
    coarse_bbox_1000: list[int] | None = None
    coarse_bbox_confidence: float = 0.0
    coarse_bbox_reason: str = ""
    confidence: float = 0.0

    def __post_init__(self) -> None:
        self.label = str(self.label or "").strip()
        self.position_hint = _normalize_position_hint(self.position_hint)
        self.size_hint = _normalize_size_hint(self.size_hint)
        self.layout_hint = _normalize_layout_hint(self.layout_hint)
        self.nearby_text = str(self.nearby_text or "").strip()
        self.coarse_bbox_1000 = _normalize_bbox(self.coarse_bbox_1000)
        self.coarse_bbox_confidence = _clamp_probability(self.coarse_bbox_confidence)
        self.coarse_bbox_reason = str(self.coarse_bbox_reason or "").strip()
        self.confidence = _clamp_probability(self.confidence)

    @classmethod
    def from_payload(cls, payload: object) -> "FigureAnchorHint | None":
        if not isinstance(payload, dict):
            return None
        return cls(
            label=str(payload.get("label", "")).strip(),
            position_hint=str(payload.get("position_hint", "")).strip(),
            size_hint=str(payload.get("size_hint", "medium")).strip() or "medium",
            layout_hint=str(payload.get("layout_hint", "single_figure")).strip() or "single_figure",
            nearby_text=str(payload.get("nearby_text", "")).strip(),
            coarse_bbox_1000=payload.get("coarse_bbox_1000"),
            coarse_bbox_confidence=_clamp_probability(payload.get("coarse_bbox_confidence", 0.0)),
            coarse_bbox_reason=str(payload.get("coarse_bbox_reason", "")).strip(),
            confidence=_clamp_probability(payload.get("confidence", 0.0)),
        )

    def to_payload(self) -> dict[str, object]:
        return {
            "label": self.label,
            "position_hint": self.position_hint,
            "size_hint": self.size_hint,
            "layout_hint": self.layout_hint,
            "nearby_text": self.nearby_text,
            "coarse_bbox_1000": self.coarse_bbox_1000,
            "coarse_bbox_confidence": self.coarse_bbox_confidence,
            "coarse_bbox_reason": self.coarse_bbox_reason,
            "confidence": self.confidence,
        }


@dataclass(slots=True)
class FigureCandidate:
    bbox_px: list[int]
    source_kind: str
    merged_count: int = 1
    detector_label: str = ""
    detector_score: float = 0.0
    area_ratio: float = 0.0
    width_ratio: float = 0.0
    height_ratio: float = 0.0
    foreground_density: float = 0.0
    text_density: float = 0.0
    seed_density: float = 0.0
    edge_density: float = 0.0
    horizontal_line_density: float = 0.0
    vertical_line_density: float = 0.0
    grid_density: float = 0.0
    whitespace_ratio: float = 0.0
    caption_density: float = 0.0
    center_x: float = 0.0
    center_y: float = 0.0


@dataclass(slots=True)
class DetectedLayoutBox:
    label: str
    score: float
    bbox_px: list[int]
    raw_payload: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        normalized_bbox = _normalize_bbox(self.bbox_px)
        if normalized_bbox is None:
            raise ValueError(f"Invalid layout bbox: {self.bbox_px!r}")
        self.bbox_px = normalized_bbox
        self.label = str(self.label or "").strip()
        self.score = _clamp_probability(self.score)
        self.raw_payload = dict(self.raw_payload or {})


@dataclass(slots=True)
class PageLayout:
    detection_size: list[int]
    content_bbox: list[int]
    is_double_column: bool = False
    left_column_bbox: list[int] | None = None
    right_column_bbox: list[int] | None = None
    gutter_bbox: list[int] | None = None


@dataclass(slots=True)
class CropDecision:
    bbox_px: list[int] | None = None
    crop_confidence: float | None = None
    crop_strategy: str = ""
    fallback_reason: str = ""
    anchor_payload: dict[str, Any] = field(default_factory=dict)
    candidate_bbox_px: list[int] | None = None
    debug_payload: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class FigureAsset:
    figure_id: str
    doc_kind: str
    source_page_name: str
    source_page_no: int
    outline_id: str | None = None
    position_hint: str = ""
    label: str = ""
    relative_path: str = ""
    asset_kind: str = "page_placeholder"
    bbox_px: list[int] | None = None
    crop_confidence: float | None = None
    crop_strategy: str = ""
    fallback_reason: str = ""
    anchor_payload: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.bbox_px = _normalize_bbox(self.bbox_px)
        self.crop_confidence = None if self.crop_confidence is None else _clamp_probability(self.crop_confidence)
        self.position_hint = str(self.position_hint or "").strip()
        self.label = str(self.label or "").strip()
        self.relative_path = str(self.relative_path or "").strip()
        self.asset_kind = str(self.asset_kind or "page_placeholder").strip() or "page_placeholder"
        self.crop_strategy = str(self.crop_strategy or "").strip()
        self.fallback_reason = str(self.fallback_reason or "").strip()
        self.anchor_payload = dict(self.anchor_payload or {})


@dataclass(slots=True)
class PlacementDecision:
    figure_id: str
    page_name: str
    page_no: int
    outline_id: str | None = None
    target_block_index: int | None = None
    placement_mode: str = "append_after_chunk"
    confidence: float = 0.0
    reason: str = ""
    matched_excerpt: str = ""

    def __post_init__(self) -> None:
        self.figure_id = str(self.figure_id or "").strip()
        self.page_name = str(self.page_name or "").strip()
        self.page_no = int(self.page_no or 0)
        self.outline_id = str(self.outline_id or "").strip() or None
        if self.target_block_index is None:
            self.target_block_index = None
        else:
            try:
                self.target_block_index = int(self.target_block_index)
            except (TypeError, ValueError):
                self.target_block_index = None
        self.placement_mode = str(self.placement_mode or "append_after_chunk").strip() or "append_after_chunk"
        self.confidence = _clamp_probability(self.confidence)
        self.reason = str(self.reason or "").strip()
        self.matched_excerpt = str(self.matched_excerpt or "").strip()

    @classmethod
    def from_payload(cls, payload: object) -> "PlacementDecision | None":
        if not isinstance(payload, dict):
            return None
        figure_id = str(payload.get("figure_id", "")).strip()
        page_name = str(payload.get("page_name", "")).strip()
        if not figure_id or not page_name:
            return None
        return cls(
            figure_id=figure_id,
            page_name=page_name,
            page_no=int(payload.get("page_no", 0) or 0),
            outline_id=str(payload.get("outline_id", "")).strip() or None,
            target_block_index=payload.get("target_block_index"),
            placement_mode=str(payload.get("placement_mode", "append_after_chunk")).strip() or "append_after_chunk",
            confidence=_clamp_probability(payload.get("confidence", 0.0)),
            reason=str(payload.get("reason", "")).strip(),
            matched_excerpt=str(payload.get("matched_excerpt", "")).strip(),
        )


@dataclass(slots=True)
class PendingFigureJob:
    page_name: str
    page_no: int
    outline_id: str | None = None
    anchors: list[dict[str, Any]] = field(default_factory=list)

    @classmethod
    def from_payload(cls, payload: object) -> "PendingFigureJob | None":
        if not isinstance(payload, dict):
            return None
        page_name = str(payload.get("page_name", "")).strip()
        if not page_name:
            return None
        try:
            page_no = int(payload.get("page_no", 0) or 0)
        except (TypeError, ValueError):
            page_no = 0
        anchors: list[dict[str, Any]] = []
        for item in payload.get("anchors", []):
            if isinstance(item, dict):
                anchors.append(dict(item))
        return cls(
            page_name=page_name,
            page_no=page_no,
            outline_id=str(payload.get("outline_id", "")).strip() or None,
            anchors=anchors,
        )


@dataclass(slots=True)
class PendingPlacementJob:
    doc_kind: str
    page_name: str
    page_no: int
    outline_id: str | None = None

    def __post_init__(self) -> None:
        self.doc_kind = str(self.doc_kind or "").strip()
        self.page_name = str(self.page_name or "").strip()
        self.page_no = int(self.page_no or 0)
        self.outline_id = str(self.outline_id or "").strip() or None

    @classmethod
    def from_payload(cls, payload: object) -> "PendingPlacementJob | None":
        if not isinstance(payload, dict):
            return None
        page_name = str(payload.get("page_name", "")).strip()
        doc_kind = str(payload.get("doc_kind", "")).strip()
        if not page_name or not doc_kind:
            return None
        try:
            page_no = int(payload.get("page_no", 0) or 0)
        except (TypeError, ValueError):
            page_no = 0
        return cls(
            doc_kind=doc_kind,
            page_name=page_name,
            page_no=page_no,
            outline_id=str(payload.get("outline_id", "")).strip() or None,
        )


@dataclass(slots=True)
class Stage3Context:
    book_name: str
    question_dir: Path
    answer_dir: Path
    skeleton_md: Path
    output_root: Path
    output_book_root: Path
    output_dir: Path
    record_path: Path
    provider_profile: str | None
    question_pages: list[Path] = field(default_factory=list)
    answer_pages: list[Path] = field(default_factory=list)
    book_summary: str = ""
    max_question_pages: int | None = None
    max_answer_pages: int | None = None
    run_signature: dict[str, Any] = field(default_factory=dict)

    @property
    def question_checkpoint_path(self) -> Path:
        return self.output_dir / "question_checkpoint.json"

    @property
    def answer_checkpoint_path(self) -> Path:
        return self.output_dir / "answer_checkpoint.json"

    @property
    def question_steps_path(self) -> Path:
        return self.output_dir / "question_steps.jsonl"

    @property
    def answer_steps_path(self) -> Path:
        return self.output_dir / "answer_steps.jsonl"

    @property
    def figure_assets_path(self) -> Path:
        return self.output_dir / "figure_assets.json"

    @property
    def question_markdown_path(self) -> Path:
        return self.output_dir / f"{self.book_name}_{QUESTION_MARKDOWN_SUFFIX}"

    @property
    def answer_markdown_path(self) -> Path:
        return self.output_dir / f"{self.book_name}_{ANSWER_MARKDOWN_SUFFIX}"

    @property
    def figures_root(self) -> Path:
        return self.output_dir / "figures"

    @property
    def figures_debug_root(self) -> Path:
        return self.output_dir / "figures_debug"

    def figure_dir(self, doc_kind: str) -> Path:
        return self.figures_root / doc_kind

    def figure_debug_dir(self, doc_kind: str) -> Path:
        return self.figures_debug_root / doc_kind

    @property
    def performance_dir(self) -> Path:
        return self.output_dir / "performance"

    @property
    def performance_model_requests_path(self) -> Path:
        return self.performance_dir / "model_requests.jsonl"

    @property
    def performance_page_steps_path(self) -> Path:
        return self.performance_dir / "page_steps.jsonl"

    @property
    def performance_summary_path(self) -> Path:
        return self.performance_dir / "summary.json"

    def record_path_for_mode(self, mode: str) -> Path:
        normalized = str(mode or "").strip().lower()
        if normalized in {"", "all", "finalize"}:
            return self.record_path
        return self.output_dir / f"stage3_record.{normalized}.json"

    def performance_doc_dir(self, doc_kind: str) -> Path:
        return self.performance_dir / str(doc_kind or "").strip().lower()

    def performance_model_requests_path_for(self, doc_kind: str) -> Path:
        return self.performance_doc_dir(doc_kind) / "model_requests.jsonl"

    def performance_page_steps_path_for(self, doc_kind: str) -> Path:
        return self.performance_doc_dir(doc_kind) / "page_steps.jsonl"

    def performance_summary_path_for(self, doc_kind: str) -> Path:
        return self.performance_doc_dir(doc_kind) / "summary.json"


@dataclass(slots=True)
class QuestionCheckpoint:
    run_signature: dict[str, Any]
    next_page_index: int = 0
    outline_index: int = 0
    carryover_tail: str = ""
    recent_outline_titles: list[str] = field(default_factory=list)
    slot_chunks: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    pending_figure_jobs: list[PendingFigureJob] = field(default_factory=list)
    pending_placement_jobs: list[PendingPlacementJob] = field(default_factory=list)
    figure_assets: list[FigureAsset] = field(default_factory=list)
    placement_decisions: dict[str, dict[str, PlacementDecision]] = field(default_factory=dict)
    figure_counter: int = 0
    warnings: list[str] = field(default_factory=list)

    @classmethod
    def from_payload(cls, payload: dict[str, Any]) -> "QuestionCheckpoint":
        return cls(
            run_signature=dict(payload.get("run_signature", {})),
            next_page_index=int(payload.get("next_page_index", 0) or 0),
            outline_index=int(payload.get("outline_index", 0) or 0),
            carryover_tail=str(payload.get("carryover_tail", "")),
            recent_outline_titles=[
                str(item)
                for item in payload.get("recent_outline_titles", [])
                if str(item).strip()
            ],
            slot_chunks={
                str(key): [dict(item) for item in value if isinstance(item, dict)]
                for key, value in dict(payload.get("slot_chunks", {})).items()
                if isinstance(value, list)
            },
            pending_figure_jobs=[
                job
                for item in payload.get("pending_figure_jobs", [])
                if (job := PendingFigureJob.from_payload(item)) is not None
            ],
            pending_placement_jobs=[
                job
                for item in payload.get("pending_placement_jobs", [])
                if (job := PendingPlacementJob.from_payload(item)) is not None
            ],
            figure_assets=[
                FigureAsset(**item)
                for item in payload.get("figure_assets", [])
                if isinstance(item, dict)
            ],
            placement_decisions=_parse_placement_decision_map(payload.get("placement_decisions", {})),
            figure_counter=int(payload.get("figure_counter", 0) or 0),
            warnings=[
                str(item)
                for item in payload.get("warnings", [])
                if str(item).strip()
            ],
        )


@dataclass(slots=True)
class AnswerCheckpoint:
    run_signature: dict[str, Any]
    next_page_index: int = 0
    carryover_tail: str = ""
    chunks: list[dict[str, Any]] = field(default_factory=list)
    pending_figure_jobs: list[PendingFigureJob] = field(default_factory=list)
    pending_placement_jobs: list[PendingPlacementJob] = field(default_factory=list)
    figure_assets: list[FigureAsset] = field(default_factory=list)
    placement_decisions: dict[str, dict[str, PlacementDecision]] = field(default_factory=dict)
    figure_counter: int = 0
    warnings: list[str] = field(default_factory=list)

    @classmethod
    def from_payload(cls, payload: dict[str, Any]) -> "AnswerCheckpoint":
        return cls(
            run_signature=dict(payload.get("run_signature", {})),
            next_page_index=int(payload.get("next_page_index", 0) or 0),
            carryover_tail=str(payload.get("carryover_tail", "")),
            chunks=[dict(item) for item in payload.get("chunks", []) if isinstance(item, dict)],
            pending_figure_jobs=[
                job
                for item in payload.get("pending_figure_jobs", [])
                if (job := PendingFigureJob.from_payload(item)) is not None
            ],
            pending_placement_jobs=[
                job
                for item in payload.get("pending_placement_jobs", [])
                if (job := PendingPlacementJob.from_payload(item)) is not None
            ],
            figure_assets=[
                FigureAsset(**item)
                for item in payload.get("figure_assets", [])
                if isinstance(item, dict)
            ],
            placement_decisions=_parse_placement_decision_map(payload.get("placement_decisions", {})),
            figure_counter=int(payload.get("figure_counter", 0) or 0),
            warnings=[
                str(item)
                for item in payload.get("warnings", [])
                if str(item).strip()
            ],
        )


@dataclass(slots=True)
class Stage3RunRecord:
    book_name: str
    question_dir: Path
    answer_dir: Path
    skeleton_md: Path
    output_root: Path
    output_book_root: Path
    output_dir: Path
    record_path: Path
    provider_profile: str | None
    run_signature: dict[str, Any]
    started_at: str
    finished_at: str | None = None
    overall_status: str = "running"
    warnings: list[str] = field(default_factory=list)
    phase_results: dict[str, dict[str, Any]] = field(default_factory=dict)
    summary: dict[str, Any] = field(default_factory=dict)


def _parse_placement_decision_map(value: object) -> dict[str, dict[str, PlacementDecision]]:
    if not isinstance(value, dict):
        return {}
    parsed: dict[str, dict[str, PlacementDecision]] = {}
    for raw_page_name, raw_page_items in value.items():
        page_name = str(raw_page_name or "").strip()
        if not page_name or not isinstance(raw_page_items, dict):
            continue
        page_decisions: dict[str, PlacementDecision] = {}
        for raw_figure_id, raw_decision in raw_page_items.items():
            figure_id = str(raw_figure_id or "").strip()
            decision = PlacementDecision.from_payload(raw_decision)
            if not figure_id or decision is None:
                continue
            page_decisions[figure_id] = decision
        if page_decisions:
            parsed[page_name] = page_decisions
    return parsed
