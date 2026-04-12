from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import pytest

CODE_ROOT = Path(__file__).resolve().parents[1] / "code"
if str(CODE_ROOT) not in sys.path:
    sys.path.insert(0, str(CODE_ROOT))

from stage1.json_io import to_jsonable
from stage4.parser import parse_markdown_document
from stage5.service import run_stage5


def _write_json(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(to_jsonable(payload), ensure_ascii=False, indent=2), encoding="utf-8")


def _build_stage5_fixture(
    root: Path,
    *,
    book_name: str = "DemoBook",
    matched_pairs: list[dict] | None = None,
) -> tuple[Path, Path]:
    output_dir = root / "workspace" / book_name / "03_transcription"
    output_dir.mkdir(parents=True, exist_ok=True)

    match_dir = output_dir.parent / "05_match"
    snapshot_dir = match_dir / "source_snapshot"
    snapshot_dir.mkdir(parents=True, exist_ok=True)

    question_md_name = f"{book_name}_questions.md"
    answer_md_name = f"{book_name}_answers.md"
    question_source_relpath = f"03_transcription/{question_md_name}"
    answer_source_relpath = f"03_transcription/{answer_md_name}"

    question_markdown = (
        "# DemoBook\n\n"
        '<!-- {"page_name":"page_0001.png","page_no":1,"outline_id":"outline_0001"} -->\n'
        "## Section A\n\n"
        "**1**\n"
        "alpha question body\n"
        "A. foo\n"
        "B. bar\n\n"
        '<!-- {"figure_id":"question_fig_0001","doc_kind":"question","relative_path":"figures/question/page_0001_0001.png"} -->\n'
        "![question image](figures/question/page_0001_0001.png)\n\n"
        "**2**\n"
        "beta question body\n"
    )
    answer_markdown = (
        "# DemoBook Answers\n\n"
        '<!-- {"page_name":"page_0101.png","page_no":101} -->\n'
        "## Section A\n\n"
        "**1 A**\n"
        "alpha answer explanation\n"
        "answer figure placeholder\n\n"
        "**2 B**\n"
        "beta answer explanation\n"
    )

    question_snapshot_path = snapshot_dir / question_md_name
    answer_snapshot_path = snapshot_dir / answer_md_name
    question_snapshot_path.write_text(question_markdown, encoding="utf-8")
    answer_snapshot_path.write_text(answer_markdown, encoding="utf-8")

    (output_dir / f"{book_name}_习题_完整转录.md").write_text(question_markdown, encoding="utf-8")
    (output_dir / f"{book_name}_答案_完整转录.md").write_text(answer_markdown, encoding="utf-8")
    (output_dir / f"{book_name}_习题_目录文档骨架.md").write_text("# DemoBook Skeleton\n", encoding="utf-8")

    _write_json(
        match_dir / "source_snapshot_manifest.json",
        {
            "stage3_run_signature": {"book_name": book_name},
            "sources": {
                "question_markdown": {"source_path": str(output_dir / question_md_name)},
                "answer_markdown": {"source_path": str(output_dir / answer_md_name)},
            },
        },
    )

    (output_dir / "figures" / "question").mkdir(parents=True, exist_ok=True)
    (output_dir / "figures" / "answer").mkdir(parents=True, exist_ok=True)
    (output_dir / "figures" / "question" / "page_0001_0001.png").write_bytes(b"question-image")
    (output_dir / "figures" / "answer" / "page_0101_0001.png").write_bytes(b"answer-image")

    if matched_pairs is None:
        question_doc = parse_markdown_document(question_snapshot_path, source_relpath=question_source_relpath)
        answer_doc = parse_markdown_document(answer_snapshot_path, source_relpath=answer_source_relpath)

        question_range = question_doc.build_source_range(6, 13)
        answer_range = answer_doc.build_source_range(6, 8)

        matched_pairs = [
            {
                "pair_id": "pair_000001",
                "order_index": 1,
                "question_excerpt": "**1**",
                "answer_excerpt": "A",
                "question": {
                    "catalog_path": ["DemoBook", "Section A"],
                    "catalog_path_text": "DemoBook > Section A",
                    "source_range": question_range,
                    "figure_relpaths": ["03_transcription/figures/question/page_0001_0001.png"],
                },
                "answer": {
                    "raw_label": "1 A",
                    "source_range": answer_range,
                    "figure_relpaths": ["03_transcription/figures/answer/page_0101_0001.png"],
                },
            }
        ]

    _write_json(match_dir / "matched_pairs.json", matched_pairs)
    return output_dir, match_dir


