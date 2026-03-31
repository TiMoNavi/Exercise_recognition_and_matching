from __future__ import annotations

LABEL_CATALOGUE_ENTRIES_SCHEMA: dict[str, object] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "entries": {
            "type": "array",
            "items": {"$ref": "#/$defs/entry"},
        },
        "warnings": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["entries", "warnings"],
    "$defs": {
        "entry": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "source_page": {"type": "string"},
                "order_in_source": {"type": "integer", "minimum": 1},
                "raw_text": {"type": "string"},
                "title": {"type": "string"},
                "level": {"type": "integer", "minimum": 1, "maximum": 4},
                "level_name": {
                    "type": "string",
                    "enum": ["level_1", "level_2", "level_3", "level_4"],
                },
                "page_refs": {"type": "array", "items": {"type": "string"}},
                "warnings": {"type": "array", "items": {"type": "string"}},
            },
            "required": [
                "source_page",
                "order_in_source",
                "raw_text",
                "title",
                "level",
                "level_name",
                "page_refs",
                "warnings",
            ],
        }
    },
}
