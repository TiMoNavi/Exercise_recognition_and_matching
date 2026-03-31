from __future__ import annotations

import base64
import mimetypes
from pathlib import Path
from typing import Any, Mapping, Sequence

from common.settings import ProviderSettings


def _guess_mime_type(image_path: Path) -> str:
    mime_type, _ = mimetypes.guess_type(str(image_path))
    return mime_type or "image/png"


def path_to_data_url(image_path: Path) -> str:
    raw = image_path.read_bytes()
    encoded = base64.b64encode(raw).decode("ascii")
    return f"data:{_guess_mime_type(image_path)};base64,{encoded}"


def build_user_message(prompt_text: str, image_paths: Sequence[Path] | None = None) -> dict[str, Any]:
    content: list[dict[str, Any]] = [{"type": "input_text", "text": prompt_text}]
    for image_path in image_paths or []:
        content.append({"type": "input_image", "image_url": path_to_data_url(image_path)})
    return {"role": "user", "content": content}


def build_structured_payload(
    settings: ProviderSettings,
    *,
    prompt_text: str,
    schema_name: str,
    schema: Mapping[str, Any],
    image_paths: Sequence[Path] | None = None,
    reasoning_effort: str | None = None,
    max_output_tokens: int | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "model": settings.model,
        "input": [build_user_message(prompt_text, image_paths)],
        "text": {
            "format": {
                "type": "json_schema",
                "name": schema_name,
                "strict": True,
                "schema": dict(schema),
            }
        },
        "stream": False,
    }

    effort = reasoning_effort or settings.reasoning_effort
    if effort:
        payload["reasoning"] = {"effort": effort}

    token_limit = max_output_tokens or settings.max_output_tokens
    if token_limit:
        payload["max_output_tokens"] = token_limit

    return payload
