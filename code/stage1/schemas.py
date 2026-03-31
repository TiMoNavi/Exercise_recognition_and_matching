from __future__ import annotations

PREFIX_SCAN_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "page_role": {
            "type": "string",
            "enum": ["toc", "irrelevant", "exercise_start", "unknown", "answer_start"],
        },
        "is_first_content_page": {"type": "boolean"},
        "printed_page_no": {"type": ["integer", "null"]},
        "short_title": {"type": "string"},
        "reason_codes": {"type": "array", "items": {"type": "string"}},
        "confidence": {"type": "number"},
        "toc_entries": {"type": "array", "items": {"type": "string"}},
    },
    "required": [
        "page_role",
        "is_first_content_page",
        "printed_page_no",
        "short_title",
        "reason_codes",
        "confidence",
        "toc_entries",
    ],
}

TAIL_SCAN_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "page_role": {
            "type": "string",
            "enum": ["normal_content", "irrelevant_tail", "mixed_tail", "unknown"],
        },
        "short_title": {"type": "string"},
        "reason_codes": {"type": "array", "items": {"type": "string"}},
        "confidence": {"type": "number"},
    },
    "required": ["page_role", "short_title", "reason_codes", "confidence"],
}
