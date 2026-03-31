from __future__ import annotations

REVIEW_DUPLICATE_VIEWS_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "should_prune": {"type": "boolean"},
        "removals": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "node_id": {"type": "string"},
                    "confidence": {"type": "string", "enum": ["low", "medium", "high"]},
                    "reason": {"type": "string"},
                    "duplicate_with_titles": {
                        "type": "array",
                        "items": {"type": "string"},
                    },
                },
                "required": ["node_id", "confidence", "reason", "duplicate_with_titles"],
            },
        },
        "warnings": {
            "type": "array",
            "items": {"type": "string"},
        },
    },
    "required": ["should_prune", "removals", "warnings"],
}
