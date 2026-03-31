from __future__ import annotations

import json
from dataclasses import asdict, is_dataclass
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any

from stage0.models import Stage0RunRecord


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def json_ready(value: Any) -> Any:
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, Enum):
        return value.value
    if is_dataclass(value):
        return {key: json_ready(item) for key, item in asdict(value).items()}
    if isinstance(value, dict):
        return {str(key): json_ready(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [json_ready(item) for item in value]
    return value


def write_record(record: Stage0RunRecord) -> None:
    record.record_path.parent.mkdir(parents=True, exist_ok=True)
    payload = json_ready(record)
    payload["progress"] = json_ready(_build_progress(record))
    with record.record_path.open("w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)
        handle.write("\n")


def start_phase(record: Stage0RunRecord, phase_name: str, message: str = "") -> None:
    record.current_phase = phase_name
    record.phase_results[phase_name] = {
        "status": "running",
        "message": message,
        "started_at": utc_now_iso(),
        "finished_at": None,
    }
    write_record(record)


def finish_phase(
    record: Stage0RunRecord,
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
    if details:
        phase["details"] = details
    write_record(record)


def _build_progress(record: Stage0RunRecord) -> dict[str, Any]:
    progress = dict(record.progress)
    progress.update(
        {
            "current_phase": record.current_phase,
            "phase_status_counts": _count_statuses(record.phase_results.values()),
            "unit_count": len(record.units),
            "unit_status_counts": _count_statuses(record.units),
            "group_count": len(record.groups),
            "group_status_counts": _count_statuses(record.groups),
            "last_error_message": record.last_error_message,
            "workers": int(record.workers or 1),
        }
    )
    return progress


def _count_statuses(items: list[Any] | Any) -> dict[str, int]:
    counts: dict[str, int] = {}
    if isinstance(items, dict):
        iterable = items.values()
    else:
        iterable = items
    for item in iterable:
        status = _extract_status(item)
        counts[status] = counts.get(status, 0) + 1
    return counts


def _extract_status(item: Any) -> str:
    if isinstance(item, dict):
        raw_status = item.get("status")
    else:
        raw_status = getattr(item, "status", None)
    if isinstance(raw_status, Enum):
        return raw_status.value
    normalized = str(raw_status or "").strip().lower()
    return normalized or "unknown"
