from __future__ import annotations

from pathlib import Path
from typing import Any

from stage1.json_io import read_json
from stage3.models import AnswerCheckpoint, QuestionCheckpoint
from stage4.models import MatchCheckpoint, MatchRecord


def read_json_if_exists(path: Path) -> dict[str, Any] | None:
    if not path.exists():
        return None
    try:
        payload = read_json(path)
    except Exception:
        return None
    return payload if isinstance(payload, dict) else None


def snapshot_stage0(record_path: Path) -> dict[str, Any]:
    payload = read_json_if_exists(record_path)
    if payload is None:
        return {"status": "not_started", "record_path": str(record_path)}
    return {
        "status": str(payload.get("overall_status", "running")),
        "record_path": str(record_path),
        "started_at": payload.get("started_at"),
        "finished_at": payload.get("finished_at"),
        "current_phase": payload.get("current_phase"),
        "progress": dict(payload.get("progress", {})),
        "phase_results": dict(payload.get("phase_results", {})),
        "summary": dict(payload.get("summary", {})),
        "last_error_message": str(payload.get("last_error_message", "")),
    }


def snapshot_stage1(book_root: Path) -> dict[str, Any]:
    record_path = book_root / "01_manifest" / "stage1_record.json"
    payload = read_json_if_exists(record_path)
    if payload is None:
        return {"status": "not_started", "record_path": str(record_path)}
    return {
        "status": str(payload.get("status", "running")),
        "record_path": str(record_path),
        "started_at": payload.get("started_at"),
        "finished_at": payload.get("finished_at"),
        "current_doc_kind": payload.get("current_doc_kind"),
        "current_subphase": payload.get("current_subphase"),
        "doc_count": int(payload.get("doc_count", 0) or 0),
        "completed_doc_count": int(payload.get("completed_doc_count", 0) or 0),
        "warning_count": int(payload.get("warning_count", 0) or 0),
        "last_error_message": str(payload.get("last_error_message", "")),
        "docs": dict(payload.get("docs", {})),
    }


def snapshot_stage2(book_root: Path) -> dict[str, Any]:
    record_path = book_root / "02_dictionary" / "stage2_record.json"
    payload = read_json_if_exists(record_path)
    if payload is None:
        return {"status": "not_started", "record_path": str(record_path)}
    summary = dict(payload.get("summary", {}))
    return {
        "status": str(payload.get("overall_status", "running")),
        "record_path": str(record_path),
        "started_at": payload.get("started_at"),
        "finished_at": payload.get("finished_at"),
        "warning_count": len(payload.get("warnings", [])),
        "phase_results": dict(payload.get("phase_results", {})),
        "summary": summary,
        "output_dir": summary.get("output_dir"),
        "skeleton_markdown_path": summary.get("skeleton_markdown_path"),
    }


