from __future__ import annotations

from pathlib import Path

import fitz

from stage0.models import DocRole, SplitPlan
from stage0.phase_10_intake_convert.sampling import read_page_count
from stage0.phase_40_recover_split.probe import classify_page_role

SCAN_STEPS = (10, 5, 2, 1)


def split_question_and_answer_pdf(model_client, pdf_path: Path, question_output: Path, answer_output: Path) -> SplitPlan:
    plan = SplitPlan(canonical_name=question_output.stem.rsplit("_", 1)[0], source_pdf=pdf_path)
    page_count = read_page_count(pdf_path)
    interval: tuple[int, int] | None = (1, page_count)

    for step in SCAN_STEPS:
        plan.boundary_steps.append(step)
        assert interval is not None
        interval = _scan_interval(model_client, pdf_path, interval[0], interval[1], step)
        if interval is None:
            plan.status = "failed"
            plan.reason = f"Unable to locate stable boundary at step {step}"
            return plan

    question_page, answer_page = interval
    if answer_page != question_page + 1:
        plan.status = "failed"
        plan.reason = f"Boundary refinement did not converge: question={question_page}, answer={answer_page}"
        return plan
    if question_page < 1 or answer_page > page_count:
        plan.status = "failed"
        plan.reason = "Boundary would produce empty output."
        return plan

    try:
        _write_split_documents(pdf_path, question_page, question_output, answer_output)
    except Exception as exc:
        plan.status = "failed"
        plan.reason = f"Split failed: {exc}"
        return plan

    plan.boundary_after_page = question_page
    plan.question_output_pdf = question_output
    plan.answer_output_pdf = answer_output
    plan.status = "completed"
    plan.reason = "split completed"
    return plan


def _scan_interval(model_client, pdf_path: Path, low_page: int, high_page: int, step: int) -> tuple[int, int] | None:
    later_answer: int | None = None
    for page_no in _descending_candidates(low_page, high_page, step):
        role = classify_page_role(model_client, pdf_path, page_no)
        if role is DocRole.ANSWER:
            later_answer = page_no
            continue
        if role is DocRole.QUESTION and later_answer is not None:
            return page_no, later_answer
    return None


def _descending_candidates(low_page: int, high_page: int, step: int) -> list[int]:
    candidates: list[int] = []
    current = high_page
    while current >= low_page:
        candidates.append(current)
        current -= step
    if candidates[-1] != low_page:
        candidates.append(low_page)
    return candidates


def _write_split_documents(pdf_path: Path, question_page: int, question_output: Path, answer_output: Path) -> None:
    question_output.parent.mkdir(parents=True, exist_ok=True)
    answer_output.parent.mkdir(parents=True, exist_ok=True)
    if question_output.exists():
        question_output.unlink()
    if answer_output.exists():
        answer_output.unlink()

    source = fitz.open(pdf_path)
    try:
        question_doc = fitz.open()
        answer_doc = fitz.open()
        try:
            question_doc.insert_pdf(source, from_page=0, to_page=question_page - 1)
            answer_doc.insert_pdf(source, from_page=question_page, to_page=source.page_count - 1)
            if question_doc.page_count < 1 or answer_doc.page_count < 1:
                raise RuntimeError("Split would generate an empty side.")
            question_doc.save(question_output)
            answer_doc.save(answer_output)
        finally:
            question_doc.close()
            answer_doc.close()
    finally:
        source.close()
