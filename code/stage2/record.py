from __future__ import annotations

import json
from dataclasses import asdict, is_dataclass
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any

from .models import Stage2RunRecord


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


def write_record(record: Stage2RunRecord) -> None:
    record.record_path.parent.mkdir(parents=True, exist_ok=True)
    with record.record_path.open("w", encoding="utf-8") as handle:
        json.dump(json_ready(record), handle, ensure_ascii=False, indent=2)
        handle.write("\n")


def start_phase(record: Stage2RunRecord, phase_name: str, message: str = "") -> None:
    record.phase_results[phase_name] = {
        "status": "running",
        "message": message,
        "started_at": utc_now_iso(),
        "finished_at": None,
    }
    write_record(record)


def finish_phase(
    record: Stage2RunRecord,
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
