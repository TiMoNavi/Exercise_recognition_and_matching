from __future__ import annotations

import json
import sys
import zipfile
from pathlib import Path

import fitz
import pytest

CODE_ROOT = Path(__file__).resolve().parents[1] / "code"
if str(CODE_ROOT) not in sys.path:
    sys.path.insert(0, str(CODE_ROOT))

from GPT.client import FakeResponsesClient
from stage0.models import DocRole, FileConversionRecord
from stage0.phase_10_intake_convert import conversion as conversion_module
from stage0.phase_10_intake_convert import service as intake_service
from stage0.service import process_source_root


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


def _make_docx(path: Path, paragraphs: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    document_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        "<w:body>"
        + "".join(f"<w:p><w:r><w:t>{text}</w:t></w:r></w:p>" for text in paragraphs)
        + "</w:body></w:document>"
    )
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/word/document.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
        "</Types>"
    )
    relationships = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"></Relationships>'
    )
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("[Content_Types].xml", content_types)
        archive.writestr("_rels/.rels", relationships)
        archive.writestr("word/document.xml", document_xml)


def _page_count(path: Path) -> int:
    document = fitz.open(path)
    try:
        return document.page_count
    finally:
        document.close()


class ProbeFailClient(FakeResponsesClient):
    def create_structured(self, **kwargs):  # type: ignore[override]
        if kwargs["task_name"] == "provider_probe":
            raise RuntimeError("probe failure")
        return super().create_structured(**kwargs)


class QuestionFirstClient(FakeResponsesClient):
    def create_structured(self, **kwargs):  # type: ignore[override]
        if kwargs["task_name"] == "stage0_classify_unit":
            metadata = kwargs.get("metadata", {}) or {}
            unit_name = str(metadata.get("unit_name", ""))
            if "答案" in unit_name or "解析" in unit_name:
                return {
                    "canonical_name": "MixedBook",
                    "role": "answer",
                    "confidence": 0.95,
                    "reason": "answer naming",
                }
            return {
                "canonical_name": "MixedBook",
                "role": "question",
                "confidence": 0.95,
                "reason": "forced question first",
            }
        return super().create_structured(**kwargs)


class AlwaysMixedClient(FakeResponsesClient):
    def create_structured(self, **kwargs):  # type: ignore[override]
        if kwargs["task_name"] == "stage0_classify_unit":
            return {
                "canonical_name": "SplitBook",
                "role": "question_and_answer",
                "confidence": 0.99,
                "reason": "forced mixed classification",
            }
        return super().create_structured(**kwargs)


class UnstableSplitClient(FakeResponsesClient):
    def create_structured(self, **kwargs):  # type: ignore[override]
        if kwargs["task_name"] == "stage0_page_role":
            return {"role": "unknown", "reason": "unstable"}
        return super().create_structured(**kwargs)


class TailAnswerOnlyProbeClient(QuestionFirstClient):
    def create_structured(self, **kwargs):  # type: ignore[override]
        if kwargs["task_name"] == "stage0_page_role":
            page_no = int((kwargs.get("metadata", {}) or {}).get("page_no", 0))
            if page_no == 30:
                return {"role": "question", "reason": "page 30 is clearly exercise-side"}
            if page_no == 50:
                return {"role": "answer", "reason": "tail probe is clearly analysis"}
        return super().create_structured(**kwargs)


class MisleadingCombinedBookClient(FakeResponsesClient):
    def create_structured(self, **kwargs):  # type: ignore[override]
        if kwargs["task_name"] == "stage0_classify_unit":
            metadata = kwargs.get("metadata", {}) or {}
            unit_name = str(metadata.get("unit_name", ""))
            if "合订本" in unit_name:
                return {
                    "canonical_name": "高考物理 一遍过 合订本",
                    "role": "question_and_answer",
                    "confidence": 0.81,
                    "reason": "misled by 合订本",
                }
        return super().create_structured(**kwargs)


def test_stage0_provider_probe_failure_writes_record(tmp_path: Path) -> None:
    source_root = tmp_path / "source"
    workspace_root = tmp_path / "workspace"
    source_root.mkdir()

    with pytest.raises(RuntimeError):
        process_source_root(
            source_root,
            workspace_root=workspace_root,
            model_client_factory=lambda: ProbeFailClient(),
        )

    record_path = workspace_root / "source" / "stage0_record.json"
    record = json.loads(record_path.read_text(encoding="utf-8"))
    assert record["overall_status"] == "failed"
    assert record["phase_results"]["phase_00_bootstrap"]["status"] == "failed"


