from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Mapping, Sequence

from PIL import Image

from GPT.client.responses_client import StructuredModelClient
from stage1.json_io import to_jsonable
from stage3.record import utc_now_iso


def _append_jsonl_row(path: Path, row: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(to_jsonable(row), ensure_ascii=False))
        handle.write("\n")


def _safe_file_size(path: Path) -> int:
    try:
        return int(path.stat().st_size)
    except OSError:
        return 0


def _safe_image_dimensions(path: Path) -> list[int] | None:
    try:
        with Image.open(path) as image:
            width_px, height_px = image.size
    except Exception:
        return None
    if width_px <= 0 or height_px <= 0:
        return None
    return [int(width_px), int(height_px)]


def _sum_image_pixels(dimensions: Sequence[list[int] | None]) -> int:
    total_pixels = 0
    for item in dimensions:
        if not item or len(item) != 2:
            continue
        width_px, height_px = item
        if width_px <= 0 or height_px <= 0:
            continue
        total_pixels += int(width_px) * int(height_px)
    return total_pixels


def _extract_inner_metrics(model_client: StructuredModelClient) -> dict[str, Any]:
    if hasattr(model_client, "consume_last_call_metrics"):
        consumed = getattr(model_client, "consume_last_call_metrics")()
        return dict(consumed or {})
    if hasattr(model_client, "pop_last_call_metrics"):
        consumed = getattr(model_client, "pop_last_call_metrics")()
        return dict(consumed or {})
    if hasattr(model_client, "last_call_metrics"):
        return dict(getattr(model_client, "last_call_metrics") or {})
    return {}


def consume_last_call_metrics(model_client: StructuredModelClient) -> dict[str, Any]:
    return _extract_inner_metrics(model_client)


def classify_model_request_failure(
    *,
    status: str,
    error_message: str,
    client_metrics: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    client_metrics_dict = dict(client_metrics or {})
    http_status_code = _coerce_optional_int(client_metrics_dict.get("http_status_code"))
    attempt_count = _coerce_optional_int(client_metrics_dict.get("attempt_count")) or 0
    retry_count = _coerce_optional_int(client_metrics_dict.get("retry_count")) or 0
    client_error = str(client_metrics_dict.get("error", "") or "").strip()
    combined_error = " ".join(part for part in [str(error_message or "").strip(), client_error] if part).strip()
    lowered = combined_error.lower()

    if str(status).strip() != "failed":
        return {
            "category": "completed",
            "reason": "",
            "http_status_code": http_status_code,
            "attempt_count": attempt_count,
            "retry_count": retry_count,
            "is_timeout_like": False,
            "is_retry_exhausted_timeout": False,
        }

    if http_status_code == 524 or "error code 524" in lowered or "returned 524" in lowered:
        category = "gateway_timeout"
        reason = "provider returned 524 timeout"
        is_timeout_like = True
    elif "timed out" in lowered or "timeout" in lowered:
        category = "request_timeout"
        reason = "request timed out waiting for provider"
        is_timeout_like = True
    elif "connection" in lowered or "connecterror" in lowered or "connect error" in lowered:
        category = "connection_error"
        reason = "connection error while contacting provider"
        is_timeout_like = False
    elif "response_not_json" in lowered:
        category = "response_not_json"
        reason = "provider success response was not json"
        is_timeout_like = False
    elif "parse_structured_output_failed" in lowered or "failed to parse structured output" in lowered:
        category = "response_parse_error"
        reason = "structured output parse failed"
        is_timeout_like = False
    elif http_status_code is not None:
        category = "http_error"
        reason = f"provider returned http {http_status_code}"
        is_timeout_like = False
    else:
        category = "other_error"
        reason = "unclassified provider/model error"
        is_timeout_like = False

    return {
        "category": category,
        "reason": reason,
        "http_status_code": http_status_code,
        "attempt_count": attempt_count,
        "retry_count": retry_count,
        "is_timeout_like": is_timeout_like,
        "is_retry_exhausted_timeout": bool(is_timeout_like and retry_count > 0),
    }


def _coerce_optional_int(value: object) -> int | None:
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


class ProfilingModelClient:
    def __init__(self, inner: StructuredModelClient, *, output_path: Path) -> None:
        self.inner = inner
        self.output_path = output_path
        self.last_call_metrics: dict[str, Any] | None = None

    def create_structured(
        self,
        *,
        task_name: str,
        prompt_text: str,
        schema_name: str,
        schema: Mapping[str, Any],
        image_paths: Sequence[Path] | None = None,
        metadata: Mapping[str, Any] | None = None,
        reasoning_effort: str | None = None,
        max_output_tokens: int | None = None,
    ) -> dict[str, Any]:
        image_list = [Path(path) for path in image_paths or []]
        metadata_dict = dict(metadata or {})
        started_at = utc_now_iso()
        started = time.perf_counter()
        error_message = ""
        status = "completed"

        try:
            return self.inner.create_structured(
                task_name=task_name,
                prompt_text=prompt_text,
                schema_name=schema_name,
                schema=schema,
                image_paths=image_list,
                metadata=metadata_dict,
                reasoning_effort=reasoning_effort,
                max_output_tokens=max_output_tokens,
            )
        except Exception as exc:
            status = "failed"
            error_message = str(exc)
            raise
        finally:
            total_seconds = time.perf_counter() - started
            file_sizes = [_safe_file_size(path) for path in image_list]
            image_dimensions = [_safe_image_dimensions(path) for path in image_list]
            image_total_pixels = _sum_image_pixels(image_dimensions)
            client_metrics = _extract_inner_metrics(self.inner)
            failure_analysis = classify_model_request_failure(
                status=status,
                error_message=error_message,
                client_metrics=client_metrics,
            )
            metrics = {
                "timestamp_utc": started_at,
                "status": status,
                "error": error_message,
                "task_name": task_name,
                "schema_name": schema_name,
                "page_index": metadata_dict.get("page_index"),
                "current_page_name": metadata_dict.get("current_page_name"),
                "current_page_no": metadata_dict.get("current_page_no"),
                "outline_id": metadata_dict.get("outline_id"),
                "prompt_chars": len(prompt_text),
                "image_count": len(image_list),
                "image_paths": [str(path) for path in image_list],
                "image_file_sizes": file_sizes,
                "image_file_total_bytes": sum(file_sizes),
                "image_dimensions": image_dimensions,
                "image_total_pixels": image_total_pixels,
                "image_total_megapixels": image_total_pixels / 1_000_000.0,
                "wrapper_total_seconds": total_seconds,
                "client_metrics": client_metrics,
                "failure_analysis": failure_analysis,
            }
            self.last_call_metrics = metrics
            _append_jsonl_row(self.output_path, metrics)

    def consume_last_call_metrics(self) -> dict[str, Any]:
        metrics = dict(self.last_call_metrics or {})
        self.last_call_metrics = None
        return metrics

    def close(self) -> None:
        if hasattr(self.inner, "close"):
            getattr(self.inner, "close")()
