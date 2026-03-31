from __future__ import annotations

from pathlib import Path
from typing import Callable

from GPT.client import StructuredModelClient
from stage0.models import Stage0Context, Stage0RunRecord
from stage0.record import finish_phase, start_phase, utc_now_iso, write_record


def bootstrap_run(
    *,
    input_root: Path,
    workspace_root: Path,
    provider_profile: str | None,
    model_client_factory: Callable[[], StructuredModelClient],
    workers: int = 1,
) -> tuple[Stage0Context, Stage0RunRecord]:
    run_root = workspace_root / input_root.name
    temp_root = run_root / "_tmp"
    merge_root = temp_root / "merge"
    split_root = temp_root / "split"
    trash_root = temp_root / "trash"
    record_path = run_root / "stage0_record.json"
    run_root.mkdir(parents=True, exist_ok=True)
    merge_root.mkdir(parents=True, exist_ok=True)
    split_root.mkdir(parents=True, exist_ok=True)
    trash_root.mkdir(parents=True, exist_ok=True)

    record = Stage0RunRecord(
        input_root=input_root,
        workspace_root=workspace_root,
        record_path=record_path,
        provider_profile=provider_profile,
        started_at=utc_now_iso(),
        workers=max(1, int(workers)),
    )
    start_phase(record, "phase_00_bootstrap", "validate input and probe provider")

    if not input_root.exists():
        finish_phase(
            record,
            "phase_00_bootstrap",
            status="failed",
            message=f"Input root does not exist: {input_root}",
        )
        record.overall_status = "failed"
        record.finished_at = utc_now_iso()
        write_record(record)
        raise FileNotFoundError(f"Input root does not exist: {input_root}")

    client = model_client_factory()
    try:
        _probe_provider(client)
    except Exception as exc:
        finish_phase(
            record,
            "phase_00_bootstrap",
            status="failed",
            message=f"Provider probe failed: {exc}",
        )
        record.overall_status = "failed"
        record.finished_at = utc_now_iso()
        write_record(record)
        if hasattr(client, "close"):
            client.close()
        raise RuntimeError(f"Provider probe failed: {exc}") from exc

    context = Stage0Context(
        input_root=input_root,
        workspace_root=workspace_root,
        run_root=run_root,
        temp_root=temp_root,
        merge_root=merge_root,
        split_root=split_root,
        trash_root=trash_root,
        record_path=record_path,
        provider_profile=provider_profile,
        model_client=client,
        model_client_factory=model_client_factory,
        workers=max(1, int(workers)),
    )
    finish_phase(
        record,
        "phase_00_bootstrap",
        status="completed",
        message="provider probe succeeded",
        details={"record_path": str(record_path)},
    )
    return context, record


def _probe_provider(client: StructuredModelClient) -> None:
    if hasattr(client, "probe"):
        probe_result = client.probe()
        if not bool(probe_result.get("ok", False)):
            raise RuntimeError(f"Provider probe returned non-ok result: {probe_result}")
        return

    schema = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "ok": {"type": "boolean"},
            "provider": {"type": "string"},
        },
        "required": ["ok", "provider"],
    }
    probe_result = client.create_structured(
        task_name="provider_probe",
        prompt_text="Return JSON only. Set ok=true and provider='alive'.",
        schema_name="provider_probe",
        schema=schema,
        metadata={"phase": "stage0"},
    )
    if not bool(probe_result.get("ok", False)):
        raise RuntimeError(f"Provider probe returned non-ok result: {probe_result}")
