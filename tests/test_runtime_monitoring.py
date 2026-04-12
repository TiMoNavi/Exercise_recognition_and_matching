from __future__ import annotations

import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient

CODE_ROOT = Path(__file__).resolve().parents[1] / "code"
if str(CODE_ROOT) not in sys.path:
    sys.path.insert(0, str(CODE_ROOT))

from pipeline.manager import PipelineRunManager
from pipeline.task_manager import (
    TaskBoardManager,
    _build_continue_action,
    _normalize_runtime_for_display,
    _resolve_current_stage,
    _resolve_display_status,
)
from pipeline import web as pipeline_web
from stage0.models import PdfSample, Stage0Context, Stage0RunRecord
from stage0.phase_10_intake_convert import service as stage0_phase10_service
from stage1.json_io import read_json, write_json
from stage1.models import ArchiveResult, BookInput, DocInput, DocKind, DocProcessResult
from stage1.service import process_book
from stage3.stop import Stage3StopRequested


def test_stage0_phase10_parallel_updates_record(tmp_path: Path, monkeypatch) -> None:
    input_root = tmp_path / "source"
    workspace_root = tmp_path / "workspace"
    run_root = workspace_root / input_root.name
    input_root.mkdir(parents=True)
    for name in ["BookA", "BookB"]:
        book_dir = input_root / name
        book_dir.mkdir()
        (book_dir / f"{name}.pdf").write_text("pdf", encoding="utf-8")

    monkeypatch.setattr(stage0_phase10_service, "list_office_documents", lambda path: [])
    monkeypatch.setattr(stage0_phase10_service, "list_pdf_documents", lambda path: sorted(path.glob("*.pdf")))
    monkeypatch.setattr(
        stage0_phase10_service,
        "sample_pdf",
        lambda pdf_path: PdfSample(
            pdf_path=pdf_path,
            page_count=1,
            first_page_text="first",
            last_page_text="last",
            probe_page_no=1,
            probe_page_text="probe",
            body_page_no=1,
            body_page_text="body",
        ),
    )

    context = Stage0Context(
        input_root=input_root,
        workspace_root=workspace_root,
        run_root=run_root,
        temp_root=run_root / "_tmp",
        merge_root=run_root / "_tmp" / "merge",
        split_root=run_root / "_tmp" / "split",
        trash_root=run_root / "_tmp" / "trash",
        record_path=run_root / "stage0_record.json",
        provider_profile=None,
        model_client=object(),
        workers=2,
    )
    context.record_path.parent.mkdir(parents=True, exist_ok=True)
    record = Stage0RunRecord(
        input_root=input_root,
        workspace_root=workspace_root,
        record_path=context.record_path,
        provider_profile=None,
        started_at="2026-03-31T00:00:00+00:00",
        workers=2,
    )

    prepared_units = stage0_phase10_service.run(context, record)

    payload = read_json(context.record_path)
    assert len(prepared_units) == 2
    assert payload["progress"]["phase_item_completed"] == 2
    assert payload["progress"]["unit_status_counts"]["ready"] == 2


def test_stage1_process_book_writes_stage1_record(tmp_path: Path, monkeypatch) -> None:
    workspace_root = tmp_path / "workspace"
    question_pdf = tmp_path / "Physics_question.pdf"
    answer_pdf = tmp_path / "Physics_answer.pdf"
    question_pdf.write_text("question", encoding="utf-8")
    answer_pdf.write_text("answer", encoding="utf-8")

    def fake_process_single_doc(
        doc: DocInput,
        *,
        raw_root: Path,
        model_client,
        dpi: int,
        prefix_limit: int,
        suffix_limit: int,
        reasoning_effort: str,
        resume: bool,
        progress_callback=None,
    ) -> DocProcessResult:
        doc_dir = raw_root / doc.doc_dir_name
        doc_dir.mkdir(parents=True, exist_ok=True)
        if progress_callback is not None:
            for subphase in ["render", "prefix_scan", "renumber", "suffix_scan"]:
                progress_callback(doc.doc_kind, subphase, {"state": "start"})
                progress_callback(doc.doc_kind, subphase, {"state": "finish"})
        return DocProcessResult(
            doc_kind=doc.doc_kind,
            pdf_path=doc.pdf_path,
            doc_dir=doc_dir,
            pages_manifest_path=doc_dir / "pages_manifest.json",
            prefix_scan_path=doc_dir / "prefix_scan.json",
            suffix_scan_path=doc_dir / "suffix_scan.json",
            page_no_offset_path=doc_dir / "page_no_offset.json",
            prefix_records=[],
            suffix_records=[],
        )

    monkeypatch.setattr("stage1.service._process_single_doc", fake_process_single_doc)
    monkeypatch.setattr(
        "stage1.service.split_catalogue_pages",
        lambda **kwargs: type(
            "CatalogueResult",
            (),
            {
                "catalogue_manifest_path": kwargs["catalogue_dir"] / "catalogue.json",
                "catalogue_page_count": 1,
                "moved_page_nos": [],
            },
        )(),
    )
    monkeypatch.setattr(
        "stage1.service._archive_pages",
        lambda **kwargs: ArchiveResult(
            archive_manifest_path=kwargs["doc_result"].doc_dir / "irrelevant_pages.json",
            archive_dir=kwargs["raw_root"] / "_archive",
            archived_page_count=0,
            archived_page_nos=[],
        ),
    )

    class DummyClient:
        def close(self) -> None:
            return None

    summary = process_book(
        book_name="Physics",
        question_pdf=question_pdf,
        answer_pdf=answer_pdf,
        workspace_root=workspace_root,
        model_client_factory=lambda: DummyClient(),
    )

    record_payload = read_json(Path(summary["record_path"]))
    assert summary["status"] == "completed"
    assert record_payload["status"] == "completed"
    assert record_payload["doc_count"] == 2
    assert record_payload["completed_doc_count"] == 2
    assert record_payload["docs"]["question"]["status"] == "completed"
    assert record_payload["docs"]["answer"]["status"] == "completed"


def test_pipeline_manager_respects_stage0_barrier_and_book_parallelism(tmp_path: Path, monkeypatch) -> None:
    source_root = tmp_path / "source"
    workspace_root = tmp_path / "workspace"
    source_root.mkdir()
    workspace_root.mkdir()
    books = []
    for name in ["Alpha", "Beta", "Gamma"]:
        question_pdf = source_root / f"{name}_question.pdf"
        answer_pdf = source_root / f"{name}_answer.pdf"
        question_pdf.write_text("q", encoding="utf-8")
        answer_pdf.write_text("a", encoding="utf-8")
        books.append(BookInput(book_name=name, question_pdf=question_pdf, answer_pdf=answer_pdf))

    stage0_done = threading.Event()
    active_lock = threading.Lock()
    active_stage1 = 0
    max_active_stage1 = 0

    def fake_stage0(input_root: Path, **kwargs):
        assert kwargs["workers"] == 4
        time.sleep(0.05)
        stage0_done.set()
        return {"status": "completed", "completed_books": 3}

    def fake_stage1_book(**kwargs):
        nonlocal active_stage1, max_active_stage1
        assert stage0_done.is_set()
        book_name = kwargs["book_name"]
        with active_lock:
            active_stage1 += 1
            max_active_stage1 = max(max_active_stage1, active_stage1)
        try:
            time.sleep(0.05)
            book_root = workspace_root / book_name
            manifest_path = book_root / "01_manifest" / "stage1_manifest.json"
            question_dir = book_root / "00_cut_raw_image" / "question_pages"
            answer_dir = book_root / "00_cut_raw_image" / "answer_pages"
            question_dir.mkdir(parents=True, exist_ok=True)
            answer_dir.mkdir(parents=True, exist_ok=True)
            write_json(
                manifest_path,
                {
                    "book_name": book_name,
                    "status": "completed",
                    "docs": [
                        {"doc_kind": "question", "doc_dir": str(question_dir)},
                        {"doc_kind": "answer", "doc_dir": str(answer_dir)},
                    ],
                },
            )
            return {
                "book_name": book_name,
                "status": "completed",
                "manifest_path": manifest_path,
                "record_path": book_root / "01_manifest" / "stage1_record.json",
            }
        finally:
            with active_lock:
                active_stage1 -= 1

    def fake_stage2(book_root: Path, **kwargs):
        skeleton_md = book_root / "02_dictionary" / f"{book_root.name}_习题_目录文档骨架.md"
        skeleton_md.parent.mkdir(parents=True, exist_ok=True)
        skeleton_md.write_text("# skeleton", encoding="utf-8")
        return {"status": "completed", "skeleton_markdown_path": str(skeleton_md)}

    def fake_stage3(**kwargs):
        output_dir = workspace_root / kwargs["book_name"] / "03_transcription"
        output_dir.mkdir(parents=True, exist_ok=True)
        return {"status": "completed", "output_dir": str(output_dir)}

    def fake_stage4(**kwargs):
        return {"status": "completed", "exact_count": 2}

    def fake_stage5(**kwargs):
        output_dir = workspace_root / kwargs["output_dir"].parent.name / "result" / kwargs["output_dir"].parent.name
        return {"status": "completed", "output_dir": str(output_dir), "pair_count": 2}

    monkeypatch.setattr("pipeline.manager.run_stage0_source_root", fake_stage0)
    monkeypatch.setattr("pipeline.manager.discover_books", lambda path: books)
    monkeypatch.setattr("pipeline.manager.run_stage1_book", fake_stage1_book)
    monkeypatch.setattr("pipeline.manager.run_stage2_book_root", fake_stage2)
    monkeypatch.setattr("pipeline.manager.run_stage3_explicit_inputs", fake_stage3)
    monkeypatch.setattr("pipeline.manager.run_stage4_match", fake_stage4)
    monkeypatch.setattr("pipeline.manager.run_stage5", fake_stage5)

    manager = PipelineRunManager()
    initial = manager.start_run(
        source_root=source_root,
        workspace_root=workspace_root,
        include_stage0=True,
        stage0_workers=4,
        max_parallel_books=2,
    )

    final_state = _wait_for_terminal_run(manager, initial["run_id"])
    assert final_state["status"] == "completed"
    assert max_active_stage1 <= 2
    assert final_state["book_status_counts"]["completed"] == 3


