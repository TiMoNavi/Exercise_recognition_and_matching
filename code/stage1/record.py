from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from stage1.json_io import write_json
from stage1.models import BookInput, DocKind, DocProcessResult


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def build_stage1_record(
    *,
    book: BookInput,
    book_root: Path,
    raw_root: Path,
    manifest_root: Path,
    warnings: list[str],
) -> dict[str, Any]:
    docs_payload = {
        doc.doc_kind.value: {
            "doc_kind": doc.doc_kind.value,
            "pdf_path": str(doc.pdf_path),
            "doc_dir": str(raw_root / doc.doc_dir_name),
            "status": "pending",
            "current_subphase": None,
            "completed_subphases": [],
            "page_no_offset": None,
            "renumbering_status": "pending",
            "catalogue_page_count": 0,
            "irrelevant_page_count": 0,
            "warning_count": 0,
            "warnings": [],
        }
        for doc in book.iter_docs()
    }
    return {
        "book_name": book.book_name,
        "book_root": str(book_root),
        "raw_root": str(raw_root),
        "manifest_root": str(manifest_root),
        "output_dir": str(book_root),
        "status": "running",
        "started_at": utc_now_iso(),
        "finished_at": None,
        "current_doc_kind": None,
        "current_subphase": None,
        "doc_count": len(docs_payload),
        "completed_doc_count": 0,
        "warning_count": len(warnings),
        "warnings": list(warnings),
        "last_error_message": "",
        "docs": docs_payload,
    }


def write_stage1_record(record_path: Path, record: dict[str, Any]) -> None:
    write_json(record_path, record)


def start_doc_subphase(
    record: dict[str, Any],
    record_path: Path,
    *,
    doc_kind: DocKind,
    subphase: str,
) -> None:
    doc_payload = record["docs"][doc_kind.value]
    doc_payload["status"] = "running"
    doc_payload["current_subphase"] = subphase
    record["status"] = "running"
    record["current_doc_kind"] = doc_kind.value
    record["current_subphase"] = subphase
    write_stage1_record(record_path, record)


def finish_doc_subphase(
    record: dict[str, Any],
    record_path: Path,
    *,
    doc_kind: DocKind,
    subphase: str,
    details: dict[str, Any] | None = None,
) -> None:
    doc_payload = record["docs"][doc_kind.value]
    completed_subphases = list(doc_payload.get("completed_subphases", []))
    if subphase not in completed_subphases:
        completed_subphases.append(subphase)
    doc_payload["completed_subphases"] = completed_subphases
    doc_payload["current_subphase"] = None
    if details:
        doc_payload.update(details)
    record["current_doc_kind"] = None
    record["current_subphase"] = None
    write_stage1_record(record_path, record)


def complete_doc(
    record: dict[str, Any],
    record_path: Path,
    *,
    doc_result: DocProcessResult,
) -> None:
    doc_payload = record["docs"][doc_result.doc_kind.value]
    doc_payload.update(
        {
            "status": "completed",
            "current_subphase": None,
            "page_no_offset": doc_result.page_no_offset,
            "renumbering_status": doc_result.renumbering_status,
            "catalogue_page_count": doc_result.catalogue_page_count,
            "irrelevant_page_count": doc_result.irrelevant_page_count,
            "warning_count": len(doc_result.warnings),
            "warnings": list(doc_result.warnings),
        }
    )
    record["completed_doc_count"] = sum(
        1
        for payload in record["docs"].values()
        if str(payload.get("status", "")).strip().lower() == "completed"
    )
    record["warning_count"] = len(record.get("warnings", [])) + sum(
        int(payload.get("warning_count", 0) or 0)
        for payload in record["docs"].values()
    )
    record["current_doc_kind"] = None
    record["current_subphase"] = None
    write_stage1_record(record_path, record)


def start_book_subphase(
    record: dict[str, Any],
    record_path: Path,
    *,
    subphase: str,
    doc_kind: DocKind | None = None,
) -> None:
    record["status"] = "running"
    record["current_doc_kind"] = doc_kind.value if doc_kind is not None else None
    record["current_subphase"] = subphase
    write_stage1_record(record_path, record)


def finish_book_subphase(
    record: dict[str, Any],
    record_path: Path,
    *,
    subphase: str,
    doc_kind: DocKind | None = None,
    details: dict[str, Any] | None = None,
) -> None:
    if doc_kind is not None and doc_kind.value in record["docs"] and details:
        record["docs"][doc_kind.value].update(details)
    record["current_doc_kind"] = None
    record["current_subphase"] = None
    write_stage1_record(record_path, record)


def mark_stage1_completed(
    record: dict[str, Any],
    record_path: Path,
    *,
    status: str,
    manifest_path: Path,
    summary_path: Path,
) -> None:
    record["status"] = status
    record["finished_at"] = utc_now_iso()
    record["current_doc_kind"] = None
    record["current_subphase"] = None
    record["manifest_path"] = str(manifest_path)
    record["summary_path"] = str(summary_path)
    write_stage1_record(record_path, record)


def mark_stage1_failed(record: dict[str, Any], record_path: Path, exc: Exception) -> None:
    record["status"] = "failed"
    record["finished_at"] = utc_now_iso()
    record["last_error_message"] = str(exc)[:400]
    write_stage1_record(record_path, record)