def test_stage0_converts_docx_and_deletes_original(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source_root = tmp_path / "source"
    workspace_root = tmp_path / "workspace"
    _make_docx(source_root / "Math_习题.docx", ["question 1", "question 2"])
    _make_pdf(source_root / "Math_答案.pdf", ["answer 1", "answer 2"])

    def succeed_convert(path: Path) -> FileConversionRecord:
        output_path = path.with_suffix(".pdf")
        _make_pdf(output_path, ["question 1", "question 2"])
        path.unlink()
        return FileConversionRecord(
            source_path=path,
            output_path=output_path,
            status="converted",
            strategy="test_converter",
            deleted_original=True,
        )

    monkeypatch.setattr(intake_service, "convert_office_document", succeed_convert)

    process_source_root(
        source_root,
        workspace_root=workspace_root,
        model_client_factory=lambda: FakeResponsesClient(),
    )

    assert not (source_root / "Math_习题.docx").exists()
    assert (source_root / "Math" / "Math_习题.pdf").exists()
    assert (source_root / "Math" / "Math_答案.pdf").exists()
    assert not (source_root / "Math_习题.pdf").exists()


def test_stage0_conversion_failure_routes_to_manual_review(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source_root = tmp_path / "source"
    workspace_root = tmp_path / "workspace"
    broken_docx = source_root / "Broken_习题.docx"
    broken_docx.parent.mkdir(parents=True, exist_ok=True)
    broken_docx.write_text("not a real docx", encoding="utf-8")

    def fail_convert(path: Path) -> FileConversionRecord:
        return FileConversionRecord(
            source_path=path,
            output_path=None,
            status="failed",
            strategy="test",
            deleted_original=False,
            error="forced failure",
        )

    monkeypatch.setattr(intake_service, "convert_office_document", fail_convert)

    process_source_root(
        source_root,
        workspace_root=workspace_root,
        model_client_factory=lambda: FakeResponsesClient(),
    )

    manual_path = source_root / "待人工确认" / "Broken_习题.docx"
    assert manual_path.exists()


def test_convert_office_document_rejects_blank_pdf_output(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source_path = tmp_path / "Blank.docx"
    source_path.write_text("placeholder", encoding="utf-8")

    def fake_word(source: Path, pdf_path: Path) -> tuple[Path | None, str]:
        document = fitz.open()
        try:
            document.new_page()
            document.save(pdf_path)
        finally:
            document.close()
        return pdf_path, "word_com"

    def fake_libreoffice(source: Path, pdf_path: Path) -> tuple[Path | None, str]:
        raise RuntimeError("LibreOffice executable was not found")

    monkeypatch.setattr(conversion_module, "_convert_with_word_com", fake_word)
    monkeypatch.setattr(conversion_module, "_convert_with_libreoffice", fake_libreoffice)

    record = conversion_module.convert_office_document(source_path)

    assert record.status == "failed"
    assert record.output_path is None
    assert source_path.exists()
    assert not source_path.with_suffix(".pdf").exists()
    assert "appears visually blank" in (record.error or "")


def test_stage0_direct_question_answer_archive(tmp_path: Path) -> None:
    source_root = tmp_path / "source"
    workspace_root = tmp_path / "workspace"
    _make_pdf(source_root / "Physics_习题.pdf", ["习题 p1", "习题 p2"])
    _make_pdf(source_root / "Physics_答案.pdf", ["答案 p1", "答案 p2"])

    process_source_root(
        source_root,
        workspace_root=workspace_root,
        model_client_factory=lambda: FakeResponsesClient(),
    )

    assert (source_root / "Physics" / "Physics_习题.pdf").exists()
    assert (source_root / "Physics" / "Physics_答案.pdf").exists()


def test_stage0_merges_multiple_answer_pdfs(tmp_path: Path) -> None:
    source_root = tmp_path / "source"
    workspace_root = tmp_path / "workspace"
    _make_pdf(source_root / "Chem_习题.pdf", ["question p1"])
    _make_pdf(source_root / "Chem_答案" / "第1章_答案.pdf", ["answer chapter 1"])
    _make_pdf(source_root / "Chem_答案" / "第2章_答案.pdf", ["answer chapter 2"])

    process_source_root(
        source_root,
        workspace_root=workspace_root,
        model_client_factory=lambda: FakeResponsesClient(),
    )

    final_answer = source_root / "Chem" / "Chem_答案.pdf"
    assert final_answer.exists()
    assert _page_count(final_answer) == 2


def test_stage0_pairs_question_with_parse_suffix_answer(tmp_path: Path) -> None:
    source_root = tmp_path / "source"
    workspace_root = tmp_path / "workspace"
    _make_pdf(source_root / "2025年计算机408统考真题.pdf", ["question 1", "question 2"])
    _make_pdf(source_root / "2025年计算机408统考真题解析.pdf", ["answer 1", "answer 2"])

    process_source_root(
        source_root,
        workspace_root=workspace_root,
        model_client_factory=lambda: FakeResponsesClient(),
    )

    assert (source_root / "2025年计算机408统考真题" / "2025年计算机408统考真题_习题.pdf").exists()
    assert (source_root / "2025年计算机408统考真题" / "2025年计算机408统考真题_答案.pdf").exists()


def test_stage0_directory_with_explicit_question_and_answer_pdfs_archives_successfully(tmp_path: Path) -> None:
    source_root = tmp_path / "source"
    workspace_root = tmp_path / "workspace"
    book_dir = source_root / "解题觉醒"
    _make_pdf(book_dir / "生物第1册解题觉醒_习题.pdf", ["question 1", "question 2"])
    _make_pdf(book_dir / "生物第1册解题觉醒_答案.pdf", ["answer 1", "answer 2"])

    process_source_root(
        source_root,
        workspace_root=workspace_root,
        model_client_factory=lambda: FakeResponsesClient(),
    )

    assert (source_root / "解题觉醒" / "解题觉醒_习题.pdf").exists()
    assert (source_root / "解题觉醒" / "解题觉醒_答案.pdf").exists()


def test_stage0_directory_with_main_book_and_parse_book_archives_successfully(tmp_path: Path) -> None:
    source_root = tmp_path / "source"
    workspace_root = tmp_path / "workspace"
    book_dir = source_root / "2026高考一遍过化学"
    _make_pdf(book_dir / "2026高考一遍过化学.pdf", ["question 1", "question 2"])
    _make_pdf(book_dir / "2026高考一遍过化学解析册.pdf", ["answer 1", "answer 2"])

    process_source_root(
        source_root,
        workspace_root=workspace_root,
        model_client_factory=lambda: FakeResponsesClient(),
    )

    assert (source_root / "2026高考一遍过化学" / "2026高考一遍过化学_习题.pdf").exists()
    assert (source_root / "2026高考一遍过化学" / "2026高考一遍过化学_答案.pdf").exists()
    assert not (source_root / "待人工确认" / "2026高考一遍过化学").exists()


def test_stage0_directory_with_main_book_and_parse_book_is_not_demoted_to_answer_only(tmp_path: Path) -> None:
    source_root = tmp_path / "source"
    workspace_root = tmp_path / "workspace"
    book_dir = source_root / "2026高考一遍过历史"
    _make_pdf(book_dir / "2026高考一遍过历史.pdf", ["question 1", "question 2"])
    _make_pdf(book_dir / "2026高考一遍过历史解析册.pdf", ["answer 1", "answer 2"])

    process_source_root(
        source_root,
        workspace_root=workspace_root,
        model_client_factory=lambda: FakeResponsesClient(),
    )

    record = json.loads((workspace_root / "source" / "stage0_record.json").read_text(encoding="utf-8"))
    group = next(item for item in record["groups"] if item["canonical_name"] == "2026高考一遍过历史")
    assert group["status"] == "completed"
    assert len(group["question_and_answer_units"]) == 1
    assert len(group["answer_units"]) == 0


def test_stage0_pairs_main_book_with_answer_directory_by_fuzzy_alias(tmp_path: Path) -> None:
    source_root = tmp_path / "source"
    workspace_root = tmp_path / "workspace"
    _make_pdf(source_root / "【主书】必刷题生物选修3.pdf", ["question 1", "question 2"])
    answer_dir = source_root / "【答案】生物选修三"
    _make_pdf(answer_dir / "第1章 发酵工程.pdf", ["answer chapter 1"])
    _make_pdf(answer_dir / "第2章 细胞工程.pdf", ["answer chapter 2"])

    process_source_root(
        source_root,
        workspace_root=workspace_root,
        model_client_factory=lambda: FakeResponsesClient(),
    )

    assert (source_root / "必刷题生物选修3" / "必刷题生物选修3_习题.pdf").exists()
    assert (source_root / "必刷题生物选修3" / "必刷题生物选修3_答案.pdf").exists()


def test_stage0_downgrades_misleading_combined_book_when_external_answer_exists(tmp_path: Path) -> None:
    source_root = tmp_path / "source"
    workspace_root = tmp_path / "workspace"
    _make_pdf(source_root / "2026《高考物理•一遍过合订本》.pdf", ["question 1", "question 2"])
    _make_pdf(source_root / "一遍过答案.pdf", ["answer 1", "answer 2"])

    process_source_root(
        source_root,
        workspace_root=workspace_root,
        model_client_factory=lambda: MisleadingCombinedBookClient(),
    )

    assert (source_root / "高考物理 一遍过" / "高考物理 一遍过_习题.pdf").exists()
    assert (source_root / "高考物理 一遍过" / "高考物理 一遍过_答案.pdf").exists()
    assert not (source_root / "待人工确认" / "2026《高考物理•一遍过合订本》.pdf").exists()


def test_stage0_ambiguous_merge_routes_group_to_manual_review(tmp_path: Path) -> None:
    source_root = tmp_path / "source"
    workspace_root = tmp_path / "workspace"
    _make_pdf(source_root / "Bio_习题.pdf", ["question p1"])
    _make_pdf(source_root / "Bio_答案" / "第1章_答案A.pdf", ["answer A"])
    _make_pdf(source_root / "Bio_答案" / "第1章_答案B.pdf", ["answer B"])

    process_source_root(
        source_root,
        workspace_root=workspace_root,
        model_client_factory=lambda: FakeResponsesClient(),
    )

    assert not (source_root / "Bio").exists()
    assert (source_root / "待人工确认" / "Bio_习题.pdf").exists()
    assert (source_root / "待人工确认" / "Bio_答案").exists()


@pytest.mark.xfail(reason="auto mixed detection was removed; only _mixed suffix enters split", strict=True)
def test_stage0_only_explicit_mixed_suffix_enters_split(tmp_path: Path) -> None:
    source_root = tmp_path / "source"
    workspace_root = tmp_path / "workspace"
    mixed_pages = [f"question {i}" for i in range(1, 31)] + [f"answer {i}" for i in range(1, 31)]
    _make_pdf(source_root / "待切分.pdf", mixed_pages)

    process_source_root(
        source_root,
        workspace_root=workspace_root,
        model_client_factory=lambda: FakeResponsesClient(),
    )

    record = json.loads((workspace_root / "source" / "stage0_record.json").read_text(encoding="utf-8"))
    promoted = [unit for unit in record["units"] if unit["detected_by_double_probe"]]
    assert promoted
    generated_books = [path for path in source_root.iterdir() if path.is_dir()]
    assert len(generated_books) == 1
    book_dir = generated_books[0]
    assert (book_dir / f"{book_dir.name}_习题.pdf").exists()
    assert (book_dir / f"{book_dir.name}_答案.pdf").exists()


@pytest.mark.xfail(reason="auto mixed detection was removed; only _mixed suffix enters split", strict=True)
def test_stage0_tail_answer_probe_alone_can_promote_question_unit_to_mixed(tmp_path: Path) -> None:
    source_root = tmp_path / "source"
    workspace_root = tmp_path / "workspace"
    mixed_pages = [f"question {i}" for i in range(1, 31)] + [f"answer {i}" for i in range(1, 31)]
    _make_pdf(source_root / "TailProbeBook.pdf", mixed_pages)

    process_source_root(
        source_root,
        workspace_root=workspace_root,
        model_client_factory=lambda: TailAnswerOnlyProbeClient(),
    )

    record = json.loads((workspace_root / "source" / "stage0_record.json").read_text(encoding="utf-8"))
    promoted = [unit for unit in record["units"] if unit["detected_by_double_probe"]]
    assert promoted
    generated_books = [path for path in source_root.iterdir() if path.is_dir()]
    assert len(generated_books) == 1
    book_dir = generated_books[0]
    assert (book_dir / f"{book_dir.name}_习题.pdf").exists()
    assert (book_dir / f"{book_dir.name}_答案.pdf").exists()


@pytest.mark.xfail(reason="unmarked single PDFs no longer split", strict=True)
def test_stage0_splits_question_and_answer_pdf_with_refined_scan(tmp_path: Path) -> None:
    source_root = tmp_path / "source"
    workspace_root = tmp_path / "workspace"
    mixed_pages = [f"question {i}" for i in range(1, 6)] + [f"answer {i}" for i in range(1, 6)]
    _make_pdf(source_root / "SplitBook.pdf", mixed_pages)

    process_source_root(
        source_root,
        workspace_root=workspace_root,
        model_client_factory=lambda: AlwaysMixedClient(),
    )

    question_pdf = source_root / "SplitBook" / "SplitBook_习题.pdf"
    answer_pdf = source_root / "SplitBook" / "SplitBook_答案.pdf"
    assert question_pdf.exists()
    assert answer_pdf.exists()
    assert _page_count(question_pdf) == 5
    assert _page_count(answer_pdf) == 5


def test_stage0_routes_question_only_input_to_match_failures(tmp_path: Path) -> None:
    source_root = tmp_path / "source"
    workspace_root = tmp_path / "workspace"
    _make_pdf(source_root / "History_习题.pdf", ["question p1", "question p2"])

    process_source_root(
        source_root,
        workspace_root=workspace_root,
        model_client_factory=lambda: FakeResponsesClient(),
    )

    assert (source_root / "匹配失败文档" / "History_习题.pdf").exists()
    assert not (source_root / "History").exists()


@pytest.mark.xfail(reason="split failure now requires an explicit _mixed suffix", strict=True)
def test_stage0_split_failure_leaves_no_half_finished_archive(tmp_path: Path) -> None:
    source_root = tmp_path / "source"
    workspace_root = tmp_path / "workspace"
    _make_pdf(source_root / "SplitFail.pdf", ["question p1", "answer p1"])

    process_source_root(
        source_root,
        workspace_root=workspace_root,
        model_client_factory=lambda: UnstableSplitClient(),
    )

    assert not (source_root / "SplitBook").exists()
    assert (source_root / "待人工确认" / "SplitFail.pdf").exists()


def test_stage0_marked_mixed_pdf_splits_by_suffix(tmp_path: Path) -> None:
    source_root = tmp_path / "source"
    workspace_root = tmp_path / "workspace"
    mixed_pages = [f"question {i}" for i in range(1, 31)] + [f"answer {i}" for i in range(1, 31)]
    _make_pdf(source_root / "MarkedBook_mixed.pdf", mixed_pages)

    process_source_root(
        source_root,
        workspace_root=workspace_root,
        model_client_factory=lambda: FakeResponsesClient(),
    )

    record = json.loads((workspace_root / "source" / "stage0_record.json").read_text(encoding="utf-8"))
    promoted = [unit for unit in record["units"] if unit["detected_by_double_probe"]]
    assert not promoted
    assert (source_root / "MarkedBook" / "MarkedBook_习题.pdf").exists()
    assert (source_root / "MarkedBook" / "MarkedBook_答案.pdf").exists()
    assert not (source_root / "MarkedBook_mixed.pdf").exists()


def test_stage0_unmarked_single_pdf_does_not_auto_split(tmp_path: Path) -> None:
    source_root = tmp_path / "source"
    workspace_root = tmp_path / "workspace"
    mixed_pages = [f"question {i}" for i in range(1, 31)] + [f"answer {i}" for i in range(1, 31)]
    _make_pdf(source_root / "MixedLike.pdf", mixed_pages)

    process_source_root(
        source_root,
        workspace_root=workspace_root,
        model_client_factory=lambda: AlwaysMixedClient(),
    )

    record = json.loads((workspace_root / "source" / "stage0_record.json").read_text(encoding="utf-8"))
    promoted = [unit for unit in record["units"] if unit["detected_by_double_probe"]]
    assert not promoted
    assert not (source_root / "MixedLike").exists()
    routed_paths = [path for path in source_root.rglob("MixedLike.pdf")]
    assert len(routed_paths) == 1
    assert routed_paths[0].parent != source_root


def test_stage0_splits_marked_question_and_answer_pdf_with_refined_scan(tmp_path: Path) -> None:
    source_root = tmp_path / "source"
    workspace_root = tmp_path / "workspace"
    mixed_pages = [f"question {i}" for i in range(1, 6)] + [f"answer {i}" for i in range(1, 6)]
    _make_pdf(source_root / "SplitBook_mixed.pdf", mixed_pages)

    process_source_root(
        source_root,
        workspace_root=workspace_root,
        model_client_factory=lambda: FakeResponsesClient(),
    )

    question_pdf = source_root / "SplitBook" / "SplitBook_习题.pdf"
    answer_pdf = source_root / "SplitBook" / "SplitBook_答案.pdf"
    assert question_pdf.exists()
    assert answer_pdf.exists()
    assert _page_count(question_pdf) == 5
    assert _page_count(answer_pdf) == 5


def test_stage0_marked_split_failure_leaves_no_half_finished_archive(tmp_path: Path) -> None:
    source_root = tmp_path / "source"
    workspace_root = tmp_path / "workspace"
    _make_pdf(source_root / "SplitFail_mixed.pdf", ["question p1", "answer p1"])

    process_source_root(
        source_root,
        workspace_root=workspace_root,
        model_client_factory=lambda: UnstableSplitClient(),
    )

    assert not (source_root / "SplitFail").exists()
    routed_paths = [path for path in source_root.rglob("SplitFail_mixed.pdf")]
    assert len(routed_paths) == 1
    assert routed_paths[0].parent != source_root


def test_stage0_marked_mixed_pdf_splits_by_suffix_without_literal_suffix_assertions(tmp_path: Path) -> None:
    source_root = tmp_path / "source"
    workspace_root = tmp_path / "workspace"
    mixed_pages = [f"question {i}" for i in range(1, 31)] + [f"answer {i}" for i in range(1, 31)]
    _make_pdf(source_root / "MarkedBook_mixed.pdf", mixed_pages)

    process_source_root(
        source_root,
        workspace_root=workspace_root,
        model_client_factory=lambda: FakeResponsesClient(),
    )

    book_dir = source_root / "MarkedBook"
    outputs = sorted(book_dir.glob("*.pdf"))
    assert book_dir.exists()
    assert len(outputs) == 2
    assert all("_mixed" not in path.stem.lower() for path in outputs)
    assert sorted(_page_count(path) for path in outputs) == [30, 30]


def test_stage0_splits_marked_pdf_with_expected_page_counts_without_literal_suffix_assertions(tmp_path: Path) -> None:
    source_root = tmp_path / "source"
    workspace_root = tmp_path / "workspace"
    mixed_pages = [f"question {i}" for i in range(1, 6)] + [f"answer {i}" for i in range(1, 6)]
    _make_pdf(source_root / "SplitBook_mixed.pdf", mixed_pages)

    process_source_root(
        source_root,
        workspace_root=workspace_root,
        model_client_factory=lambda: FakeResponsesClient(),
    )

    book_dir = source_root / "SplitBook"
    outputs = sorted(book_dir.glob("*.pdf"))
    assert book_dir.exists()
    assert len(outputs) == 2
    assert sorted(_page_count(path) for path in outputs) == [5, 5]


def test_stage0_record_keeps_single_json_with_phase_summaries(tmp_path: Path) -> None:
    source_root = tmp_path / "source"
    workspace_root = tmp_path / "workspace"
    _make_pdf(source_root / "English_习题.pdf", ["question p1"])
    _make_pdf(source_root / "English_答案.pdf", ["answer p1"])

    process_source_root(
        source_root,
        workspace_root=workspace_root,
        model_client_factory=lambda: FakeResponsesClient(),
    )

    run_root = workspace_root / "source"
    json_files = sorted(run_root.glob("*.json"))
    assert [path.name for path in json_files] == ["stage0_record.json"]
    record = json.loads(json_files[0].read_text(encoding="utf-8"))
    assert "phase_00_bootstrap" in record["phase_results"]
    assert "phase_50_finalize" in record["phase_results"]
    assert record["summary"]["completed_books"] == 1