def test_task_board_manager_scans_tasks_and_writes_runtime_files(tmp_path: Path, monkeypatch) -> None:
    source_root = tmp_path / "source"
    workspace_root = tmp_path / "workspace"
    source_root.mkdir()
    workspace_root.mkdir()

    alpha_dir = source_root / "Alpha"
    alpha_dir.mkdir()
    (alpha_dir / "Alpha_question.pdf").write_text("q", encoding="utf-8")
    (alpha_dir / "Alpha_answer.pdf").write_text("a", encoding="utf-8")

    beta_dir = source_root / "Beta"
    beta_dir.mkdir()
    (beta_dir / "Beta_question.pdf").write_text("q", encoding="utf-8")

    (source_root / "raw_input.pdf").write_text("pdf", encoding="utf-8")

    stage1_active = 0
    stage1_max_active = 0
    stage1_lock = threading.Lock()

    def fake_stage1(**kwargs):
        nonlocal stage1_active, stage1_max_active
        book_name = kwargs["book_name"]
        book_root = workspace_root / book_name
        raw_root = book_root / "00_cut_raw_image"
        manifest_root = book_root / "01_manifest"
        raw_root.mkdir(parents=True, exist_ok=True)
        manifest_root.mkdir(parents=True, exist_ok=True)
        with stage1_lock:
            stage1_active += 1
            stage1_max_active = max(stage1_max_active, stage1_active)
        try:
            time.sleep(0.05)
            question_dir = raw_root / f"{book_name}_{DocKind.QUESTION.cn_suffix}"
            answer_dir = raw_root / f"{book_name}_{DocKind.ANSWER.cn_suffix}"
            catalogue_dir = raw_root / f"{book_name}_目录"
            question_dir.mkdir(parents=True, exist_ok=True)
            answer_dir.mkdir(parents=True, exist_ok=True)
            catalogue_dir.mkdir(parents=True, exist_ok=True)
            (question_dir / "page_0001.png").write_text("q", encoding="utf-8")
            (answer_dir / "page_0001.png").write_text("a", encoding="utf-8")
            (catalogue_dir / "page_0001.png").write_text("catalogue", encoding="utf-8")
            manifest_path = manifest_root / "stage1_manifest.json"
            record_path = manifest_root / "stage1_record.json"
            write_json(
                manifest_path,
                {
                    "book_name": book_name,
                    "status": "completed",
                    "docs": [
                        {"doc_kind": "question", "doc_dir": str(question_dir)},
                        {"doc_kind": "answer", "doc_dir": str(answer_dir)},
                    ],
                },
            )
            write_json(
                record_path,
                {
                    "status": "completed",
                    "record_path": str(record_path),
                    "doc_count": 2,
                    "completed_doc_count": 2,
                    "warning_count": 0,
                    "docs": {
                        "question": {"status": "completed"},
                        "answer": {"status": "completed"},
                    },
                },
            )
            return {
                "status": "completed",
                "manifest_path": manifest_path,
                "record_path": record_path,
                "summary_path": manifest_root / "stage1_summary.json",
            }
        finally:
            with stage1_lock:
                stage1_active -= 1

    def fake_stage2(book_root: Path, **kwargs):
        output_dir = book_root / "02_dictionary"
        output_dir.mkdir(parents=True, exist_ok=True)
        skeleton_md = output_dir / f"{book_root.name}_习题_目录文档骨架.md"
        skeleton_md.write_text("# skeleton", encoding="utf-8")
        record_path = output_dir / "stage2_record.json"
        write_json(
            record_path,
            {
                "overall_status": "completed",
                "warning_count": 0,
                "summary": {
                    "status": "completed",
                    "output_dir": str(output_dir),
                    "record_path": str(record_path),
                    "skeleton_markdown_path": str(skeleton_md),
                },
            },
        )
        return {
            "status": "completed",
            "output_dir": str(output_dir),
            "record_path": str(record_path),
            "skeleton_markdown_path": str(skeleton_md),
        }

    def fake_stage3(**kwargs):
        book_name = kwargs["book_name"]
        output_dir = workspace_root / book_name / "03_transcription"
        output_dir.mkdir(parents=True, exist_ok=True)
        record_path = output_dir / "stage3_record.json"
        question_md = output_dir / f"{book_name}_question.md"
        answer_md = output_dir / f"{book_name}_answer.md"
        question_md.write_text("# q", encoding="utf-8")
        answer_md.write_text("# a", encoding="utf-8")
        run_signature = {
            "book_name": book_name,
            "question_dir": str(kwargs["question_dir"]),
            "answer_dir": str(kwargs["answer_dir"]),
            "skeleton_md": str(kwargs["skeleton_md"]),
            "max_question_pages": None,
            "max_answer_pages": None,
        }
        write_json(
            record_path,
            {
                "overall_status": "completed",
                "run_signature": run_signature,
                "summary": {
                    "status": "completed",
                    "output_dir": str(output_dir),
                    "record_path": str(record_path),
                    "question_markdown_path": str(question_md),
                    "answer_markdown_path": str(answer_md),
                    "figure_assets_path": str(output_dir / "figure_assets.json"),
                    "question_page_count": 1,
                    "answer_page_count": 1,
                    "question_step_count": 1,
                    "answer_step_count": 1,
                    "warning_count": 0,
                },
            },
        )
        write_json(output_dir / "question_checkpoint.json", {"run_signature": run_signature, "next_page_index": 1})
        write_json(output_dir / "answer_checkpoint.json", {"run_signature": run_signature, "next_page_index": 1})
        write_json(output_dir / "figure_assets.json", [])
        return {
            "status": "completed",
            "output_dir": str(output_dir),
            "record_path": str(record_path),
            "question_markdown_path": str(question_md),
            "answer_markdown_path": str(answer_md),
        }

    def fake_stage4(**kwargs):
        output_dir = kwargs["output_dir"]
        book_root = output_dir.parent
        match_dir = book_root / "05_match"
        match_dir.mkdir(parents=True, exist_ok=True)
        (match_dir / "source_snapshot").mkdir(parents=True, exist_ok=True)
        record_path = match_dir / "match_record.json"
        checkpoint_path = match_dir / "match_checkpoint.json"
        write_json(match_dir / "source_snapshot_manifest.json", {"stage3_run_signature": {"book_name": book_root.name}})
        write_json(
            record_path,
            {
                "stage3_run_signature": {"book_name": book_root.name},
                "stage4_policy_version": "test",
                "prompt_versions": {},
                "state": {},
                "status": "completed",
                "matches": [],
                "pending": [],
                "unresolved": [],
                "warnings": [],
            },
        )
        write_json(
            checkpoint_path,
            {
                "stage3_run_signature": {"book_name": book_root.name},
                "stage4_policy_version": "test",
                "prompt_versions": {},
                "state": {},
                "finished": True,
            },
        )
        write_json(match_dir / "matched_pairs.json", [])
        (match_dir / "matched_preview.md").write_text("# preview", encoding="utf-8")
        return {
            "status": "completed",
            "record_path": str(record_path),
            "checkpoint_path": str(checkpoint_path),
            "matched_pairs_path": str(match_dir / "matched_pairs.json"),
            "matched_preview_path": str(match_dir / "matched_preview.md"),
            "exact_count": 0,
            "probable_count": 0,
        }

    def fake_stage5(**kwargs):
        output_dir = kwargs["output_dir"]
        book_root = output_dir.parent
        result_dir = book_root.parent.parent / "result" / book_root.name
        result_dir.mkdir(parents=True, exist_ok=True)
        record_path = result_dir / "stage5_record.json"
        aggregated_json_path = result_dir / "export.json"
        preview_path = result_dir / "preview.md"
        write_json(
            record_path,
            {
                "status": "completed",
                "warning_count": 0,
                "summary": {
                    "status": "completed",
                    "output_dir": str(result_dir),
                    "record_path": str(record_path),
                    "aggregated_json_path": str(aggregated_json_path),
                    "preview_path": str(preview_path),
                    "pair_count": 0,
                },
            },
        )
        write_json(aggregated_json_path, {"book_name": book_root.name, "pair_count": 0, "pairs": []})
        preview_path.write_text("# preview", encoding="utf-8")
        return {
            "status": "completed",
            "output_dir": str(result_dir),
            "record_path": str(record_path),
            "aggregated_json_path": str(aggregated_json_path),
            "preview_path": str(preview_path),
            "pair_count": 0,
        }

    monkeypatch.setattr("pipeline.task_manager.run_stage1_book", fake_stage1)
    monkeypatch.setattr("pipeline.task_manager.run_stage2_book_root", fake_stage2)
    monkeypatch.setattr("pipeline.task_manager.run_stage3_explicit_inputs", fake_stage3)
    monkeypatch.setattr("pipeline.task_manager.run_stage4_match", fake_stage4)
    monkeypatch.setattr("pipeline.task_manager.run_stage5", fake_stage5)

    manager = TaskBoardManager(max_parallel_tasks=2)
    board = manager.get_board(source_root=source_root, workspace_root=workspace_root)
    statuses = {task["task_id"]: task["readiness_status"] for task in board["tasks"]}
    assert statuses["Alpha"] == "ready_full"
    assert statuses["Beta"] == "ready_partial"
    assert statuses["raw_input.pdf"] == "gray_disabled"
    assert board["runtime_settings"] == {"stage0_parallelism": 1, "task_parallelism": 2}

    assert manager.update_runtime_settings(task_parallelism=1) == {"stage0_parallelism": 1, "task_parallelism": 1}

    result = manager.run_tasks_bulk(source_root=source_root, workspace_root=workspace_root, task_ids=["Alpha"])
    assert result["accepted_task_ids"] == ["Alpha"]
    alpha = _wait_for_terminal_task(manager, "Alpha", source_root=source_root, workspace_root=workspace_root)
    assert alpha["status"] == "completed"
    assert stage1_max_active <= 1
    assert (workspace_root / "Alpha" / "_task" / "task_state.json").exists()
    assert (workspace_root / "Alpha" / "_task" / "task_events.jsonl").exists()
    assert (workspace_root / "Alpha" / "_task" / "exception_report.json").exists()
    assert alpha["runtime"]["stage5"]["status"] == "completed"
    assert alpha["event_count"] >= 6


