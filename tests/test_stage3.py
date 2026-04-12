from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

CODE_ROOT = Path(__file__).resolve().parents[1] / "code"
if str(CODE_ROOT) not in sys.path:
    sys.path.insert(0, str(CODE_ROOT))

from GPT.client import FakeResponsesClient
from stage1.json_io import read_json, read_jsonl
from stage3.phase_30_transcribe_answer.service import _build_answer_previous_page_context
from stage3.service import process_explicit_inputs
from stage4.service import run_stage4
from stage5.service import run_stage5
from stage3.stop import Stage3StopRequested
from stage3.skeleton_parser import parse_skeleton_markdown

LECTURE_PART = "\u8bb2\u89e3\u90e8\u5206"
EXERCISE_PART = "\u7ec3\u4e60\u90e8\u5206"
QUESTION_TRANSCRIPTION_TASK = "stage3_transcribe_question_page_body"
QUESTION_STRUCTURE_TASK = "stage3_review_question_page_structure"
ANSWER_TRANSCRIPTION_TASK = "stage3_transcribe_answer_window"
ANSWER_TEXT_TRANSCRIPTION_TASK = "stage3_transcribe_answer_page_body"
ANSWER_WINDOW_REVIEW_TASK = "stage3_review_answer_window"


def _make_png(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    image = Image.new("RGB", (800, 1200), color="white")
    draw = ImageDraw.Draw(image)
    draw.text((48, 48), text, fill="black")
    image.save(path)


def _write_skeleton(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "\n".join(
            [
                "# DemoBook",
                "",
                "## Chapter One",
                "",
                f'<!-- {{"outline_id": "outline_0001", "active_ref": {{"{EXERCISE_PART}": 1}}}} -->',
                "",
                "### Section One",
                "",
                (
                    f'<!-- {{"outline_id": "outline_0002", '
                    f'"refs": {{"{LECTURE_PART}": 3, "{EXERCISE_PART}": 5}}}} -->'
                ),
                "",
                "## Chapter Two",
                "",
                f'<!-- {{"outline_id": "outline_0003", "active_ref": {{"{EXERCISE_PART}": 7}}}} -->',
                "",
                "### Section Two",
                "",
                (
                    f'<!-- {{"outline_id": "outline_0004", '
                    f'"refs": {{"{LECTURE_PART}": 9, "{EXERCISE_PART}": 11}}}} -->'
                ),
                "",
            ]
        )
        + "\n",
        encoding="utf-8",
    )


def _write_skeleton_without_refs(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "\n".join(
            [
                "# DemoBook",
                "",
                "## Chapter One",
                "",
                '<!-- {"outline_id": "outline_0001"} -->',
                "",
                "### Section One",
                "",
                '<!-- {"outline_id": "outline_0002"} -->',
                "",
            ]
        )
        + "\n",
        encoding="utf-8",
    )


def _write_three_level_skeleton(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "\n".join(
            [
                "# DemoBook",
                "",
                "## Chapter One",
                "",
                '<!-- {"outline_id": "outline_0001"} -->',
                "",
                "### Section One",
                "",
                '<!-- {"outline_id": "outline_0002"} -->',
                "",
                "#### Topic One",
                "",
                '<!-- {"outline_id": "outline_0003"} -->',
                "",
                "## Chapter Two",
                "",
                '<!-- {"outline_id": "outline_0004"} -->',
                "",
            ]
        )
        + "\n",
        encoding="utf-8",
    )


def _write_physics_like_skeleton(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "\n".join(
            [
                "# 教材完全解读高中物理人教版必修2",
                "",
                "## 考前必记",
                "",
                '<!-- {"outline_id": "outline_0001", "refs": {"讲解部分": 1}} -->',
                "",
                "## 物理核心素养",
                "",
                '<!-- {"outline_id": "outline_0002", "refs": {"讲解部分": 3}} -->',
                "",
                "## 第五章 抛体运动",
                "",
                '<!-- {"outline_id": "outline_0003", "active_ref": {"练习部分": 8}} -->',
                "",
                "### 第1节 曲线运动",
                "",
                '<!-- {"outline_id": "outline_0004", "refs": {"讲解部分": 5, "练习部分": 8}} -->',
                "",
                "### 第2节 运动的合成与分解",
                "",
                '<!-- {"outline_id": "outline_0005", "refs": {"讲解部分": 10, "练习部分": 14}} -->',
                "",
            ]
        )
        + "\n",
        encoding="utf-8",
    )


def _prepare_inputs(root: Path) -> tuple[Path, Path, Path]:
    question_dir = root / "input" / "DemoBook_question"
    answer_dir = root / "input" / "DemoBook_answer"
    skeleton_md = root / "input" / "DemoBook_skeleton.md"
    for page_no in range(1, 5):
        _make_png(question_dir / f"page_{page_no:04d}.png", f"question {page_no}")
    for page_no in range(101, 103):
        _make_png(answer_dir / f"page_{page_no:04d}.png", f"answer {page_no}")
    _write_skeleton(skeleton_md)
    return question_dir, answer_dir, skeleton_md


def _prepare_inputs_without_answers(root: Path) -> tuple[Path, Path, Path]:
    question_dir = root / "input" / "DemoBook_question"
    answer_dir = root / "input" / "DemoBook_answer"
    skeleton_md = root / "input" / "DemoBook_skeleton.md"
    for page_no in range(1, 5):
        _make_png(question_dir / f"page_{page_no:04d}.png", f"question {page_no}")
    answer_dir.mkdir(parents=True, exist_ok=True)
    _write_skeleton(skeleton_md)
    return question_dir, answer_dir, skeleton_md


class NoAdvanceQuestionClient(FakeResponsesClient):
    def __init__(self) -> None:
        self.question_transcription_prompts: list[str] = []
        self.question_structure_prompts: list[str] = []
        self.answer_prompts: list[str] = []

    def create_structured(self, **kwargs):  # type: ignore[override]
        if kwargs["task_name"] == QUESTION_TRANSCRIPTION_TASK:
            self.question_transcription_prompts.append(str(kwargs.get("prompt_text", "")))
            payload = super().create_structured(**kwargs)
            return payload
        if kwargs["task_name"] == QUESTION_STRUCTURE_TASK:
            self.question_structure_prompts.append(str(kwargs.get("prompt_text", "")))
            payload = super().create_structured(**kwargs)
            payload["advance_outline"] = False
            return payload
        if kwargs["task_name"] == ANSWER_TRANSCRIPTION_TASK:
            self.answer_prompts.append(str(kwargs.get("prompt_text", "")))
        return super().create_structured(**kwargs)


class SwitchOnSecondQuestionPageClient(FakeResponsesClient):
    def create_structured(self, **kwargs):  # type: ignore[override]
        if kwargs["task_name"] == QUESTION_STRUCTURE_TASK:
            payload = super().create_structured(**kwargs)
            page_name = str((kwargs.get("metadata", {}) or {}).get("current_page_name", ""))
            payload["advance_outline"] = page_name == "page_0002.png"
            return payload
        return super().create_structured(**kwargs)


class FailOnceQuestionClient(FakeResponsesClient):
    def __init__(self, *, fail_on_question_call: int) -> None:
        self.fail_on_question_call = fail_on_question_call
        self.question_calls = 0
        self.failed = False

    def create_structured(self, **kwargs):  # type: ignore[override]
        if kwargs["task_name"] == QUESTION_TRANSCRIPTION_TASK:
            self.question_calls += 1
            if self.question_calls == self.fail_on_question_call and not self.failed:
                self.failed = True
                raise RuntimeError("forced question phase failure")
        return super().create_structured(**kwargs)


class FailOnceAnswerClient(FakeResponsesClient):
    def __init__(self, *, fail_on_answer_call: int) -> None:
        self.fail_on_answer_call = fail_on_answer_call
        self.answer_calls = 0
        self.failed = False

    def create_structured(self, **kwargs):  # type: ignore[override]
        if kwargs["task_name"] == ANSWER_TRANSCRIPTION_TASK:
            self.answer_calls += 1
            if self.answer_calls == self.fail_on_answer_call and not self.failed:
                self.failed = True
                raise RuntimeError("forced answer phase failure")
        return super().create_structured(**kwargs)


def test_stage3_allows_empty_answer_dir_and_chain_continues(tmp_path: Path) -> None:
    question_dir, answer_dir, skeleton_md = _prepare_inputs_without_answers(tmp_path)

    summary = process_explicit_inputs(
        book_name="DemoBook",
        question_dir=question_dir,
        answer_dir=answer_dir,
        skeleton_md=skeleton_md,
        output_root=tmp_path / "workspace",
        model_client_factory=lambda: FakeResponsesClient(),
    )

    assert summary["status"] == "completed_with_warning"
    assert summary["answer_page_count"] == 0
    assert summary["answer_step_count"] == 0

    output_dir = Path(str(summary["output_dir"]))
    answer_md_path = Path(str(summary["answer_markdown_path"]))
    answer_md = answer_md_path.read_text(encoding="utf-8")
    assert answer_md == "# DemoBook 答案\n"

    record = read_json(output_dir / "stage3_record.json")
    assert record["overall_status"] == "completed_with_warning"
    assert any("No answer page images were found" in warning for warning in record["warnings"])

    stage4_summary = run_stage4(output_dir=output_dir, model_client_factory=lambda: FakeResponsesClient(), resume=True)
    assert stage4_summary["status"] == "completed"
    assert stage4_summary["exact_count"] == 0

    stage5_summary = run_stage5(output_dir=output_dir)
    assert stage5_summary["status"] == "completed"
    assert stage5_summary["pair_count"] == 0


class ObserveTwoPassAnswerClient(FakeResponsesClient):
    def __init__(self) -> None:
        self.answer_text_prompts: list[str] = []
        self.answer_review_prompts: list[str] = []
        self.answer_call_log: list[tuple[str, list[str]]] = []

    def create_structured(self, **kwargs):  # type: ignore[override]
        task_name = kwargs["task_name"]
        image_paths = [Path(path).name for path in kwargs.get("image_paths", []) or []]
        if task_name == ANSWER_TEXT_TRANSCRIPTION_TASK:
            self.answer_text_prompts.append(str(kwargs.get("prompt_text", "")))
            self.answer_call_log.append((task_name, image_paths))
        elif task_name == ANSWER_WINDOW_REVIEW_TASK:
            self.answer_review_prompts.append(str(kwargs.get("prompt_text", "")))
            self.answer_call_log.append((task_name, image_paths))
        return super().create_structured(**kwargs)


class FailOnceAnswerReviewClient(FakeResponsesClient):
    def __init__(self) -> None:
        self.failed = False

    def create_structured(self, **kwargs):  # type: ignore[override]
        if kwargs["task_name"] == ANSWER_WINDOW_REVIEW_TASK and not self.failed:
            self.failed = True
            raise RuntimeError("forced answer review failure")
        return super().create_structured(**kwargs)


class StopAfterFirstQuestionPageClient(FakeResponsesClient):
    def __init__(self, stop_flag: dict[str, bool]) -> None:
        self.stop_flag = stop_flag
        self.question_calls = 0

    def create_structured(self, **kwargs):  # type: ignore[override]
        payload = super().create_structured(**kwargs)
        if kwargs["task_name"] == QUESTION_TRANSCRIPTION_TASK:
            self.question_calls += 1
            if self.question_calls == 1:
                self.stop_flag["requested"] = True
        return payload


def test_parse_skeleton_markdown_extracts_outline_slots_and_start_pages(tmp_path: Path) -> None:
    skeleton_md = tmp_path / "DemoBook_skeleton.md"
    _write_skeleton(skeleton_md)

    parsed = parse_skeleton_markdown(skeleton_md, fallback_title="FallbackBook")

    assert parsed.document_title == "DemoBook"
    assert [slot.outline_id for slot in parsed.slots] == [
        "outline_0001",
        "outline_0002",
        "outline_0003",
        "outline_0004",
    ]
    assert [slot.start_page_no for slot in parsed.slots] == [1, 3, 7, 9]
    assert parsed.slots[1].refs[LECTURE_PART] == 3
    assert parsed.transcription_slots[0].outline_id == "outline_0002"
    assert parsed.transcription_slots[1].outline_id == "outline_0004"


def test_parse_skeleton_markdown_builds_tree_breadcrumbs_and_leaf_transcription_slots(tmp_path: Path) -> None:
    skeleton_md = tmp_path / "DemoBook_skeleton.md"
    _write_three_level_skeleton(skeleton_md)

    parsed = parse_skeleton_markdown(skeleton_md, fallback_title="FallbackBook")

    assert [slot.outline_id for slot in parsed.slots] == [
        "outline_0001",
        "outline_0002",
        "outline_0003",
        "outline_0004",
    ]
    assert parsed.slots[0].has_children is True
    assert parsed.slots[1].has_children is True
    assert parsed.slots[2].has_children is False
    assert parsed.slots[2].parent_outline_id == "outline_0002"
    assert parsed.slots[2].breadcrumb_titles == ["Chapter One", "Section One", "Topic One"]
    assert parsed.slots[2].breadcrumb_text == "Chapter One / Section One / Topic One"
    assert parsed.slots[2].breadcrumb_heading_lines == [
        "## Chapter One",
        "### Section One",
        "#### Topic One",
    ]
    assert [slot.outline_id for slot in parsed.transcription_slots] == ["outline_0003", "outline_0004"]


def test_parse_skeleton_markdown_skips_parent_chapter_when_child_sections_exist(tmp_path: Path) -> None:
    skeleton_md = tmp_path / "PhysicsBook_skeleton.md"
    _write_physics_like_skeleton(skeleton_md)

    parsed = parse_skeleton_markdown(skeleton_md, fallback_title="FallbackBook")

    assert [slot.outline_id for slot in parsed.transcription_slots] == [
        "outline_0001",
        "outline_0002",
        "outline_0004",
        "outline_0005",
    ]
    assert parsed.slots[2].has_children is True
    assert parsed.slots[2].breadcrumb_text == "第五章 抛体运动"
    assert parsed.slots[3].breadcrumb_text == "第五章 抛体运动 / 第1节 曲线运动"
    assert parsed.slots[4].breadcrumb_text == "第五章 抛体运动 / 第2节 运动的合成与分解"


def test_parse_skeleton_markdown_allows_slots_without_refs(tmp_path: Path) -> None:
    skeleton_md = tmp_path / "DemoBook_skeleton.md"
    _write_skeleton_without_refs(skeleton_md)

    parsed = parse_skeleton_markdown(skeleton_md, fallback_title="FallbackBook")

    assert [slot.outline_id for slot in parsed.slots] == ["outline_0001", "outline_0002"]
    assert [slot.start_page_no for slot in parsed.slots] == [None, None]


def test_stage3_processes_explicit_inputs_and_keeps_outline_switch_local(tmp_path: Path) -> None:
    question_dir, answer_dir, skeleton_md = _prepare_inputs(tmp_path)
    output_root = tmp_path / "workspace_test2"
    client = NoAdvanceQuestionClient()

    summary = process_explicit_inputs(
        book_name="DemoBook",
        question_dir=question_dir,
        answer_dir=answer_dir,
        skeleton_md=skeleton_md,
        output_root=output_root,
        resume=False,
        max_question_pages=4,
        max_answer_pages=2,
        answer_two_pass_mode=False,
        model_client_factory=lambda: client,
    )

    output_dir = output_root / "DemoBook" / "03_transcription"
    question_steps = read_jsonl(output_dir / "question_steps.jsonl")
    answer_steps = read_jsonl(output_dir / "answer_steps.jsonl")
    record = read_json(output_dir / "stage3_record.json")
    perf_steps = read_jsonl(output_dir / "performance" / "page_steps.jsonl")
    perf_requests = read_jsonl(output_dir / "performance" / "model_requests.jsonl")
    perf_summary = read_json(output_dir / "performance" / "summary.json")

    assert summary["output_dir"] == str(output_dir)
    assert output_dir.exists()
    assert not str(output_dir).startswith(str(question_dir))
    assert [row["page_index"] for row in question_steps] == [0, 1, 2, 3]
    assert [row["active_outline_id"] for row in question_steps] == ["outline_0002"] * 4
    assert [row["assigned_outline_id"] for row in question_steps] == ["outline_0002"] * 4
    assert [row["active_outline_path"] for row in question_steps] == ["Chapter One / Section One"] * 4
    assert [row["next_outline_path"] for row in question_steps] == ["Chapter Two / Section Two"] * 4
    assert question_steps[0]["previous_page_name"] is None
    assert question_steps[0]["previous_page_markdown_chars"] == 0
    assert question_steps[1]["previous_page_name"] == "page_0001.png"
    assert question_steps[1]["previous_page_outline_path"] == "Chapter One / Section One"
    assert question_steps[1]["previous_page_markdown_chars"] > 0
    assert all("supplementary book titled 'DemoBook'" in row["book_summary"] for row in question_steps)
    assert question_steps[0]["recent_topic_summary"] == "Recently focused on: Chapter One / Section One"
    assert [row["page_no"] for row in answer_steps] == [101, 102]
    assert answer_steps[0]["previous_page_name"] is None
    assert answer_steps[1]["previous_page_name"] == "page_0101.png"
    assert answer_steps[1]["previous_page_markdown_chars"] > 0
    assert all("supplementary book titled 'DemoBook'" in row["book_summary"] for row in answer_steps)
    assert answer_steps[0]["recent_flow_summary"] == "Starting sequential answer transcription."
    assert answer_steps[1]["recent_flow_summary"] == "Recently transcribed answer pages: page_0101.png"
    assert record["overall_status"] in {"completed", "completed_with_warning"}
    assert len(perf_steps) == 6
    assert len(perf_requests) == 10
    assert perf_summary["page_step_completed_count"] == 6
    assert perf_summary["throughput"]["avg_page_seconds"] >= 0.0
    assert perf_summary["model_request_breakdown"]["avg_request_seconds"] >= 0.0
    assert perf_summary["text_context"]["avg_previous_page_markdown_chars"] > 0.0
    assert perf_summary["failure_analysis"]["model_requests"]["task_names"] == {}
    question_perf = [row for row in perf_steps if row["doc_kind"] == "question"]
    answer_perf = [row for row in perf_steps if row["doc_kind"] == "answer"]
    assert [row["window_image_count"] for row in question_perf] == [2, 2, 2, 1]
    assert [row["window_image_count"] for row in answer_perf] == [2, 1]
    assert question_perf[0]["previous_page_markdown_chars"] == 0
    assert question_perf[1]["previous_page_markdown_chars"] > 0
    assert answer_perf[1]["previous_page_markdown_chars"] > 0
    assert Path(str(summary["question_markdown_path"])).exists()
    assert Path(str(summary["answer_markdown_path"])).exists()
    assert Path(str(summary["figure_assets_path"])).exists()
    assert (output_dir / "DemoBook_skeleton.md").exists()
    assert all(row["question_subrequest_count"] == 2 for row in question_perf)
    assert all(len(row["question_subrequests"]) == 2 for row in question_perf)

    question_md = Path(str(summary["question_markdown_path"])).read_text(encoding="utf-8")
    assert "## Chapter One" in question_md
    assert "### Section One" in question_md
    assert "- synthetic question transcript for page_0003.png under outline_0002" in question_md
    assert question_md.index("### Section One") < question_md.index("- synthetic question transcript for page_0001.png under outline_0002")
    assert client.question_transcription_prompts
    assert client.question_structure_prompts
    assert "Book summary:" in client.question_transcription_prompts[0]
    assert "Recent topic summary:" in client.question_transcription_prompts[0]
    assert "Previous page transcript:" in client.question_transcription_prompts[0]
    assert "Attached images for this step:" in client.question_transcription_prompts[0]
    assert "Preserve formulas with LaTeX" in client.question_transcription_prompts[0]
    assert "Active outline path:" in client.question_transcription_prompts[0]
    assert "## Chapter One" in client.question_transcription_prompts[0]
    assert "### Section One" in client.question_transcription_prompts[0]
    assert "Do not decide outline switching here." in client.question_transcription_prompts[0]
    assert "page_0001.png" in client.question_transcription_prompts[1]
    assert "page_0001.png under Chapter One / Section One" in client.question_transcription_prompts[1]
    assert "Current page markdown_increment:" in client.question_structure_prompts[0]
    assert "Next outline path:" in client.question_structure_prompts[0]
    assert "## Chapter Two" in client.question_structure_prompts[0]
    assert "### Section Two" in client.question_structure_prompts[0]
    assert "Do not rewrite or expand the supplied markdown_increment." in client.question_structure_prompts[0]
    assert client.answer_prompts
    assert "Book summary:" in client.answer_prompts[0]
    assert "Recent answer flow summary:" in client.answer_prompts[0]
    assert "Previous page continuity context:" in client.answer_prompts[0]
    assert "Attached images for this step:" in client.answer_prompts[0]
    assert "Preserve formulas with LaTeX" in client.answer_prompts[0]
    assert "page_0101.png" in client.answer_prompts[1]


def test_stage3_answer_two_pass_mode_sends_split_requests_and_keeps_outputs_compatible(tmp_path: Path) -> None:
    question_dir, answer_dir, skeleton_md = _prepare_inputs(tmp_path)
    output_root = tmp_path / "workspace_test2"
    client = ObserveTwoPassAnswerClient()

    summary = process_explicit_inputs(
        book_name="DemoBook",
        question_dir=question_dir,
        answer_dir=answer_dir,
        skeleton_md=skeleton_md,
        output_root=output_root,
        resume=False,
        max_question_pages=4,
        max_answer_pages=2,
        answer_two_pass_mode=True,
        model_client_factory=lambda: client,
    )

    output_dir = output_root / "DemoBook" / "03_transcription"
    answer_steps = read_jsonl(output_dir / "answer_steps.jsonl")
    answer_perf = [row for row in read_jsonl(output_dir / "performance" / "answer" / "page_steps.jsonl") if row["status"] == "completed"]

    assert summary["status"] in {"completed", "completed_with_warning"}
    assert [row["page_name"] for row in answer_steps] == ["page_0101.png", "page_0102.png"]
    assert [task_name for task_name, _ in client.answer_call_log] == [
        ANSWER_TEXT_TRANSCRIPTION_TASK,
        ANSWER_WINDOW_REVIEW_TASK,
        ANSWER_TEXT_TRANSCRIPTION_TASK,
        ANSWER_WINDOW_REVIEW_TASK,
    ]
    assert client.answer_call_log[0][1] == ["page_0101.png"]
    assert client.answer_call_log[1][1] == ["page_0101.png", "page_0102.png"]
    assert client.answer_call_log[2][1] == ["page_0102.png"]
    assert client.answer_call_log[3][1] == ["page_0102.png"]
    assert "Do not emit figure anchors in this step." in client.answer_text_prompts[0]
    assert "Do not rewrite, expand, or paraphrase the supplied markdown_increment." in client.answer_review_prompts[0]
    assert "Current page markdown_increment:" in client.answer_review_prompts[0]
    assert all(row["answer_subrequest_count"] == 2 for row in answer_perf)
    assert all(len(row["answer_subrequests"]) == 2 for row in answer_perf)
    assert answer_perf[0]["request_image_count_sum"] == 3
    assert answer_perf[1]["request_image_count_sum"] == 2
    answer_md = Path(str(summary["answer_markdown_path"])).read_text(encoding="utf-8")
    assert "- synthetic answer transcript for page_0101.png" in answer_md
    assert "- synthetic answer transcript for page_0102.png" in answer_md


def test_stage3_defaults_answer_two_pass_mode_to_true(tmp_path: Path) -> None:
    question_dir, answer_dir, skeleton_md = _prepare_inputs(tmp_path)
    output_root = tmp_path / "workspace_test2"
    client = ObserveTwoPassAnswerClient()

    summary = process_explicit_inputs(
        book_name="DemoBook",
        question_dir=question_dir,
        answer_dir=answer_dir,
        skeleton_md=skeleton_md,
        output_root=output_root,
        resume=False,
        max_question_pages=4,
        max_answer_pages=2,
        model_client_factory=lambda: client,
    )

    assert summary["status"] in {"completed", "completed_with_warning"}
    assert [task_name for task_name, _ in client.answer_call_log] == [
        ANSWER_TEXT_TRANSCRIPTION_TASK,
        ANSWER_WINDOW_REVIEW_TASK,
        ANSWER_TEXT_TRANSCRIPTION_TASK,
        ANSWER_WINDOW_REVIEW_TASK,
    ]


def test_stage3_answer_previous_page_context_prefers_carryover_tail_over_full_transcript() -> None:
    context = _build_answer_previous_page_context(
        previous_page_name="page_0101.png",
        previous_page_markdown="A" * 2000,
        carryover_tail="tail snippet",
    )

    assert "carryover tail" in context
    assert "A" * 200 not in context


def test_stage3_answer_previous_page_context_falls_back_to_tail_excerpt_when_carryover_missing() -> None:
    previous_page_markdown = "prefix-" + ("B" * 600)

    context = _build_answer_previous_page_context(
        previous_page_name="page_0101.png",
        previous_page_markdown=previous_page_markdown,
        carryover_tail="",
    )

    assert context.startswith("(tail excerpt)")
    assert context.endswith("B" * 400)


def test_stage3_switches_outline_only_when_model_requests_it(tmp_path: Path) -> None:
    question_dir, answer_dir, skeleton_md = _prepare_inputs(tmp_path)
    output_root = tmp_path / "workspace_test2"

    process_explicit_inputs(
        book_name="DemoBook",
        question_dir=question_dir,
        answer_dir=answer_dir,
        skeleton_md=skeleton_md,
        output_root=output_root,
        resume=False,
        max_question_pages=4,
        max_answer_pages=2,
        model_client_factory=lambda: SwitchOnSecondQuestionPageClient(),
    )

    output_dir = output_root / "DemoBook" / "03_transcription"
    question_steps = read_jsonl(output_dir / "question_steps.jsonl")
    question_checkpoint = read_json(output_dir / "question_checkpoint.json")
    assert [row["active_outline_id"] for row in question_steps] == [
        "outline_0002",
        "outline_0002",
        "outline_0004",
        "outline_0004",
    ]
    assert [row["assigned_outline_id"] for row in question_steps] == [
        "outline_0002",
        "outline_0004",
        "outline_0004",
        "outline_0004",
    ]
    assert [row["assigned_outline_path"] for row in question_steps] == [
        "Chapter One / Section One",
        "Chapter Two / Section Two",
        "Chapter Two / Section Two",
        "Chapter Two / Section Two",
    ]
    assert question_checkpoint["recent_outline_titles"] == [
        "Chapter One / Section One",
        "Chapter Two / Section Two",
    ]


def test_stage3_resume_uses_checkpoint_without_duplicate_steps(tmp_path: Path) -> None:
    question_dir, answer_dir, skeleton_md = _prepare_inputs(tmp_path)
    output_root = tmp_path / "workspace_test2"

    with pytest.raises(RuntimeError):
        process_explicit_inputs(
            book_name="DemoBook",
            question_dir=question_dir,
            answer_dir=answer_dir,
            skeleton_md=skeleton_md,
            output_root=output_root,
            resume=False,
            max_question_pages=4,
            max_answer_pages=2,
            model_client_factory=lambda: FailOnceQuestionClient(fail_on_question_call=2),
        )

    output_dir = output_root / "DemoBook" / "03_transcription"
    partial_checkpoint = read_json(output_dir / "question_checkpoint.json")
    partial_steps = read_jsonl(output_dir / "question_steps.jsonl")
    partial_question_md_path = output_dir / "DemoBook_习题_完整转录.md"
    assert partial_checkpoint["next_page_index"] == 1
    assert [row["page_name"] for row in partial_steps] == ["page_0001.png"]
    assert partial_question_md_path.exists()
    partial_question_md = partial_question_md_path.read_text(encoding="utf-8")
    assert "## Chapter One" in partial_question_md
    assert "### Section One" in partial_question_md
    assert "- synthetic question transcript for page_0001.png under outline_0002" in partial_question_md

    summary = process_explicit_inputs(
        book_name="DemoBook",
        question_dir=question_dir,
        answer_dir=answer_dir,
        skeleton_md=skeleton_md,
        output_root=output_root,
        resume=True,
        max_question_pages=4,
        max_answer_pages=2,
        model_client_factory=lambda: FakeResponsesClient(),
    )

    question_steps = read_jsonl(output_dir / "question_steps.jsonl")
    answer_steps = read_jsonl(output_dir / "answer_steps.jsonl")
    question_pages = [row["page_name"] for row in question_steps]
    resumed_page = next(row for row in question_steps if row["page_name"] == "page_0002.png")
    assert summary["status"] in {"completed", "completed_with_warning"}
    assert question_pages == ["page_0001.png", "page_0002.png", "page_0003.png", "page_0004.png"]
    assert len(set(question_pages)) == len(question_pages)
    assert resumed_page["previous_page_name"] == "page_0001.png"
    assert resumed_page["previous_page_outline_path"] == "Chapter One / Section One"
    assert resumed_page["previous_page_markdown_chars"] > 0
    assert [row["page_name"] for row in answer_steps] == ["page_0101.png", "page_0102.png"]


def test_stage3_answer_two_pass_mode_resume_accepts_completed_legacy_outputs(tmp_path: Path) -> None:
    question_dir, answer_dir, skeleton_md = _prepare_inputs(tmp_path)
    output_root = tmp_path / "workspace_test2"

    process_explicit_inputs(
        book_name="DemoBook",
        question_dir=question_dir,
        answer_dir=answer_dir,
        skeleton_md=skeleton_md,
        output_root=output_root,
        resume=False,
        max_question_pages=4,
        max_answer_pages=2,
        model_client_factory=lambda: FakeResponsesClient(),
    )

    resumed = process_explicit_inputs(
        book_name="DemoBook",
        question_dir=question_dir,
        answer_dir=answer_dir,
        skeleton_md=skeleton_md,
        output_root=output_root,
        resume=True,
        max_question_pages=4,
        max_answer_pages=2,
        answer_two_pass_mode=True,
        model_client_factory=lambda: FakeResponsesClient(),
    )

    assert resumed["status"] in {"completed", "completed_with_warning"}


def test_stage3_answer_two_pass_mode_resume_accepts_legacy_in_progress_answer_checkpoint(tmp_path: Path) -> None:
    question_dir, answer_dir, skeleton_md = _prepare_inputs(tmp_path)
    output_root = tmp_path / "workspace_test2"

    with pytest.raises(RuntimeError, match="forced answer phase failure"):
        process_explicit_inputs(
            book_name="DemoBook",
            question_dir=question_dir,
            answer_dir=answer_dir,
            skeleton_md=skeleton_md,
            output_root=output_root,
            resume=False,
            max_question_pages=4,
            max_answer_pages=2,
            answer_two_pass_mode=False,
            mode="answer",
            model_client_factory=lambda: FailOnceAnswerClient(fail_on_answer_call=2),
        )

    output_dir = output_root / "DemoBook" / "03_transcription"
    checkpoint_before_resume = read_json(output_dir / "answer_checkpoint.json")
    assert checkpoint_before_resume["next_page_index"] == 1

    client = ObserveTwoPassAnswerClient()
    resumed = process_explicit_inputs(
        book_name="DemoBook",
        question_dir=question_dir,
        answer_dir=answer_dir,
        skeleton_md=skeleton_md,
        output_root=output_root,
        resume=True,
        max_question_pages=4,
        max_answer_pages=2,
        answer_two_pass_mode=True,
        mode="answer",
        model_client_factory=lambda: client,
    )

    answer_steps = read_jsonl(output_dir / "answer_steps.jsonl")

    assert resumed["status"] in {"completed", "completed_with_warning"}
    assert [row["page_name"] for row in answer_steps] == ["page_0101.png", "page_0102.png"]
    assert [task_name for task_name, _ in client.answer_call_log] == [
        ANSWER_TEXT_TRANSCRIPTION_TASK,
        ANSWER_WINDOW_REVIEW_TASK,
        ANSWER_TEXT_TRANSCRIPTION_TASK,
        ANSWER_WINDOW_REVIEW_TASK,
    ]
    assert client.answer_call_log[0][1] == ["page_0101.png"]
    assert client.answer_call_log[1][1] == ["page_0101.png", "page_0102.png"]
    assert client.answer_call_log[2][1] == ["page_0102.png"]
    assert client.answer_call_log[3][1] == ["page_0102.png"]


def test_stage3_legacy_run_signature_is_backfilled_with_answer_two_pass_mode(tmp_path: Path) -> None:
    question_dir, answer_dir, skeleton_md = _prepare_inputs(tmp_path)
    output_root = tmp_path / "workspace_test2"

    summary = process_explicit_inputs(
        book_name="DemoBook",
        question_dir=question_dir,
        answer_dir=answer_dir,
        skeleton_md=skeleton_md,
        output_root=output_root,
        resume=False,
        max_question_pages=4,
        max_answer_pages=2,
        model_client_factory=lambda: FakeResponsesClient(),
    )

    assert summary["status"] in {"completed", "completed_with_warning"}

    output_dir = output_root / "DemoBook" / "03_transcription"
    record_path = output_dir / "stage3_record.json"
    record_payload = read_json(record_path)
    del record_payload["run_signature"]["answer_two_pass_mode"]
    record_path.write_text(json.dumps(record_payload, ensure_ascii=False, indent=2), encoding="utf-8")

    resumed = process_explicit_inputs(
        book_name="DemoBook",
        question_dir=question_dir,
        answer_dir=answer_dir,
        skeleton_md=skeleton_md,
        output_root=output_root,
        resume=True,
        max_question_pages=4,
        max_answer_pages=2,
        model_client_factory=lambda: FakeResponsesClient(),
    )

    backfilled_record = read_json(record_path)

    assert resumed["status"] in {"completed", "completed_with_warning"}
    assert backfilled_record["run_signature"]["answer_two_pass_mode"] is False


def test_stage3_honors_stop_callback_and_resumes_cleanly(tmp_path: Path) -> None:
    question_dir, answer_dir, skeleton_md = _prepare_inputs(tmp_path)
    output_root = tmp_path / "workspace_test2"
    stop_flag = {"requested": False}

    with pytest.raises(Stage3StopRequested):
        process_explicit_inputs(
            book_name="DemoBook",
            question_dir=question_dir,
            answer_dir=answer_dir,
            skeleton_md=skeleton_md,
            output_root=output_root,
            resume=False,
            max_question_pages=4,
            max_answer_pages=2,
            model_client_factory=lambda: StopAfterFirstQuestionPageClient(stop_flag),
            should_stop=lambda: stop_flag["requested"],
        )

    output_dir = output_root / "DemoBook" / "03_transcription"
    question_steps = read_jsonl(output_dir / "question_steps.jsonl")
    question_checkpoint = read_json(output_dir / "question_checkpoint.json")
    record = read_json(output_dir / "stage3_record.json")

    assert [row["page_name"] for row in question_steps] == ["page_0001.png"]
    assert question_checkpoint["next_page_index"] == 1
    assert not (output_dir / "answer_checkpoint.json").exists()
    assert record["overall_status"] == "stopped"
    assert record["phase_results"]["phase_20_transcribe_question"]["status"] == "stopped"

    stop_flag["requested"] = False
    summary = process_explicit_inputs(
        book_name="DemoBook",
        question_dir=question_dir,
        answer_dir=answer_dir,
        skeleton_md=skeleton_md,
        output_root=output_root,
        resume=True,
        max_question_pages=4,
        max_answer_pages=2,
        model_client_factory=lambda: FakeResponsesClient(),
    )

    resumed_question_steps = read_jsonl(output_dir / "question_steps.jsonl")
    answer_steps = read_jsonl(output_dir / "answer_steps.jsonl")
    assert summary["status"] in {"completed", "completed_with_warning"}
    assert [row["page_name"] for row in resumed_question_steps] == [
        "page_0001.png",
        "page_0002.png",
        "page_0003.png",
        "page_0004.png",
    ]
    assert [row["page_name"] for row in answer_steps] == ["page_0101.png", "page_0102.png"]


def test_stage3_answer_two_pass_mode_second_pass_failure_does_not_commit_partial_page(tmp_path: Path) -> None:
    question_dir, answer_dir, skeleton_md = _prepare_inputs(tmp_path)
    output_root = tmp_path / "workspace_test2"

    with pytest.raises(RuntimeError, match="forced answer review failure"):
        process_explicit_inputs(
            book_name="DemoBook",
            question_dir=question_dir,
            answer_dir=answer_dir,
            skeleton_md=skeleton_md,
            output_root=output_root,
            resume=False,
            max_question_pages=4,
            max_answer_pages=2,
            answer_two_pass_mode=True,
            mode="answer",
            model_client_factory=lambda: FailOnceAnswerReviewClient(),
        )

    output_dir = output_root / "DemoBook" / "03_transcription"
    answer_checkpoint = read_json(output_dir / "answer_checkpoint.json")
    answer_perf = read_jsonl(output_dir / "performance" / "answer" / "page_steps.jsonl")

    assert answer_checkpoint["next_page_index"] == 0
    assert answer_checkpoint["chunks"] == []
    assert answer_checkpoint["pending_figure_jobs"] == []
    assert answer_perf[0]["status"] == "failed"
    assert answer_perf[0]["failed_subrequest_name"] == "window_review"
    assert answer_perf[0]["completed_subrequest_count"] == 1
    assert answer_perf[0]["answer_subrequest_count"] == 2

    summary = process_explicit_inputs(
        book_name="DemoBook",
        question_dir=question_dir,
        answer_dir=answer_dir,
        skeleton_md=skeleton_md,
        output_root=output_root,
        resume=True,
        max_question_pages=4,
        max_answer_pages=2,
        answer_two_pass_mode=True,
        mode="answer",
        model_client_factory=lambda: FakeResponsesClient(),
    )

    answer_steps = read_jsonl(output_dir / "answer_steps.jsonl")
    assert summary["status"] in {"completed", "completed_with_warning"}
    assert [row["page_name"] for row in answer_steps] == ["page_0101.png", "page_0102.png"]


def test_stage3_supports_split_modes_then_finalize(tmp_path: Path) -> None:
    question_dir, answer_dir, skeleton_md = _prepare_inputs(tmp_path)
    output_root = tmp_path / "workspace_test2"

    question_summary = process_explicit_inputs(
        book_name="DemoBook",
        question_dir=question_dir,
        answer_dir=answer_dir,
        skeleton_md=skeleton_md,
        output_root=output_root,
        resume=False,
        mode="question",
        max_question_pages=4,
        max_answer_pages=2,
        model_client_factory=lambda: FakeResponsesClient(),
    )

    output_dir = output_root / "DemoBook" / "03_transcription"
    assert question_summary["mode"] == "question"
    assert question_summary["requires_finalize"] is True
    assert (output_dir / "stage3_record.question.json").exists()
    assert not (output_dir / "stage3_record.json").exists()
    assert (output_dir / "question_checkpoint.json").exists()
    assert not (output_dir / "answer_checkpoint.json").exists()

    answer_summary = process_explicit_inputs(
        book_name="DemoBook",
        question_dir=question_dir,
        answer_dir=answer_dir,
        skeleton_md=skeleton_md,
        output_root=output_root,
        resume=True,
        mode="answer",
        max_question_pages=4,
        max_answer_pages=2,
        answer_two_pass_mode=False,
        model_client_factory=lambda: FakeResponsesClient(),
    )

    assert answer_summary["mode"] == "answer"
    assert answer_summary["requires_finalize"] is True
    assert (output_dir / "stage3_record.answer.json").exists()
    assert (output_dir / "answer_checkpoint.json").exists()
    assert (output_dir / "DemoBook_习题_完整转录.md").exists()
    assert (output_dir / "DemoBook_答案_完整转录.md").exists()

    final_summary = process_explicit_inputs(
        book_name="DemoBook",
        question_dir=question_dir,
        answer_dir=answer_dir,
        skeleton_md=skeleton_md,
        output_root=output_root,
        resume=True,
        mode="finalize",
        max_question_pages=4,
        max_answer_pages=2,
    )

    record = read_json(output_dir / "stage3_record.json")
    perf_steps = read_jsonl(output_dir / "performance" / "page_steps.jsonl")
    perf_requests = read_jsonl(output_dir / "performance" / "model_requests.jsonl")
    assert final_summary["status"] in {"completed", "completed_with_warning"}
    assert record["overall_status"] in {"completed", "completed_with_warning"}
    assert len(perf_steps) == 6
    assert len(perf_requests) == 10


def test_stage3_split_question_resume_preserves_completed_answer_outputs(tmp_path: Path) -> None:
    question_dir, answer_dir, skeleton_md = _prepare_inputs(tmp_path)
    output_root = tmp_path / "workspace_test2"

    process_explicit_inputs(
        book_name="DemoBook",
        question_dir=question_dir,
        answer_dir=answer_dir,
        skeleton_md=skeleton_md,
        output_root=output_root,
        resume=False,
        mode="answer",
        max_question_pages=4,
        max_answer_pages=2,
        model_client_factory=lambda: FakeResponsesClient(),
    )

    with pytest.raises(RuntimeError):
        process_explicit_inputs(
            book_name="DemoBook",
            question_dir=question_dir,
            answer_dir=answer_dir,
            skeleton_md=skeleton_md,
            output_root=output_root,
            resume=False,
            mode="question",
            max_question_pages=4,
            max_answer_pages=2,
            model_client_factory=lambda: FailOnceQuestionClient(fail_on_question_call=2),
        )

    output_dir = output_root / "DemoBook" / "03_transcription"
    answer_steps_before = read_jsonl(output_dir / "answer_steps.jsonl")
    assert [row["page_name"] for row in answer_steps_before] == ["page_0101.png", "page_0102.png"]

    process_explicit_inputs(
        book_name="DemoBook",
        question_dir=question_dir,
        answer_dir=answer_dir,
        skeleton_md=skeleton_md,
        output_root=output_root,
        resume=True,
        mode="question",
        max_question_pages=4,
        max_answer_pages=2,
        model_client_factory=lambda: FakeResponsesClient(),
    )
    process_explicit_inputs(
        book_name="DemoBook",
        question_dir=question_dir,
        answer_dir=answer_dir,
        skeleton_md=skeleton_md,
        output_root=output_root,
        resume=True,
        mode="finalize",
        max_question_pages=4,
        max_answer_pages=2,
    )

    question_steps = read_jsonl(output_dir / "question_steps.jsonl")
    answer_steps_after = read_jsonl(output_dir / "answer_steps.jsonl")
    assert [row["page_name"] for row in question_steps] == [
        "page_0001.png",
        "page_0002.png",
        "page_0003.png",
        "page_0004.png",
    ]
    assert [row["page_name"] for row in answer_steps_after] == ["page_0101.png", "page_0102.png"]


def test_stage3_split_answer_resume_preserves_completed_question_outputs(tmp_path: Path) -> None:
    question_dir, answer_dir, skeleton_md = _prepare_inputs(tmp_path)
    output_root = tmp_path / "workspace_test2"

    process_explicit_inputs(
        book_name="DemoBook",
        question_dir=question_dir,
        answer_dir=answer_dir,
        skeleton_md=skeleton_md,
        output_root=output_root,
        resume=False,
        mode="question",
        max_question_pages=4,
        max_answer_pages=2,
        model_client_factory=lambda: FakeResponsesClient(),
    )

    with pytest.raises(RuntimeError):
        process_explicit_inputs(
            book_name="DemoBook",
            question_dir=question_dir,
            answer_dir=answer_dir,
            skeleton_md=skeleton_md,
            output_root=output_root,
            resume=False,
            mode="answer",
            max_question_pages=4,
            max_answer_pages=2,
            answer_two_pass_mode=False,
            model_client_factory=lambda: FailOnceAnswerClient(fail_on_answer_call=2),
        )

    output_dir = output_root / "DemoBook" / "03_transcription"
    question_steps_before = read_jsonl(output_dir / "question_steps.jsonl")
    assert [row["page_name"] for row in question_steps_before] == [
        "page_0001.png",
        "page_0002.png",
        "page_0003.png",
        "page_0004.png",
    ]

    process_explicit_inputs(
        book_name="DemoBook",
        question_dir=question_dir,
        answer_dir=answer_dir,
        skeleton_md=skeleton_md,
        output_root=output_root,
        resume=True,
        mode="answer",
        max_question_pages=4,
        max_answer_pages=2,
        model_client_factory=lambda: FakeResponsesClient(),
    )
    process_explicit_inputs(
        book_name="DemoBook",
        question_dir=question_dir,
        answer_dir=answer_dir,
        skeleton_md=skeleton_md,
        output_root=output_root,
        resume=True,
        mode="finalize",
        max_question_pages=4,
        max_answer_pages=2,
    )

    question_steps_after = read_jsonl(output_dir / "question_steps.jsonl")
    answer_steps = read_jsonl(output_dir / "answer_steps.jsonl")
    assert [row["page_name"] for row in question_steps_after] == [
        "page_0001.png",
        "page_0002.png",
        "page_0003.png",
        "page_0004.png",
    ]
    assert [row["page_name"] for row in answer_steps] == ["page_0101.png", "page_0102.png"]
