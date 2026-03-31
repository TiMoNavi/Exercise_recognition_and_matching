from __future__ import annotations

from typing import Any

from GPT.client import StructuredModelClient
from stage4.config import ANSWER_PROMPT_VERSION, QUESTION_PROMPT_VERSION, QUESTION_START_PROMPT_VERSION
from stage4.prompts import render_answer_locator_prompt, render_question_match_prompt, render_question_start_prompt
from stage4.schemas import ANSWER_LOCATOR_SCHEMA, QUESTION_MATCHER_SCHEMA, QUESTION_START_LOCATOR_SCHEMA


def locate_question_start(
    *,
    model_client: StructuredModelClient,
    payload: dict[str, Any],
    metadata: dict[str, Any],
    reasoning_effort: str,
) -> dict[str, Any]:
    return model_client.create_structured(
        task_name="stage4_locate_question_start",
        prompt_text=render_question_start_prompt(payload),
        schema_name="stage4_locate_question_start",
        schema=QUESTION_START_LOCATOR_SCHEMA,
        metadata={**metadata, "prompt_version": QUESTION_START_PROMPT_VERSION},
        reasoning_effort=reasoning_effort,
    )


def locate_answer_unit(
    *,
    model_client: StructuredModelClient,
    payload: dict[str, Any],
    metadata: dict[str, Any],
    reasoning_effort: str,
) -> dict[str, Any]:
    return model_client.create_structured(
        task_name="stage4_locate_answer_unit",
        prompt_text=render_answer_locator_prompt(payload),
        schema_name="stage4_locate_answer_unit",
        schema=ANSWER_LOCATOR_SCHEMA,
        metadata={**metadata, "prompt_version": ANSWER_PROMPT_VERSION},
        reasoning_effort=reasoning_effort,
    )


def match_question_window(
    *,
    model_client: StructuredModelClient,
    payload: dict[str, Any],
    metadata: dict[str, Any],
    reasoning_effort: str,
) -> dict[str, Any]:
    return model_client.create_structured(
        task_name="stage4_match_question_window",
        prompt_text=render_question_match_prompt(payload),
        schema_name="stage4_match_question_window",
        schema=QUESTION_MATCHER_SCHEMA,
        metadata={**metadata, "prompt_version": QUESTION_PROMPT_VERSION},
        reasoning_effort=reasoning_effort,
    )
