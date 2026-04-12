from __future__ import annotations

import sys
from pathlib import Path

import httpx
import pytest

CODE_ROOT = Path(__file__).resolve().parents[1] / "code"
if str(CODE_ROOT) not in sys.path:
    sys.path.insert(0, str(CODE_ROOT))

from GPT.client import ResponsesClient
from common.settings import ProviderSettings


def _build_settings() -> ProviderSettings:
    root = Path(__file__).resolve().parents[1]
    return ProviderSettings(
        project_root=root,
        code_root=root / "code",
        api_key="test-key",
        base_url="http://unit.test/v1",
        model="gpt-5.4",
    )


def _build_schema() -> dict:
    return {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "ok": {"type": "boolean"},
        },
        "required": ["ok"],
    }


def test_responses_client_accepts_plain_json_success_payload() -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "response": {
                    "output_text": '{"ok": true}',
                }
            },
        )

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    client = ResponsesClient(_build_settings(), http_client=http_client)
    try:
        result = client.create_structured(
            task_name="unit_test",
            prompt_text="Return JSON only.",
            schema_name="unit_test",
            schema=_build_schema(),
        )
    finally:
        client.close()

    assert result == {"ok": True}


def test_responses_client_accepts_sse_success_payload() -> None:
    sse_payload = "\n".join(
        [
            "event: response.created",
            'data: {"type":"response.created","response":{"id":"resp_1","status":"in_progress"}}',
            "",
            "event: response.completed",
            'data: {"type":"response.completed","response":{"id":"resp_1","status":"completed","output_text":"{\\"ok\\": true}"}}',
            "",
        ]
    )

    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            text=sse_payload,
            headers={"content-type": "text/event-stream"},
        )

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    client = ResponsesClient(_build_settings(), http_client=http_client)
    try:
        result = client.create_structured(
            task_name="unit_test",
            prompt_text="Return JSON only.",
            schema_name="unit_test",
            schema=_build_schema(),
        )
    finally:
        client.close()

    assert result == {"ok": True}


def test_responses_client_retries_524_then_succeeds(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("GPT.client.responses_client.time.sleep", lambda _: None)
    settings = _build_settings()
    attempts = {"count": 0}
    request_timeouts: list[float] = []
    expected_timeouts = pytest.approx(
        [
            settings.request_timeout_seconds,
            settings.request_timeout_seconds * 1.35,
            settings.request_timeout_seconds * 1.35 * 1.35,
        ]
    )

    def handler(request: httpx.Request) -> httpx.Response:
        attempts["count"] += 1
        request_timeouts.append(float(request.extensions["timeout"]["read"]))
        if attempts["count"] < 3:
            return httpx.Response(524, json={"error": {"message": "gateway timeout"}})
        return httpx.Response(
            200,
            json={
                "response": {
                    "output_text": '{"ok": true}',
                }
            },
        )

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    client = ResponsesClient(settings, http_client=http_client)
    try:
        result = client.create_structured(
            task_name="unit_test",
            prompt_text="Return JSON only.",
            schema_name="unit_test",
            schema=_build_schema(),
        )
        metrics = client.pop_last_call_metrics()
    finally:
        client.close()

    assert result == {"ok": True}
    assert attempts["count"] == 3
    assert request_timeouts == expected_timeouts
    assert metrics["attempt_count"] == 3
    assert metrics["retry_count"] == 2


def test_responses_client_retries_timeout_with_escalating_attempt_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("GPT.client.responses_client.time.sleep", lambda _: None)
    settings = _build_settings()
    attempts = {"count": 0}
    request_timeouts: list[float] = []
    expected_timeouts = pytest.approx(
        [
            settings.request_timeout_seconds,
            settings.request_timeout_seconds * 1.35,
            settings.request_timeout_seconds * 1.35 * 1.35,
        ]
    )

    def handler(request: httpx.Request) -> httpx.Response:
        attempts["count"] += 1
        request_timeouts.append(float(request.extensions["timeout"]["read"]))
        if attempts["count"] < 3:
            raise httpx.ReadTimeout("timed out", request=request)
        return httpx.Response(
            200,
            json={
                "response": {
                    "output_text": '{"ok": true}',
                }
            },
        )

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    client = ResponsesClient(settings, http_client=http_client)
    try:
        result = client.create_structured(
            task_name="unit_test",
            prompt_text="Return JSON only.",
            schema_name="unit_test",
            schema=_build_schema(),
        )
        metrics = client.pop_last_call_metrics()
    finally:
        client.close()

    assert result == {"ok": True}
    assert attempts["count"] == 3
    assert request_timeouts == expected_timeouts
    assert metrics["attempt_count"] == 3
    assert metrics["retry_count"] == 2
    assert metrics["attempt_timeout_seconds"] == pytest.approx(settings.request_timeout_seconds * 1.35 * 1.35)
    assert metrics["attempt_timeout_history_seconds"] == expected_timeouts


def test_responses_client_caps_large_timeout_budget_at_320_seconds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("GPT.client.responses_client.time.sleep", lambda _: None)
    settings = _build_settings()
    settings.request_timeout_seconds = 300.0
    attempts = {"count": 0}
    request_timeouts: list[float] = []
    expected_timeouts = pytest.approx([240.0, 280.0, 320.0])

    def handler(request: httpx.Request) -> httpx.Response:
        attempts["count"] += 1
        request_timeouts.append(float(request.extensions["timeout"]["read"]))
        if attempts["count"] < 3:
            raise httpx.ReadTimeout("timed out", request=request)
        return httpx.Response(
            200,
            json={
                "response": {
                    "output_text": '{"ok": true}',
                }
            },
        )

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    client = ResponsesClient(settings, http_client=http_client)
    try:
        result = client.create_structured(
            task_name="unit_test",
            prompt_text="Return JSON only.",
            schema_name="unit_test",
            schema=_build_schema(),
        )
        metrics = client.pop_last_call_metrics()
    finally:
        client.close()

    assert result == {"ok": True}
    assert attempts["count"] == 3
    assert request_timeouts == expected_timeouts
    assert metrics["attempt_timeout_seconds"] == pytest.approx(320.0)
    assert metrics["attempt_timeout_history_seconds"] == expected_timeouts


def test_responses_client_can_pin_every_attempt_timeout_to_fixed_value(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("GPT.client.responses_client.time.sleep", lambda _: None)
    settings = _build_settings()
    settings.request_timeout_seconds = 300.0
    settings.fixed_attempt_timeout_seconds = 320.0
    attempts = {"count": 0}
    request_timeouts: list[float] = []
    expected_timeouts = pytest.approx([320.0, 320.0, 320.0])

    def handler(request: httpx.Request) -> httpx.Response:
        attempts["count"] += 1
        request_timeouts.append(float(request.extensions["timeout"]["read"]))
        if attempts["count"] < 3:
            raise httpx.ReadTimeout("timed out", request=request)
        return httpx.Response(
            200,
            json={
                "response": {
                    "output_text": '{"ok": true}',
                }
            },
        )

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    client = ResponsesClient(settings, http_client=http_client)
    try:
        result = client.create_structured(
            task_name="unit_test",
            prompt_text="Return JSON only.",
            schema_name="unit_test",
            schema=_build_schema(),
        )
        metrics = client.pop_last_call_metrics()
    finally:
        client.close()

    assert result == {"ok": True}
    assert attempts["count"] == 3
    assert request_timeouts == expected_timeouts
    assert metrics["attempt_timeout_seconds"] == pytest.approx(320.0)
    assert metrics["attempt_timeout_history_seconds"] == expected_timeouts
