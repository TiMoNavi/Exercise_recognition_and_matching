from __future__ import annotations

POSITION_HINT_ENUM = [
    "top_left",
    "top_center",
    "top_right",
    "middle_left",
    "middle_center",
    "middle_right",
    "bottom_left",
    "bottom_center",
    "bottom_right",
    "full_width_top",
    "full_width_middle",
    "full_width_bottom",
]
SIZE_HINT_ENUM = ["small", "medium", "large", "full_width"]
LAYOUT_HINT_ENUM = ["single_figure", "diagram_with_caption", "multi_panel", "table_like", "formula_block"]

ANSWER_TRANSCRIPTION_SCHEMA: dict[str, object] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "markdown_increment": {"type": "string"},
        "carryover_tail": {"type": "string"},
        "warnings": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["markdown_increment", "carryover_tail", "warnings"],
}

ANSWER_WINDOW_REVIEW_SCHEMA: dict[str, object] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "carryover_tail": {"type": "string"},
        "figure_anchors": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "label": {"type": "string"},
                    "position_hint": {"type": "string", "enum": POSITION_HINT_ENUM},
                    "size_hint": {"type": "string", "enum": SIZE_HINT_ENUM},
                    "layout_hint": {"type": "string", "enum": LAYOUT_HINT_ENUM},
                    "nearby_text": {"type": "string"},
                    "confidence": {"type": "number"},
                },
                "required": ["label", "position_hint", "size_hint", "layout_hint", "nearby_text", "confidence"],
            },
        },
        "warnings": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["carryover_tail", "figure_anchors", "warnings"],
}

ANSWER_WINDOW_SCHEMA: dict[str, object] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "markdown_increment": {"type": "string"},
        "carryover_tail": {"type": "string"},
        "figure_anchors": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "label": {"type": "string"},
                    "position_hint": {"type": "string", "enum": POSITION_HINT_ENUM},
                    "size_hint": {"type": "string", "enum": SIZE_HINT_ENUM},
                    "layout_hint": {"type": "string", "enum": LAYOUT_HINT_ENUM},
                    "nearby_text": {"type": "string"},
                    "confidence": {"type": "number"},
                },
                "required": ["label", "position_hint", "size_hint", "layout_hint", "nearby_text", "confidence"],
            },
        },
        "warnings": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["markdown_increment", "carryover_tail", "figure_anchors", "warnings"],
}
