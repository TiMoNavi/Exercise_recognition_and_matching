from __future__ import annotations

import json
from pathlib import Path
from typing import Callable

from GPT.client import ResponsesClient, StructuredModelClient
from common.settings import load_settings
from stage2.models import Stage2Context, Stage2RunRecord
from stage2.phase_00_bootstrap.service import bootstrap_run
from stage2.record import finish_phase, start_phase, utc_now_iso, write_record

PHASE_10_REQUEST_TIMEOUT_SECONDS = 240.0
PHASE_30_REQUEST_TIMEOUT_SECONDS = 300.0
PHASE_40_REQUEST_TIMEOUT_SECONDS = 180.0
PHASE_45_REQUEST_TIMEOUT_SECONDS = 180.0


def _build_model_client_factory(
    *,
    provider_profile: str | None,
    model: str,
    reasoning_effort: str,
    request_timeout_seconds: float | None = None,
) -> Callable[[], StructuredModelClient]:
    def factory() -> StructuredModelClient:
        settings = load_settings(profile_name=provider_profile)
        settings.model = model
        settings.reasoning_effort = reasoning_effort
        if request_timeout_seconds is not None:
            settings.request_timeout_seconds = max(settings.request_timeout_seconds, float(request_timeout_seconds))
        return ResponsesClient(settings)

    return factory