def test_stage5_exports_full_markdown_and_copies_images(tmp_path: Path) -> None:
    output_dir, _ = _build_stage5_fixture(tmp_path)

    summary = run_stage5(output_dir=output_dir)

    result_dir = output_dir.parents[2] / "result" / "DemoBook"
    aggregated_json_path = Path(str(summary["aggregated_json_path"]))
    preview_path = Path(str(summary["preview_path"]))
    full_transcription_dir = result_dir / "整本书转录"
    payload = json.loads(aggregated_json_path.read_text(encoding="utf-8"))
    preview = preview_path.read_text(encoding="utf-8")
    exported_pair = payload["pairs"][0]

    assert summary["status"] == "completed"
    assert summary["export_mode"] == "full"
    assert summary["pair_count"] == 1
    assert summary["output_dir"] == str(result_dir)
    assert summary["record_path"] == str(result_dir / "stage5_record.json")
    assert summary["aggregated_json_path"] == str(aggregated_json_path)
    assert summary["preview_path"] == str(preview_path)
    assert summary["full_transcription_dir"] == str(full_transcription_dir)
    assert summary["full_transcription_item_count"] == 4
    assert sorted(summary["full_transcription_items"]) == [
        "整本书转录/DemoBook_习题_完整转录.md",
        "整本书转录/DemoBook_习题_目录文档骨架.md",
        "整本书转录/DemoBook_答案_完整转录.md",
        "整本书转录/figures",
    ]

    assert payload["book_name"] == "DemoBook"
    assert payload["pair_count"] == 1
    assert exported_pair["question"]["markdown"].startswith("**1**")
    assert "alpha question body" in exported_pair["question"]["markdown"]
    assert "A. foo" in exported_pair["question"]["markdown"]
    assert "![question image](images/question/page_0001_0001.png)" in exported_pair["question"]["markdown"]
    assert "<!--" not in exported_pair["question"]["markdown"]
    assert "answer figure placeholder" in exported_pair["answer"]["markdown"]
    assert "images/answer/page_0101_0001.png" in exported_pair["answer"]["markdown"]
    assert exported_pair["question"]["figure_relpaths"] == ["images/question/page_0001_0001.png"]
    assert exported_pair["answer"]["figure_relpaths"] == ["images/answer/page_0101_0001.png"]

    assert (result_dir / "images" / "question" / "page_0001_0001.png").read_bytes() == b"question-image"
    assert (result_dir / "images" / "answer" / "page_0101_0001.png").read_bytes() == b"answer-image"
    assert (full_transcription_dir / "DemoBook_习题_完整转录.md").read_text(encoding="utf-8").startswith("# DemoBook")
    assert (full_transcription_dir / "DemoBook_答案_完整转录.md").read_text(encoding="utf-8").startswith("# DemoBook Answers")
    assert (full_transcription_dir / "DemoBook_习题_目录文档骨架.md").read_text(encoding="utf-8") == "# DemoBook Skeleton\n"
    assert (full_transcription_dir / "figures" / "question" / "page_0001_0001.png").read_bytes() == b"question-image"
    assert (full_transcription_dir / "figures" / "answer" / "page_0101_0001.png").read_bytes() == b"answer-image"

    assert "# DemoBook" in preview
    assert "## 1. 1 A" in preview
    assert "images/question/page_0001_0001.png" in preview
    assert "images/answer/page_0101_0001.png" in preview
    assert "<!--" not in preview
    assert "03_transcription/" not in preview
    assert not re.search(r"[A-Za-z]:[\\/]", preview)


