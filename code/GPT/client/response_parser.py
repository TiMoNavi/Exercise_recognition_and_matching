from __future__ import annotations

import json
from typing import Any


def extract_error_text_from_response(response: Any) -> str:
    try:
        payload = response.json()
    except Exception:
        return response.text.strip()

    if isinstance(payload, dict):
        for key in ("detail", "message", "error"):
            value = payload.get(key)
            if isinstance(value, str):
                return value
            if isinstance(value, dict) and isinstance(value.get("message"), str):
                return value["message"]
        return json.dumps(payload, ensure_ascii=False)

    return str(payload)


def _strip_code_fences(text: str) -> str:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        cleaned = "\n".join(lines).strip()
    return cleaned


def extract_output_text(payload: Any) -> str:
    if isinstance(payload, dict) and isinstance(payload.get("response"), dict):
        payload = payload["response"]

    if isinstance(payload, dict):
        output_text = payload.get("output_text")
        if isinstance(output_text, str) and output_text.strip():
            return output_text

        if isinstance(payload.get("text"), str) and payload["text"].strip():
            return payload["text"]

        output = payload.get("output", [])
        if isinstance(output, list):
            chunks: list[str] = []
            for item in output:
                if not isinstance(item, dict):
                    continue
                if item.get("type") != "message":
                    continue
                for content in item.get("content", []):
                    if not isinstance(content, dict):
                        continue
                    text = content.get("text")
                    if isinstance(text, str) and text.strip():
                        chunks.append(text)
            if chunks:
                return "\n".join(chunks)

        choices = payload.get("choices", [])
        if isinstance(choices, list):
            chunks = []
            for choice in choices:
                if not isinstance(choice, dict):
                    continue
                message = choice.get("message", {})
                content = message.get("content")
                if isinstance(content, str) and content.strip():
                    chunks.append(content)
            if chunks:
                return "\n".join(chunks)

    raise ValueError("Could not extract output text from response payload.")


def parse_structured_output(payload: Any) -> dict[str, Any]:
    if isinstance(payload, dict) and isinstance(payload.get("response"), dict):
        payload = payload["response"]

    if isinstance(payload, dict) and isinstance(payload.get("output_parsed"), dict):
        return payload["output_parsed"]

    text = extract_output_text(payload)
    cleaned = _strip_code_fences(text)
    parsed = json.loads(cleaned)
    if not isinstance(parsed, dict):
        raise ValueError("Structured output is not a JSON object.")
    return parsed