def _load_completed_summary(record_path: Path, final_json_path: Path) -> dict[str, object] | None:
    if not record_path.exists() or not final_json_path.exists():
        return None
    try:
        payload = json.loads(record_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    status = str(payload.get("overall_status", "")).strip().lower()
    if status not in {"completed", "completed_with_warning"}:
        return None
    summary = payload.get("summary")
    if isinstance(summary, dict):
        return summary
    return None


def _clear_stage2_outputs(output_dir: Path) -> None:
    raw_dir = output_dir / "raw_dictionary_md"
    for path in [
        output_dir / "stage2_record.json",
        output_dir / "question_dictionary.json",
        output_dir / "question_dictionary_rules.json",
        output_dir / "question_dictionary_entries.json",
        output_dir / "question_dictionary_draft.json",
        output_dir / "question_dictionary_review.json",
        output_dir / "question_dictionary_prune_review.json",
    ]:
        if path.exists():
            path.unlink()
    if raw_dir.exists():
        for child in raw_dir.glob("*.md"):
            child.unlink()
    if output_dir.exists():
        for child in output_dir.glob("*_question_dictionary.md"):
            child.unlink()
        for child in output_dir.glob("*_目录文档骨架.md"):
            child.unlink()


def _mark_skipped_phase(record: Stage2RunRecord, phase_name: str, message: str) -> None:
    start_phase(record, phase_name, message)
    finish_phase(record, phase_name, status="skipped", message=message)


def _mark_running_phase_failed(record: Stage2RunRecord, exc: Exception) -> None:
    for phase_name, phase in reversed(list(record.phase_results.items())):
        if str(phase.get("status", "")).strip().lower() != "running":
            continue
        finish_phase(record, phase_name, status="failed", message=str(exc))
        return


def _remember_client(clients: list[StructuredModelClient], client: StructuredModelClient) -> None:
    if all(existing is not client for existing in clients):
        clients.append(client)


def process_book_root(
    book_root: Path,
    *,
    output_book_root: Path | None = None,
    provider_profile: str | None = None,
    model: str = "gpt-5.4",
    reasoning_effort: str = "high",
    resume: bool = True,
    model_client_factory: Callable[[], StructuredModelClient] | None = None,
) -> dict[str, object]:
    from stage2.phase_10_extract_catalogue_pages.service import run as run_phase_10
    from stage2.phase_20_merge_raw_dictionary.service import run as run_phase_20
    from stage2.phase_30_build_tree.service import run as run_phase_30
    from stage2.phase_40_review_tree.service import run as run_phase_40
    from stage2.phase_45_prune_duplicate_views.service import run as run_phase_45
    from stage2.phase_50_finalize.service import build_draft_payload, run as run_phase_50

    book_root = book_root.resolve()
    output_book_root = (output_book_root or book_root).resolve()
    output_dir = output_book_root / "02_dictionary"
    record_path = output_dir / "stage2_record.json"
    final_json_path = output_dir / "question_dictionary.json"

    if resume:
        existing = _load_completed_summary(record_path, final_json_path)
        if existing is not None:
            return existing
    else:
        _clear_stage2_outputs(output_dir)

    if model_client_factory is None:
        phase_10_model_client_factory = _build_model_client_factory(
            provider_profile=provider_profile,
            model=model,
            reasoning_effort=reasoning_effort,
            request_timeout_seconds=PHASE_10_REQUEST_TIMEOUT_SECONDS,
        )
        phase_30_model_client_factory = _build_model_client_factory(
            provider_profile=provider_profile,
            model=model,
            reasoning_effort=reasoning_effort,
            request_timeout_seconds=PHASE_30_REQUEST_TIMEOUT_SECONDS,
        )
        phase_40_model_client_factory = _build_model_client_factory(
            provider_profile=provider_profile,
            model=model,
            reasoning_effort=reasoning_effort,
            request_timeout_seconds=PHASE_40_REQUEST_TIMEOUT_SECONDS,
        )
        phase_45_model_client_factory = _build_model_client_factory(
            provider_profile=provider_profile,
            model=model,
            reasoning_effort=reasoning_effort,
            request_timeout_seconds=PHASE_45_REQUEST_TIMEOUT_SECONDS,
        )
    else:
        phase_10_model_client_factory = model_client_factory
        phase_30_model_client_factory = model_client_factory
        phase_40_model_client_factory = model_client_factory
        phase_45_model_client_factory = model_client_factory

    context: Stage2Context | None = None
    record: Stage2RunRecord | None = None
    opened_clients: list[StructuredModelClient] = []
    try:
        context, record = bootstrap_run(
            book_root=book_root,
            output_book_root=output_book_root,
            provider_profile=provider_profile,
        )

        if context.has_real_catalogue:
            phase_10_model_client = phase_10_model_client_factory()
            _remember_client(opened_clients, phase_10_model_client)
            page_extractions = run_phase_10(context, record, model_client=phase_10_model_client)
            merged_path = run_phase_20(context, record, page_extractions=page_extractions)
            phase_30_model_client = phase_30_model_client_factory()
            _remember_client(opened_clients, phase_30_model_client)
            rules_payload = run_phase_30(context, record, model_client=phase_30_model_client, merged_path=merged_path)
            phase_40_model_client = phase_40_model_client_factory()
            _remember_client(opened_clients, phase_40_model_client)
            entries_payload = run_phase_40(
                context,
                record,
                model_client=phase_40_model_client,
                merged_path=merged_path,
                rules_payload=rules_payload,
            )
            draft_payload = build_draft_payload(
                context,
                record_warnings=record.warnings,
                rules_payload=rules_payload,
                entries_payload=entries_payload,
            )
            phase_45_model_client = phase_45_model_client_factory()
            _remember_client(opened_clients, phase_45_model_client)
            draft_payload = run_phase_45(
                context,
                record,
                model_client=phase_45_model_client,
                draft_payload=draft_payload,
            )
        else:
            page_extractions = []
            rules_payload = None
            entries_payload = None
            draft_payload = build_draft_payload(
                context,
                record_warnings=record.warnings,
                rules_payload=None,
                entries_payload=None,
            )
            _mark_skipped_phase(record, "phase_10_extract_catalogue_pages", "no real catalogue pages to extract")
            _mark_skipped_phase(record, "phase_20_merge_raw_dictionary", "no raw catalogue markdown to merge")
            _mark_skipped_phase(record, "phase_30_detect_level_patterns", "no real catalogue pages to detect level patterns from")
            _mark_skipped_phase(record, "phase_40_label_catalogue_entries", "no real catalogue pages to label entries from")
            _mark_skipped_phase(record, "phase_45_prune_duplicate_views", "no real catalogue tree to review")

        summary = run_phase_50(
            context,
            record,
            page_extractions=page_extractions,
            draft_payload=draft_payload,
        )
        record.finished_at = utc_now_iso()
        record.overall_status = str(summary.get("status", "completed"))
        record.summary = dict(summary)
        write_record(record)
        return summary
    except Exception as exc:
        if record is not None:
            _mark_running_phase_failed(record, exc)
            record.finished_at = utc_now_iso()
            record.overall_status = "failed"
            write_record(record)
        raise
    finally:
        for model_client in opened_clients:
            if hasattr(model_client, "close"):
                model_client.close()
