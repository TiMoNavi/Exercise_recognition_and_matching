from __future__ import annotations


SOURCE_RANGE_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "start_line": {"type": "integer"},
        "end_line": {"type": "integer"},
    },
    "required": ["start_line", "end_line"],
}

QUESTION_START_LOCATOR_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "decision": {
            "type": "string",
            "enum": ["found_start", "need_more_question_prefix", "use_document_start"],
        },
        "start_line": {"type": "integer"},
        "confidence": {"type": "number"},
        "reason": {"type": "string"},
        "evidence": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["decision", "start_line", "confidence", "reason", "evidence"],
}

ANSWER_LOCATOR_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "decision": {
            "type": "string",
            "enum": ["candidate_ready", "skip_non_answer_block", "need_more_answer_context", "weak_boundary", "at_end"],
        },
        "block_kind": {
            "type": "string",
            "enum": ["matchable_answer_unit", "non_matchable_commentary", "section_heading", "unknown"],
        },
        "candidate": {
            "anyOf": [
                {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "raw_label": {"type": "string"},
                        "answer_excerpt": {"type": "string"},
                        "analysis_excerpt": {"type": "string"},
                        "source_range": SOURCE_RANGE_SCHEMA,
                        "unit_confidence": {"type": "number"},
                        "boundary_confidence": {"type": "number"},
                    },
                    "required": [
                        "raw_label",
                        "answer_excerpt",
                        "analysis_excerpt",
                        "source_range",
                        "unit_confidence",
                        "boundary_confidence",
                    ],
                },
                {"type": "null"},
            ]
        },
        "consumed_range": {"anyOf": [SOURCE_RANGE_SCHEMA, {"type": "null"}]},
        "reason": {"type": "string"},
        "warnings": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["decision", "block_kind", "candidate", "consumed_range", "reason", "warnings"],
}

QUESTION_MATCHER_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "decision": {
            "type": "string",
            "enum": [
                "accept_exact",
                "accept_probable",
                "no_match_yet",
                "overshot_suspected",
                "wrong_candidate_kind",
                "ambiguous",
                "need_more_question_context",
            ],
        },
        "matched_range": {"anyOf": [SOURCE_RANGE_SCHEMA, {"type": "null"}]},
        "candidate_kind": {"type": "string"},
        "confidence": {"type": "number"},
        "score_gap": {"type": "number"},
        "reason": {"type": "string"},
        "evidence": {"type": "array", "items": {"type": "string"}},
        "suspicion_flags": {"type": "array", "items": {"type": "string"}},
    },
    "required": [
        "decision",
        "matched_range",
        "candidate_kind",
        "confidence",
        "score_gap",
        "reason",
        "evidence",
        "suspicion_flags",
    ],
}
