from __future__ import annotations


def classification_schema() -> dict[str, object]:
    return {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "canonical_name": {"type": "string"},
            "role": {
                "type": "string",
                "enum": ["question", "answer", "question_and_answer"],
            },
            "confidence": {"type": "number"},
            "reason": {"type": "string"},
        },
        "required": ["canonical_name", "role", "confidence", "reason"],
    }


def pairing_schema() -> dict[str, object]:
    group_schema = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "canonical_name": {"type": "string"},
            "association_type": {"type": "string"},
            "question_unit_ids": {"type": "array", "items": {"type": "string"}},
            "answer_unit_ids": {"type": "array", "items": {"type": "string"}},
            "question_and_answer_unit_ids": {"type": "array", "items": {"type": "string"}},
            "confidence": {"type": "number"},
            "reason": {"type": "string"},
        },
        "required": [
            "canonical_name",
            "association_type",
            "question_unit_ids",
            "answer_unit_ids",
            "question_and_answer_unit_ids",
            "confidence",
            "reason",
        ],
    }
    return {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "groups": {
                "type": "array",
                "items": group_schema,
            }
        },
        "required": ["groups"],
    }
