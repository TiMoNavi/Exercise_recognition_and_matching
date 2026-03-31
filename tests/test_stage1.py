from __future__ import annotations

from pathlib import Path
import sys

import fitz

CODE_ROOT = Path(__file__).resolve().parents[1] / "code"
if str(CODE_ROOT) not in sys.path:
    sys.path.insert(0, str(CODE_ROOT))

from GPT.client import FakeResponsesClient
from stage1.discovery import discover_books
from stage1.json_io import read_json, read_jsonl
from stage1.models import FrontScanRecord
from stage1.page_no_offset import calculate_page_no_offset
from stage1.render import render_pdf
from stage1.service import process_source_root


def _make_pdf(path: Path, page_texts: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.parent / f"tmp_{abs(hash(path.name))}.pdf"
    document = fitz.open()
    for text in page_texts:
        page = document.new_page()
        page.insert_text((72, 72), text)
    document.save(temp_path)
    document.close()
    temp_path.rename(path)


def test_discover_books_accepts_plus_underscore_and_dash_names(tmp_path: Path) -> None:
    source_root = tmp_path / "source"
    _make_pdf(source_root / "BookA" / "BookA+习题.pdf", ["q1"])
    _make_pdf(source_root / "BookA" / "BookA+答案.pdf", ["a1"])
    _make_pdf(source_root / "BookB" / "BookB_习题.pdf", ["q1"])
    _make_pdf(source_root / "BookB" / "BookB_答案.pdf", ["a1"])
    _make_pdf(source_root / "Book-C" / "Book-C-习题.pdf", ["q1"])
    _make_pdf(source_root / "Book-C" / "Book-C-答案.pdf", ["a1"])
    _make_pdf(source_root / "散落原始.pdf", ["ignored"])

    books = discover_books(source_root)

    assert [book.book_name for book in books] == ["Book-C", "BookA", "BookB"]
    assert all(book.is_valid for book in books)


def test_render_pdf_reuses_complete_output_and_cleans_dirty_output(tmp_path: Path) -> None:
    pdf_path = tmp_path / "source" / "Resume_习题.pdf"
    doc_dir = tmp_path / "workspace" / "Resume_习题"
    _make_pdf(pdf_path, ["p1", "p2"])

    render_pdf(pdf_path, doc_dir, dpi=72, resume=True)
    sentinel = doc_dir / "sentinel.keep"
    sentinel.write_text("sentinel", encoding="utf-8")

    render_pdf(pdf_path, doc_dir, dpi=72, resume=True)

    assert sentinel.exists()

    dirty_dir = tmp_path / "workspace" / "Dirty_习题"
    dirty_dir.mkdir(parents=True, exist_ok=True)
    (dirty_dir / "page_0001.png").write_bytes(b"junk")

    render_pdf(pdf_path, dirty_dir, dpi=72, resume=True)

    assert sorted(path.name for path in dirty_dir.glob("page_*.png")) == ["page_0001.png", "page_0002.png"]
    assert (dirty_dir / "pages_manifest.jsonl").exists()


def test_process_source_root_runs_dual_side_flow_with_catalogue_and_archive(tmp_path: Path) -> None:
    source_root = tmp_path / "source"
    workspace_root = tmp_path / "workspace"
    _make_pdf(source_root / "Physics" / "Physics+习题.pdf", [f"q{i}" for i in range(1, 6)])
    _make_pdf(source_root / "Physics" / "Physics+答案.pdf", [f"a{i}" for i in range(1, 5)])

    summary = process_source_root(
        source_root,
        workspace_root=workspace_root,
        workers=1,
        model_client_factory=lambda: FakeResponsesClient(),
    )

    manifest = read_json(Path(summary["manifest_paths"][0]))
    docs = {doc["doc_kind"]: doc for doc in manifest["docs"]}

    assert summary["book_count"] == 1
    assert manifest["status"] == "completed"
    assert docs["question"]["renumbering_status"] == "renamed"
    assert docs["question"]["page_no_offset"] == 2
    assert docs["answer"]["renumbering_status"] == "renamed"
    assert docs["answer"]["page_no_offset"] == 1

    question_dir = workspace_root / "Physics" / "00_cut_raw_image" / "Physics_习题"
    answer_dir = workspace_root / "Physics" / "00_cut_raw_image" / "Physics_答案"
    catalogue_dir = workspace_root / "Physics" / "00_cut_raw_image" / "Physics_目录"
    archive_question_dir = workspace_root / "Physics" / "00_cut_raw_image" / "_废页" / "Physics_习题"
    archive_answer_dir = workspace_root / "Physics" / "00_cut_raw_image" / "_废页" / "Physics_答案"

    assert sorted(path.name for path in question_dir.glob("page_*.png")) == ["page_0001.png", "page_0002.png"]
    assert sorted(path.name for path in answer_dir.glob("page_*.png")) == ["page_0001.png", "page_0002.png"]
    assert sorted(path.name for path in catalogue_dir.glob("*.png")) == ["习题_page_0000.png"]
    assert sorted(path.name for path in archive_question_dir.glob("page_*.png")) == ["page_-0001.png", "page_0003.png"]
    assert sorted(path.name for path in archive_answer_dir.glob("page_*.png")) == ["page_0000.png", "page_0003.png"]

    question_pages_manifest = read_jsonl(question_dir / "pages_manifest.jsonl")
    answer_pages_manifest = read_jsonl(answer_dir / "pages_manifest.jsonl")
    assert [row["page_no"] for row in question_pages_manifest] == [1, 2]
    assert [row["page_no"] for row in answer_pages_manifest] == [1, 2]
    assert {row["rendered_pdf_page_no"] for row in question_pages_manifest} == {3, 4}
    assert {row["rendered_pdf_page_no"] for row in answer_pages_manifest} == {2, 3}


class NoCatalogueClient(FakeResponsesClient):
    def create_structured(self, **kwargs):  # type: ignore[override]
        task_name = kwargs["task_name"]
        metadata = kwargs.get("metadata", {}) or {}
        if task_name == "stage1_front_scan" and metadata.get("doc_kind") == "question":
            scan_position = int(metadata.get("scan_position", 0) or 0)
            if scan_position == 1:
                return {
                    "page_role": "irrelevant",
                    "is_first_content_page": False,
                    "printed_page_no": None,
                    "short_title": "front matter",
                    "reason_codes": ["front_matter"],
                    "confidence": 0.98,
                    "toc_entries": [],
                }
            if scan_position == 2:
                return {
                    "page_role": "exercise_start",
                    "is_first_content_page": True,
                    "printed_page_no": 1,
                    "short_title": "exercise start",
                    "reason_codes": ["exercise_keywords"],
                    "confidence": 0.98,
                    "toc_entries": [],
                }
        return super().create_structured(**kwargs)


def test_process_source_root_creates_catalogue_placeholder_png_when_missing(tmp_path: Path) -> None:
    source_root = tmp_path / "source"
    workspace_root = tmp_path / "workspace"
    _make_pdf(source_root / "NoToc" / "NoToc+习题.pdf", [f"q{i}" for i in range(1, 5)])
    _make_pdf(source_root / "NoToc" / "NoToc+答案.pdf", [f"a{i}" for i in range(1, 4)])

    process_source_root(
        source_root,
        workspace_root=workspace_root,
        workers=1,
        model_client_factory=lambda: NoCatalogueClient(),
    )

    catalogue_dir = workspace_root / "NoToc" / "00_cut_raw_image" / "NoToc_目录"
    manifest = read_json(catalogue_dir / "catalogue_manifest.json")

    assert sorted(path.name for path in catalogue_dir.glob("*.png")) == ["习题_page_0001.png"]
    assert manifest["catalogue_page_count"] == 0


class FalseEarlyExerciseClient(FakeResponsesClient):
    def create_structured(self, **kwargs):  # type: ignore[override]
        task_name = kwargs["task_name"]
        metadata = kwargs.get("metadata", {}) or {}
        if task_name == "stage1_front_scan" and metadata.get("doc_kind") == "question":
            scan_position = int(metadata.get("scan_position", 0) or 0)
            if scan_position <= 4:
                return {
                    "page_role": "irrelevant",
                    "is_first_content_page": False,
                    "printed_page_no": None,
                    "short_title": "front matter",
                    "reason_codes": ["front_matter"],
                    "confidence": 0.98,
                    "toc_entries": [],
                }
            if scan_position <= 10:
                return {
                    "page_role": "unknown",
                    "is_first_content_page": False,
                    "printed_page_no": None,
                    "short_title": "explanation",
                    "reason_codes": ["body_content", "contains_examples"],
                    "confidence": 0.88,
                    "toc_entries": [],
                }
            if scan_position == 11:
                return {
                    "page_role": "exercise_start",
                    "is_first_content_page": True,
                    "printed_page_no": None,
                    "short_title": "false exercise start",
                    "reason_codes": ["has_questions_inside_explanation"],
                    "confidence": 0.85,
                    "toc_entries": [],
                }
            if scan_position <= 16:
                return {
                    "page_role": "toc",
                    "is_first_content_page": False,
                    "printed_page_no": None,
                    "short_title": "catalogue",
                    "reason_codes": ["toc_layout"],
                    "confidence": 0.98,
                    "toc_entries": [f"entry {scan_position}"],
                }
            if scan_position <= 18:
                return {
                    "page_role": "unknown",
                    "is_first_content_page": False,
                    "printed_page_no": None,
                    "short_title": "post catalogue waste",
                    "reason_codes": ["body_content"],
                    "confidence": 0.82,
                    "toc_entries": [],
                }
            if scan_position == 19:
                return {
                    "page_role": "exercise_start",
                    "is_first_content_page": True,
                    "printed_page_no": None,
                    "short_title": "real exercise start",
                    "reason_codes": ["exercise_keywords"],
                    "confidence": 0.98,
                    "toc_entries": [],
                }
            return {
                "page_role": "unknown",
                "is_first_content_page": False,
                "printed_page_no": None,
                "short_title": "question page",
                "reason_codes": ["body_content"],
                "confidence": 0.8,
                "toc_entries": [],
            }
        if task_name == "stage1_tail_scan" and metadata.get("doc_kind") == "question":
            return {
                "page_role": "normal_content",
                "short_title": "body page",
                "reason_codes": ["body_content"],
                "confidence": 0.9,
            }
        return super().create_structured(**kwargs)


def test_process_source_root_keeps_scanning_after_false_early_exercise_until_real_start(tmp_path: Path) -> None:
    source_root = tmp_path / "source"
    workspace_root = tmp_path / "workspace"
    _make_pdf(source_root / "Prefix" / "Prefix+习题.pdf", [f"q{i}" for i in range(1, 25)])
    _make_pdf(source_root / "Prefix" / "Prefix+答案.pdf", [f"a{i}" for i in range(1, 5)])

    process_source_root(
        source_root,
        workspace_root=workspace_root,
        workers=1,
        prefix_limit=12,
        model_client_factory=lambda: FalseEarlyExerciseClient(),
    )

    question_dir = workspace_root / "Prefix" / "00_cut_raw_image" / "Prefix_习题"
    catalogue_dir = workspace_root / "Prefix" / "00_cut_raw_image" / "Prefix_目录"
    archive_question_dir = workspace_root / "Prefix" / "00_cut_raw_image" / "_废页" / "Prefix_习题"

    prefix_scan = read_json(question_dir / "prefix_scan.json")
    roles_by_page = {int(row["page_no"]): str(row["page_role"]) for row in prefix_scan["pages"]}

    assert roles_by_page[11] == "irrelevant"
    assert [roles_by_page[page_no] for page_no in range(12, 17)] == ["toc", "toc", "toc", "toc", "toc"]
    assert roles_by_page[17] == "irrelevant"
    assert roles_by_page[18] == "irrelevant"
    assert roles_by_page[19] == "exercise_start"

    assert sorted(path.name for path in catalogue_dir.glob("*.png")) == [
        "习题_page_0012.png",
        "习题_page_0013.png",
        "习题_page_0014.png",
        "习题_page_0015.png",
        "习题_page_0016.png",
    ]

    archived_names = {path.name for path in archive_question_dir.glob("page_*.png")}
    for page_no in [*range(1, 12), 17, 18]:
        assert f"page_{page_no:04d}.png" in archived_names

    remaining_question_pages = {path.name for path in question_dir.glob("page_*.png")}
    assert "page_0019.png" in remaining_question_pages
    assert "page_0011.png" not in remaining_question_pages
    assert "page_0012.png" not in remaining_question_pages


class AnswerTocAndTailClient(FakeResponsesClient):
    def create_structured(self, **kwargs):  # type: ignore[override]
        task_name = kwargs["task_name"]
        metadata = kwargs.get("metadata", {}) or {}
        if task_name == "stage1_front_scan" and metadata.get("doc_kind") == "answer":
            scan_position = int(metadata.get("scan_position", 0) or 0)
            if scan_position == 1:
                return {
                    "page_role": "irrelevant",
                    "is_first_content_page": False,
                    "printed_page_no": None,
                    "short_title": "answer cover",
                    "reason_codes": ["cover"],
                    "confidence": 0.98,
                    "toc_entries": [],
                }
            if scan_position == 2:
                return {
                    "page_role": "exercise_start",
                    "is_first_content_page": True,
                    "printed_page_no": None,
                    "short_title": "答案速查",
                    "reason_codes": ["contains_dense_answer_entries"],
                    "confidence": 0.98,
                    "toc_entries": ["专题一"],
                }
            if scan_position == 3:
                return {
                    "page_role": "exercise_start",
                    "is_first_content_page": True,
                    "printed_page_no": 1,
                    "short_title": "answer start",
                    "reason_codes": ["answer_body"],
                    "confidence": 0.98,
                    "toc_entries": [],
                }
        if task_name == "stage1_tail_scan" and metadata.get("doc_kind") == "answer":
            if metadata.get("is_last_page"):
                return {
                    "page_role": "normal_content",
                    "short_title": "答案页（专题六至十）",
                    "reason_codes": ["dense_answer_key_content", "continuous_page_number_ranges"],
                    "confidence": 0.95,
                }
        return super().create_structured(**kwargs)


def test_process_source_root_archives_answer_toc_and_answer_listing_tail(tmp_path: Path) -> None:
    source_root = tmp_path / "source"
    workspace_root = tmp_path / "workspace"
    _make_pdf(source_root / "Book" / "Book+习题.pdf", [f"q{i}" for i in range(1, 6)])
    _make_pdf(source_root / "Book" / "Book+答案.pdf", [f"a{i}" for i in range(1, 7)])

    process_source_root(
        source_root,
        workspace_root=workspace_root,
        workers=1,
        model_client_factory=lambda: AnswerTocAndTailClient(),
    )

    answer_dir = workspace_root / "Book" / "00_cut_raw_image" / "Book_答案"
    archive_answer_dir = workspace_root / "Book" / "00_cut_raw_image" / "_废页" / "Book_答案"

    assert not (answer_dir / "page_0000.png").exists()
    assert not (answer_dir / "page_0004.png").exists()
    assert (archive_answer_dir / "page_0000.png").exists()
    assert (archive_answer_dir / "page_0004.png").exists()


def test_process_source_root_accepts_single_side_input_with_warning(tmp_path: Path) -> None:
    source_root = tmp_path / "source"
    workspace_root = tmp_path / "workspace"
    _make_pdf(source_root / "Solo" / "Solo+习题.pdf", ["q1", "q2", "q3"])

    summary = process_source_root(
        source_root,
        workspace_root=workspace_root,
        workers=1,
        model_client_factory=lambda: FakeResponsesClient(),
    )

    manifest = read_json(Path(summary["manifest_paths"][0]))

    assert manifest["status"] == "completed"
    assert manifest["answer_pdf"] is None
    assert any("Missing answer PDF" in warning for warning in manifest["warnings"])
    assert [doc["doc_kind"] for doc in manifest["docs"]] == ["question"]


def test_offset_selection_prioritizes_first_content_page() -> None:
    records = [
        FrontScanRecord(
            page_name="page_0002.png",
            page_no=2,
            image_path=Path("page_0002.png"),
            page_role="toc",
            is_first_content_page=False,
            printed_page_no=1,
            short_title="toc",
            reason_codes=[],
            confidence=0.9,
            toc_entries=[],
        ),
        FrontScanRecord(
            page_name="page_0005.png",
            page_no=5,
            image_path=Path("page_0005.png"),
            page_role="exercise_start",
            is_first_content_page=True,
            printed_page_no=1,
            short_title="body",
            reason_codes=[],
            confidence=0.9,
            toc_entries=[],
        ),
        FrontScanRecord(
            page_name="page_0006.png",
            page_no=6,
            image_path=Path("page_0006.png"),
            page_role="exercise_start",
            is_first_content_page=False,
            printed_page_no=2,
            short_title="body",
            reason_codes=[],
            confidence=0.9,
            toc_entries=[],
        ),
    ]

    decision = calculate_page_no_offset(records)

    assert decision.selected_offset == 4
    assert decision.status == "selected"
