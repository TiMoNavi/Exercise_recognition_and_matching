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
from stage4.service import run_stage4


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
        assert len(record["pending"]) == 3
    else:
        assert len(record["unresolved"]) == 3


def test_stage4_resume_does_not_duplicate_exact_pairs(tmp_path: Path) -> None:
    output_dir = _build_stage3_dir(
        tmp_path,
        question_md=_demo_question_markdown(),
        answer_md=_demo_answer_markdown(),
        figure_assets=_demo_figure_assets(),
    )

    with pytest.raises(RuntimeError):
        run_stage4(output_dir=output_dir, model_client_factory=lambda: CrashAfterFirstExactClient(), resume=True)

    match_dir = output_dir.parent / "05_match"
    paused_record = read_json(match_dir / "match_record.json")
    paused_steps = read_jsonl(match_dir / "match_steps.jsonl")

    assert paused_record["status"] == "paused_for_resume"
    assert paused_record["last_error_message"] == "forced stage4 crash after first exact"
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


def test_stage4_resume_uses_frozen_snapshot_when_stage3_source_grows(tmp_path: Path) -> None:
    output_dir = _build_stage3_dir(
        tmp_path,
        question_md=_demo_question_markdown(),
        answer_md=_demo_answer_markdown(),
        figure_assets=_demo_figure_assets(),
        overall_status="running",
    )

    with pytest.raises(RuntimeError):
        run_stage4(output_dir=output_dir, model_client_factory=lambda: CrashAfterFirstExactClient(), resume=True)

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