def test_task_board_manager_stage0_is_always_single_threaded(tmp_path: Path, monkeypatch) -> None:
    source_root = tmp_path / "source"
    workspace_root = tmp_path / "workspace"
    source_root.mkdir()
    workspace_root.mkdir()

    observed: dict[str, int] = {}
    finished = threading.Event()

    def fake_stage0(source_root: Path, **kwargs):
        observed["workers"] = kwargs["workers"]
        finished.set()
        return {"status": "completed"}

    monkeypatch.setattr("pipeline.task_manager.run_stage0_source_root", fake_stage0)

    manager = TaskBoardManager(max_parallel_tasks=4)
    manager.run_stage0(source_root=source_root, workspace_root=workspace_root, workers=9)

    assert finished.wait(timeout=1.0)
    assert observed["workers"] == 1
    assert manager.get_runtime_settings() == {"stage0_parallelism": 1, "task_parallelism": 4}


def test_task_board_manager_allows_from_stage2_without_existing_stage3_outputs(tmp_path: Path, monkeypatch) -> None:
    source_root = tmp_path / "source"
    workspace_root = tmp_path / "workspace"
    source_root.mkdir()
    workspace_root.mkdir()

    alpha_dir = source_root / "Alpha"
    alpha_dir.mkdir()
    (alpha_dir / "Alpha_question.pdf").write_text("q", encoding="utf-8")
    (alpha_dir / "Alpha_answer.pdf").write_text("a", encoding="utf-8")

    book_root = workspace_root / "Alpha"
    raw_root = book_root / "00_cut_raw_image"
    manifest_root = book_root / "01_manifest"
    question_dir = raw_root / f"Alpha_{DocKind.QUESTION.cn_suffix}"
    answer_dir = raw_root / f"Alpha_{DocKind.ANSWER.cn_suffix}"
    catalogue_dir = raw_root / "Alpha_\u76ee\u5f55"
    question_dir.mkdir(parents=True, exist_ok=True)
    answer_dir.mkdir(parents=True, exist_ok=True)
    catalogue_dir.mkdir(parents=True, exist_ok=True)
    (question_dir / "page_0001.png").write_text("q", encoding="utf-8")
    (answer_dir / "page_0001.png").write_text("a", encoding="utf-8")
    (catalogue_dir / "page_0001.png").write_text("catalogue", encoding="utf-8")
    manifest_root.mkdir(parents=True, exist_ok=True)
    write_json(
        manifest_root / "stage1_manifest.json",
        {
            "book_name": "Alpha",
            "status": "completed",
            "docs": [
                {"doc_kind": "question", "doc_dir": str(question_dir)},
                {"doc_kind": "answer", "doc_dir": str(answer_dir)},
            ],
        },
    )
    write_json(
        manifest_root / "stage1_record.json",
        {
            "status": "completed",
            "record_path": str(manifest_root / "stage1_record.json"),
            "doc_count": 2,
            "completed_doc_count": 2,
            "warning_count": 0,
            "docs": {
                "question": {"status": "completed"},
                "answer": {"status": "completed"},
            },
        },
    )

    stage_calls: list[str] = []

    def fake_stage2(book_root: Path, **kwargs):
        stage_calls.append("stage2")
        output_dir = book_root / "02_dictionary"
        output_dir.mkdir(parents=True, exist_ok=True)
        skeleton_md = output_dir / "skeleton.md"
        skeleton_md.write_text("# skeleton", encoding="utf-8")
        record_path = output_dir / "stage2_record.json"
        write_json(
            record_path,
            {
                "overall_status": "completed",
                "warning_count": 0,
                "summary": {
                    "status": "completed",
                    "output_dir": str(output_dir),
                    "record_path": str(record_path),
                    "skeleton_markdown_path": str(skeleton_md),
                },
            },
        )
        return {
            "status": "completed",
            "output_dir": str(output_dir),
            "record_path": str(record_path),
            "skeleton_markdown_path": str(skeleton_md),
        }

    def fake_stage3(**kwargs):
        stage_calls.append("stage3")
        output_dir = workspace_root / kwargs["book_name"] / "03_transcription"
        output_dir.mkdir(parents=True, exist_ok=True)
        record_path = output_dir / "stage3_record.json"
        question_md = output_dir / "Alpha_question.md"
        answer_md = output_dir / "Alpha_answer.md"
        question_md.write_text("# q", encoding="utf-8")
        answer_md.write_text("# a", encoding="utf-8")
        run_signature = {
            "book_name": kwargs["book_name"],
            "question_dir": str(kwargs["question_dir"]),
            "answer_dir": str(kwargs["answer_dir"]),
            "skeleton_md": str(kwargs["skeleton_md"]),
        }
        write_json(
            record_path,
            {
                "overall_status": "completed",
                "run_signature": run_signature,
                "summary": {
                    "status": "completed",
                    "output_dir": str(output_dir),
                    "record_path": str(record_path),
                    "question_markdown_path": str(question_md),
                    "answer_markdown_path": str(answer_md),
                    "figure_assets_path": str(output_dir / "figure_assets.json"),
                    "warning_count": 0,
                },
            },
        )
        write_json(output_dir / "question_checkpoint.json", {"run_signature": run_signature, "next_page_index": 1})
        write_json(output_dir / "answer_checkpoint.json", {"run_signature": run_signature, "next_page_index": 1})
        write_json(output_dir / "figure_assets.json", [])
        return {
            "status": "completed",
            "output_dir": str(output_dir),
            "record_path": str(record_path),
            "question_markdown_path": str(question_md),
            "answer_markdown_path": str(answer_md),
        }

    def fake_stage4(**kwargs):
        stage_calls.append("stage4")
        match_dir = kwargs["output_dir"].parent / "05_match"
        match_dir.mkdir(parents=True, exist_ok=True)
        (match_dir / "source_snapshot").mkdir(parents=True, exist_ok=True)
        record_path = match_dir / "match_record.json"
        checkpoint_path = match_dir / "match_checkpoint.json"
        write_json(match_dir / "source_snapshot_manifest.json", {"stage3_run_signature": {"book_name": "Alpha"}})
        write_json(
            record_path,
            {
                "stage3_run_signature": {"book_name": "Alpha"},
                "stage4_policy_version": "test",
                "prompt_versions": {},
                "state": {},
                "status": "completed",
                "matches": [],
                "pending": [],
                "unresolved": [],
                "warnings": [],
            },
        )
        write_json(
            checkpoint_path,
            {
                "stage3_run_signature": {"book_name": "Alpha"},
                "stage4_policy_version": "test",
                "prompt_versions": {},
                "state": {},
                "finished": True,
            },
        )
        write_json(match_dir / "matched_pairs.json", [])
        (match_dir / "matched_preview.md").write_text("# preview", encoding="utf-8")
        return {
            "status": "completed",
            "record_path": str(record_path),
            "checkpoint_path": str(checkpoint_path),
            "matched_pairs_path": str(match_dir / "matched_pairs.json"),
            "matched_preview_path": str(match_dir / "matched_preview.md"),
            "exact_count": 0,
            "probable_count": 0,
        }

    def fake_stage5(**kwargs):
        stage_calls.append("stage5")
        output_dir = kwargs["output_dir"]
        book_root = output_dir.parent
        result_dir = book_root.parent.parent / "result" / book_root.name
        result_dir.mkdir(parents=True, exist_ok=True)
        record_path = result_dir / "stage5_record.json"
        aggregated_json_path = result_dir / "export.json"
        preview_path = result_dir / "preview.md"
        write_json(
            record_path,
            {
                "status": "completed",
                "warning_count": 0,
                "summary": {
                    "status": "completed",
                    "output_dir": str(result_dir),
                    "record_path": str(record_path),
                    "aggregated_json_path": str(aggregated_json_path),
                    "preview_path": str(preview_path),
                    "pair_count": 0,
                },
            },
        )
        write_json(aggregated_json_path, {"book_name": "Alpha", "pair_count": 0, "pairs": []})
        preview_path.write_text("# preview", encoding="utf-8")
        return {
            "status": "completed",
            "output_dir": str(result_dir),
            "record_path": str(record_path),
            "aggregated_json_path": str(aggregated_json_path),
            "preview_path": str(preview_path),
            "pair_count": 0,
        }

    monkeypatch.setattr("pipeline.task_manager.run_stage2_book_root", fake_stage2)
    monkeypatch.setattr("pipeline.task_manager.run_stage3_explicit_inputs", fake_stage3)
    monkeypatch.setattr("pipeline.task_manager.run_stage4_match", fake_stage4)
    monkeypatch.setattr("pipeline.task_manager.run_stage5", fake_stage5)

    manager = TaskBoardManager(max_parallel_tasks=2)
    manager.run_task(
        task_id="Alpha",
        source_root=source_root,
        workspace_root=workspace_root,
        action_mode="from_stage",
        stage="stage2",
    )

    alpha = _wait_for_terminal_task(manager, "Alpha", source_root=source_root, workspace_root=workspace_root)
    assert alpha["status"] == "completed"
    assert stage_calls == ["stage2", "stage3", "stage4", "stage5"]


