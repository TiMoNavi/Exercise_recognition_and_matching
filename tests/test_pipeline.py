from __future__ import annotations

import sys
from pathlib import Path

CODE_ROOT = Path(__file__).resolve().parents[1] / "code"
if str(CODE_ROOT) not in sys.path:
    sys.path.insert(0, str(CODE_ROOT))

from pipeline import service as pipeline_service
from stage1.json_io import write_json


def _write_stage1_manifest(
    path: Path,
    *,
    book_name: str,
    question_dir: Path | None,
    answer_dir: Path | None,
) -> None:
    docs: list[dict[str, object]] = []
    if question_dir is not None:
        question_dir.mkdir(parents=True, exist_ok=True)
        docs.append({"doc_kind": "question", "doc_dir": str(question_dir)})
    if answer_dir is not None:
        answer_dir.mkdir(parents=True, exist_ok=True)
        docs.append({"doc_kind": "answer", "doc_dir": str(answer_dir)})
    write_json(
        path,
        {
            "book_name": book_name,
            "status": "completed",
            "docs": docs,
        },
    )


def test_run_pipeline_links_stage_outputs(tmp_path: Path, monkeypatch) -> None:
    source_root = tmp_path / "source_file"
    workspace_root = tmp_path / "workspace"
    book_root = workspace_root / "Physics"
    manifest_path = book_root / "01_manifest" / "stage1_manifest.json"
    question_dir = book_root / "00_cut_raw_image" / "Physics_\u4e60\u9898"
    answer_dir = book_root / "00_cut_raw_image" / "Physics_\u7b54\u6848"
    skeleton_md = book_root / "02_dictionary" / "Physics_\u4e60\u9898_\u76ee\u5f55\u6587\u6863\u9aa8\u67b6.md"
    stage3_output_dir = book_root / "03_transcription"

    _write_stage1_manifest(
        manifest_path,
        book_name="Physics",
        question_dir=question_dir,
        answer_dir=answer_dir,
    )
    skeleton_md.parent.mkdir(parents=True, exist_ok=True)
    skeleton_md.write_text("# Physics\n", encoding="utf-8")

    call_order: list[str] = []

    def fake_stage0(input_root: Path, **kwargs):
        assert input_root == source_root.resolve()
        assert kwargs["workspace_root"] == workspace_root.resolve()
        assert callable(kwargs["model_client_factory"])
        call_order.append("stage0")
        return {"status": "completed", "completed_books": 1}

    def fake_stage1(input_root: Path, **kwargs):
        assert input_root == source_root.resolve()
        assert kwargs["workspace_root"] == workspace_root.resolve()
        call_order.append("stage1")
        return {
            "source_root": str(input_root),
            "workspace_root": str(kwargs["workspace_root"]),
            "book_count": 1,
            "manifest_paths": [str(manifest_path)],
        }

    def fake_stage2(book_root_arg: Path, **kwargs):
        assert book_root_arg == book_root.resolve()
        call_order.append("stage2")
        return {
            "status": "completed",
            "output_dir": str(book_root / "02_dictionary"),
            "skeleton_markdown_path": str(skeleton_md),
        }

    def fake_stage3(**kwargs):
        assert kwargs["book_name"] == "Physics"
        assert kwargs["question_dir"] == question_dir.resolve()
        assert kwargs["answer_dir"] == answer_dir.resolve()
        assert kwargs["skeleton_md"] == skeleton_md.resolve()
        assert kwargs["output_root"] == workspace_root.resolve()
        call_order.append("stage3")
        return {
            "status": "completed",
            "output_dir": str(stage3_output_dir),
            "question_markdown_path": str(stage3_output_dir / "Physics_q.md"),
            "answer_markdown_path": str(stage3_output_dir / "Physics_a.md"),
        }

    def fake_stage4(**kwargs):
        assert kwargs["output_dir"] == stage3_output_dir.resolve()
        call_order.append("stage4")
        return {
            "status": "completed",
            "output_dir": str(book_root / "05_match"),
            "matched_pairs_path": str(book_root / "05_match" / "matched_pairs.json"),
            "exact_count": 3,
        }

    def fake_stage5(**kwargs):
        assert kwargs["output_dir"] == stage3_output_dir.resolve()
        call_order.append("stage5")
        return {
            "status": "completed",
            "output_dir": str(book_root.parent.parent / "result" / "Physics"),
            "aggregated_json_path": str(book_root.parent.parent / "result" / "Physics" / "Physics.json"),
            "preview_path": str(book_root.parent.parent / "result" / "Physics" / "Physics.md"),
            "pair_count": 3,
        }

    monkeypatch.setattr(pipeline_service, "run_stage0_source_root", fake_stage0)
    monkeypatch.setattr(pipeline_service, "run_stage1_source_root", fake_stage1)
    monkeypatch.setattr(pipeline_service, "run_stage2_book_root", fake_stage2)
    monkeypatch.setattr(pipeline_service, "run_stage3_explicit_inputs", fake_stage3)
    monkeypatch.setattr(pipeline_service, "run_stage4_match", fake_stage4)
    monkeypatch.setattr(pipeline_service, "run_stage5", fake_stage5)

    summary = pipeline_service.run_pipeline(
        source_root=source_root,
        workspace_root=workspace_root,
        include_stage0=True,
        book_names=["Physics"],
    )

    assert call_order == ["stage0", "stage1", "stage2", "stage3", "stage4", "stage5"]
    assert summary["status"] == "completed"
    assert summary["stage4_completed_book_count"] == 1
    assert summary["stage5_completed_book_count"] == 1
    assert summary["missing_selected_books"] == []
    assert len(summary["book_results"]) == 1
    assert summary["book_results"][0]["book_name"] == "Physics"
    assert summary["book_results"][0]["status"] == "completed"
    assert summary["book_results"][0]["stage4"]["exact_count"] == 3
    assert summary["book_results"][0]["stage5"]["pair_count"] == 3


