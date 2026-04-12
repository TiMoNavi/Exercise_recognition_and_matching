from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import pytest

CODE_ROOT = Path(__file__).resolve().parents[1] / "code"
if str(CODE_ROOT) not in sys.path:
    sys.path.insert(0, str(CODE_ROOT))

from GPT.client import FakeResponsesClient
from stage1.json_io import read_json, read_jsonl
from stage3.models import ANSWER_MARKDOWN_SUFFIX, QUESTION_MARKDOWN_SUFFIX
from stage4.models import AnswerUnit, MatchEntry, MatchPayload
from stage4.parser import parse_markdown_document, select_figure_relpaths
from stage4.render import render_matched_pairs, render_matched_preview
from stage4 import service as stage4_service
from stage4.service import run_stage4
from stage5.service import run_stage5


def _write_json(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _build_stage3_dir(
    root: Path,
    *,
    question_md: str,
    answer_md: str,
    figure_assets: list[dict] | None = None,
    book_name: str = "DemoBook",
    overall_status: str = "completed",
) -> Path:
    output_dir = root / "workspace" / book_name / "03_transcription"
    output_dir.mkdir(parents=True, exist_ok=True)
    run_signature = {
        "book_name": book_name,
        "question_dir": str(root / "input" / "question"),
        "answer_dir": str(root / "input" / "answer"),
        "skeleton_md": str(root / "input" / f"{book_name}_skeleton.md"),
        "max_question_pages": None,
        "max_answer_pages": None,
        "question_slot_mode": "leaf_breadcrumb_v1",
    }
    _write_json(
        output_dir / "stage3_record.json",
        {
            "run_signature": run_signature,
            "overall_status": overall_status,
            "summary": {},
        },
    )
    _write_json(output_dir / "question_checkpoint.json", {"run_signature": run_signature})
    _write_json(output_dir / "answer_checkpoint.json", {"run_signature": run_signature})
    (output_dir / f"{book_name}_习题_完整转录.md").write_text(question_md, encoding="utf-8")
    (output_dir / f"{book_name}_答案_完整转录.md").write_text(answer_md, encoding="utf-8")
    if figure_assets is not None:
        _write_json(output_dir / "figure_assets.json", figure_assets)
    return output_dir


def _demo_question_markdown(*, filler_lines: int = 0) -> str:
    filler = "\n".join(f"题目前导行 {index}" for index in range(filler_lines))
    if filler:
        filler += "\n"
    return (
        "# DemoBook\n\n"
        '<!-- {"page_name":"page_0001.png","page_no":1,"outline_id":"outline_0001"} -->\n'
        "## Section A\n\n"
        f"{filler}"
        "**1**\n\n"
        "alpha question body\n\n"
        '<!-- {"figure_id":"question_fig_0001","doc_kind":"question","source_page_name":"page_0001.png","source_page_no":1,"outline_id":"outline_0001","relative_path":"figures/question/page_0001_0001.png"} -->\n'
        "![题1图](figures/question/page_0001_0001.png)\n\n"
        "**2**\n\n"
        "beta question body\n\n"
        "**3**\n\n"
        "gamma question body\n"
    )


def _demo_answer_markdown(*, long_first_answer: bool = False) -> str:
    extra_lines = "".join(f"补充解析行 {index}\n" for index in range(90)) if long_first_answer else ""
    return (
        "# DemoBook 答案\n\n"
        '<!-- {"page_name":"page_0101.png","page_no":101} -->\n'
        "## Section A\n\n"
        "**1 A**\n\n"
        "【解析】alpha answer explanation\n"
        f"{extra_lines}\n"
        '<!-- {"figure_id":"answer_fig_0001","doc_kind":"answer","source_page_name":"page_0101.png","source_page_no":101,"outline_id":null,"relative_path":"figures/answer/page_0101_0001.png"} -->\n'
        "![答1图](figures/answer/page_0101_0001.png)\n\n"
        "**2 B**\n\n"
        "【解析】beta answer explanation\n\n"
        "**3 C**\n\n"
        "【解析】gamma answer explanation\n"
    )


def _demo_answer_markdown_with_reflection_block(*, reflection_lines: int = 12) -> str:
    reflection = "".join(f"题后讲解行 {index}\n" for index in range(reflection_lines))
    return (
        "# DemoBook 答案\n\n"
        '<!-- {"page_name":"page_0101.png","page_no":101} -->\n'
        "## Section A\n\n"
        "**1 A**\n\n"
        "【解析】alpha answer explanation\n\n"
        "## 题目反思\n\n"
        "你以为你会了吗？\n\n"
        "方法讲解\n\n"
        f"{reflection}\n"
        "## 答案解析\n\n"
        "**2 B**\n\n"
        "【解析】beta answer explanation\n\n"
        "**3 C**\n\n"
        "【解析】gamma answer explanation\n"
    )


def _politics_style_answer_markdown(*, long_first_answer: bool = False) -> str:
    filler = "".join(f"补充分析行 {index}\n" for index in range(90)) if long_first_answer else ""
    return (
        "# DemoBook 答案\n\n"
        '<!-- {"page_name":"page_0191.png","page_no":191} -->\n'
        "# 2026高考创新题觉醒速递\n\n"
        "## 命题新动向1 创新形式\n\n"
        "**1.B** 【解析】第一题解析\n\n"
        "【点拨】第一题点拨\n\n"
        f"{filler}"
        "26.5\n\n"
        "27.4\n\n"
        "**2.（答案示例）**\n\n"
        "第二题答案示例\n\n"
        "**4.参考答案**\n\n"
        "第四题参考答案\n"
    )


def _reordered_section_question_markdown(*, filler_lines: int = 760) -> str:
    filler = "\n".join(f"section-a filler {index}" for index in range(filler_lines))
    return (
        "# DemoBook\n\n"
        "## Section A\n\n"
        "**1**\n\n"
        "alpha question body\n\n"
        f"{filler}\n\n"
        "## Section B\n\n"
        "**5**\n\n"
        "omega question body\n"
    )


def _reordered_section_answer_markdown() -> str:
    return (
        "# DemoBook 答案\n\n"
        "## Section B\n\n"
        "**5.A**\n\n"
        "omega answer explanation\n\n"
        "## Section A\n\n"
        "**1.B**\n\n"
        "alpha answer explanation\n"
    )


def _lane_restart_question_markdown(*, filler_lines: int = 760) -> str:
    filler = "\n".join(f"lane filler {index}" for index in range(filler_lines))
    return (
        "# DemoBook\n\n"
        "**1**\n\n"
        "alpha question body\n\n"
        f"{filler}\n\n"
        "**5**\n\n"
        "omega question body\n\n"
        "**6**\n\n"
        "sigma question body\n"
    )


def _lane_restart_answer_markdown() -> str:
    return (
        "# DemoBook 댑갭\n\n"
        "**5.A**\n\n"
        "omega answer explanation\n\n"
        "**6.B**\n\n"
        "sigma answer explanation\n\n"
        "**1.C**\n\n"
        "alpha answer explanation\n"
    )


def _demo_figure_assets() -> list[dict]:
    return [
        {
            "figure_id": "question_fig_0001",
            "doc_kind": "question",
            "source_page_name": "page_0001.png",
            "source_page_no": 1,
            "outline_id": "outline_0001",
            "label": "题1图",
            "relative_path": "figures/question/page_0001_0001.png",
            "anchor_payload": {"nearby_text": "alpha question body"},
        },
        {
            "figure_id": "answer_fig_0001",
            "doc_kind": "answer",
            "source_page_name": "page_0101.png",
            "source_page_no": 101,
            "outline_id": None,
            "label": "答1图",
            "relative_path": "figures/answer/page_0101_0001.png",
            "anchor_payload": {"nearby_text": "alpha answer explanation"},
        },
    ]


def _materialize_demo_figure_files(output_dir: Path) -> None:
    for relpath in [
        "figures/question/page_0001_0001.png",
        "figures/answer/page_0101_0001.png",
    ]:
        path = output_dir / Path(relpath)
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.exists():
            path.write_bytes(b"not-a-real-png-but-good-enough-for-copy")


class NoMatchThenExactClient(FakeResponsesClient):
    def __init__(self) -> None:
        self.question_calls = 0

    def create_structured(self, **kwargs):  # type: ignore[override]
        if kwargs["task_name"] == "stage4_match_question_window":
            self.question_calls += 1
            if self.question_calls == 1:
                return {
                    "decision": "no_match_yet",
                    "matched_range": None,
                    "candidate_kind": "unknown",
                    "confidence": 0.1,
                    "score_gap": 0.0,
                    "reason": "forced no match for first scan",
                    "evidence": [],
                    "suspicion_flags": [],
                }
        return super().create_structured(**kwargs)


class SoftDecisionClient(FakeResponsesClient):
    def __init__(self, decision: str) -> None:
        self.decision = decision

    def create_structured(self, **kwargs):  # type: ignore[override]
        if kwargs["task_name"] == "stage4_match_question_window":
            metadata = dict(kwargs.get("metadata", {}) or {})
            if self.decision == "accept_probable":
                line_no = int(metadata.get("window_start_line", 1) or 1)
                return {
                    "decision": "accept_probable",
                    "matched_range": {"start_line": line_no, "end_line": line_no + 1},
                    "candidate_kind": "exercise",
                    "confidence": 0.61,
                    "score_gap": 0.05,
                    "reason": "forced probable",
                    "evidence": [],
                    "suspicion_flags": [],
                }
            return {
                "decision": self.decision,
                "matched_range": None,
                "candidate_kind": "unknown",
                "confidence": 0.2,
                "score_gap": 0.0,
                "reason": f"forced {self.decision}",
                "evidence": [],
                "suspicion_flags": [],
            }
        return super().create_structured(**kwargs)


class CrashAfterFirstExactClient(FakeResponsesClient):
    def __init__(self) -> None:
        self.question_calls = 0

    def create_structured(self, **kwargs):  # type: ignore[override]
        if kwargs["task_name"] == "stage4_match_question_window":
            self.question_calls += 1
        result = super().create_structured(**kwargs)
        if kwargs["task_name"] == "stage4_locate_answer_unit" and self.question_calls >= 1:
            raise RuntimeError("forced stage4 crash after first exact")
        return result


class QuestionMatchCrashClient(FakeResponsesClient):
    def __init__(self) -> None:
        self.failed = False

    def create_structured(self, **kwargs):  # type: ignore[override]
        if kwargs["task_name"] == "stage4_match_question_window" and not self.failed:
            self.failed = True
            raise RuntimeError("forced question match crash")
        return super().create_structured(**kwargs)


class TailCutThenNormalClient(FakeResponsesClient):
    def __init__(self) -> None:
        self.injected_truncated = False

    def create_structured(self, **kwargs):  # type: ignore[override]
        if kwargs["task_name"] == "stage4_locate_answer_unit" and not self.injected_truncated:
            metadata = dict(kwargs.get("metadata", {}) or {})
            window_lines = [dict(item) for item in metadata.get("window_lines", []) if isinstance(item, dict)]
            label_line = next((item for item in window_lines if str(item.get("text", "")).strip() == "**1 A**"), None)
            if label_line is not None:
                self.injected_truncated = True
                return {
                    "decision": "candidate_ready",
                    "block_kind": "matchable_answer_unit",
                    "candidate": {
                        "raw_label": "1 A",
                        "answer_excerpt": "A",
                        "analysis_excerpt": "alpha answer explanation",
                        "source_range": {
                            "start_line": int(label_line.get("line_no", 1) or 1),
                            "end_line": int(metadata.get("window_end_line", 1) or 1),
                        },
                        "unit_confidence": 0.74,
                        "boundary_confidence": 0.21,
                    },
                    "consumed_range": {
                        "start_line": int(label_line.get("line_no", 1) or 1),
                        "end_line": int(metadata.get("window_end_line", 1) or 1),
                    },
                    "reason": "forced truncated answer candidate at the window tail",
                    "warnings": [],
                }
        return super().create_structured(**kwargs)


class PromptCaptureClient(FakeResponsesClient):
    def __init__(self) -> None:
        self.calls: list[dict[str, str]] = []

    def create_structured(self, **kwargs):  # type: ignore[override]
        self.calls.append(
            {
                "task_name": str(kwargs["task_name"]),
                "prompt_text": str(kwargs["prompt_text"]),
            }
        )
        return super().create_structured(**kwargs)


class OvershotUntilCompensationClient(FakeResponsesClient):
    def __init__(self, target_label: str = "2") -> None:
        self.target_label = target_label

    def create_structured(self, **kwargs):  # type: ignore[override]
        if kwargs["task_name"] == "stage4_match_question_window":
            metadata = dict(kwargs.get("metadata", {}) or {})
            answer_label = str(metadata.get("answer_label", "")).strip()
            if answer_label == self.target_label and not metadata.get("compensation_mode", False):
                return {
                    "decision": "overshot_suspected",
                    "matched_range": None,
                    "candidate_kind": "unknown",
                    "confidence": 0.2,
                    "score_gap": 0.0,
                    "reason": "forced pending before compensation",
                    "evidence": [],
                    "suspicion_flags": [],
                }
        return super().create_structured(**kwargs)


class OutOfWindowExactThenRetryClient(FakeResponsesClient):
    def __init__(self) -> None:
        self.injected_invalid_exact = False

    def create_structured(self, **kwargs):  # type: ignore[override]
        if kwargs["task_name"] == "stage4_match_question_window" and not self.injected_invalid_exact:
            self.injected_invalid_exact = True
            metadata = dict(kwargs.get("metadata", {}) or {})
            window_end_line = int(metadata.get("window_end_line", 1) or 1)
            return {
                "decision": "accept_exact",
                "matched_range": {
                    "start_line": window_end_line + 50,
                    "end_line": window_end_line + 50,
                },
                "candidate_kind": "exercise",
                "confidence": 0.99,
                "score_gap": 0.9,
                "reason": "forced out-of-window exact",
                "evidence": ["forced invalid matched range"],
                "suspicion_flags": [],
            }
        return super().create_structured(**kwargs)


def _install_persist_crash_after_first_exact(monkeypatch) -> None:
    original_persist = stage4_service._persist_outputs
    state = {"triggered": False}

    def _crashing_persist(*args, **kwargs):
        original_persist(*args, **kwargs)
        if state["triggered"]:
            return
        steps = kwargs.get("steps", [])
        if any(
            step.get("kind") == "question_match" and step.get("action") == "accept_exact_and_advance"
            for step in steps
        ):
            state["triggered"] = True
            raise RuntimeError("forced persist crash after first exact")

    monkeypatch.setattr(stage4_service, "_persist_outputs", _crashing_persist)


def test_stage4_parser_extracts_line_metadata_and_figure_paths(tmp_path: Path) -> None:
    output_dir = _build_stage3_dir(
        tmp_path,
        question_md=_demo_question_markdown(),
        answer_md=_demo_answer_markdown(),
        figure_assets=_demo_figure_assets(),
    )

    question_doc = parse_markdown_document(
        output_dir / "DemoBook_习题_完整转录.md",
        source_relpath="03_transcription/DemoBook_习题_完整转录.md",
    )
    source_range = question_doc.build_source_range(5, 9)

    assert source_range.start_line == 5
    assert source_range.page_no == 1
    assert source_range.outline_id == "outline_0001"
    assert source_range.heading_path == ["DemoBook", "Section A"]
    assert question_doc.image_paths_in_range(5, 12) == ["figures/question/page_0001_0001.png"]


def test_stage4_local_answer_anchor_filters_titles_and_decimal_rows() -> None:
    assert stage4_service._is_local_answer_anchor_line("**1.B**")
    assert stage4_service._is_local_answer_anchor_line("**2.（答案示例）**")
    assert stage4_service._is_local_answer_anchor_line("**4.参考答案**")
    assert not stage4_service._is_local_answer_anchor_line("# 2026高考创新题觉醒速递")
    assert not stage4_service._is_local_answer_anchor_line("26.5")
    assert not stage4_service._is_local_answer_anchor_line("**一、**")
    assert not stage4_service._is_local_answer_anchor_line("**三（1—5）**")
    assert not stage4_service._is_local_answer_anchor_line("**三、1-5**")
    assert not stage4_service._is_local_answer_anchor_line(
        "**1.**",
        heading_path=["专题三 政治与法治", "考点3 认识论", "老师有招"],
    )
    assert stage4_service._is_local_answer_anchor_line(
        "**12.D**",
        heading_path=["专题三 政治与法治", "考点3 认识论", "老师有招"],
    )


def test_stage4_local_answer_fallback_requests_more_context_before_skipping(tmp_path: Path) -> None:
    output_dir = _build_stage3_dir(
        tmp_path,
        question_md=_demo_question_markdown(),
        answer_md=_politics_style_answer_markdown(long_first_answer=True),
        figure_assets=_demo_figure_assets(),
    )
    answer_path = output_dir / f"DemoBook_{ANSWER_MARKDOWN_SUFFIX}"
    answer_doc = parse_markdown_document(
        answer_path,
        source_relpath=f"03_transcription/{answer_path.name}",
    )

    first_anchor = stage4_service._find_next_answer_anchor_in_range(answer_doc, start_line=1, end_line=40)
    assert first_anchor is not None
    assert answer_doc.raw_text(first_anchor, first_anchor).strip().startswith("**1.B**")

    narrow = stage4_service._build_local_answer_candidate_from_window(
        answer_doc=answer_doc,
        window_start_line=1,
        window_end_line=40,
        is_end_of_document=False,
    )
    assert narrow is not None
    assert narrow["decision"] in {"candidate_ready", "need_more_answer_context"}

    wide = stage4_service._build_local_answer_candidate_from_window(
        answer_doc=answer_doc,
        window_start_line=1,
        window_end_line=140,
        is_end_of_document=False,
    )
    assert wide is not None
    assert wide["decision"] == "candidate_ready"
    assert wide["candidate"]["raw_label"] == "1.B"


def test_stage4_answer_rescue_cursor_prefers_nearest_anchor(monkeypatch) -> None:
    class _DummyAnswerDoc:
        line_count = 100

        @staticmethod
        def clamp_line(line_no: int) -> int:
            return max(1, min(100, int(line_no)))

    monkeypatch.setattr(stage4_service, "_find_next_generic_answer_section_title", lambda *_args, **_kwargs: 50)
    monkeypatch.setattr(stage4_service, "_find_next_answer_anchor_in_range", lambda *_args, **_kwargs: 4)

    rescue_cursor = stage4_service._find_next_answer_rescue_cursor(
        _DummyAnswerDoc(),
        current_cursor=1,
        after_line=3,
        fallback_line=10,
    )

    assert rescue_cursor == 4


def test_stage4_new_lane_seeds_question_cursor_from_current_progress() -> None:
    state = stage4_service.MatchState(question_cursor=720)
    active = stage4_service.AnswerUnit(
        answer_unit_id="answer_000003",
        order_index=3,
        raw_label="1.C",
        answer_excerpt="alpha answer explanation",
        analysis_excerpt="",
        source_range=stage4_service.SourceRange(
            source_relpath="03_transcription/demo_answer.md",
            start_line=20,
            end_line=24,
            heading_path=["DemoBook", "Section A"],
        ),
        question_lane_key="lane_0002",
    )

    rebase = stage4_service._restore_question_cursor_for_active_lane(
        state=state,
        steps=[{"kind": "question_start_scan", "located_start_line": 106}],
        active=active,
    )

    assert rebase is None
    assert state.question_cursor == 720
    assert state.question_lane_cursors["lane_0002"] == 720


def test_stage4_label_rescue_prefers_heading_overlap(tmp_path: Path) -> None:
    question_md = (
        "# DemoBook\n\n"
        "## 专题一 旧章节\n\n"
        "**1**\n\n"
        "legacy question body\n\n"
        "## 专题三 政治与法治\n\n"
        "### 考点3 认识论\n\n"
        "#### 觉醒集训\n\n"
        "**1**\n\n"
        "target question body\n"
    )
    question_path = tmp_path / "demo_question.md"
    question_path.write_text(question_md, encoding="utf-8")
    question_doc = parse_markdown_document(question_path, source_relpath="03_transcription/demo_question.md")
    active = stage4_service.AnswerUnit(
        answer_unit_id="answer_000322",
        order_index=322,
        raw_label="1.A",
        answer_excerpt="target answer",
        analysis_excerpt="",
        source_range=stage4_service.SourceRange(
            source_relpath="03_transcription/demo_answer.md",
            start_line=1,
            end_line=3,
            heading_path=["专题三 政治与法治", "考点3 认识论", "觉醒集训"],
        ),
        question_lane_key="lane_0026",
    )
    state = stage4_service.MatchState(question_cursor=1, question_lane_cursors={"lane_0026": 1})

    candidates = stage4_service._build_question_label_rescue_candidates(
        active=active,
        question_doc=question_doc,
        record=stage4_service.MatchRecord(
            stage3_run_signature={},
            stage4_policy_version="test",
            prompt_versions={},
            state=state,
            started_at="2026-01-01T00:00:00+00:00",
            updated_at="2026-01-01T00:00:00+00:00",
        ),
        state=state,
        steps=[{"kind": "question_start_scan", "located_start_line": 1}],
        config=stage4_service.Stage4Config(question_label_rescue_max_candidates=4, question_label_rescue_window_lines=40),
        allow_backward=True,
    )

    assert candidates[0]["anchor_line"] == 15


def test_stage4_preview_rewrites_question_and_answer_image_paths(tmp_path: Path) -> None:
    output_dir = _build_stage3_dir(
        tmp_path,
        question_md=_demo_question_markdown(),
        answer_md=_demo_answer_markdown(),
        figure_assets=_demo_figure_assets(),
    )
    question_doc = parse_markdown_document(
        output_dir / "DemoBook_习题_完整转录.md",
        source_relpath="03_transcription/DemoBook_习题_完整转录.md",
    )
    answer_doc = parse_markdown_document(
        output_dir / "DemoBook_答案_完整转录.md",
        source_relpath="03_transcription/DemoBook_答案_完整转录.md",
    )
    answer_range = answer_doc.build_source_range(5, 10)
    answer_unit = AnswerUnit(
        answer_unit_id="answer_000001",
        order_index=1,
        raw_label="1",
        answer_excerpt="A",
        analysis_excerpt="alpha answer explanation",
        source_range=answer_range,
        figure_relpaths=["03_transcription/figures/answer/page_0101_0001.png"],
    )
    question_range = question_doc.build_source_range(5, 10)
    match = MatchEntry(
        pair_id="pair_000001",
        order_index=1,
        status="exact",
        answer=answer_unit,
        question_source_range=question_range,
        question_excerpt="alpha question body",
        question_figure_relpaths=["03_transcription/figures/question/page_0001_0001.png"],
        match=MatchPayload(decision="accept_exact", confidence=0.95, score_gap=0.4),
    )

    preview = render_matched_preview(question_doc=question_doc, matches=[match])
    pairs = render_matched_pairs([match])

    assert "![题1图](../03_transcription/figures/question/page_0001_0001.png)" in preview
    assert "![1](../03_transcription/figures/answer/page_0101_0001.png)" in preview
    assert pairs[0]["answer"]["figure_relpaths"] == ["03_transcription/figures/answer/page_0101_0001.png"]
    assert pairs[0]["question"]["catalog_path"] == ["DemoBook", "Section A"]
    assert pairs[0]["question"]["catalog_path_text"] == "DemoBook > Section A"


def test_stage4_model_prompts_strip_comments_and_image_metadata(tmp_path: Path) -> None:
    output_dir = _build_stage3_dir(
        tmp_path,
        question_md=_demo_question_markdown(),
        answer_md=_demo_answer_markdown(),
        figure_assets=_demo_figure_assets(),
    )
    client = PromptCaptureClient()

    run_stage4(output_dir=output_dir, model_client_factory=lambda: client, resume=True)

    prompt_blob = "\n".join(call["prompt_text"] for call in client.calls if call["task_name"].startswith("stage4_"))

    assert "<!--" not in prompt_blob
    assert "relative_path" not in prompt_blob
    assert "figures/question/page_0001_0001.png" not in prompt_blob
    assert "figures/answer/page_0101_0001.png" not in prompt_blob
    assert "![题1图]" not in prompt_blob
    assert "![答1图]" not in prompt_blob
    assert "[IMAGE]" in prompt_blob


def test_stage4_run_e2e_writes_match_outputs(tmp_path: Path) -> None:
    output_dir = _build_stage3_dir(
        tmp_path,
        question_md=_demo_question_markdown(),
        answer_md=_demo_answer_markdown(),
        figure_assets=_demo_figure_assets(),
    )

    summary = run_stage4(output_dir=output_dir, model_client_factory=lambda: FakeResponsesClient(), resume=True)

    match_dir = output_dir.parent / "05_match"
    matched_pairs = read_json(match_dir / "matched_pairs.json")
    record = read_json(match_dir / "match_record.json")
    preview = (match_dir / "matched_preview.md").read_text(encoding="utf-8")
    steps = read_jsonl(match_dir / "match_steps.jsonl")

    assert summary["exact_count"] == 3
    assert len(matched_pairs) == 3
    assert record["status"] == "completed"
    assert matched_pairs[0]["question"]["catalog_path"] == ["DemoBook", "Section A"]
    assert matched_pairs[0]["question"]["source_range"]["heading_path"] == ["DemoBook", "Section A"]
    assert "> [答案匹配]" in preview
    assert "../03_transcription/figures/question/page_0001_0001.png" in preview
    assert not re.search(r"[A-Za-z]:\\\\", preview)
    assert steps


def test_stage4_filters_reflection_blocks_from_answer_units(tmp_path: Path) -> None:
    output_dir = _build_stage3_dir(
        tmp_path,
        question_md=_demo_question_markdown(),
        answer_md=_demo_answer_markdown_with_reflection_block(),
        figure_assets=_demo_figure_assets(),
    )

    summary = run_stage4(output_dir=output_dir, model_client_factory=lambda: FakeResponsesClient(), resume=True)

    match_dir = output_dir.parent / "05_match"
    record = read_json(match_dir / "match_record.json")
    answer_lines = (output_dir / "DemoBook_答案_完整转录.md").read_text(encoding="utf-8").splitlines()
    reflection_line = answer_lines.index("## 题目反思") + 1
    first_answer = next(item for item in record["answer_units"] if item["order_index"] == 1)

    assert summary["exact_count"] == 3
    assert not any("题目反思" in item["raw_label"] for item in record["answer_units"])
    assert first_answer["source_range"]["end_line"] == reflection_line - 1


def test_stage4_tail_cut_candidate_requires_more_answer_context(tmp_path: Path) -> None:
    output_dir = _build_stage3_dir(
        tmp_path,
        question_md=_demo_question_markdown(),
        answer_md=_demo_answer_markdown(long_first_answer=True),
        figure_assets=_demo_figure_assets(),
    )

    summary = run_stage4(output_dir=output_dir, model_client_factory=lambda: TailCutThenNormalClient(), resume=True)

    steps = read_jsonl(output_dir.parent / "05_match" / "match_steps.jsonl")
    first_answer_step = next(step for step in steps if step["kind"] == "answer_locate")

    assert summary["exact_count"] == 3
    assert first_answer_step["decision"] == "need_more_answer_context"
    assert first_answer_step["action"] == "expand_answer_window"


def test_stage4_answer_locate_exhaustion_recovers_instead_of_pausing(tmp_path: Path) -> None:
    output_dir = _build_stage3_dir(
        tmp_path,
        question_md=_demo_question_markdown(),
        answer_md=_demo_answer_markdown_with_reflection_block(reflection_lines=260),
        figure_assets=_demo_figure_assets(),
    )

    summary = run_stage4(output_dir=output_dir, model_client_factory=lambda: FakeResponsesClient(), resume=True)

    match_dir = output_dir.parent / "05_match"
    record = read_json(match_dir / "match_record.json")
    steps = read_jsonl(match_dir / "match_steps.jsonl")

    assert summary["status"] == "completed_with_warning"
    assert summary["exact_count"] == 3
    assert record["status"] == "completed_with_warning"
    assert record["last_error_message"] == ""
    assert any(step["action"] == "recover_after_answer_locate_failure" for step in steps)
    assert not any(step["action"] == "pause_for_resume" for step in steps)


def test_stage4_question_match_runtime_error_skips_active_answer(tmp_path: Path) -> None:
    output_dir = _build_stage3_dir(
        tmp_path,
        question_md=_demo_question_markdown(),
        answer_md=_demo_answer_markdown(),
        figure_assets=_demo_figure_assets(),
    )

    summary = run_stage4(output_dir=output_dir, model_client_factory=lambda: QuestionMatchCrashClient(), resume=True)

    match_dir = output_dir.parent / "05_match"
    record = read_json(match_dir / "match_record.json")
    steps = read_jsonl(match_dir / "match_steps.jsonl")

    assert summary["status"] == "completed_with_warning"
    assert summary["exact_count"] == 2
    assert any(item["decision"] == "runtime_error_skipped" for item in record["unresolved"])
    assert any(step["action"] == "skip_active_answer_on_runtime_error" for step in steps)
    assert not any(step["action"] == "pause_for_resume" for step in steps)


def test_stage4_completed_with_warning_still_feeds_stage5(tmp_path: Path) -> None:
    output_dir = _build_stage3_dir(
        tmp_path,
        question_md=_demo_question_markdown(),
        answer_md=_demo_answer_markdown_with_reflection_block(reflection_lines=260),
        figure_assets=_demo_figure_assets(),
    )
    _materialize_demo_figure_files(output_dir)

    stage4_summary = run_stage4(output_dir=output_dir, model_client_factory=lambda: FakeResponsesClient(), resume=True)
    stage5_summary = run_stage5(output_dir=output_dir)

    assert stage4_summary["status"] == "completed_with_warning"
    assert stage5_summary["status"] == "completed"
    assert stage5_summary["pair_count"] == stage4_summary["exact_count"]


def test_stage4_no_match_yet_only_moves_question_cursor(tmp_path: Path) -> None:
    output_dir = _build_stage3_dir(
        tmp_path,
        question_md=_demo_question_markdown(filler_lines=100),
        answer_md=_demo_answer_markdown(),
        figure_assets=_demo_figure_assets(),
    )

    run_stage4(output_dir=output_dir, model_client_factory=lambda: NoMatchThenExactClient(), resume=True)

    steps = read_jsonl(output_dir.parent / "05_match" / "match_steps.jsonl")
    first_scan_step = steps[0]
    first_question_step = next(step for step in steps if step["kind"] == "question_match")

    assert first_scan_step["kind"] == "question_start_scan"
    assert first_scan_step["located_start_line"] == 106
    assert first_question_step["decision"] == "no_match_yet"
    assert first_question_step["action"] == "advance_question_cursor"
    assert first_question_step["question_window"]["start_line"] == 106
    assert first_question_step["question_cursor"] == 119


def test_stage4_need_more_answer_context_expands_answer_window(tmp_path: Path) -> None:
    output_dir = _build_stage3_dir(
        tmp_path,
        question_md=_demo_question_markdown(),
        answer_md=_demo_answer_markdown(long_first_answer=True),
        figure_assets=_demo_figure_assets(),
    )

    run_stage4(output_dir=output_dir, model_client_factory=lambda: FakeResponsesClient(), resume=True)

    steps = read_jsonl(output_dir.parent / "05_match" / "match_steps.jsonl")
    first_step = next(step for step in steps if step["kind"] == "answer_locate")

    assert first_step["kind"] == "answer_locate"
    assert first_step["decision"] == "need_more_answer_context"
    assert first_step["action"] == "expand_answer_window"
    assert first_step["answer_cursor"] == 1
    assert first_step["answer_window_expands"] == 1


def test_stage4_rejects_out_of_window_exact_without_jumping_cursor(tmp_path: Path) -> None:
    output_dir = _build_stage3_dir(
        tmp_path,
        question_md=_demo_question_markdown(),
        answer_md=_demo_answer_markdown(),
        figure_assets=_demo_figure_assets(),
    )

    summary = run_stage4(
        output_dir=output_dir,
        model_client_factory=lambda: OutOfWindowExactThenRetryClient(),
        resume=True,
    )

    match_dir = output_dir.parent / "05_match"
    record = read_json(match_dir / "match_record.json")
    steps = read_jsonl(match_dir / "match_steps.jsonl")

    first_question_step = next(step for step in steps if step["kind"] == "question_match")

    assert summary["exact_count"] == 3
    assert first_question_step["decision"] == "need_more_question_context"
    assert first_question_step["action"] == "expand_question_window"
    assert first_question_step["question_cursor"] == first_question_step["question_window"]["start_line"]
    assert any("outside current question window" in warning for warning in record["warnings"])


def test_stage4_compensation_recovers_pending_after_later_exact_anchor(tmp_path: Path) -> None:
    output_dir = _build_stage3_dir(
        tmp_path,
        question_md=_demo_question_markdown(),
        answer_md=_demo_answer_markdown(),
        figure_assets=_demo_figure_assets(),
    )

    summary = run_stage4(
        output_dir=output_dir,
        model_client_factory=lambda: OvershotUntilCompensationClient("2"),
        resume=True,
    )

    match_dir = output_dir.parent / "05_match"
    record = read_json(match_dir / "match_record.json")
    matched_pairs = read_json(match_dir / "matched_pairs.json")
    steps = read_jsonl(match_dir / "match_steps.jsonl")

    assert summary["exact_count"] == 3
    assert len(matched_pairs) == 3
    assert record["pending"] == []
    assert any(
        step["kind"] == "pending_compensation" and step["decision"] == "accept_exact"
        for step in steps
    )


def test_stage4_restores_question_cursor_when_answer_numbering_restarts(tmp_path: Path) -> None:
    output_dir = _build_stage3_dir(
        tmp_path,
        question_md=_lane_restart_question_markdown(),
        answer_md=_lane_restart_answer_markdown(),
    )

    summary = run_stage4(output_dir=output_dir, model_client_factory=lambda: FakeResponsesClient(), resume=True)

    match_dir = output_dir.parent / "05_match"
    record = read_json(match_dir / "match_record.json")
    steps = read_jsonl(match_dir / "match_steps.jsonl")

    exact_matches = sorted(
        [item for item in record["matches"] if item["status"] == "exact"],
        key=lambda item: item["order_index"],
    )
    answer_units = sorted(record["answer_units"], key=lambda item: item["order_index"])

    assert summary["status"] == "completed"
    assert summary["exact_count"] == 3
    assert [item["answer"]["raw_label"] for item in exact_matches] == ["5.A", "6.B", "1.C"]
    assert [item["question_lane_key"] for item in answer_units] == ["lane_0001", "lane_0001", "lane_0002"]
    assert exact_matches[0]["question_source_range"]["start_line"] > 700
    assert exact_matches[1]["question_source_range"]["start_line"] > exact_matches[0]["question_source_range"]["start_line"]
    assert exact_matches[2]["question_source_range"]["start_line"] < 10
    assert any(
        step["kind"] == "question_match" and step["action"] == "accept_exact_via_label_rescue"
        for step in steps
    )


def test_stage4_pending_compensation_recovers_with_label_rescue_after_lane_switch(tmp_path: Path) -> None:
    output_dir = _build_stage3_dir(
        tmp_path,
        question_md=_lane_restart_question_markdown(),
        answer_md=_lane_restart_answer_markdown(),
    )

    summary = run_stage4(
        output_dir=output_dir,
        model_client_factory=lambda: OvershotUntilCompensationClient("6.B"),
        resume=True,
    )

    match_dir = output_dir.parent / "05_match"
    record = read_json(match_dir / "match_record.json")
    steps = read_jsonl(match_dir / "match_steps.jsonl")

    assert summary["exact_count"] == 3
    assert record["pending"] == []
    assert any(
        step["kind"] == "pending_compensation"
        and step["action"] in {"compensation_accept_exact", "compensation_accept_exact_via_label_rescue"}
        and step.get("question_lane_key") == "lane_0001"
        for step in steps
    )


@pytest.mark.parametrize("decision", ["accept_probable", "ambiguous", "overshot_suspected"])
def test_stage4_soft_statuses_do_not_enter_matched_pairs(tmp_path: Path, decision: str) -> None:
    output_dir = _build_stage3_dir(
        tmp_path,
        question_md=_demo_question_markdown(),
        answer_md=_demo_answer_markdown(),
        figure_assets=_demo_figure_assets(),
    )

    run_stage4(output_dir=output_dir, model_client_factory=lambda: SoftDecisionClient(decision), resume=True)

    match_dir = output_dir.parent / "05_match"
    matched_pairs = read_json(match_dir / "matched_pairs.json")
    record = read_json(match_dir / "match_record.json")

    assert matched_pairs == []
    if decision == "accept_probable":
        assert any(item["status"] == "probable" for item in record["matches"])
    elif decision == "overshot_suspected":
        assert record["pending"] == []
        assert len(record["unresolved"]) == 3
    else:
        assert len(record["unresolved"]) == 3


def test_stage4_resume_does_not_duplicate_exact_pairs(tmp_path: Path, monkeypatch) -> None:
    output_dir = _build_stage3_dir(
        tmp_path,
        question_md=_demo_question_markdown(),
        answer_md=_demo_answer_markdown(),
        figure_assets=_demo_figure_assets(),
    )

    _install_persist_crash_after_first_exact(monkeypatch)
    with pytest.raises(RuntimeError):
        run_stage4(output_dir=output_dir, model_client_factory=lambda: FakeResponsesClient(), resume=True)

    match_dir = output_dir.parent / "05_match"
    paused_record = read_json(match_dir / "match_record.json")
    paused_steps = read_jsonl(match_dir / "match_steps.jsonl")

    assert paused_record["status"] == "paused_for_resume"
    assert paused_record["last_error_message"] == "forced persist crash after first exact"
    assert any(
        step["kind"] == "runtime_error" and step["action"] == "pause_for_resume"
        for step in paused_steps
    )

    summary = run_stage4(output_dir=output_dir, model_client_factory=lambda: FakeResponsesClient(), resume=True)

    final_record = read_json(match_dir / "match_record.json")
    matched_pairs = read_json(match_dir / "matched_pairs.json")
    final_steps = read_jsonl(match_dir / "match_steps.jsonl")
    pair_ids = [item["pair_id"] for item in matched_pairs]

    assert summary["status"] == "completed"
    assert summary["resume_count"] == 1
    assert summary["last_error_message"] == ""
    assert final_record["status"] == "completed"
    assert final_record["resume_count"] == 1
    assert final_record["last_error_message"] == ""
    assert any(step["kind"] == "resume_recovery" for step in final_steps)
    assert len(matched_pairs) == 3
    assert len(pair_ids) == len(set(pair_ids))
    assert pair_ids.count("pair_000001") == 1


def test_stage4_completed_resume_returns_output_paths(tmp_path: Path) -> None:
    output_dir = _build_stage3_dir(
        tmp_path,
        question_md=_demo_question_markdown(),
        answer_md=_demo_answer_markdown(),
        figure_assets=_demo_figure_assets(),
    )

    first = run_stage4(output_dir=output_dir, model_client_factory=lambda: FakeResponsesClient(), resume=True)
    second = run_stage4(output_dir=output_dir, model_client_factory=lambda: FakeResponsesClient(), resume=True)

    assert first["status"] == "completed"
    assert second["status"] == "completed"
    assert second["record_path"]
    assert second["matched_pairs_path"]
    assert second["matched_preview_path"]


def test_stage4_client_init_failure_persists_pause_for_resume(tmp_path: Path) -> None:
    output_dir = _build_stage3_dir(
        tmp_path,
        question_md=_demo_question_markdown(),
        answer_md=_demo_answer_markdown(),
        figure_assets=_demo_figure_assets(),
    )

    def _raise_factory_error():
        raise RuntimeError("forced client init failure")

    with pytest.raises(RuntimeError):
        run_stage4(output_dir=output_dir, model_client_factory=_raise_factory_error, resume=True)

    match_dir = output_dir.parent / "05_match"
    record = read_json(match_dir / "match_record.json")
    steps = read_jsonl(match_dir / "match_steps.jsonl")

    assert record["status"] == "paused_for_resume"
    assert record["last_error_message"] == "forced client init failure"
    assert steps[-1]["kind"] == "runtime_error"
    assert steps[-1]["action"] == "pause_for_resume"


def test_stage4_question_start_scan_skips_preface(tmp_path: Path) -> None:
    output_dir = _build_stage3_dir(
        tmp_path,
        question_md=_demo_question_markdown(filler_lines=100),
        answer_md=_demo_answer_markdown(),
        figure_assets=_demo_figure_assets(),
    )

    run_stage4(output_dir=output_dir, model_client_factory=lambda: FakeResponsesClient(), resume=True)

    steps = read_jsonl(output_dir.parent / "05_match" / "match_steps.jsonl")
    first_step = steps[0]

    assert first_step["kind"] == "question_start_scan"
    assert first_step["decision"] == "found_start"
    assert first_step["action"] == "set_initial_question_cursor"
    assert first_step["located_start_line"] == 106
    assert first_step["question_cursor"] == 106


def test_stage4_running_stage3_uses_snapshot(tmp_path: Path) -> None:
    output_dir = _build_stage3_dir(
        tmp_path,
        question_md=_demo_question_markdown(),
        answer_md=_demo_answer_markdown(),
        figure_assets=_demo_figure_assets(),
        overall_status="running",
    )

    summary = run_stage4(output_dir=output_dir, model_client_factory=lambda: FakeResponsesClient(), resume=True)

    match_dir = output_dir.parent / "05_match"
    manifest = read_json(match_dir / "source_snapshot_manifest.json")
    question_snapshot = (match_dir / "source_snapshot" / f"DemoBook_{QUESTION_MARKDOWN_SUFFIX}").read_text(encoding="utf-8")

    assert summary["exact_count"] == 3
    assert manifest["stage3_overall_status_at_snapshot"] == "running"
    assert "**1**" in question_snapshot


def test_stage4_can_stop_after_question_start_scan(tmp_path: Path) -> None:
    output_dir = _build_stage3_dir(
        tmp_path,
        question_md=_demo_question_markdown(),
        answer_md=_demo_answer_markdown(),
        figure_assets=_demo_figure_assets(),
    )
    stop_checks = {"count": 0}

    def should_stop() -> bool:
        stop_checks["count"] += 1
        return stop_checks["count"] >= 3

    summary = run_stage4(
        output_dir=output_dir,
        model_client_factory=lambda: FakeResponsesClient(),
        resume=True,
        should_stop=should_stop,
    )

    match_dir = output_dir.parent / "05_match"
    match_record = read_json(match_dir / "match_record.json")
    match_checkpoint = read_json(match_dir / "match_checkpoint.json")

    assert summary["status"] == "stopped"
    assert match_record["status"] == "stopped"
    assert match_checkpoint["finished"] is False
    assert summary["exact_count"] == 0


def test_stage4_resume_uses_frozen_snapshot_when_stage3_source_grows(tmp_path: Path, monkeypatch) -> None:
    output_dir = _build_stage3_dir(
        tmp_path,
        question_md=_demo_question_markdown(),
        answer_md=_demo_answer_markdown(),
        figure_assets=_demo_figure_assets(),
        overall_status="running",
    )

    _install_persist_crash_after_first_exact(monkeypatch)
    with pytest.raises(RuntimeError):
        run_stage4(output_dir=output_dir, model_client_factory=lambda: FakeResponsesClient(), resume=True)

    question_path = output_dir / f"DemoBook_{QUESTION_MARKDOWN_SUFFIX}"
    answer_path = output_dir / f"DemoBook_{ANSWER_MARKDOWN_SUFFIX}"
    question_path.write_text(question_path.read_text(encoding="utf-8") + "\n**4**\n\nnew delta question\n", encoding="utf-8")
    answer_path.write_text(answer_path.read_text(encoding="utf-8") + "\n**4 D**\n\nnew delta answer\n", encoding="utf-8")

    run_stage4(output_dir=output_dir, model_client_factory=lambda: FakeResponsesClient(), resume=True)

    match_dir = output_dir.parent / "05_match"
    matched_pairs = read_json(match_dir / "matched_pairs.json")
    question_snapshot = (match_dir / "source_snapshot" / f"DemoBook_{QUESTION_MARKDOWN_SUFFIX}").read_text(encoding="utf-8")
    answer_snapshot = (match_dir / "source_snapshot" / f"DemoBook_{ANSWER_MARKDOWN_SUFFIX}").read_text(encoding="utf-8")

    assert len(matched_pairs) == 3
    assert "new delta question" not in question_snapshot
    assert "new delta answer" not in answer_snapshot
