from __future__ import annotations


FIGURE_PLACEMENT_REVIEW_SCHEMA: dict[str, object] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "placements": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "figure_id": {"type": "string"},
                    "target_block_index": {"type": ["integer", "null"]},
                    "placement_mode": {
                        "type": "string",
                        "enum": ["llm_verified", "append_after_chunk"],
                    },
                    "confidence": {"type": "number"},
                    "reason": {"type": "string"},
                    "matched_excerpt": {"type": "string"},
                },
                "required": [
                    "figure_id",
                    "target_block_index",
                    "placement_mode",
                    "confidence",
                    "reason",
                    "matched_excerpt",
                ],
            },
        }
    },
    "required": ["placements"],
}