def test_run_pipeline_stops_after_stage2_when_answer_is_missing(tmp_path: Path, monkeypatch) -> None:
    source_root = tmp_path / "source_file"
    workspace_root = tmp_path / "workspace"
    book_root = workspace_root / "History"
    manifest_path = book_root / "01_manifest" / "stage1_manifest.json"
    question_dir = book_root / "00_cut_raw_image" / "History_\u4e60\u9898"
    skeleton_md = book_root / "02_dictionary" / "History_\u4e60\u9898_\u76ee\u5f55\u6587\u6863\u9aa8\u67b6.md"

    _write_stage1_manifest(
        manifest_path,
        book_name="History",
        question_dir=question_dir,
        answer_dir=None,
    )
    skeleton_md.parent.mkdir(parents=True, exist_ok=True)
    skeleton_md.write_text("# History\n", encoding="utf-8")

    stage2_calls: list[Path] = []
    stage3_calls = 0
    stage4_calls = 0

    def fake_stage1(input_root: Path, **kwargs):
        return {
            "source_root": str(input_root),
            "workspace_root": str(kwargs["workspace_root"]),
            "book_count": 1,
            "manifest_paths": [str(manifest_path)],
        }

    def fake_stage2(book_root_arg: Path, **kwargs):
        stage2_calls.append(book_root_arg)
        return {
            "status": "completed",
            "output_dir": str(book_root / "02_dictionary"),
            "skeleton_markdown_path": str(skeleton_md),
        }

    def fake_stage3(**kwargs):
        nonlocal stage3_calls
        stage3_calls += 1
        return {}

    def fake_stage4(**kwargs):
        nonlocal stage4_calls
        stage4_calls += 1
        return {}

    monkeypatch.setattr(pipeline_service, "run_stage1_source_root", fake_stage1)
    monkeypatch.setattr(pipeline_service, "run_stage2_book_root", fake_stage2)
    monkeypatch.setattr(pipeline_service, "run_stage3_explicit_inputs", fake_stage3)
    monkeypatch.setattr(pipeline_service, "run_stage4_match", fake_stage4)

    summary = pipeline_service.run_pipeline(
        source_root=source_root,
        workspace_root=workspace_root,
        include_stage0=False,
    )

    assert stage2_calls == [book_root.resolve()]
    assert stage3_calls == 0
    assert stage4_calls == 0
    assert summary["status"] == "completed_with_warning"
    assert len(summary["book_results"]) == 1
    assert summary["book_results"][0]["status"] == "completed_with_warning"
    assert summary["book_results"][0]["stop_stage"] == "stage2"
    assert "answer page directory" in summary["book_results"][0]["stop_reason"]
