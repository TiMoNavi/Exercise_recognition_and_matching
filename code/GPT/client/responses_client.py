from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Mapping, Protocol, Sequence
from urllib.parse import urlparse

import httpx

from common.settings import ProviderSettings

from .request_builder import build_structured_payload
from .response_parser import extract_error_text_from_response, parse_structured_output

RETRYABLE_HTTP_STATUS_CODES = {429, 500, 502, 503, 504, 524}
MAX_RETRYABLE_STATUS_RETRIES = 2
RETRYABLE_STATUS_BACKOFF_SECONDS = (2.0, 5.0)
MAX_TIMEOUT_RETRIES = 2
TIMEOUT_RETRY_BACKOFF_SECONDS = (1.0, 3.0)
MAX_TRANSIENT_HTTP_ERROR_RETRIES = 2
TRANSIENT_HTTP_ERROR_BACKOFF_SECONDS = (1.0, 3.0)
TIMEOUT_SCALE_FACTOR = 1.35
ATTEMPT_TIMEOUT_CEILINGS_SECONDS = (240.0, 280.0, 320.0)


class ResponsesAPIError(RuntimeError):
    """Raised when the provider returns an error or malformed payload."""


class StructuredModelClient(Protocol):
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
    ) -> dict[str, Any]: ...