def test_stage5_uses_snapshot_ranges_not_stage4_excerpts(tmp_path: Path) -> None:
    output_dir, _ = _build_stage5_fixture(tmp_path)

    summary = run_stage5(output_dir=output_dir)

    aggregated_json_path = Path(str(summary["aggregated_json_path"]))
    payload = json.loads(aggregated_json_path.read_text(encoding="utf-8"))
    pair = payload["pairs"][0]

    assert pair["question"]["markdown"] != "**1**"
    assert pair["answer"]["markdown"] != "A"
    assert "B. bar" in pair["question"]["markdown"]
    assert "alpha answer explanation" in pair["answer"]["markdown"]


def test_stage5_empty_pairs_still_writes_outputs(tmp_path: Path) -> None:
    output_dir, _ = _build_stage5_fixture(tmp_path, matched_pairs=[])

    summary = run_stage5(output_dir=output_dir)

    payload = json.loads(Path(str(summary["aggregated_json_path"])).read_text(encoding="utf-8"))
    preview = Path(str(summary["preview_path"])).read_text(encoding="utf-8")

    assert summary["pair_count"] == 0
    assert summary["export_mode"] == "full"
    assert payload == {"book_name": "DemoBook", "pair_count": 0, "pairs": []}
    assert "# DemoBook" in preview
    assert "0" in preview


@pytest.mark.parametrize(
    "missing_path",
    [
        "matched_pairs.json",
        "source_snapshot",
        "source_snapshot_manifest.json",
    ],
)
def test_stage5_missing_stage4_inputs_falls_back_to_stage3_only(
    tmp_path: Path,
    missing_path: str,
) -> None:
    output_dir, match_dir = _build_stage5_fixture(tmp_path)

    target = match_dir / missing_path
    if target.is_dir():
        for child in target.rglob("*"):
            if child.is_file():
                child.unlink()
        target.rmdir()
    else:
        target.unlink()

    summary = run_stage5(output_dir=output_dir)

    result_dir = output_dir.parents[2] / "result" / "DemoBook"
    full_transcription_dir = result_dir / "整本书转录"

    assert summary["status"] == "completed"
    assert summary["export_mode"] == "stage3_only"
    assert summary["pair_count"] == 0
    assert summary["aggregated_json_path"] is None
    assert summary["preview_path"] is None
    assert summary["full_transcription_dir"] == str(full_transcription_dir)
    assert (full_transcription_dir / "DemoBook_习题_完整转录.md").exists()
    assert (full_transcription_dir / "DemoBook_答案_完整转录.md").exists()
    assert (full_transcription_dir / "DemoBook_习题_目录文档骨架.md").exists()
    assert (full_transcription_dir / "figures" / "question" / "page_0001_0001.png").exists()
    assert not any(path.name == "stage5_record.tmp" for path in result_dir.glob("*.tmp"))
    assert not any(path.name.endswith(".md") and path.parent == result_dir for path in result_dir.glob("*.md"))
    assert not any(
        path.suffix == ".json" and path.name != "stage5_record.json"
        for path in result_dir.glob("*.json")
    )


def test_stage5_without_match_dir_still_exports_stage3_only(tmp_path: Path) -> None:
    output_dir, match_dir = _build_stage5_fixture(tmp_path)

    for child in sorted(match_dir.rglob("*"), reverse=True):
        if child.is_file():
            child.unlink()
        elif child.is_dir():
            child.rmdir()
    match_dir.rmdir()

    summary = run_stage5(output_dir=output_dir)

    result_dir = output_dir.parents[2] / "result" / "DemoBook"
    assert summary["status"] == "completed"
    assert summary["export_mode"] == "stage3_only"
    assert summary["aggregated_json_path"] is None
    assert summary["preview_path"] is None
    assert (result_dir / "整本书转录" / "DemoBook_习题_完整转录.md").exists()
