from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from stage1.json_io import read_json, write_json

from .models import Stage3RunRecord

LEGACY_SIGNATURE_DEFAULTS: dict[str, Any] = {
    "answer_two_pass_mode": False,
}
RESUME_COMPATIBILITY_IGNORED_KEYS = {
    "answer_two_pass_mode",
}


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
    payload = read_json(path)
    if not isinstance(payload, dict):
        return payload
    normalized_payload, changed = backfill_signature_defaults(payload)
    if changed:
        write_json(path, normalized_payload)
    return normalized_payload


def _normalize_run_signature(signature: dict[str, Any]) -> dict[str, Any]:
    normalized = dict(signature)
    for key, default_value in LEGACY_SIGNATURE_DEFAULTS.items():
        normalized.setdefault(key, default_value)
    return normalized


def _normalize_run_signature_for_comparison(signature: dict[str, Any]) -> dict[str, Any]:
    normalized = _normalize_run_signature(signature)
    for key in RESUME_COMPATIBILITY_IGNORED_KEYS:
        normalized.pop(key, None)
    return normalized


def backfill_signature_defaults(payload: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    normalized_payload = dict(payload)
    changed = False
    for signature_key in ("run_signature", "stage3_run_signature"):
        signature = normalized_payload.get(signature_key)
        if not isinstance(signature, dict):
            continue
        normalized_signature = _normalize_run_signature(signature)
        if normalized_signature != signature:
            normalized_payload[signature_key] = normalized_signature
            changed = True
    return normalized_payload, changed


def assert_signature_matches(existing_signature: object, expected_signature: dict[str, Any], *, label: str) -> None:
    if not isinstance(existing_signature, dict):
        raise RuntimeError(f"{label} is missing a valid run signature. Re-run with --no-resume.")
    if _normalize_run_signature_for_comparison(dict(existing_signature)) != _normalize_run_signature_for_comparison(
        dict(expected_signature)
    ):
        raise RuntimeError(f"{label} was created with a different input or page limit. Re-run with --no-resume.")