def snapshot_stage3(book_root: Path) -> dict[str, Any]:
    output_dir = book_root / "03_transcription"
    aggregate_record = read_json_if_exists(output_dir / "stage3_record.json")
    question_record = read_json_if_exists(output_dir / "stage3_record.question.json")
    answer_record = read_json_if_exists(output_dir / "stage3_record.answer.json")
    question_checkpoint_payload = read_json_if_exists(output_dir / "question_checkpoint.json")
    answer_checkpoint_payload = read_json_if_exists(output_dir / "answer_checkpoint.json")

    if aggregate_record is None and question_record is None and answer_record is None:
        return {"status": "not_started", "record_path": str(output_dir / "stage3_record.json")}

    base_record = aggregate_record or question_record or answer_record or {}
    question_checkpoint = (
        QuestionCheckpoint.from_payload(question_checkpoint_payload)
        if question_checkpoint_payload is not None
        else None
    )
    answer_checkpoint = (
        AnswerCheckpoint.from_payload(answer_checkpoint_payload)
        if answer_checkpoint_payload is not None
        else None
    )
    summary = dict((aggregate_record or {}).get("summary", {}))
    question_total = _resolve_stage3_page_total(base_record, doc_key="question")
    answer_total = _resolve_stage3_page_total(base_record, doc_key="answer")
    return {
        "status": _combine_stage3_statuses(
            [
                (aggregate_record or {}).get("overall_status"),
                (question_record or {}).get("overall_status"),
                (answer_record or {}).get("overall_status"),
            ]
        ),
        "record_path": str(output_dir / "stage3_record.json"),
        "question_record_path": str(output_dir / "stage3_record.question.json"),
        "answer_record_path": str(output_dir / "stage3_record.answer.json"),
        "started_at": base_record.get("started_at"),
        "finished_at": base_record.get("finished_at"),
        "warning_count": len((aggregate_record or {}).get("warnings", [])),
        "phase_results": dict((aggregate_record or {}).get("phase_results", {})),
        "summary": summary,
        "output_dir": summary.get("output_dir"),
        "question_markdown_path": summary.get("question_markdown_path"),
        "answer_markdown_path": summary.get("answer_markdown_path"),
        "figure_assets_path": summary.get("figure_assets_path"),
        "question": {
            "page_total": summary.get("question_page_count") or question_total,
            "page_done": (
                question_checkpoint.next_page_index
                if question_checkpoint is not None
                else summary.get("question_step_count")
            ),
            "pending_figure_jobs": len(question_checkpoint.pending_figure_jobs) if question_checkpoint is not None else 0,
            "pending_placement_jobs": len(question_checkpoint.pending_placement_jobs) if question_checkpoint is not None else 0,
            "warning_count": len(question_checkpoint.warnings) if question_checkpoint is not None else 0,
        },
        "answer": {
            "page_total": summary.get("answer_page_count") or answer_total,
            "page_done": (
                answer_checkpoint.next_page_index
                if answer_checkpoint is not None
                else summary.get("answer_step_count")
            ),
            "pending_figure_jobs": len(answer_checkpoint.pending_figure_jobs) if answer_checkpoint is not None else 0,
            "pending_placement_jobs": len(answer_checkpoint.pending_placement_jobs) if answer_checkpoint is not None else 0,
            "warning_count": len(answer_checkpoint.warnings) if answer_checkpoint is not None else 0,
        },
    }


def snapshot_stage4(book_root: Path) -> dict[str, Any]:
    match_dir = book_root / "05_match"
    record_path = match_dir / "match_record.json"
    checkpoint_path = match_dir / "match_checkpoint.json"
    source_snapshot_dir = match_dir / "source_snapshot"
    source_snapshot_manifest_path = match_dir / "source_snapshot_manifest.json"
    record_payload = read_json_if_exists(record_path)
    checkpoint_payload = read_json_if_exists(checkpoint_path)
    if record_payload is None and checkpoint_payload is None:
        return {"status": "not_started", "record_path": str(record_path)}

    record = MatchRecord.from_payload(record_payload or {})
    checkpoint = MatchCheckpoint.from_payload(checkpoint_payload or {})
    exact_count = len([item for item in record.matches if item.status == "exact"])
    probable_count = len([item for item in record.matches if item.status == "probable"])
    resolved_count = exact_count + probable_count
    total_count = len(record.matches) + len(record.pending) + len(record.unresolved)
    return {
        "status": record.status,
        "record_path": str(record_path),
        "checkpoint_path": str(checkpoint_path),
        "output_dir": str(match_dir),
        "matched_pairs_path": str(match_dir / "matched_pairs.json"),
        "matched_preview_path": str(match_dir / "matched_preview.md"),
        "match_steps_path": str(match_dir / "match_steps.jsonl"),
        "source_snapshot_dir": str(source_snapshot_dir),
        "source_snapshot_manifest_path": str(source_snapshot_manifest_path),
        "started_at": record.started_at,
        "finished_at": record.finished_at,
        "exact_count": exact_count,
        "probable_count": probable_count,
        "resolved_count": resolved_count,
        "total_count": total_count,
        "pending_count": len(record.pending),
        "unresolved_count": len(record.unresolved),
        "warning_count": len(record.warnings),
        "resume_count": record.resume_count,
        "last_resumed_at": record.last_resumed_at,
        "last_error_message": record.last_error_message,
        "state": {
            "answer_cursor": checkpoint.state.answer_cursor,
            "question_cursor": checkpoint.state.question_cursor,
            "active_answer_status": checkpoint.state.active_answer_status,
            "finished": checkpoint.state.finished,
        },
    }


