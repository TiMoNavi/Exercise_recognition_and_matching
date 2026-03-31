from __future__ import annotations

from pathlib import Path
from typing import Callable

from GPT.client import ResponsesClient, StructuredModelClient
from common.settings import load_settings
from stage0.models import Stage0Context, Stage0RunRecord
from stage0.phase_00_bootstrap.service import bootstrap_run
from stage0.phase_10_intake_convert.service import run as run_phase_10
from stage0.phase_20_classify_pair.service import run as run_phase_20
from stage0.phase_30_merge.service import run as run_phase_30
from stage0.phase_40_recover_split.service import run as run_phase_40
from stage0.phase_50_finalize.service import run as run_phase_50
from stage0.record import utc_now_iso, write_record


def process_source_root(
    input_root: Path,
    *,
    workspace_root: Path = Path("workspace"),
    provider_profile: str | None = None,
    model_client_factory: Callable[[], StructuredModelClient] | None = None,
    workers: int = 1,
) -> dict[str, object]:
    input_root = input_root.resolve()
    workspace_root = workspace_root.resolve()

    if model_client_factory is None:
        model_client_factory = lambda: ResponsesClient(load_settings(profile_name=provider_profile))

    context: Stage0Context | None = None
    record: Stage0RunRecord | None = None
    try:
        context, record = bootstrap_run(
            input_root=input_root,
            workspace_root=workspace_root,
            provider_profile=provider_profile,
            model_client_factory=model_client_factory,
            workers=max(1, int(workers)),
        )
        prepared_units = run_phase_10(context, record)
        classified_units, groups = run_phase_20(context, record, prepared_units)
        groups = run_phase_30(context, record, groups)
        classified_units, groups = run_phase_40(context, record, classified_units, groups)
        summary = run_phase_50(context, record, classified_units, groups)
        record.finished_at = utc_now_iso()
        record.overall_status = str(summary.get("status", "completed"))
        record.summary = summary
        write_record(record)
        return summary
    except Exception as exc:
        if record is not None:
            record.finished_at = utc_now_iso()
            record.overall_status = "failed"
            record.last_error_message = str(exc)[:400]
            write_record(record)
        raise
    finally:
        if context is not None and hasattr(context.model_client, "close"):
            context.model_client.close()
