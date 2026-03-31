from __future__ import annotations

import argparse
import json
from pathlib import Path

from _bootstrap import bootstrap

bootstrap()

from common.settings import load_settings
from GPT.client.responses_client import ResponsesClient


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Probe the constrained Responses provider.")
    parser.add_argument("--image", type=Path, default=None, help="Optional image path for an inline input_image probe.")
    return parser.parse_args()


def main() -> None:
    args = _parse_args()
    settings = load_settings()
    client = ResponsesClient(settings)
    try:
        if args.image is None:
            result = client.probe()
        else:
            schema = {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "page_kind": {"type": "string"},
                    "contains_questions": {"type": "boolean"},
                },
                "required": ["page_kind", "contains_questions"],
            }
            prompt = "\n".join(
                [
                    "Read the attached textbook page image.",
                    "Return JSON only.",
                    "page_kind should be a short label like catalogue, exercise, answer, or other.",
                ]
            )
            result = client.create_structured(
                task_name="image_probe",
                prompt_text=prompt,
                schema_name="image_probe",
                schema=schema,
                image_paths=[args.image],
            )
        print(json.dumps(result, ensure_ascii=False, indent=2))
    finally:
        client.close()


if __name__ == "__main__":
    main()