class ResponsesClient:
    def __init__(self, settings: ProviderSettings, http_client: httpx.Client | None = None) -> None:
        self.settings = settings
        self._http_client = http_client or httpx.Client(
            timeout=settings.request_timeout_seconds,
            trust_env=_should_trust_env(settings.base_url),
        )
        self.last_call_metrics: dict[str, Any] | None = None

    def pop_last_call_metrics(self) -> dict[str, Any]:
        metrics = dict(self.last_call_metrics or {})
        self.last_call_metrics = None
        return metrics

    def close(self) -> None:
        self._http_client.close()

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
        del task_name, metadata
        prompt_text = str(prompt_text)
        image_list = [Path(path) for path in image_paths or []]
        image_file_sizes = [_safe_file_size(path) for path in image_list]
        started = time.perf_counter()
        build_started = time.perf_counter()
        payload = build_structured_payload(
            self.settings,
            prompt_text=prompt_text,
            schema_name=schema_name,
            schema=schema,
            image_paths=image_list,
            reasoning_effort=reasoning_effort,
            max_output_tokens=max_output_tokens,
        )
        build_payload_seconds = time.perf_counter() - build_started

        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": self.settings.user_agent,
        }
        auth_value = self.settings.api_key
        if self.settings.api_key_prefix:
            auth_value = f"{self.settings.api_key_prefix} {auth_value}"
        headers[self.settings.api_key_header] = auth_value
        if self.settings.send_legacy_api_key_headers:
            headers["api-key"] = self.settings.api_key
            headers["x-api-key"] = self.settings.api_key

        attempt_count = 0
        http_post_seconds = 0.0
        response: httpx.Response | None = None
        error_text = ""
        attempt_timeout_history: list[float] = []
        while True:
            attempt_count += 1
            attempt_timeout_seconds = _attempt_timeout_seconds(
                self.settings.request_timeout_seconds,
                attempt_count,
                fixed_timeout_seconds=self.settings.fixed_attempt_timeout_seconds,
            )
            attempt_timeout_history.append(attempt_timeout_seconds)
            post_started = time.perf_counter()
            try:
                response = self._http_client.post(
                    self.settings.responses_url,
                    headers=headers,
                    json=payload,
                    timeout=attempt_timeout_seconds,
                )
                http_post_seconds += time.perf_counter() - post_started
            except httpx.TimeoutException as exc:
                http_post_seconds += time.perf_counter() - post_started
                if _should_retry_timeout(attempt_count):
                    time.sleep(_timeout_retry_backoff_seconds(attempt_count))
                    continue
                self.last_call_metrics = {
                    "model": self.settings.model,
                    "base_url": self.settings.base_url,
                    "reasoning_effort": reasoning_effort or self.settings.reasoning_effort,
                    "request_timeout_seconds": self.settings.request_timeout_seconds,
                    "attempt_timeout_seconds": attempt_timeout_seconds,
                    "attempt_timeout_history_seconds": attempt_timeout_history,
                    "prompt_chars": len(prompt_text),
                    "image_count": len(image_list),
                    "image_file_sizes": image_file_sizes,
                    "image_file_total_bytes": sum(image_file_sizes),
                    "estimated_base64_image_bytes": _estimate_base64_total_bytes(image_file_sizes),
                    "build_payload_seconds": build_payload_seconds,
                    "http_post_seconds": http_post_seconds or time.perf_counter() - started,
                    "response_json_seconds": 0.0,
                    "parse_output_seconds": 0.0,
                    "http_status_code": None,
                    "response_success": False,
                    "error": str(exc),
                    "attempt_count": attempt_count,
                    "retry_count": attempt_count - 1,
                    "total_seconds": time.perf_counter() - started,
                }
                raise ResponsesAPIError(f"Provider request failed: {exc}") from exc
            except httpx.HTTPError as exc:
                http_post_seconds += time.perf_counter() - post_started
                if _should_retry_http_error(exc, attempt_count):
                    time.sleep(_transient_http_error_backoff_seconds(attempt_count))
                    continue
                self.last_call_metrics = {
                    "model": self.settings.model,
                    "base_url": self.settings.base_url,
                    "reasoning_effort": reasoning_effort or self.settings.reasoning_effort,
                    "request_timeout_seconds": self.settings.request_timeout_seconds,
                    "attempt_timeout_seconds": attempt_timeout_seconds,
                    "attempt_timeout_history_seconds": attempt_timeout_history,
                    "prompt_chars": len(prompt_text),
                    "image_count": len(image_list),
                    "image_file_sizes": image_file_sizes,
                    "image_file_total_bytes": sum(image_file_sizes),
                    "estimated_base64_image_bytes": _estimate_base64_total_bytes(image_file_sizes),
                    "build_payload_seconds": build_payload_seconds,
                    "http_post_seconds": http_post_seconds or time.perf_counter() - started,
                    "response_json_seconds": 0.0,
                    "parse_output_seconds": 0.0,
                    "http_status_code": None,
                    "response_success": False,
                    "error": str(exc),
                    "attempt_count": attempt_count,
                    "retry_count": attempt_count - 1,
                    "total_seconds": time.perf_counter() - started,
                }
                raise ResponsesAPIError(f"Provider request failed: {exc}") from exc

            if response.is_success:
                break

            error_text = extract_error_text_from_response(response)
            if _should_retry_response_status(response.status_code, attempt_count):
                time.sleep(_retryable_status_backoff_seconds(attempt_count))
                continue

            self.last_call_metrics = {
                "model": self.settings.model,
                "base_url": self.settings.base_url,
                "reasoning_effort": reasoning_effort or self.settings.reasoning_effort,
                "request_timeout_seconds": self.settings.request_timeout_seconds,
                "attempt_timeout_seconds": attempt_timeout_seconds,
                "attempt_timeout_history_seconds": attempt_timeout_history,
                "prompt_chars": len(prompt_text),
                "image_count": len(image_list),
                "image_file_sizes": image_file_sizes,
                "image_file_total_bytes": sum(image_file_sizes),
                "estimated_base64_image_bytes": _estimate_base64_total_bytes(image_file_sizes),
                "build_payload_seconds": build_payload_seconds,
                "http_post_seconds": http_post_seconds,
                "response_json_seconds": 0.0,
                "parse_output_seconds": 0.0,
                "http_status_code": response.status_code,
                "response_success": False,
                "error": error_text,
                "attempt_count": attempt_count,
                "retry_count": attempt_count - 1,
                "total_seconds": time.perf_counter() - started,
            }
            raise ResponsesAPIError(f"Provider returned {response.status_code}: {error_text}")

        try:
            json_started = time.perf_counter()
            assert response is not None
            body = _parse_success_payload(response)
            response_json_seconds = time.perf_counter() - json_started
        except ValueError as exc:
            self.last_call_metrics = {
                "model": self.settings.model,
                "base_url": self.settings.base_url,
                "reasoning_effort": reasoning_effort or self.settings.reasoning_effort,
                "request_timeout_seconds": self.settings.request_timeout_seconds,
                "attempt_timeout_seconds": attempt_timeout_history[-1] if attempt_timeout_history else self.settings.request_timeout_seconds,
                "attempt_timeout_history_seconds": attempt_timeout_history,
                "prompt_chars": len(prompt_text),
                "image_count": len(image_list),
                "image_file_sizes": image_file_sizes,
                "image_file_total_bytes": sum(image_file_sizes),
                "estimated_base64_image_bytes": _estimate_base64_total_bytes(image_file_sizes),
                "build_payload_seconds": build_payload_seconds,
                "http_post_seconds": http_post_seconds,
                "response_json_seconds": time.perf_counter() - (json_started if 'json_started' in locals() else started),
                "parse_output_seconds": 0.0,
                "http_status_code": response.status_code,
                "response_success": True,
                "error": f"response_not_json: {exc}",
                "attempt_count": attempt_count,
                "retry_count": attempt_count - 1,
                "total_seconds": time.perf_counter() - started,
            }
            raise ResponsesAPIError(f"Provider success response was not JSON: {response.text[:500]}") from exc

        try:
            parse_started = time.perf_counter()
            parsed = parse_structured_output(body)
            parse_output_seconds = time.perf_counter() - parse_started
            self.last_call_metrics = {
                "model": self.settings.model,
                "base_url": self.settings.base_url,
                "reasoning_effort": reasoning_effort or self.settings.reasoning_effort,
                "request_timeout_seconds": self.settings.request_timeout_seconds,
                "attempt_timeout_seconds": attempt_timeout_history[-1] if attempt_timeout_history else self.settings.request_timeout_seconds,
                "attempt_timeout_history_seconds": attempt_timeout_history,
                "prompt_chars": len(prompt_text),
                "image_count": len(image_list),
                "image_file_sizes": image_file_sizes,
                "image_file_total_bytes": sum(image_file_sizes),
                "estimated_base64_image_bytes": _estimate_base64_total_bytes(image_file_sizes),
                "build_payload_seconds": build_payload_seconds,
                "http_post_seconds": http_post_seconds,
                "response_json_seconds": response_json_seconds,
                "parse_output_seconds": parse_output_seconds,
                "http_status_code": response.status_code,
                "response_success": True,
                "error": "",
                "attempt_count": attempt_count,
                "retry_count": attempt_count - 1,
                "total_seconds": time.perf_counter() - started,
            }
            return parsed
        except Exception as exc:
            self.last_call_metrics = {
                "model": self.settings.model,
                "base_url": self.settings.base_url,
                "reasoning_effort": reasoning_effort or self.settings.reasoning_effort,
                "request_timeout_seconds": self.settings.request_timeout_seconds,
                "attempt_timeout_seconds": attempt_timeout_history[-1] if attempt_timeout_history else self.settings.request_timeout_seconds,
                "attempt_timeout_history_seconds": attempt_timeout_history,
                "prompt_chars": len(prompt_text),
                "image_count": len(image_list),
                "image_file_sizes": image_file_sizes,
                "image_file_total_bytes": sum(image_file_sizes),
                "estimated_base64_image_bytes": _estimate_base64_total_bytes(image_file_sizes),
                "build_payload_seconds": build_payload_seconds,
                "http_post_seconds": http_post_seconds,
                "response_json_seconds": response_json_seconds,
                "parse_output_seconds": time.perf_counter() - (parse_started if 'parse_started' in locals() else started),
                "http_status_code": response.status_code,
                "response_success": True,
                "error": f"parse_structured_output_failed: {exc}",
                "attempt_count": attempt_count,
                "retry_count": attempt_count - 1,
                "total_seconds": time.perf_counter() - started,
            }
            raise ResponsesAPIError(f"Failed to parse structured output: {exc}") from exc

    def probe(self) -> dict[str, Any]:
        schema = {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "ok": {"type": "boolean"},
                "provider": {"type": "string"},
            },
            "required": ["ok", "provider"],
        }
        return self.create_structured(
            task_name="provider_probe",
            prompt_text="Return JSON only. Set ok=true and provider='alive'.",
            schema_name="provider_probe",
            schema=schema,
        )


