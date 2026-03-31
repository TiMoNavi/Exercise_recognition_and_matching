from __future__ import annotations

DETECT_LEVEL_PATTERNS_SCHEMA: dict[str, object] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "level_patterns": {
            "type": "array",
            "items": {"$ref": "#/$defs/level_pattern"},
        },
        "page_ref_rules": {
            "type": "array",
            "items": {"$ref": "#/$defs/page_ref_rule"},
        },
        "warnings": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["level_patterns", "page_ref_rules", "warnings"],
    "$defs": {
        "level_pattern": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "level": {"type": "integer", "minimum": 1, "maximum": 4},
                "level_name": {
                    "type": "string",
                    "enum": ["level_1", "level_2", "level_3", "level_4"],
                },
                "patterns": {"type": "array", "items": {"type": "string"}},
                "description": {"type": "string"},
            },
            "required": ["level", "level_name", "patterns", "description"],
        },
        "page_ref_rule": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "rule_name": {"type": "string"},
                "examples": {"type": "array", "items": {"type": "string"}},
                "description": {"type": "string"},
            },
            "required": ["rule_name", "examples", "description"],
        },
    },
}