def test_task_board_manager_allows_stage5_with_only_stage3_outputs(tmp_path: Path) -> None:
    source_root = tmp_path / "source"
    workspace_root = tmp_path / "workspace"
    source_root.mkdir()
    workspace_root.mkdir()

    alpha_dir = source_root / "Alpha"
    alpha_dir.mkdir()
    (alpha_dir / "Alpha_question.pdf").write_text("q", encoding="utf-8")
    (alpha_dir / "Alpha_answer.pdf").write_text("a", encoding="utf-8")

    output_dir = workspace_root / "Alpha" / "03_transcription"
    output_dir.mkdir(parents=True, exist_ok=True)
    (output_dir / "Alpha_习题_完整转录.md").write_text("# q\n", encoding="utf-8")
    (output_dir / "Alpha_答案_完整转录.md").write_text("# a\n", encoding="utf-8")
    (output_dir / "Alpha_习题_目录文档骨架.md").write_text("# skeleton\n", encoding="utf-8")
    (output_dir / "figures" / "question").mkdir(parents=True, exist_ok=True)
    (output_dir / "figures" / "question" / "page_0001_0001.png").write_bytes(b"img")
    write_json(
        output_dir / "stage3_record.json",
        {
            "overall_status": "completed",
            "summary": {
                "output_dir": str(output_dir),
                "question_markdown_path": str(output_dir / "Alpha_习题_完整转录.md"),
                "answer_markdown_path": str(output_dir / "Alpha_答案_完整转录.md"),
                "figure_assets_path": str(output_dir / "figure_assets.json"),
            },
            "warnings": [],
            "phase_results": {},
        },
    )

    manager = TaskBoardManager(max_parallel_tasks=1)
    before = manager.get_task("Alpha", source_root=source_root, workspace_root=workspace_root)
    assert before["stages"]["stage5"]["available"] is True

    manager.run_task(
        task_id="Alpha",
        source_root=source_root,
        workspace_root=workspace_root,
        action_mode="stage_only",
        stage="stage5",
    )

    alpha = _wait_for_terminal_task(manager, "Alpha", source_root=source_root, workspace_root=workspace_root)
    assert alpha["status"] == "completed"
    assert alpha["runtime"]["stage5"]["status"] == "completed"
    assert alpha["runtime"]["stage5"]["export_mode"] == "stage3_only"
    expected_full_transcription_dir = tmp_path / "result" / "Alpha" / "整本书转录"
    assert alpha["runtime"]["stage5"]["full_transcription_dir"] == str(expected_full_transcription_dir)
    assert (expected_full_transcription_dir / "Alpha_习题_完整转录.md").exists()


def test_task_board_manager_supports_stop_and_clear_stage_actions(tmp_path: Path, monkeypatch) -> None:
    source_root = tmp_path / "source"
    workspace_root = tmp_path / "workspace"
    source_root.mkdir()
    workspace_root.mkdir()

    alpha_dir = source_root / "Alpha"
    alpha_dir.mkdir()
    (alpha_dir / "Alpha_question.pdf").write_text("q", encoding="utf-8")
    (alpha_dir / "Alpha_answer.pdf").write_text("a", encoding="utf-8")

    stage1_started = threading.Event()
    stage2_calls = 0

    def fake_stage1(**kwargs):
        book_name = kwargs["book_name"]
        book_root = workspace_root / book_name
        raw_root = book_root / "00_cut_raw_image"
        manifest_root = book_root / "01_manifest"
        raw_root.mkdir(parents=True, exist_ok=True)
        manifest_root.mkdir(parents=True, exist_ok=True)
        stage1_started.set()
        time.sleep(0.15)
        question_dir = raw_root / f"{book_name}_{DocKind.QUESTION.cn_suffix}"
        answer_dir = raw_root / f"{book_name}_{DocKind.ANSWER.cn_suffix}"
        catalogue_dir = raw_root / f"{book_name}_目录"
        question_dir.mkdir(parents=True, exist_ok=True)
        answer_dir.mkdir(parents=True, exist_ok=True)
        catalogue_dir.mkdir(parents=True, exist_ok=True)
        (question_dir / "page_0001.png").write_text("q", encoding="utf-8")
        (answer_dir / "page_0001.png").write_text("a", encoding="utf-8")
        (catalogue_dir / "page_0001.png").write_text("catalogue", encoding="utf-8")
        manifest_path = manifest_root / "stage1_manifest.json"
        record_path = manifest_root / "stage1_record.json"
        write_json(
            manifest_path,
            {
                "book_name": book_name,
                "status": "completed",
                "docs": [
                    {"doc_kind": "question", "doc_dir": str(question_dir)},
                    {"doc_kind": "answer", "doc_dir": str(answer_dir)},
                ],
            },
        )
        write_json(
            record_path,
            {
                "status": "completed",
                "record_path": str(record_path),
                "doc_count": 2,
                "completed_doc_count": 2,
                "warning_count": 0,
                "docs": {
                    "question": {"status": "completed"},
                    "answer": {"status": "completed"},
                },
            },
        )
        return {
            "status": "completed",
            "manifest_path": manifest_path,
            "record_path": record_path,
            "summary_path": manifest_root / "stage1_summary.json",
        }

    def fake_stage2(book_root: Path, **kwargs):
        nonlocal stage2_calls
        stage2_calls += 1
        raise AssertionError("stage2 should not be reached after stop request")

    monkeypatch.setattr("pipeline.task_manager.run_stage1_book", fake_stage1)
    monkeypatch.setattr("pipeline.task_manager.run_stage2_book_root", fake_stage2)

    manager = TaskBoardManager(max_parallel_tasks=1)
    manager.run_task(
        task_id="Alpha",
        source_root=source_root,
        workspace_root=workspace_root,
        action_mode="full",
    )

    assert stage1_started.wait(timeout=1.0)
    stop_payload = manager.request_stop_task_stage(
        task_id="Alpha",
        source_root=source_root,
        workspace_root=workspace_root,
        stage="stage1",
    )
    assert stop_payload["current_action"]["stop_requested"] is True

    alpha = _wait_for_terminal_task(manager, "Alpha", source_root=source_root, workspace_root=workspace_root)
    assert alpha["status"] == "stopped"
    assert stage2_calls == 0

    cleared = manager.clear_task_stage(
        task_id="Alpha",
        source_root=source_root,
        workspace_root=workspace_root,
        stage="stage1",
    )
    assert cleared["status"] == "ready_full"
    assert not (workspace_root / "Alpha" / "00_cut_raw_image").exists()
    assert not (workspace_root / "Alpha" / "01_manifest").exists()


def test_task_board_manager_stops_stage3_during_execution(tmp_path: Path, monkeypatch) -> None:
    source_root = tmp_path / "source"
    workspace_root = tmp_path / "workspace"
    source_root.mkdir()
    workspace_root.mkdir()

    alpha_dir = source_root / "Alpha"
    alpha_dir.mkdir()
    (alpha_dir / "Alpha_question.pdf").write_text("q", encoding="utf-8")
    (alpha_dir / "Alpha_answer.pdf").write_text("a", encoding="utf-8")

    stage3_started = threading.Event()

    def fake_stage1(**kwargs):
        book_name = kwargs["book_name"]
        book_root = workspace_root / book_name
        raw_root = book_root / "00_cut_raw_image"
        manifest_root = book_root / "01_manifest"
        raw_root.mkdir(parents=True, exist_ok=True)
        manifest_root.mkdir(parents=True, exist_ok=True)
        question_dir = raw_root / "question_pages"
        answer_dir = raw_root / "answer_pages"
        catalogue_dir = raw_root / f"{book_name}_\u76ee\u5f55"
        question_dir.mkdir(parents=True, exist_ok=True)
        answer_dir.mkdir(parents=True, exist_ok=True)
        catalogue_dir.mkdir(parents=True, exist_ok=True)
        (question_dir / "page_0001.png").write_text("q", encoding="utf-8")
        (answer_dir / "page_0001.png").write_text("a", encoding="utf-8")
        (catalogue_dir / "page_0001.png").write_text("catalogue", encoding="utf-8")
        manifest_path = manifest_root / "stage1_manifest.json"
        record_path = manifest_root / "stage1_record.json"
        write_json(
            manifest_path,
            {
                "book_name": book_name,
                "status": "completed",
                "docs": [
                    {"doc_kind": "question", "doc_dir": str(question_dir)},
                    {"doc_kind": "answer", "doc_dir": str(answer_dir)},
                ],
            },
        )
        write_json(
            record_path,
            {
                "status": "completed",
                "record_path": str(record_path),
                "doc_count": 2,
                "completed_doc_count": 2,
                "warning_count": 0,
                "docs": {
                    "question": {"status": "completed"},
                    "answer": {"status": "completed"},
                },
            },
        )
        return {
            "status": "completed",
            "manifest_path": manifest_path,
            "record_path": record_path,
            "summary_path": manifest_root / "stage1_summary.json",
        }

    def fake_stage2(book_root: Path, **kwargs):
        output_dir = book_root / "02_dictionary"
        output_dir.mkdir(parents=True, exist_ok=True)
        skeleton_md = output_dir / "skeleton.md"
        skeleton_md.write_text("# skeleton", encoding="utf-8")
        record_path = output_dir / "stage2_record.json"
        write_json(
            record_path,
            {
                "overall_status": "completed",
                "warning_count": 0,
                "summary": {
                    "status": "completed",
                    "output_dir": str(output_dir),
                    "record_path": str(record_path),
                    "skeleton_markdown_path": str(skeleton_md),
                },
            },
        )
        return {
            "status": "completed",
            "output_dir": str(output_dir),
            "record_path": str(record_path),
            "skeleton_markdown_path": str(skeleton_md),
        }

    def fake_stage3(**kwargs):
        should_stop = kwargs["should_stop"]
        stage3_started.set()
        deadline = time.time() + 2.0
        while time.time() < deadline:
            if should_stop():
                raise Stage3StopRequested("fake stage3 observed stop request")
            time.sleep(0.01)
        raise AssertionError("stage3 stop request was not observed")

    def fake_stage4(**kwargs):
        raise AssertionError("stage4 should not be reached after stopping stage3")

    monkeypatch.setattr("pipeline.task_manager.run_stage1_book", fake_stage1)
    monkeypatch.setattr("pipeline.task_manager.run_stage2_book_root", fake_stage2)
    monkeypatch.setattr("pipeline.task_manager.run_stage3_explicit_inputs", fake_stage3)
    monkeypatch.setattr("pipeline.task_manager.run_stage4_match", fake_stage4)

    manager = TaskBoardManager(max_parallel_tasks=1)
    manager.run_task(
        task_id="Alpha",
        source_root=source_root,
        workspace_root=workspace_root,
        action_mode="full",
    )

    assert stage3_started.wait(timeout=1.0)
    stop_payload = manager.request_stop_task_stage(
        task_id="Alpha",
        source_root=source_root,
        workspace_root=workspace_root,
        stage="stage3",
    )
    assert stop_payload["current_action"]["stop_requested"] is True

    alpha = _wait_for_terminal_task(manager, "Alpha", source_root=source_root, workspace_root=workspace_root)
    assert alpha["status"] == "stopped"


