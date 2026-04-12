from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import re
from typing import Any

IMAGE_INLINE_RE = re.compile(r"!\[(.*?)\]\((.*?)\)")
MODEL_IMAGE_PLACEHOLDER = "[IMAGE]"


@dataclass(slots=True)
class SourceRange:
    source_relpath: str
    start_line: int
    end_line: int
    page_name: str | None = None
    page_no: int | None = None
    outline_id: str | None = None
    heading_path: list[str] = field(default_factory=list)
    excerpt_head: str = ""
    excerpt_tail: str = ""

    @classmethod
    def from_payload(cls, payload: dict[str, Any] | None) -> "SourceRange":
        payload = dict(payload or {})
        return cls(
            source_relpath=str(payload.get("source_relpath", "")),
            start_line=int(payload.get("start_line", 1) or 1),
            end_line=int(payload.get("end_line", 1) or 1),
            page_name=str(payload.get("page_name", "")).strip() or None,
            page_no=int(payload["page_no"]) if payload.get("page_no") not in (None, "") else None,
            outline_id=str(payload.get("outline_id", "")).strip() or None,
            heading_path=[str(item) for item in payload.get("heading_path", []) if str(item).strip()],
            excerpt_head=str(payload.get("excerpt_head", "")),
            excerpt_tail=str(payload.get("excerpt_tail", "")),
        )


@dataclass(slots=True)
class FigureAssetRef:
    figure_id: str
    doc_kind: str
    source_page_name: str = ""
    source_page_no: int | None = None
    outline_id: str | None = None
    label: str = ""
    nearby_text: str = ""
    canonical_relpath: str = ""


@dataclass(slots=True)
class MarkdownLine:
    line_no: int
    text: str
    heading_path: list[str] = field(default_factory=list)
    page_name: str | None = None
    page_no: int | None = None
    outline_id: str | None = None
    comment_payload: dict[str, Any] | None = None
    image_alt: str = ""
    image_path: str = ""


@dataclass(slots=True)
class MarkdownDocument:
    path: Path
    source_relpath: str
    lines: list[MarkdownLine]

    @property
    def line_count(self) -> int:
        return len(self.lines)

    def clamp_line(self, line_no: int) -> int:
        if not self.lines:
            return 1
        return max(1, min(int(line_no), self.line_count))

    def window_bounds(self, *, cursor: int, size: int) -> tuple[int, int]:
        start_line = self.clamp_line(cursor)
        end_line = min(self.line_count, start_line + max(1, int(size)) - 1)
        return start_line, end_line

    def raw_text(self, start_line: int, end_line: int) -> str:
        if not self.lines:
            return ""
        start_line = self.clamp_line(start_line)
        end_line = self.clamp_line(end_line)
        if end_line < start_line:
            return ""
        return "\n".join(line.text for line in self.lines[start_line - 1 : end_line])

    def numbered_window_text(self, start_line: int, end_line: int) -> str:
        if not self.lines:
            return ""
        start_line = self.clamp_line(start_line)
        end_line = self.clamp_line(end_line)
        if end_line < start_line:
            return ""
        return "\n".join(f"[{line.line_no:05d}] {line.text}" for line in self.lines[start_line - 1 : end_line])

    def model_text(self, start_line: int, end_line: int) -> str:
        if not self.lines:
            return ""
        start_line = self.clamp_line(start_line)
        end_line = self.clamp_line(end_line)
        if end_line < start_line:
            return ""
        return "\n".join(
            rendered
            for line in self.lines[start_line - 1 : end_line]
            if (rendered := self.model_line_text(line)) is not None
        )

    def numbered_model_window_text(self, start_line: int, end_line: int) -> str:
        if not self.lines:
            return ""
        start_line = self.clamp_line(start_line)
        end_line = self.clamp_line(end_line)
        if end_line < start_line:
            return ""
        rendered_lines: list[str] = []
        for line in self.lines[start_line - 1 : end_line]:
            visible_text = self.model_line_text(line)
            if visible_text is None:
                continue
            rendered_lines.append(f"[{line.line_no:05d}] {visible_text}")
        return "\n".join(rendered_lines)

    def model_line_text(self, line: MarkdownLine) -> str | None:
        if line.comment_payload is not None:
            return None
        text = line.text
        if not text:
            return ""
        if line.image_path:
            replaced = IMAGE_INLINE_RE.sub(MODEL_IMAGE_PLACEHOLDER, text).strip()
            return replaced or MODEL_IMAGE_PLACEHOLDER
        return text

    def build_source_range(self, start_line: int, end_line: int) -> SourceRange:
        if not self.lines:
            return SourceRange(
                source_relpath=self.source_relpath,
                start_line=1,
                end_line=1,
            )
        start_line = self.clamp_line(start_line)
        end_line = self.clamp_line(end_line)
        window = self.lines[start_line - 1 : end_line]
        first_meta = next((line for line in window if line.text.strip()), window[0])
        last_meta = next((line for line in reversed(window) if line.text.strip()), window[-1])
        excerpt_lines = [
            line.text.strip()
            for line in window
            if line.text.strip()
            and not line.text.strip().startswith("<!--")
            and not line.text.strip().startswith("![")
        ]
        excerpt_head = excerpt_lines[0] if excerpt_lines else ""
        excerpt_tail = excerpt_lines[-1] if excerpt_lines else ""
        return SourceRange(
            source_relpath=self.source_relpath,
            start_line=start_line,
            end_line=end_line,
            page_name=first_meta.page_name,
            page_no=first_meta.page_no,
            outline_id=first_meta.outline_id,
            heading_path=list(first_meta.heading_path),
            excerpt_head=excerpt_head[:200],
            excerpt_tail=excerpt_tail[:200],
        )

    def image_paths_in_range(self, start_line: int, end_line: int) -> list[str]:
        if not self.lines:
            return []
        start_line = self.clamp_line(start_line)
        end_line = self.clamp_line(end_line)
        paths: list[str] = []
        seen: set[str] = set()
        for line in self.lines[start_line - 1 : end_line]:
            for candidate in [line.image_path, str((line.comment_payload or {}).get("relative_path", "")).strip()]:
                if not candidate or candidate in seen:
                    continue
                seen.add(candidate)
                paths.append(candidate)
        return paths