def snapshot_stage5(book_root: Path) -> dict[str, Any]:
    result_dirs = _stage5_result_dir_candidates(book_root)
    result_dir = result_dirs[0]
    record_path = result_dir / "stage5_record.json"
    payload = None
    for candidate_dir in result_dirs:
        candidate_record_path = candidate_dir / "stage5_record.json"
        candidate_payload = read_json_if_exists(candidate_record_path)
        if candidate_payload is None:
            continue
        result_dir = candidate_dir
        record_path = candidate_record_path
        payload = candidate_payload
        break
    if payload is None:
        aggregated_json_path = None
        preview_path = None
        for candidate_dir in result_dirs:
            aggregated_json_path = _find_stage5_output(candidate_dir, suffix=".json", exclude_names={"stage5_record.json"})
            preview_path = _find_stage5_output(candidate_dir, suffix=".md")
            if aggregated_json_path is not None or preview_path is not None:
                result_dir = candidate_dir
                record_path = candidate_dir / "stage5_record.json"
                break
        if aggregated_json_path is None and preview_path is None:
            return {"status": "not_started", "record_path": str(record_path), "output_dir": str(result_dir)}
        summary = {
            "status": "completed",
            "export_mode": "full",
            "output_dir": str(result_dir),
            "record_path": str(record_path),
            "aggregated_json_path": str(aggregated_json_path) if aggregated_json_path is not None else None,
            "preview_path": str(preview_path) if preview_path is not None else None,
        }
        return {
            "status": "completed",
            "record_path": str(record_path),
            "output_dir": str(result_dir),
            "started_at": None,
            "finished_at": None,
            "warning_count": 0,
            "export_mode": summary.get("export_mode"),
            "full_transcription_dir": summary.get("full_transcription_dir"),
            "aggregated_json_path": str(aggregated_json_path) if aggregated_json_path is not None else None,
            "preview_path": str(preview_path) if preview_path is not None else None,
            "summary": summary,
        }

    summary = dict(payload.get("summary", {}))
    return {
        "status": str(payload.get("status", summary.get("status", "completed"))),
        "record_path": str(record_path),
        "output_dir": summary.get("output_dir"),
        "started_at": payload.get("started_at"),
        "finished_at": payload.get("finished_at"),
        "warning_count": int(payload.get("warning_count", 0) or 0),
        "export_mode": summary.get("export_mode"),
        "full_transcription_dir": summary.get("full_transcription_dir"),
        "aggregated_json_path": summary.get("aggregated_json_path"),
        "preview_path": summary.get("preview_path"),
        "summary": summary,
    }


def _stage5_result_dir_candidates(book_root: Path) -> tuple[Path, ...]:
    preferred = book_root.parent.parent / "result" / book_root.name
    legacy = book_root / "result" / book_root.name
    if preferred == legacy:
        return (preferred,)
    return (preferred, legacy)


def snapshot_book_runtime(book_root: Path) -> dict[str, Any]:
    return {
        "stage1": snapshot_stage1(book_root),
        "stage2": snapshot_stage2(book_root),
        "stage3": snapshot_stage3(book_root),
        "stage4": snapshot_stage4(book_root),
        "stage5": snapshot_stage5(book_root),
    }


def _resolve_stage3_page_total(record_payload: dict[str, Any], *, doc_key: str) -> int:
    run_signature = dict(record_payload.get("run_signature", {}))
    raw_dir = str(run_signature.get(f"{doc_key}_dir", "")).strip()
    if not raw_dir:
        return 0
    page_dir = Path(raw_dir)
    if not page_dir.exists():
        return 0
    max_pages = run_signature.get(f"max_{doc_key}_pages")
    pages = sorted(page_dir.glob("page_*.png"))
    if max_pages not in (None, ""):
        try:
            pages = pages[: int(max_pages)]
        except (TypeError, ValueError):
            pass
    return len(pages)


def _combine_stage3_statuses(statuses: list[object]) -> str:
    normalized = [str(status or "").strip().lower() for status in statuses if str(status or "").strip()]
    if any(status == "failed" for status in normalized):
        return "failed"
    if any(status == "running" for status in normalized):
        return "running"
    if any(status == "stopped" for status in normalized):
        return "stopped"
    if any(status == "completed_with_warning" for status in normalized):
        return "completed_with_warning"
    if any(status == "completed" for status in normalized):
        return "completed"
    return "not_started"


def _find_stage5_output(result_dir: Path, *, suffix: str, exclude_names: set[str] | None = None) -> Path | None:
    if not result_dir.exists():
        return None
    excluded = exclude_names or set()
    for candidate in sorted(result_dir.glob(f"*{suffix}")):
        if candidate.name in excluded:
            continue
        return candidate
    return None