def _safe_file_size(path: Path) -> int:
    try:
        return int(path.stat().st_size)
    except OSError:
        return 0


def _estimate_base64_total_bytes(file_sizes: Sequence[int]) -> int:
    total = 0
    for size in file_sizes:
        if size <= 0:
            continue
        total += ((size + 2) // 3) * 4
    return total


def _should_retry_response_status(status_code: int, attempt_count: int) -> bool:
    if status_code not in RETRYABLE_HTTP_STATUS_CODES:
        return False
    return attempt_count <= MAX_RETRYABLE_STATUS_RETRIES


def _should_retry_timeout(attempt_count: int) -> bool:
    return attempt_count <= MAX_TIMEOUT_RETRIES


def _retryable_status_backoff_seconds(attempt_count: int) -> float:
    index = max(0, min(len(RETRYABLE_STATUS_BACKOFF_SECONDS) - 1, attempt_count - 1))
    return float(RETRYABLE_STATUS_BACKOFF_SECONDS[index])


def _timeout_retry_backoff_seconds(attempt_count: int) -> float:
    index = max(0, min(len(TIMEOUT_RETRY_BACKOFF_SECONDS) - 1, attempt_count - 1))
    return float(TIMEOUT_RETRY_BACKOFF_SECONDS[index])


def _transient_http_error_backoff_seconds(attempt_count: int) -> float:
    index = max(0, min(len(TRANSIENT_HTTP_ERROR_BACKOFF_SECONDS) - 1, attempt_count - 1))
    return float(TRANSIENT_HTTP_ERROR_BACKOFF_SECONDS[index])


def _should_retry_http_error(exc: httpx.HTTPError, attempt_count: int) -> bool:
    if attempt_count > MAX_TRANSIENT_HTTP_ERROR_RETRIES:
        return False
    return isinstance(
        exc,
        (
            httpx.RemoteProtocolError,
            httpx.ReadError,
            httpx.WriteError,
            httpx.ConnectError,
            httpx.ProxyError,
            httpx.CloseError,
        ),
    )


def _attempt_timeout_seconds(
    base_timeout_seconds: float,
    attempt_count: int,
    *,
    fixed_timeout_seconds: float | None = None,
) -> float:
    if fixed_timeout_seconds is not None:
        return max(1.0, float(fixed_timeout_seconds))
    base = max(1.0, float(base_timeout_seconds))
    scaled = base * (TIMEOUT_SCALE_FACTOR ** max(0, attempt_count - 1))
    index = max(0, min(len(ATTEMPT_TIMEOUT_CEILINGS_SECONDS) - 1, attempt_count - 1))
    return min(ATTEMPT_TIMEOUT_CEILINGS_SECONDS[index], scaled)


def _parse_success_payload(response: httpx.Response) -> Any:
    try:
        return response.json()
    except ValueError:
        payload = _parse_sse_payload(response.text)
        if payload is None:
            raise
        return payload


def _parse_sse_payload(text: str) -> Any | None:
    cleaned = str(text or "").strip()
    if not cleaned:
        return None

    events: list[tuple[str, Any]] = []
    event_name = ""
    data_lines: list[str] = []

    def flush_event() -> None:
        nonlocal event_name, data_lines
        if not data_lines:
            event_name = ""
            return
        data = "\n".join(data_lines).strip()
        data_lines = []
        if not data or data == "[DONE]":
            event_name = ""
            return
        try:
            payload = json.loads(data)
        except ValueError:
            event_name = ""
            return
        events.append((event_name, payload))
        event_name = ""

    for raw_line in cleaned.splitlines():
        line = raw_line.rstrip("\r")
        if not line.strip():
            flush_event()
            continue
        if line.startswith("event:"):
            if data_lines:
                flush_event()
            event_name = line.split(":", 1)[1].strip()
            continue
        if line.startswith("data:"):
            data_lines.append(line.split(":", 1)[1].lstrip())

    flush_event()
    if not events:
        return None

    preferred_events = (
        "response.completed",
        "response.output_text.done",
        "response.failed",
        "response.error",
    )
    for wanted in preferred_events:
        for name, payload in reversed(events):
            if name == wanted:
                return payload

    for _, payload in reversed(events):
        if isinstance(payload, dict) and payload.get("response") is not None:
            return payload

    return events[-1][1]


def _should_trust_env(base_url: str) -> bool:
    hostname = (urlparse(str(base_url)).hostname or "").strip().lower()
    if hostname in {"127.0.0.1", "localhost", "::1"}:
        return False
    return True
