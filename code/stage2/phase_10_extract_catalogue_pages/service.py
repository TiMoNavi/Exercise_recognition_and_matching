from __future__ import annotations

import time
from pathlib import Path
from typing import Sequence

import httpx

from GPT.client import ResponsesAPIError, StructuredModelClient
from stage2.models import PageExtraction, Stage2Context, Stage2RunRecord
from stage2.phase_10_extract_catalogue_pages.prompts import render_extract_prompt
from stage2.phase_10_extract_catalogue_pages.schemas import EXTRACT_PAGE_SCHEMA
from stage2.record import finish_phase, start_phase

MAX_TIMEOUT_RETRIES = 2
TIMEOUT_RETRY_DELAYS_SECONDS = (2.0, 5.0)


def run(
    context: Stage2Context,
    record: Stage2RunRecord,
    *,
    model_client: StructuredModelClient,
) -> list[PageExtraction]:
    phase_name = "phase_10_extract_catalogue_pages"
    start_phase(record, phase_name, "extracting catalogue pages")
    extractions: list[PageExtraction] = []
    warning_count = 0
    retry_count = 0
    current_page_name = ""

    try:
        for page_path in context.source_pages:
            current_page_name = page_path.name
            extraction, page_retry_count = _extract_single_page(context, page_path, model_client=model_client)
            extractions.append(extraction)
            retry_count += page_retry_count
            warning_count += len(extraction.warnings)
            for warning in extraction.warnings:
                if warning not in record.warnings:
                    record.warnings.append(warning)
    except Exception as exc:
        retry_count += _read_retry_count(exc)
        finish_phase(
            record,
            phase_name,
            status="failed",
            message=f"failed on {current_page_name or 'unknown page'}: {exc}",
            details={
                "page_count": len(context.source_pages),
                "completed_page_count": len(extractions),
                "failed_page": current_page_name or None,
                "retry_count": retry_count,
            },
        )
        raise

    finish_phase(
        record,
        phase_name,
        status="completed",
        message=f"extracted {len(extractions)} catalogue pages",
        details={"page_count": len(extractions), "warning_count": warning_count, "retry_count": retry_count},
    )
    return extractions


def _extract_single_page(
    context: Stage2Context,
    page_path: Path,
    *,
    model_client: StructuredModelClient,
) -> tuple[PageExtraction, int]:
    prompt_text = render_extract_prompt(book_name=context.book_name, page_name=page_path.name)
    retry_count = 0

    while True:
        try:
            parsed = model_client.create_structured(
                task_name="stage2_extract_catalogue_page",
                prompt_text=prompt_text,
                schema_name="stage2_extract_catalogue_page",
                schema=EXTRACT_PAGE_SCHEMA,
                image_paths=[page_path],
                metadata={"book_name": context.book_name, "page_name": page_path.name},
            )
            break
        except ResponsesAPIError as exc:
            if retry_count >= MAX_TIMEOUT_RETRIES or not _is_retryable_timeout(exc):
                setattr(exc, "page_retry_count", retry_count)
                raise
            time.sleep(_retry_delay_seconds(retry_count))
            retry_count += 1

    markdown = str(parsed.get("markdown", "")).strip() or "(empty)"
    warnings = _normalize_warning_list(parsed.get("warnings", []))

    markdown_path = context.raw_dir / f"{page_path.stem}.md"
    markdown_path.write_text(f"{markdown}\n", encoding="utf-8")
    return (
        PageExtraction(
            page_name=page_path.name,
            source_path=page_path,
            markdown_path=markdown_path,
            markdown=markdown,
            warnings=warnings,
        ),
        retry_count,
    )


def _is_retryable_timeout(exc: ResponsesAPIError) -> bool:
    if isinstance(exc.__cause__, httpx.TimeoutException):
        return True
    lowered = str(exc).lower()
    return "timed out" in lowered or "timeout" in lowered


def _retry_delay_seconds(retry_count: int) -> float:
    if retry_count < len(TIMEOUT_RETRY_DELAYS_SECONDS):
        return TIMEOUT_RETRY_DELAYS_SECONDS[retry_count]
    return TIMEOUT_RETRY_DELAYS_SECONDS[-1]


def _read_retry_count(exc: Exception) -> int:
    try:
        return int(getattr(exc, "page_retry_count", 0))
    except (TypeError, ValueError):
        return 0


def _normalize_warning_list(value: object) -> list[str]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        return []
    normalized: list[str] = []
    for item in value:
        text = str(item).strip()
        if text and text not in normalized:
            normalized.append(text)
    return normalized
