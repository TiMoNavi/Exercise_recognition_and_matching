from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from stage1.json_io import read_json, write_json

from .models import Stage3RunRecord


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def write_record(record: Stage3RunRecord) -> None:
    write_json(record.record_path, record)


def start_phase(record: Stage3RunRecord, phase_name: str, message: str = "") -> None:
    record.phase_results[phase_name] = {
        "status": "running",
        "message": message,
        "started_at": utc_now_iso(),
        "finished_at": None,
    }
    write_record(record)


def finish_phase(
    record: Stage3RunRecord,
    phase_name: str,
    *,
    status: str,
    message: str = "",
    details: dict[str, Any] | None = None,
) -> None:
    phase = record.phase_results.setdefault(phase_name, {})
    phase["status"] = status
    phase["message"] = message
    phase["finished_at"] = utc_now_iso()
    if details is not None:
        phase["details"] = details
    write_record(record)


def load_json_if_exists(path: Path) -> dict[str, Any] | None:
    if not path.exists():
        return None
    return read_json(path)


def assert_signature_matches(existing_signature: object, expected_signature: dict[str, Any], *, label: str) -> None:
    if not isinstance(existing_signature, dict):
        raise RuntimeError(f"{label} is missing a valid run signature. Re-run with --no-resume.")
    if dict(existing_signature) != dict(expected_signature):
        raise RuntimeError(f"{label} was created with a different input or page limit. Re-run with --no-resume.")