@dataclass(slots=True)
class AnswerUnit:
    answer_unit_id: str
    order_index: int
    raw_label: str
    answer_excerpt: str
    analysis_excerpt: str
    source_range: SourceRange
    question_lane_key: str = ""
    figure_relpaths: list[str] = field(default_factory=list)
    unit_confidence: float = 0.0
    boundary_confidence: float = 0.0
    raw_text: str = ""

    @classmethod
    def from_payload(cls, payload: dict[str, Any] | None) -> "AnswerUnit":
        payload = dict(payload or {})
        return cls(
            answer_unit_id=str(payload.get("answer_unit_id", "")),
            order_index=int(payload.get("order_index", 0) or 0),
            question_lane_key=str(payload.get("question_lane_key", "")),
            raw_label=str(payload.get("raw_label", "")),
            answer_excerpt=str(payload.get("answer_excerpt", "")),
            analysis_excerpt=str(payload.get("analysis_excerpt", "")),
            source_range=SourceRange.from_payload(payload.get("source_range")),
            figure_relpaths=[str(item) for item in payload.get("figure_relpaths", []) if str(item).strip()],
            unit_confidence=float(payload.get("unit_confidence", 0.0) or 0.0),
            boundary_confidence=float(payload.get("boundary_confidence", 0.0) or 0.0),
            raw_text=str(payload.get("raw_text", "")),
        )


@dataclass(slots=True)
class MatchPayload:
    decision: str
    confidence: float = 0.0
    score_gap: float = 0.0
    reason: str = ""
    evidence: list[str] = field(default_factory=list)
    suspicion_flags: list[str] = field(default_factory=list)

    @classmethod
    def from_payload(cls, payload: dict[str, Any] | None) -> "MatchPayload":
        payload = dict(payload or {})
        return cls(
            decision=str(payload.get("decision", "")),
            confidence=float(payload.get("confidence", 0.0) or 0.0),
            score_gap=float(payload.get("score_gap", 0.0) or 0.0),
            reason=str(payload.get("reason", "")),
            evidence=[str(item) for item in payload.get("evidence", []) if str(item).strip()],
            suspicion_flags=[str(item) for item in payload.get("suspicion_flags", []) if str(item).strip()],
        )


@dataclass(slots=True)
class MatchEntry:
    pair_id: str
    order_index: int
    status: str
    answer: AnswerUnit
    question_source_range: SourceRange
    question_excerpt: str
    question_figure_relpaths: list[str] = field(default_factory=list)
    match: MatchPayload = field(default_factory=MatchPayload)

    @classmethod
    def from_payload(cls, payload: dict[str, Any] | None) -> "MatchEntry":
        payload = dict(payload or {})
        return cls(
            pair_id=str(payload.get("pair_id", "")),
            order_index=int(payload.get("order_index", 0) or 0),
            status=str(payload.get("status", "")),
            answer=AnswerUnit.from_payload(payload.get("answer")),
            question_source_range=SourceRange.from_payload(payload.get("question_source_range")),
            question_excerpt=str(payload.get("question_excerpt", "")),
            question_figure_relpaths=[
                str(item)
                for item in payload.get("question_figure_relpaths", [])
                if str(item).strip()
            ],
            match=MatchPayload.from_payload(payload.get("match")),
        )