def test_task_board_manager_stops_stage4_during_execution(tmp_path: Path, monkeypatch) -> None:
    source_root = tmp_path / "source"
    workspace_root = tmp_path / "workspace"
    source_root.mkdir()
    workspace_root.mkdir()

    alpha_dir = source_root / "Alpha"
    alpha_dir.mkdir()
    (alpha_dir / "Alpha_question.pdf").write_text("q", encoding="utf-8")
    (alpha_dir / "Alpha_answer.pdf").write_text("a", encoding="utf-8")

    book_root = workspace_root / "Alpha"
    output_dir = book_root / "03_transcription"
    output_dir.mkdir(parents=True, exist_ok=True)
    question_md = output_dir / "Alpha_question.md"
    answer_md = output_dir / "Alpha_answer.md"
    question_md.write_text("# question", encoding="utf-8")
    answer_md.write_text("# answer", encoding="utf-8")

    run_signature = {
        "book_name": "Alpha",
        "question_dir": str(book_root / "00_cut_raw_image" / "question_pages"),
        "answer_dir": str(book_root / "00_cut_raw_image" / "answer_pages"),
        "skeleton_md": str(book_root / "02_dictionary" / "skeleton.md"),
    }
    record_path = output_dir / "stage3_record.json"
    write_json(
        record_path,
        {
            "overall_status": "completed",
            "run_signature": run_signature,
            "summary": {
                "status": "completed",
                "output_dir": str(output_dir),
                "record_path": str(record_path),
                "question_markdown_path": str(question_md),
                "answer_markdown_path": str(answer_md),
                "figure_assets_path": str(output_dir / "figure_assets.json"),
                "warning_count": 0,
            },
        },
    )
    write_json(output_dir / "question_checkpoint.json", {"run_signature": run_signature, "next_page_index": 1})
    write_json(output_dir / "answer_checkpoint.json", {"run_signature": run_signature, "next_page_index": 1})
    write_json(output_dir / "figure_assets.json", [])

    stage4_started = threading.Event()

    def fake_stage4(**kwargs):
        should_stop = kwargs["should_stop"]
        stage4_started.set()
        match_dir = kwargs["output_dir"].parent / "05_match"
        match_dir.mkdir(parents=True, exist_ok=True)
        (match_dir / "source_snapshot").mkdir(parents=True, exist_ok=True)
        checkpoint_path = match_dir / "match_checkpoint.json"
        preview_path = match_dir / "matched_preview.md"
        pairs_path = match_dir / "matched_pairs.json"
        manifest_path = match_dir / "source_snapshot_manifest.json"
        record_path = match_dir / "match_record.json"
        preview_path.write_text("# preview", encoding="utf-8")
        write_json(pairs_path, [])
        write_json(manifest_path, {"stage3_run_signature": {"book_name": "Alpha"}})
        deadline = time.time() + 2.0
        while time.time() < deadline:
            if should_stop():
                write_json(
                    record_path,
                    {
                        "stage3_run_signature": {"book_name": "Alpha"},
                        "stage4_policy_version": "test",
                        "prompt_versions": {},
                        "state": {},
                        "status": "stopped",
                        "matches": [],
                        "pending": [],
                        "unresolved": [],
                        "warnings": [],
                    },
                )
                write_json(
                    checkpoint_path,
                    {
                        "stage3_run_signature": {"book_name": "Alpha"},
                        "stage4_policy_version": "test",
                        "prompt_versions": {},
                        "state": {},
                        "finished": False,
                    },
                )
                return {
                    "status": "stopped",
                    "record_path": str(record_path),
                    "checkpoint_path": str(checkpoint_path),
                    "matched_pairs_path": str(pairs_path),
                    "matched_preview_path": str(preview_path),
                    "source_snapshot_dir": str(match_dir / "source_snapshot"),
                    "source_snapshot_manifest_path": str(manifest_path),
                    "exact_count": 0,
                    "probable_count": 0,
                }
            time.sleep(0.01)
        raise AssertionError("stage4 stop request was not observed")

    monkeypatch.setattr("pipeline.task_manager.run_stage4_match", fake_stage4)

    manager = TaskBoardManager(max_parallel_tasks=1)
    manager.run_task(
        task_id="Alpha",
        source_root=source_root,
        workspace_root=workspace_root,
        action_mode="from_stage",
        stage="stage4",
    )

    assert stage4_started.wait(timeout=1.0)
    stop_payload = manager.request_stop_task_stage(
        task_id="Alpha",
        source_root=source_root,
        workspace_root=workspace_root,
        stage="stage4",
    )
    assert stop_payload["current_action"]["stop_requested"] is True

    alpha = _wait_for_terminal_task(manager, "Alpha", source_root=source_root, workspace_root=workspace_root)
    assert alpha["status"] == "stopped"
    assert alpha["runtime"]["stage4"]["status"] == "stopped"


