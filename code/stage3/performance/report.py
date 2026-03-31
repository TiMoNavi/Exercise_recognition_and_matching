from __future__ import annotations

import statistics
from pathlib import Path
from typing import Any, Iterable

from stage1.json_io import read_jsonl, write_json, write_jsonl
from stage3.performance.profiler import classify_model_request_failure

DOC_KINDS = ("question", "answer")


def _read_jsonl_if_exists(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    return read_jsonl(path)


def _read_jsonl_many(paths: Iterable[Path]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for path in paths:
        rows.extend(_read_jsonl_if_exists(path))
    return rows


def _sum_numeric(rows: Iterable[dict[str, Any]], key: str) -> float:
    total = 0.0
    for row in rows:
        try:
            total += float(row.get(key, 0.0) or 0.0)
        except (TypeError, ValueError):
            continue
    return total


def _safe_avg(total: float, count: int) -> float:
    if count <= 0:
        return 0.0
    return total / count


def _safe_rate(count: int, total_seconds: float) -> float:
    if count <= 0 or total_seconds <= 0:
        return 0.0
    return count / total_seconds


def _collect_distribution(rows: Iterable[dict[str, Any]], key: str) -> list[float]:
    values: list[float] = []
    for row in rows:
        try:
            value = float(row.get(key, 0.0) or 0.0)
        except (TypeError, ValueError):
            continue
        if value > 0.0:
            values.append(value)
    return values


def _median(values: list[float]) -> float:
    if not values:
        return 0.0
    return float(statistics.median(values))


def _safe_max(values: list[float]) -> float:
    if not values:
        return 0.0
    return max(values)


def _collect_numeric_from_rows(
    rows: Iterable[dict[str, Any]],
    extractor,
) -> list[float]:
    values: list[float] = []
    for row in rows:
        try:
            value = float(extractor(row) or 0.0)
        except (TypeError, ValueError):
            continue
        if value > 0.0:
            values.append(value)
    return values


def _dict_from_counts_desc(items: dict[str, int]) -> dict[str, int]:
    return {
        key: items[key]
        for key in sorted(items, key=lambda item: (-items[item], item))
    }


def _request_failure_analysis(row: dict[str, Any]) -> dict[str, Any]:
    existing = row.get("failure_analysis")
    if isinstance(existing, dict) and existing:
        return dict(existing)
    return classify_model_request_failure(
        status=str(row.get("status", "") or ""),
        error_message=str(row.get("error", "") or ""),
        client_metrics=dict(row.get("client_metrics", {}) or {}),
    )


def _build_request_payload_profile(rows: list[dict[str, Any]]) -> dict[str, Any]:
    prompt_chars = _collect_numeric_from_rows(rows, lambda row: row.get("prompt_chars", 0.0))
    image_total_mb = _collect_numeric_from_rows(rows, lambda row: float(row.get("image_file_total_bytes", 0.0) or 0.0) / (1024.0 * 1024.0))
    estimated_base64_mb = _collect_numeric_from_rows(
        rows,
        lambda row: float(dict(row.get("client_metrics", {}) or {}).get("estimated_base64_image_bytes", 0.0) or 0.0)
        / (1024.0 * 1024.0),
    )
    image_total_megapixels = _collect_numeric_from_rows(rows, lambda row: row.get("image_total_megapixels", 0.0))
    request_total_seconds = _collect_numeric_from_rows(
        rows,
        lambda row: dict(row.get("client_metrics", {}) or {}).get("total_seconds", row.get("wrapper_total_seconds", 0.0)),
    )
    return {
        "count": len(rows),
        "avg_prompt_chars": _safe_avg(sum(prompt_chars), len(prompt_chars)),
        "max_prompt_chars": _safe_max(prompt_chars),
        "avg_image_file_total_mb": _safe_avg(sum(image_total_mb), len(image_total_mb)),
        "max_image_file_total_mb": _safe_max(image_total_mb),
        "avg_estimated_base64_mb": _safe_avg(sum(estimated_base64_mb), len(estimated_base64_mb)),
        "max_estimated_base64_mb": _safe_max(estimated_base64_mb),
        "avg_image_total_megapixels": _safe_avg(sum(image_total_megapixels), len(image_total_megapixels)),
        "max_image_total_megapixels": _safe_max(image_total_megapixels),
        "avg_request_seconds": _safe_avg(sum(request_total_seconds), len(request_total_seconds)),
        "max_request_seconds": _safe_max(request_total_seconds),
    }


def _build_model_failure_analysis(rows: list[dict[str, Any]]) -> dict[str, Any]:
    category_counts: dict[str, int] = {}
    reason_counts: dict[str, int] = {}
    http_status_counts: dict[str, int] = {}
    task_counts: dict[str, int] = {}
    timeout_like_count = 0
    retry_exhausted_timeout_count = 0
    slowest_samples: list[dict[str, Any]] = []

    for row in rows:
        failure = _request_failure_analysis(row)
        category = str(failure.get("category", "") or "unknown").strip() or "unknown"
        reason = str(failure.get("reason", "") or "unknown").strip() or "unknown"
        task_name = str(row.get("task_name", "") or "unknown").strip() or "unknown"
        http_status_code = failure.get("http_status_code")

        category_counts[category] = category_counts.get(category, 0) + 1
        reason_counts[reason] = reason_counts.get(reason, 0) + 1
        task_counts[task_name] = task_counts.get(task_name, 0) + 1
        if http_status_code is not None:
            http_key = str(http_status_code)
            http_status_counts[http_key] = http_status_counts.get(http_key, 0) + 1
        if bool(failure.get("is_timeout_like")):
            timeout_like_count += 1
        if bool(failure.get("is_retry_exhausted_timeout")):
            retry_exhausted_timeout_count += 1

        slowest_samples.append(
            {
                "task_name": task_name,
                "current_page_name": row.get("current_page_name"),
                "failure_category": category,
                "failure_reason": reason,
                "prompt_chars": row.get("prompt_chars"),
                "image_file_total_mb": float(row.get("image_file_total_bytes", 0.0) or 0.0) / (1024.0 * 1024.0),
                "wrapper_total_seconds": float(row.get("wrapper_total_seconds", 0.0) or 0.0),
            }
        )

    slowest_samples.sort(key=lambda item: float(item.get("wrapper_total_seconds", 0.0) or 0.0), reverse=True)
    return {
        "failed_request_count": len(rows),
        "timeout_like_count": timeout_like_count,
        "retry_exhausted_timeout_count": retry_exhausted_timeout_count,
        "categories": _dict_from_counts_desc(category_counts),
        "reasons": _dict_from_counts_desc(reason_counts),
        "http_status_codes": _dict_from_counts_desc(http_status_counts),
        "task_names": _dict_from_counts_desc(task_counts),
        "slowest_failed_requests": slowest_samples[:5],
    }


def _build_page_failure_analysis(rows: list[dict[str, Any]]) -> dict[str, Any]:
    category_counts: dict[str, int] = {}
    reason_counts: dict[str, int] = {}
    for row in rows:
        category = str(row.get("failure_category", "") or "").strip()
        reason = str(row.get("failure_reason", "") or "").strip()
        if not category or not reason:
            inferred = classify_model_request_failure(
                status="failed",
                error_message=str(row.get("error", "") or ""),
                client_metrics=dict((row.get("model_request") or {}).get("client_metrics", {}) or {}),
            )
            category = category or str(inferred.get("category", "") or "unknown").strip() or "unknown"
            reason = reason or str(inferred.get("reason", "") or "unknown").strip() or "unknown"
        category_counts[category] = category_counts.get(category, 0) + 1
        reason_counts[reason] = reason_counts.get(reason, 0) + 1
    return {
        "failed_page_count": len(rows),
        "categories": _dict_from_counts_desc(category_counts),
        "reasons": _dict_from_counts_desc(reason_counts),
    }


def _resolve_log_paths(performance_dir: Path, *, doc_kind: str | None = None) -> tuple[list[Path], list[Path]]:
    performance_dir = performance_dir.resolve()
    if doc_kind is not None:
        normalized_doc_kind = str(doc_kind or "").strip().lower()
        doc_dir = performance_dir / normalized_doc_kind
        return [doc_dir / "page_steps.jsonl"], [doc_dir / "model_requests.jsonl"]

    doc_page_paths = [performance_dir / name / "page_steps.jsonl" for name in DOC_KINDS]
    doc_model_paths = [performance_dir / name / "model_requests.jsonl" for name in DOC_KINDS]
    if any(path.exists() for path in [*doc_page_paths, *doc_model_paths]):
        return doc_page_paths, doc_model_paths
    return [performance_dir / "page_steps.jsonl"], [performance_dir / "model_requests.jsonl"]


def _build_summary_from_rows(
    *,
    performance_dir: Path,
    page_steps: list[dict[str, Any]],
    model_requests: list[dict[str, Any]],
) -> dict[str, Any]:
    performance_dir = performance_dir.resolve()

    page_ok = [row for row in page_steps if str(row.get("status", "")).strip() == "completed"]
    page_failed = [row for row in page_steps if str(row.get("status", "")).strip() == "failed"]
    request_ok = [row for row in model_requests if str(row.get("status", "")).strip() == "completed"]
    request_failed = [row for row in model_requests if str(row.get("status", "")).strip() == "failed"]

    total_page_seconds = _sum_numeric(page_ok, "page_total_seconds")
    total_prompt_seconds = _sum_numeric(page_ok, "prompt_build_seconds")
    total_model_seconds = _sum_numeric(page_ok, "model_call_seconds")
    total_crop_seconds = _sum_numeric(page_ok, "figure_crop_seconds")
    total_previous_page_markdown_chars = _sum_numeric(page_ok, "previous_page_markdown_chars")
    total_text_context_chars = _sum_numeric(page_ok, "text_context_total_chars")

    build_payload_seconds = 0.0
    provider_wait_seconds = 0.0
    response_json_seconds = 0.0
    parse_output_seconds = 0.0
    request_total_seconds = 0.0
    request_image_total_bytes = 0.0
    request_image_count = 0.0
    for row in request_ok:
        client_metrics = dict(row.get("client_metrics", {}) or {})
        build_payload_seconds += float(client_metrics.get("build_payload_seconds", 0.0) or 0.0)
        provider_wait_seconds += float(client_metrics.get("http_post_seconds", 0.0) or 0.0)
        response_json_seconds += float(client_metrics.get("response_json_seconds", 0.0) or 0.0)
        parse_output_seconds += float(client_metrics.get("parse_output_seconds", 0.0) or 0.0)
        request_total_seconds += float(client_metrics.get("total_seconds", row.get("wrapper_total_seconds", 0.0)) or 0.0)
        request_image_total_bytes += float(row.get("image_file_total_bytes", 0.0) or 0.0)
        request_image_count += float(row.get("image_count", 0.0) or 0.0)

    page_total_distribution = _collect_distribution(page_ok, "page_total_seconds")
    model_total_distribution = _collect_distribution(page_ok, "model_call_seconds")

    summary = {
        "performance_dir": str(performance_dir),
        "page_step_count": len(page_steps),
        "page_step_completed_count": len(page_ok),
        "page_step_failed_count": len(page_failed),
        "model_request_count": len(model_requests),
        "model_request_completed_count": len(request_ok),
        "model_request_failed_count": len(request_failed),
        "throughput": {
            "total_page_seconds": total_page_seconds,
            "avg_page_seconds": _safe_avg(total_page_seconds, len(page_ok)),
            "median_page_seconds": _median(page_total_distribution),
            "pages_per_minute": _safe_rate(len(page_ok), total_page_seconds) * 60.0,
            "pages_per_hour": _safe_rate(len(page_ok), total_page_seconds) * 3600.0,
        },
        "page_stage_breakdown": {
            "total_prompt_build_seconds": total_prompt_seconds,
            "avg_prompt_build_seconds": _safe_avg(total_prompt_seconds, len(page_ok)),
            "total_model_call_seconds": total_model_seconds,
            "avg_model_call_seconds": _safe_avg(total_model_seconds, len(page_ok)),
            "median_model_call_seconds": _median(model_total_distribution),
            "total_figure_crop_seconds": total_crop_seconds,
            "avg_figure_crop_seconds": _safe_avg(total_crop_seconds, len(page_ok)),
        },
        "text_context": {
            "total_previous_page_markdown_chars": total_previous_page_markdown_chars,
            "avg_previous_page_markdown_chars": _safe_avg(total_previous_page_markdown_chars, len(page_ok)),
            "total_text_context_chars": total_text_context_chars,
            "avg_text_context_chars": _safe_avg(total_text_context_chars, len(page_ok)),
        },
        "model_request_breakdown": {
            "total_request_seconds": request_total_seconds,
            "avg_request_seconds": _safe_avg(request_total_seconds, len(request_ok)),
            "total_build_payload_seconds": build_payload_seconds,
            "avg_build_payload_seconds": _safe_avg(build_payload_seconds, len(request_ok)),
            "total_provider_wait_seconds": provider_wait_seconds,
            "avg_provider_wait_seconds": _safe_avg(provider_wait_seconds, len(request_ok)),
            "total_response_json_seconds": response_json_seconds,
            "avg_response_json_seconds": _safe_avg(response_json_seconds, len(request_ok)),
            "total_parse_output_seconds": parse_output_seconds,
            "avg_parse_output_seconds": _safe_avg(parse_output_seconds, len(request_ok)),
            "avg_image_count": _safe_avg(request_image_count, len(request_ok)),
            "avg_image_file_total_mb": _safe_avg(request_image_total_bytes, len(request_ok)) / (1024.0 * 1024.0),
        },
        "request_payload_profile": {
            "completed": _build_request_payload_profile(request_ok),
            "failed": _build_request_payload_profile(request_failed),
        },
        "failure_analysis": {
            "model_requests": _build_model_failure_analysis(request_failed),
            "page_steps": _build_page_failure_analysis(page_failed),
        },
        "current_judgement": {
            "dominant_page_stage": _pick_dominant_stage(
                prompt_seconds=total_prompt_seconds,
                model_seconds=total_model_seconds,
                crop_seconds=total_crop_seconds,
            ),
            "dominant_request_stage": _pick_dominant_request_stage(
                build_payload_seconds=build_payload_seconds,
                provider_wait_seconds=provider_wait_seconds,
                response_json_seconds=response_json_seconds,
                parse_output_seconds=parse_output_seconds,
            ),
            "dominant_failure_category": _pick_dominant_failure_category(request_failed),
        },
    }
    return summary


def build_performance_summary(performance_dir: Path, *, doc_kind: str | None = None) -> dict[str, Any]:
    performance_dir = performance_dir.resolve()
    page_paths, model_paths = _resolve_log_paths(performance_dir, doc_kind=doc_kind)
    page_steps = _read_jsonl_many(page_paths)
    model_requests = _read_jsonl_many(model_paths)
    return _build_summary_from_rows(
        performance_dir=performance_dir if doc_kind is None else performance_dir / str(doc_kind).strip().lower(),
        page_steps=page_steps,
        model_requests=model_requests,
    )


def _pick_dominant_stage(*, prompt_seconds: float, model_seconds: float, crop_seconds: float) -> str:
    values = {
        "prompt_build": prompt_seconds,
        "model_call": model_seconds,
        "figure_crop": crop_seconds,
    }
    label, value = max(values.items(), key=lambda item: item[1])
    return label if value > 0.0 else "unknown"


def _pick_dominant_request_stage(
    *,
    build_payload_seconds: float,
    provider_wait_seconds: float,
    response_json_seconds: float,
    parse_output_seconds: float,
) -> str:
    values = {
        "build_payload": build_payload_seconds,
        "provider_wait_or_inference": provider_wait_seconds,
        "response_json": response_json_seconds,
        "parse_output": parse_output_seconds,
    }
    label, value = max(values.items(), key=lambda item: item[1])
    return label if value > 0.0 else "unknown"


def _pick_dominant_failure_category(rows: list[dict[str, Any]]) -> str:
    if not rows:
        return "none"
    counts = _build_model_failure_analysis(rows)["categories"]
    if not counts:
        return "unknown"
    return next(iter(counts))


def write_performance_summary(performance_dir: Path, *, doc_kind: str | None = None) -> dict[str, Any]:
    performance_dir = performance_dir.resolve()
    summary = build_performance_summary(performance_dir, doc_kind=doc_kind)
    output_path = performance_dir / "summary.json"
    if doc_kind is not None:
        output_path = performance_dir / str(doc_kind).strip().lower() / "summary.json"
    write_json(output_path, summary)
    return summary


def write_aggregated_logs(performance_dir: Path) -> dict[str, Any]:
    performance_dir = performance_dir.resolve()
    page_paths, model_paths = _resolve_log_paths(performance_dir)
    page_rows = _read_jsonl_many(page_paths)
    model_rows = _read_jsonl_many(model_paths)
    write_jsonl(performance_dir / "page_steps.jsonl", page_rows)
    write_jsonl(performance_dir / "model_requests.jsonl", model_rows)
    summary = _build_summary_from_rows(
        performance_dir=performance_dir,
        page_steps=page_rows,
        model_requests=model_rows,
    )
    write_json(performance_dir / "summary.json", summary)
    return summary