@dataclass(slots=True)
class PendingAnswer:
    answer_unit_id: str
    order_index: int
    pending_reason: str
    retry_count: int = 0
    left_anchor_order_index: int | None = None
    right_anchor_order_index: int | None = None
    last_window_start_line: int | None = None
    last_window_end_line: int | None = None
    last_retry_reason: str = ""

    @classmethod
    def from_payload(cls, payload: dict[str, Any] | None) -> "PendingAnswer":
        payload = dict(payload or {})
        return cls(
            answer_unit_id=str(payload.get("answer_unit_id", "")),
            order_index=int(payload.get("order_index", 0) or 0),
            pending_reason=str(payload.get("pending_reason", "")),
            retry_count=int(payload.get("retry_count", 0) or 0),
            left_anchor_order_index=(
                int(payload["left_anchor_order_index"])
                if payload.get("left_anchor_order_index") not in (None, "")
                else None
            ),
            right_anchor_order_index=(
                int(payload["right_anchor_order_index"])
                if payload.get("right_anchor_order_index") not in (None, "")
                else None
            ),
            last_window_start_line=(
                int(payload["last_window_start_line"])
                if payload.get("last_window_start_line") not in (None, "")
                else None
            ),
            last_window_end_line=(
                int(payload["last_window_end_line"])
                if payload.get("last_window_end_line") not in (None, "")
                else None
            ),
            last_retry_reason=str(payload.get("last_retry_reason", "")),
        )


@dataclass(slots=True)
class UnresolvedAnswer:
    answer_unit_id: str
    order_index: int
    decision: str
    reason: str = ""

    @classmethod
    def from_payload(cls, payload: dict[str, Any] | None) -> "UnresolvedAnswer":
        payload = dict(payload or {})
        return cls(
            answer_unit_id=str(payload.get("answer_unit_id", "")),
            order_index=int(payload.get("order_index", 0) or 0),
            decision=str(payload.get("decision", "")),
            reason=str(payload.get("reason", "")),
        )


@dataclass(slots=True)
class MatchState:
    answer_cursor: int = 1
    question_cursor: int = 1
    answer_window_expands: int = 0
    question_window_expands: int = 0
    forward_scan_count: int = 0
    soft_failure_count: int = 0
    next_answer_order_index: int = 1
    next_pair_index: int = 1
    next_question_lane_index: int = 1
    active_answer_unit_id: str | None = None
    active_question_lane_key: str | None = None
    active_answer_status: str = "idle"
    question_lane_cursors: dict[str, int] = field(default_factory=dict)
    finished: bool = False

    @classmethod
    def from_payload(cls, payload: dict[str, Any] | None) -> "MatchState":
        payload = dict(payload or {})
        active_answer_unit_id = str(payload.get("active_answer_unit_id", "")).strip() or None
        active_question_lane_key = str(payload.get("active_question_lane_key", "")).strip() or None
        question_lane_cursors = {
            str(key): int(value)
            for key, value in dict(payload.get("question_lane_cursors", {})).items()
            if str(key).strip() and value not in (None, "")
        }
        return cls(
            answer_cursor=int(payload.get("answer_cursor", 1) or 1),
            question_cursor=int(payload.get("question_cursor", 1) or 1),
            answer_window_expands=int(payload.get("answer_window_expands", 0) or 0),
            question_window_expands=int(payload.get("question_window_expands", 0) or 0),
            forward_scan_count=int(payload.get("forward_scan_count", 0) or 0),
            soft_failure_count=int(payload.get("soft_failure_count", 0) or 0),
            next_answer_order_index=int(payload.get("next_answer_order_index", 1) or 1),
            next_pair_index=int(payload.get("next_pair_index", 1) or 1),
            next_question_lane_index=int(payload.get("next_question_lane_index", 1) or 1),
            active_answer_unit_id=active_answer_unit_id,
            active_question_lane_key=active_question_lane_key,
            active_answer_status=str(payload.get("active_answer_status", "idle")),
            question_lane_cursors=question_lane_cursors,
            finished=bool(payload.get("finished", False)),
        )