def test_task_board_manager_can_continue_from_stopped_stage3(tmp_path: Path, monkeypatch) -> None:
    source_root = tmp_path / "source"
    workspace_root = tmp_path / "workspace"
    source_root.mkdir()
    workspace_root.mkdir()

    alpha_dir = source_root / "Alpha"
    alpha_dir.mkdir()
    (alpha_dir / "Alpha_question.pdf").write_text("q", encoding="utf-8")
    (alpha_dir / "Alpha_answer.pdf").write_text("a", encoding="utf-8")

    stage3_started = threading.Event()
    stage3_call_count = 0
    stage_calls: list[str] = []

    def fake_stage1(**kwargs):
        book_name = kwargs["book_name"]
        book_root = workspace_root / book_name
        raw_root = book_root / "00_cut_raw_image"
        manifest_root = book_root / "01_manifest"
        raw_root.mkdir(parents=True, exist_ok=True)
        manifest_root.mkdir(parents=True, exist_ok=True)
        question_dir = raw_root / "question_pages"
        answer_dir = raw_root / "answer_pages"
        catalogue_dir = raw_root / f"{book_name}_目录"
        question_dir.mkdir(parents=True, exist_ok=True)
        answer_dir.mkdir(parents=True, exist_ok=True)
        catalogue_dir.mkdir(parents=True, exist_ok=True)
        (question_dir / "page_0001.png").write_text("q", encoding="utf-8")
        (answer_dir / "page_0001.png").write_text("a", encoding="utf-8")
        (catalogue_dir / "page_0001.png").write_text("catalogue", encoding="utf-8")
        manifest_path = manifest_root / "stage1_manifest.json"
        record_path = manifest_root / "stage1_record.json"
        write_json(
            manifest_path,
            {
                "book_name": book_name,
                "status": "completed",
                "docs": [
                    {"doc_kind": "question", "doc_dir": str(question_dir)},
                    {"doc_kind": "answer", "doc_dir": str(answer_dir)},
                ],
            },
        )
        write_json(
            record_path,
            {
                "status": "completed",
                "record_path": str(record_path),
                "doc_count": 2,
                "completed_doc_count": 2,
                "warning_count": 0,
                "docs": {
                    "question": {"status": "completed"},
                    "answer": {"status": "completed"},
                },
            },
        )
        return {
            "status": "completed",
            "manifest_path": manifest_path,
            "record_path": record_path,
            "summary_path": manifest_root / "stage1_summary.json",
        }

    def fake_stage2(book_root: Path, **kwargs):
        output_dir = book_root / "02_dictionary"
        output_dir.mkdir(parents=True, exist_ok=True)
        skeleton_md = output_dir / "skeleton.md"
        skeleton_md.write_text("# skeleton", encoding="utf-8")
        record_path = output_dir / "stage2_record.json"
        write_json(
            record_path,
            {
                "overall_status": "completed",
                "warning_count": 0,
                "summary": {
                    "status": "completed",
                    "output_dir": str(output_dir),
                    "record_path": str(record_path),
                    "skeleton_markdown_path": str(skeleton_md),
                },
            },
        )
        return {
            "status": "completed",
            "output_dir": str(output_dir),
            "record_path": str(record_path),
            "skeleton_markdown_path": str(skeleton_md),
        }

    def fake_stage3(**kwargs):
        nonlocal stage3_call_count
        stage3_call_count += 1
        stage_calls.append(f"stage3:{stage3_call_count}")
        output_dir = workspace_root / kwargs["book_name"] / "03_transcription"
        output_dir.mkdir(parents=True, exist_ok=True)
        record_path = output_dir / "stage3_record.json"
        question_checkpoint_path = output_dir / "question_checkpoint.json"
        answer_checkpoint_path = output_dir / "answer_checkpoint.json"
        question_md = output_dir / "Alpha_question.md"
        answer_md = output_dir / "Alpha_answer.md"
        run_signature = {
            "book_name": kwargs["book_name"],
            "question_dir": str(kwargs["question_dir"]),
            "answer_dir": str(kwargs["answer_dir"]),
            "skeleton_md": str(kwargs["skeleton_md"]),
        }

        if stage3_call_count == 1:
            question_md.write_text("# partial question", encoding="utf-8")
            answer_md.write_text("# partial answer", encoding="utf-8")
            write_json(question_checkpoint_path, {"run_signature": run_signature, "next_page_index": 2})
            write_json(answer_checkpoint_path, {"run_signature": run_signature, "next_page_index": 0})
            write_json(
                record_path,
                {
                    "overall_status": "running",
                    "run_signature": run_signature,
                    "summary": {
                        "status": "running",
                        "output_dir": str(output_dir),
                        "record_path": str(record_path),
                        "question_markdown_path": str(question_md),
                        "answer_markdown_path": str(answer_md),
                        "figure_assets_path": str(output_dir / "figure_assets.json"),
                        "question_page_count": 5,
                        "answer_page_count": 5,
                        "question_step_count": 2,
                        "answer_step_count": 0,
                        "warning_count": 0,
                    },
                },
            )
            stage3_started.set()
            deadline = time.time() + 2.0
            while time.time() < deadline:
                if kwargs["should_stop"]():
                    write_json(
                        record_path,
                        {
                            "overall_status": "stopped",
                            "run_signature": run_signature,
                            "summary": {
                                "status": "stopped",
                                "output_dir": str(output_dir),
                                "record_path": str(record_path),
                                "question_markdown_path": str(question_md),
                                "answer_markdown_path": str(answer_md),
                                "figure_assets_path": str(output_dir / "figure_assets.json"),
                                "question_page_count": 5,
                                "answer_page_count": 5,
                                "question_step_count": 2,
                                "answer_step_count": 0,
                                "warning_count": 0,
                            },
                        },
                    )
                    raise Stage3StopRequested("fake stage3 observed stop request")
                time.sleep(0.01)
            raise AssertionError("stage3 stop request was not observed")

        assert kwargs["resume"] is True
        question_md.write_text("# completed question", encoding="utf-8")
        answer_md.write_text("# completed answer", encoding="utf-8")
        write_json(question_checkpoint_path, {"run_signature": run_signature, "next_page_index": 5})
        write_json(answer_checkpoint_path, {"run_signature": run_signature, "next_page_index": 5})
        write_json(output_dir / "figure_assets.json", [])
        write_json(
            record_path,
            {
                "overall_status": "completed",
                "run_signature": run_signature,
                "summary": {
                    "status": "completed",
                    "output_dir": str(output_dir),
                    "record_path": str(record_path),
                    "question_markdown_path": str(question_md),
                    "answer_markdown_path": str(answer_md),
                    "figure_assets_path": str(output_dir / "figure_assets.json"),
                    "question_page_count": 5,
                    "answer_page_count": 5,
                    "question_step_count": 5,
                    "answer_step_count": 5,
                    "warning_count": 0,
                },
            },
        )
        return {
            "status": "completed",
            "output_dir": str(output_dir),
            "record_path": str(record_path),
            "question_markdown_path": str(question_md),
            "answer_markdown_path": str(answer_md),
        }

    def fake_stage4(**kwargs):
        stage_calls.append("stage4")
        match_dir = kwargs["output_dir"].parent / "05_match"
        match_dir.mkdir(parents=True, exist_ok=True)
        (match_dir / "source_snapshot").mkdir(parents=True, exist_ok=True)
        record_path = match_dir / "match_record.json"
        checkpoint_path = match_dir / "match_checkpoint.json"
        write_json(match_dir / "source_snapshot_manifest.json", {"stage3_run_signature": {"book_name": "Alpha"}})
        write_json(
            record_path,
            {
                "stage3_run_signature": {"book_name": "Alpha"},
                "stage4_policy_version": "test",
                "prompt_versions": {},
                "state": {},
                "status": "completed",
                "matches": [],
                "pending": [],
                "unresolved": [],
                "warnings": [],
            },
        )
        write_json(
            checkpoint_path,
            {
                "stage3_run_signature": {"book_name": "Alpha"},
                "stage4_policy_version": "test",
                "prompt_versions": {},
                "state": {},
                "finished": True,
            },
        )
        write_json(match_dir / "matched_pairs.json", [])
        (match_dir / "matched_preview.md").write_text("# preview", encoding="utf-8")
        return {
            "status": "completed",
            "record_path": str(record_path),
            "checkpoint_path": str(checkpoint_path),
            "matched_pairs_path": str(match_dir / "matched_pairs.json"),
            "matched_preview_path": str(match_dir / "matched_preview.md"),
            "exact_count": 0,
            "probable_count": 0,
        }

    def fake_stage5(**kwargs):
        stage_calls.append("stage5")
        output_dir = kwargs["output_dir"]
        book_root = output_dir.parent
        result_dir = book_root.parent.parent / "result" / book_root.name
        result_dir.mkdir(parents=True, exist_ok=True)
        record_path = result_dir / "stage5_record.json"
        aggregated_json_path = result_dir / "export.json"
        preview_path = result_dir / "preview.md"
        write_json(
            record_path,
            {
                "status": "completed",
                "warning_count": 0,
                "summary": {
                    "status": "completed",
                    "output_dir": str(result_dir),
                    "record_path": str(record_path),
                    "aggregated_json_path": str(aggregated_json_path),
                    "preview_path": str(preview_path),
                    "pair_count": 0,
                },
            },
        )
        write_json(aggregated_json_path, {"book_name": "Alpha", "pair_count": 0, "pairs": []})
        preview_path.write_text("# preview", encoding="utf-8")
        return {
            "status": "completed",
            "output_dir": str(result_dir),
            "record_path": str(record_path),
            "aggregated_json_path": str(aggregated_json_path),
            "preview_path": str(preview_path),
            "pair_count": 0,
        }

    monkeypatch.setattr("pipeline.task_manager.run_stage1_book", fake_stage1)
    monkeypatch.setattr("pipeline.task_manager.run_stage2_book_root", fake_stage2)
    monkeypatch.setattr("pipeline.task_manager.run_stage3_explicit_inputs", fake_stage3)
    monkeypatch.setattr("pipeline.task_manager.run_stage4_match", fake_stage4)
    monkeypatch.setattr("pipeline.task_manager.run_stage5", fake_stage5)

    manager = TaskBoardManager(max_parallel_tasks=1)
    manager.run_task(
        task_id="Alpha",
        source_root=source_root,
        workspace_root=workspace_root,
        action_mode="full",
    )

    assert stage3_started.wait(timeout=1.0)
    manager.request_stop_task_stage(
        task_id="Alpha",
        source_root=source_root,
        workspace_root=workspace_root,
        stage="stage3",
    )

    stopped_task = _wait_for_terminal_task(manager, "Alpha", source_root=source_root, workspace_root=workspace_root)
    assert stopped_task["status"] == "stopped"
    assert stopped_task["continue_action"]["available"] is True
    assert stopped_task["continue_action"]["resume_stage"] == "stage3"
    assert stopped_task["continue_action"]["chain"] == ["stage3", "stage4", "stage5"]

    manager.continue_task(
        task_id="Alpha",
        source_root=source_root,
        workspace_root=workspace_root,
    )

    resumed_task = _wait_for_terminal_task(manager, "Alpha", source_root=source_root, workspace_root=workspace_root)
    assert resumed_task["status"] == "completed"
    assert resumed_task["runtime"]["stage5"]["status"] == "completed"
    assert stage_calls == ["stage3:1", "stage3:2", "stage4", "stage5"]


