from __future__ import annotations

from dataclasses import dataclass


STAGE4_POLICY_VERSION = "stage4_v3_anchor_filters_lane_seeded_rescue"
QUESTION_START_PROMPT_VERSION = "stage4.question_start_locator.v1"
ANSWER_PROMPT_VERSION = "stage4.answer_locator.v2"
QUESTION_PROMPT_VERSION = "stage4.question_matcher.v1"


@dataclass(slots=True)
class Stage4Config:
    question_start_scan_initial_lines: int = 320
    question_start_scan_expand_lines: int = 160
    question_start_scan_max_expands: int = 4
    answer_window_initial_lines: int = 80
    answer_window_expand_lines: int = 40
    answer_window_max_expands: int = 3
    question_window_initial_lines: int = 120
    question_window_expand_lines: int = 80
    question_window_max_expands: int = 2
    max_forward_scans_per_answer: int = 6
    max_soft_failures_per_answer: int = 1
    question_label_rescue_max_candidates: int = 8
    question_label_rescue_window_lines: int = 220