@dataclass(slots=True)
class MatchRecord:
    stage3_run_signature: dict[str, Any]
    stage4_policy_version: str
    prompt_versions: dict[str, str]
    state: MatchState
    answer_units: list[AnswerUnit] = field(default_factory=list)
    matches: list[MatchEntry] = field(default_factory=list)
    pending: list[PendingAnswer] = field(default_factory=list)
    unresolved: list[UnresolvedAnswer] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    started_at: str = ""
    updated_at: str = ""
    finished_at: str | None = None
    status: str = "running"
    resume_count: int = 0
    last_resumed_at: str | None = None
    last_error_message: str = ""

    @classmethod
    def from_payload(cls, payload: dict[str, Any] | None) -> "MatchRecord":
        payload = dict(payload or {})
        return cls(
            stage3_run_signature=dict(payload.get("stage3_run_signature", {})),
            stage4_policy_version=str(payload.get("stage4_policy_version", "")),
            prompt_versions={str(key): str(value) for key, value in dict(payload.get("prompt_versions", {})).items()},
            state=MatchState.from_payload(payload.get("state")),
            answer_units=[AnswerUnit.from_payload(item) for item in payload.get("answer_units", []) if isinstance(item, dict)],
            matches=[MatchEntry.from_payload(item) for item in payload.get("matches", []) if isinstance(item, dict)],
            pending=[PendingAnswer.from_payload(item) for item in payload.get("pending", []) if isinstance(item, dict)],
            unresolved=[
                UnresolvedAnswer.from_payload(item)
                for item in payload.get("unresolved", [])
                if isinstance(item, dict)
            ],
            warnings=[str(item) for item in payload.get("warnings", []) if str(item).strip()],
            started_at=str(payload.get("started_at", "")),
            updated_at=str(payload.get("updated_at", "")),
            finished_at=str(payload.get("finished_at", "")).strip() or None,
            status=str(payload.get("status", "running")),
            resume_count=int(payload.get("resume_count", 0) or 0),
            last_resumed_at=str(payload.get("last_resumed_at", "")).strip() or None,
            last_error_message=str(payload.get("last_error_message", "")),
        )


@dataclass(slots=True)
class MatchCheckpoint:
    stage3_run_signature: dict[str, Any]
    stage4_policy_version: str
    prompt_versions: dict[str, str]
    state: MatchState
    active_answer_unit: AnswerUnit | None = None
    warnings: list[str] = field(default_factory=list)
    started_at: str = ""
    updated_at: str = ""
    finished: bool = False

    @classmethod
    def from_payload(cls, payload: dict[str, Any] | None) -> "MatchCheckpoint":
        payload = dict(payload or {})
        active_answer_payload = payload.get("active_answer_unit")
        return cls(
            stage3_run_signature=dict(payload.get("stage3_run_signature", {})),
            stage4_policy_version=str(payload.get("stage4_policy_version", "")),
            prompt_versions={str(key): str(value) for key, value in dict(payload.get("prompt_versions", {})).items()},
            state=MatchState.from_payload(payload.get("state")),
            active_answer_unit=AnswerUnit.from_payload(active_answer_payload) if isinstance(active_answer_payload, dict) else None,
            warnings=[str(item) for item in payload.get("warnings", []) if str(item).strip()],
            started_at=str(payload.get("started_at", "")),
            updated_at=str(payload.get("updated_at", "")),
            finished=bool(payload.get("finished", False)),
        )


@dataclass(slots=True)
class Stage4Context:
    output_dir: Path
    book_root: Path
    match_dir: Path
    stage3_record_path: Path
    question_checkpoint_path: Path
    answer_checkpoint_path: Path
    question_markdown_path: Path
    answer_markdown_path: Path
    figure_assets_path: Path | None

    @property
    def match_record_path(self) -> Path:
        return self.match_dir / "match_record.json"

    @property
    def match_checkpoint_path(self) -> Path:
        return self.match_dir / "match_checkpoint.json"

    @property
    def matched_pairs_path(self) -> Path:
        return self.match_dir / "matched_pairs.json"

    @property
    def matched_preview_path(self) -> Path:
        return self.match_dir / "matched_preview.md"

    @property
    def match_steps_path(self) -> Path:
        return self.match_dir / "match_steps.jsonl"

    @property
    def source_snapshot_dir(self) -> Path:
        return self.match_dir / "source_snapshot"

    @property
    def source_snapshot_manifest_path(self) -> Path:
        return self.match_dir / "source_snapshot_manifest.json"

    @property
    def question_snapshot_path(self) -> Path:
        return self.source_snapshot_dir / self.question_markdown_path.name

    @property
    def answer_snapshot_path(self) -> Path:
        return self.source_snapshot_dir / self.answer_markdown_path.name

    @property
    def figure_assets_snapshot_path(self) -> Path | None:
        if self.figure_assets_path is None:
            return None
        return self.source_snapshot_dir / self.figure_assets_path.name