def test_web_api_exposes_task_endpoints(monkeypatch) -> None:
    class DummyTaskManager:
        def __init__(self) -> None:
            self.stage0_calls = 0
            self.bulk_calls = 0
            self.task_calls: list[tuple[str, str, str | None]] = []
            self.continue_calls: list[str] = []
            self.timeout_auto_continue_calls: list[tuple[str, bool]] = []
            self.clear_calls: list[tuple[str, str]] = []
            self.stop_calls: list[tuple[str, str]] = []
            self.runtime_settings_calls: list[int] = []
            self.stage0_workers: list[int] = []
            self.bulk_kwargs: list[dict[str, object]] = []
            self.task_kwargs: list[dict[str, object]] = []

        def run_stage0(self, **kwargs):
            self.stage0_calls += 1
            self.stage0_workers.append(kwargs["workers"])
            return {"status": "running", "record_path": "workspace/source/stage0_record.json", "observed": {"status": "running"}}

        def get_board(self, **kwargs):
            return {
                "source_root": "source_file",
                "workspace_root": "workspace",
                "stage0": {"status": "running", "observed": {"status": "running"}},
                "tasks": [{"task_id": "Alpha", "status": "ready_full", "readiness_status": "ready_full", "bulk_selectable": True}],
                "counts": {},
                "runtime_settings": {"stage0_parallelism": 1, "task_parallelism": 3},
            }

        def update_runtime_settings(self, *, task_parallelism: int):
            self.runtime_settings_calls.append(task_parallelism)
            return {"stage0_parallelism": 1, "task_parallelism": task_parallelism}

        def get_runtime_settings(self):
            return {"stage0_parallelism": 1, "task_parallelism": 3}

        def get_task(self, task_id: str, **kwargs):
            return {
                "task_id": task_id,
                "book_name": task_id,
                "status": "running",
                "readiness_status": "ready_full",
                "source_path": "source_file/Alpha",
                "runtime": {},
                "stages": {},
                "events": [{"event_id": 1, "kind": "queued", "message": "queued"}],
                "timeout_auto_continue": {"enabled": False, "scheduled": False, "scheduled_for": None, "delay_seconds": 300, "timeout_like": False, "reason": ""},
                "exception_report": {"status": "running", "warnings": [], "stage_issues": []},
            }

        def run_tasks_bulk(self, **kwargs):
            self.bulk_calls += 1
            self.bulk_kwargs.append(kwargs)
            return {"status": "accepted", "accepted_task_ids": ["Alpha"], "rejected": [], "board": self.get_board()}

        def run_task(self, *, task_id: str, action_mode: str, stage: str | None = None, **kwargs):
            self.task_calls.append((task_id, action_mode, stage))
            self.task_kwargs.append(kwargs)
            return self.get_task(task_id)

        def clear_task_stage(self, *, task_id: str, stage: str, **kwargs):
            self.clear_calls.append((task_id, stage))
            return self.get_task(task_id)

        def continue_task(self, *, task_id: str, **kwargs):
            self.continue_calls.append(task_id)
            return self.get_task(task_id)

        def set_task_timeout_auto_continue(self, *, task_id: str, enabled: bool, **kwargs):
            self.timeout_auto_continue_calls.append((task_id, enabled))
            task = self.get_task(task_id)
            task["timeout_auto_continue"] = {
                "enabled": enabled,
                "scheduled": False,
                "scheduled_for": None,
                "delay_seconds": 300,
                "timeout_like": False,
                "reason": "",
            }
            return task

        def request_stop_task_stage(self, *, task_id: str, stage: str, **kwargs):
            self.stop_calls.append((task_id, stage))
            return self.get_task(task_id)

    dummy_manager = DummyTaskManager()
    monkeypatch.setattr(pipeline_web, "task_manager", dummy_manager)
    client = TestClient(pipeline_web.app)

    assert client.post("/api/stage0/run", json={"source_root": "source_file", "workspace_root": "workspace", "workers": 9}).status_code == 200
    assert client.get("/api/tasks").status_code == 200
    assert client.post("/api/runtime-settings", json={"task_parallelism": 5}).status_code == 200
    assert client.get("/api/tasks/Alpha").status_code == 200
    assert client.post("/api/tasks/run-bulk", json={"task_ids": ["Alpha"], "max_parallel_tasks": 9, "answer_two_pass_mode": True}).status_code == 200
    assert client.post("/api/tasks/Alpha/run", json={"mode": "from_stage", "stage": "stage3", "max_parallel_tasks": 9, "answer_two_pass_mode": True}).status_code == 200
    assert client.post("/api/tasks/Alpha/continue", json={"max_parallel_tasks": 9, "answer_two_pass_mode": True}).status_code == 200
    assert client.post("/api/tasks/Alpha/timeout-auto-continue", json={"enabled": True}).status_code == 200
    assert client.post("/api/tasks/Alpha/clear-stage", json={"stage": "stage3"}).status_code == 200
    assert client.post("/api/tasks/Alpha/stop-stage", json={"stage": "stage3"}).status_code == 200
    assert dummy_manager.stage0_calls == 1
    assert dummy_manager.stage0_workers == [1]
    assert dummy_manager.bulk_calls == 1
    assert dummy_manager.runtime_settings_calls == [5]
    assert dummy_manager.task_calls == [("Alpha", "from_stage", "stage3")]
    assert dummy_manager.continue_calls == ["Alpha"]
    assert dummy_manager.timeout_auto_continue_calls == [("Alpha", True)]
    assert dummy_manager.clear_calls == [("Alpha", "stage3")]
    assert dummy_manager.stop_calls == [("Alpha", "stage3")]
    assert "max_parallel_tasks" not in dummy_manager.bulk_kwargs[0]
    assert "max_parallel_tasks" not in dummy_manager.task_kwargs[0]
    assert dummy_manager.bulk_kwargs[0]["answer_two_pass_mode"] is True
    assert dummy_manager.task_kwargs[0]["answer_two_pass_mode"] is True

    with client.stream("GET", "/api/tasks/events?once=1") as response:
        assert response.status_code == 200
        first_chunk = next(response.iter_text())
        assert "Alpha" in first_chunk

    with client.stream("GET", "/api/tasks/Alpha/events?once=1") as response:
        assert response.status_code == 200
        first_chunk = next(response.iter_text())
        assert "queued" in first_chunk


def test_task_board_manager_auto_continues_timeout_failed_task_after_delay(tmp_path: Path, monkeypatch) -> None:
    source_root = tmp_path / "source"
    workspace_root = tmp_path / "workspace"
    source_root.mkdir()
    workspace_root.mkdir()

    alpha_dir = source_root / "Alpha"
    alpha_dir.mkdir()
    (alpha_dir / "Alpha_question.pdf").write_text("q", encoding="utf-8")
    (alpha_dir / "Alpha_answer.pdf").write_text("a", encoding="utf-8")

    book_root = workspace_root / "Alpha"
    raw_root = book_root / "00_cut_raw_image"
    manifest_root = book_root / "01_manifest"
    stage2_root = book_root / "02_dictionary"
    question_dir = raw_root / f"Alpha_{DocKind.QUESTION.cn_suffix}"
    answer_dir = raw_root / f"Alpha_{DocKind.ANSWER.cn_suffix}"
    catalogue_dir = raw_root / "Alpha_\u76ee\u5f55"
    question_dir.mkdir(parents=True, exist_ok=True)
    answer_dir.mkdir(parents=True, exist_ok=True)
    catalogue_dir.mkdir(parents=True, exist_ok=True)
    (question_dir / "page_0001.png").write_text("q", encoding="utf-8")
    (answer_dir / "page_0001.png").write_text("a", encoding="utf-8")
    (catalogue_dir / "page_0001.png").write_text("catalogue", encoding="utf-8")

    manifest_root.mkdir(parents=True, exist_ok=True)
    write_json(
        manifest_root / "stage1_manifest.json",
        {
            "book_name": "Alpha",
            "status": "completed",
            "docs": [
                {"doc_kind": "question", "doc_dir": str(question_dir)},
                {"doc_kind": "answer", "doc_dir": str(answer_dir)},
            ],
        },
    )
    write_json(
        manifest_root / "stage1_record.json",
        {
            "status": "completed",
            "record_path": str(manifest_root / "stage1_record.json"),
            "doc_count": 2,
            "completed_doc_count": 2,
            "warning_count": 0,
            "docs": {
                "question": {"status": "completed"},
                "answer": {"status": "completed"},
            },
        },
    )

    stage2_root.mkdir(parents=True, exist_ok=True)
    skeleton_md = stage2_root / "skeleton.md"
    skeleton_md.write_text("# skeleton", encoding="utf-8")
    write_json(
        stage2_root / "stage2_record.json",
        {
            "overall_status": "completed",
            "warning_count": 0,
            "summary": {
                "status": "completed",
                "output_dir": str(stage2_root),
                "record_path": str(stage2_root / "stage2_record.json"),
                "skeleton_markdown_path": str(skeleton_md),
            },
        },
    )

    stage3_calls: list[str] = []
    stage3_kwargs: list[dict[str, object]] = []

    def fake_stage3(**kwargs):
        stage3_calls.append(f"stage3:{len(stage3_calls) + 1}")
        stage3_kwargs.append(dict(kwargs))
        if len(stage3_calls) == 1:
            raise RuntimeError("Provider request failed: timed out")
        output_dir = workspace_root / kwargs["book_name"] / "03_transcription"
        output_dir.mkdir(parents=True, exist_ok=True)
        record_path = output_dir / "stage3_record.json"
        question_md = output_dir / "Alpha_question.md"
        answer_md = output_dir / "Alpha_answer.md"
        question_md.write_text("# q", encoding="utf-8")
        answer_md.write_text("# a", encoding="utf-8")
        run_signature = {
            "book_name": kwargs["book_name"],
            "question_dir": str(kwargs["question_dir"]),
            "answer_dir": str(kwargs["answer_dir"]),
            "skeleton_md": str(kwargs["skeleton_md"]),
        }
        write_json(
            record_path,
            {
                "overall_status": "completed",
                "run_signature": run_signature,
                "summary": {
                    "status": "completed",
                    "output_dir": str(output_dir),
                    "record_path": str(record_path),
                    "question_markdown_path": str(question_md),
                    "answer_markdown_path": str(answer_md),
                    "figure_assets_path": str(output_dir / "figure_assets.json"),
                    "warning_count": 0,
                },
            },
        )
        write_json(output_dir / "question_checkpoint.json", {"run_signature": run_signature, "next_page_index": 1})
        write_json(output_dir / "answer_checkpoint.json", {"run_signature": run_signature, "next_page_index": 1})
        return {
            "status": "completed",
            "output_dir": str(output_dir),
            "record_path": str(record_path),
            "question_markdown_path": str(question_md),
            "answer_markdown_path": str(answer_md),
        }

    monkeypatch.setattr("pipeline.task_manager.run_stage3_explicit_inputs", fake_stage3)
    monkeypatch.setattr("pipeline.task_manager.AUTO_CONTINUE_DELAY_SECONDS", 0.01)

    manager = TaskBoardManager(max_parallel_tasks=1)
    manager.set_task_timeout_auto_continue(
        task_id="Alpha",
        source_root=source_root,
        workspace_root=workspace_root,
        enabled=True,
    )
    manager.run_task(
        task_id="Alpha",
        source_root=source_root,
        workspace_root=workspace_root,
        action_mode="stage_only",
        stage="stage3",
        answer_two_pass_mode=True,
    )

    deadline = time.time() + 5.0
    completed_task = None
    while time.time() < deadline:
        task = manager.get_task("Alpha", source_root=source_root, workspace_root=workspace_root)
        if task["status"] == "completed":
            completed_task = task
            break
        time.sleep(0.05)

    assert completed_task is not None
    assert completed_task["runtime"]["stage3"]["status"] == "completed"
    assert stage3_calls == ["stage3:1", "stage3:2"]
    assert [kwargs["answer_two_pass_mode"] for kwargs in stage3_kwargs] == [True, True]
    events = completed_task["events"]
    assert any(event["kind"] == "timeout_auto_continue_triggered" for event in events)


def _wait_for_terminal_run(manager: PipelineRunManager, run_id: str, timeout: float = 5.0) -> dict[str, object]:
    deadline = time.time() + timeout
    while time.time() < deadline:
        state = manager.get_run(run_id, include_runtime=False)
        if not state.get("active") and state.get("status") != "running":
            return state
        time.sleep(0.05)
    raise AssertionError(f"Run {run_id} did not finish within {timeout} seconds.")


def test_resolve_current_stage_prefers_runtime_over_stale_terminal_task_state() -> None:
    task_state = {
        "status": "completed_with_warning",
        "current_stage": "stage4",
        "current_action": {
            "status": "completed_with_warning",
            "requested_stage": "stage4",
            "chain": ["stage4"],
        },
    }
    runtime = {
        "stage1": {"status": "completed"},
        "stage2": {"status": "completed_with_warning"},
        "stage3": {"status": "completed"},
        "stage4": {"status": "completed"},
        "stage5": {"status": "completed"},
    }

    assert _resolve_current_stage(None, task_state, runtime) == "stage5"


def test_resolve_display_status_marks_stale_running_state_as_interrupted() -> None:
    task_state = {
        "status": "running",
        "current_action": {
            "status": "running",
            "requested_stage": "stage4",
            "chain": ["stage4", "stage5"],
        },
    }
    runtime = {stage_name: {"status": "not_started"} for stage_name in ["stage1", "stage2", "stage3", "stage4", "stage5"]}

    assert _resolve_display_status(
        readiness_status="ready_full",
        runtime=runtime,
        task_state=task_state,
        active_handle=None,
    ) == "interrupted"


def test_build_continue_action_ignores_stale_events_from_previous_runs() -> None:
    runtime = {stage_name: {"status": "not_started"} for stage_name in ["stage1", "stage2", "stage3", "stage4", "stage5"]}
    task_state = {
        "status": "running",
        "current_stage": "stage4",
        "current_action": {
            "mode": "from_stage",
            "requested_stage": "stage4",
            "chain": ["stage4", "stage5"],
            "status": "running",
            "requested_at": "2026-03-31T10:00:00+00:00",
        },
    }
    events = [
        {
            "at": "2026-03-31T09:00:00+00:00",
            "kind": "stopped",
            "stage": "stage3",
            "message": "Previous run stopped after stage3.",
            "details": {"boundary": "after_stage"},
        }
    ]

    action = _build_continue_action(
        active_handle=None,
        task_state=task_state,
        runtime=runtime,
        status="interrupted",
        current_stage="stage4",
        events=events,
    )

    assert action["available"] is True
    assert action["resume_stage"] == "stage4"
    assert action["chain"] == ["stage4", "stage5"]


def test_build_continue_action_disabled_after_manual_stop_request() -> None:
    runtime = {stage_name: {"status": "not_started"} for stage_name in ["stage1", "stage2", "stage3", "stage4", "stage5"]}
    task_state = {
        "status": "running",
        "current_stage": "stage3",
        "current_action": {
            "mode": "continue_auto",
            "requested_stage": "stage3",
            "chain": ["stage3"],
            "status": "running",
            "requested_at": "2026-04-10T11:03:37+00:00",
            "stop_requested": True,
            "stop_stage": "stage3",
            "stop_requested_at": "2026-04-10T11:08:26+00:00",
        },
    }
    events = [
        {
            "at": "2026-04-10T11:08:26+00:00",
            "kind": "stop_requested",
            "stage": "stage3",
            "message": "Stop requested for stage3.",
            "details": {},
        }
    ]

    action = _build_continue_action(
        active_handle=None,
        task_state=task_state,
        runtime=runtime,
        status="interrupted",
        current_stage="stage3",
        events=events,
    )

    assert action["available"] is False
    assert action["resume_stage"] is None
    assert "manual stop" in str(action["reason"]).lower()


def test_resolve_display_status_treats_stale_manual_stop_as_stopped() -> None:
    runtime = {stage_name: {"status": "not_started"} for stage_name in ["stage1", "stage2", "stage3", "stage4", "stage5"]}
    runtime["stage4"] = {"status": "running"}
    task_state = {
        "status": "running",
        "current_stage": "stage4",
        "current_action": {
            "mode": "continue_auto",
            "requested_stage": "stage4",
            "chain": ["stage4", "stage5"],
            "status": "running",
            "stop_requested": True,
            "stop_stage": "stage4",
        },
    }

    status = _resolve_display_status(
        readiness_status="ready_full",
        runtime=runtime,
        task_state=task_state,
        active_handle=None,
    )

    assert status == "stopped"


def test_normalize_runtime_for_display_marks_stale_running_stage_as_stopped() -> None:
    runtime = {stage_name: {"status": "not_started"} for stage_name in ["stage1", "stage2", "stage3", "stage4", "stage5"]}
    runtime["stage4"] = {"status": "running", "exact_count": 0}
    task_state = {
        "status": "running",
        "current_stage": "stage4",
        "current_action": {
            "status": "running",
            "stop_requested": True,
            "stop_stage": "stage4",
        },
    }

    normalized = _normalize_runtime_for_display(
        runtime=runtime,
        task_state=task_state,
        active_handle=None,
        status="stopped",
    )

    assert runtime["stage4"]["status"] == "running"
    assert normalized["stage4"]["status"] == "stopped"


def test_timeout_auto_continue_stays_disabled_after_manual_stop(tmp_path: Path) -> None:
    manager = TaskBoardManager(max_parallel_tasks=1)
    source_root = tmp_path / "source"
    workspace_root = tmp_path / "workspace"
    source_root.mkdir()
    workspace_root.mkdir()

    task_state = {
        "status": "stopped",
        "updated_at": "2026-04-11T00:10:00+00:00",
        "current_action": {
            "mode": "continue_auto",
            "requested_stage": "stage4",
            "chain": ["stage4", "stage5"],
            "status": "stopped",
            "requested_at": "2026-04-11T00:00:00+00:00",
            "finished_at": "2026-04-11T00:05:00+00:00",
            "stop_requested": True,
            "stop_stage": "stage4",
        },
    }
    task = {
        "task_id": "Alpha",
        "workspace_root": workspace_root / "Alpha",
        "source_root": source_root / "Alpha",
        "task_config": {"auto_continue_on_timeout": True},
        "continue_action": {
            "available": True,
            "resume_stage": "stage4",
            "chain": ["stage4", "stage5"],
            "interruption_reason": "Provider request timed out.",
        },
        "events": [
            {
                "at": "2026-04-11T00:05:00+00:00",
                "kind": "stopped",
                "stage": "stage4",
                "message": "Stage4 timed out before the manual stop completed.",
                "details": {},
            }
        ],
        "last_error_message": "Provider request timed out.",
        "exception_report": {"last_error_message": "Provider request timed out."},
    }

    payload = manager._reconcile_timeout_auto_continue(task, task_state)

    assert payload["enabled"] is True
    assert payload["timeout_like"] is True
    assert payload["scheduled"] is False
    assert "manual stop" in str(payload["reason"]).lower()


def test_timeout_auto_continue_fire_skips_manual_stop(tmp_path: Path, monkeypatch) -> None:
    source_root = tmp_path / "source"
    workspace_root = tmp_path / "workspace"
    source_root.mkdir()
    workspace_root.mkdir()
    book_root = workspace_root / "Alpha"
    task_root = book_root / "_task"
    task_root.mkdir(parents=True, exist_ok=True)
    task_state_path = task_root / "task_state.json"
    write_json(
        task_state_path,
        {
            "current_action": {
                "mode": "continue_auto",
                "requested_stage": "stage4",
                "chain": ["stage4"],
                "status": "stopped",
                "stop_requested": True,
                "stop_stage": "stage4",
            }
        },
    )

    manager = TaskBoardManager(max_parallel_tasks=1)
    continue_calls: list[str] = []
    task_key = (str(workspace_root), "Alpha")
    timer = threading.Timer(60.0, lambda: None)
    manager._auto_continue_tasks[task_key] = SimpleNamespace(
        task_key=task_key,
        fingerprint="fp",
        scheduled_for="2026-04-11T00:06:00+00:00",
        timer=timer,
    )

    def fake_scan_task(*, task_id: str, source_root: Path, workspace_root: Path):
        return {
            "task_id": task_id,
            "book_name": task_id,
            "status": "stopped",
            "timeout_auto_continue": {
                "enabled": True,
                "timeout_like": True,
            },
            "continue_action": {
                "available": True,
                "resume_stage": "stage4",
                "chain": ["stage4"],
            },
            "task_runtime_paths": {
                "task_state_path": task_state_path,
            },
        }

    def fake_continue_task(*, task_id: str, **kwargs):
        continue_calls.append(task_id)
        raise AssertionError("continue_task should not be called after a manual stop")

    monkeypatch.setattr(manager, "_scan_task", fake_scan_task)
    monkeypatch.setattr(manager, "continue_task", fake_continue_task)

    manager._fire_timeout_auto_continue(
        task_id="Alpha",
        source_root=source_root,
        workspace_root=workspace_root,
        task_key=task_key,
        fingerprint="fp",
    )

    assert continue_calls == []


def _wait_for_terminal_task(
    manager: TaskBoardManager,
    task_id: str,
    *,
    source_root: Path,
    workspace_root: Path,
    timeout: float = 5.0,
) -> dict[str, object]:
    deadline = time.time() + timeout
    while time.time() < deadline:
        task = manager.get_task(task_id, source_root=source_root, workspace_root=workspace_root)
        if task.get("status") in {"completed", "completed_with_warning", "failed", "stopped"}:
            return task
        time.sleep(0.05)
    raise AssertionError(f"Task {task_id} did not finish within {timeout} seconds.")
