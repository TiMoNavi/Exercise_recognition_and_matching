from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from GPT.client import StructuredModelClient
from stage1.json_io import read_json, write_json
from stage1.models import DocKind, FrontScanRecord, TailScanRecord
from stage1.prompts import build_prefix_prompt, build_tail_prompt
from stage1.render import read_pages_manifest
from stage1.schemas import PREFIX_SCAN_SCHEMA, TAIL_SCAN_SCHEMA

PREFIX_SCAN_FILENAME = "prefix_scan.json"
SUFFIX_SCAN_FILENAME = "suffix_scan.json"
QUESTION_PREFIX_SCAN_FLOOR = 24
QUESTION_EXERCISE_CONFIRMATION_LOOKAHEAD = 4


def scan_prefix_pages(
    doc_dir: Path,
    *,
    doc_kind: DocKind,
    model_client: StructuredModelClient,
    prefix_limit: int,
    reasoning_effort: str | None = None,
    resume: bool = True,
) -> list[FrontScanRecord]:
    output_path = doc_dir / PREFIX_SCAN_FILENAME
    if resume and output_path.exists():
        return _read_prefix_scan(output_path)

    scan_limit = max(0, prefix_limit)
    if doc_kind is DocKind.QUESTION:
        scan_limit = max(scan_limit, QUESTION_PREFIX_SCAN_FLOOR)

    pages = read_pages_manifest(doc_dir)[:scan_limit]
    prompt_text = build_prefix_prompt(doc_kind)
    records: list[FrontScanRecord] = []
    candidate_exercise_index: int | None = None
    pages_after_candidate = 0
    for scan_position, page in enumerate(pages, start=1):
        response = model_client.create_structured(
            task_name="stage1_front_scan",
            prompt_text=prompt_text,
            schema_name="stage1_front_scan",
            schema=PREFIX_SCAN_SCHEMA,
            image_paths=[page.image_path],
            metadata={
                "doc_kind": doc_kind.value,
                "scan_position": scan_position,
                "page_no": page.page_no,
                "page_name": page.page_name,
            },
            reasoning_effort=reasoning_effort,
        )
        short_title = str(response.get("short_title", "")).strip()
        reason_codes = [str(item) for item in response.get("reason_codes", [])]
        toc_entries = [str(item) for item in response.get("toc_entries", [])]
        printed_page_no = _coerce_optional_int(response.get("printed_page_no"))
        page_role = _normalize_prefix_role(str(response["page_role"]))
        is_first_content_page = bool(response.get("is_first_content_page", False))
        if _looks_like_answer_navigation_prefix(
            doc_kind=doc_kind,
            page_role=page_role,
            short_title=short_title,
            reason_codes=reason_codes,
            printed_page_no=printed_page_no,
            toc_entries=toc_entries,
        ):
            page_role = "toc"
            is_first_content_page = False
        record = FrontScanRecord(
            page_name=page.page_name,
            page_no=page.page_no,
            image_path=page.image_path,
            page_role=page_role,
            is_first_content_page=is_first_content_page,
            printed_page_no=printed_page_no,
            short_title=short_title,
            reason_codes=reason_codes,
            confidence=float(response.get("confidence", 0.0)),
            toc_entries=toc_entries,
        )
        records.append(record)
        if doc_kind is not DocKind.QUESTION:
            if page_role == "exercise_start":
                break
            continue

        if page_role == "toc":
            candidate_exercise_index = None
            pages_after_candidate = 0
            continue

        if candidate_exercise_index is None:
            if page_role == "exercise_start":
                candidate_exercise_index = len(records) - 1
                pages_after_candidate = 0
            continue

        pages_after_candidate += 1
        if pages_after_candidate >= QUESTION_EXERCISE_CONFIRMATION_LOOKAHEAD:
            break

    if doc_kind is DocKind.QUESTION:
        records = _normalize_question_prefix_records(records)

    write_json(output_path, {"doc_kind": doc_kind.value, "scan_limit": scan_limit, "pages": records})
    return records


def scan_suffix_pages(
    doc_dir: Path,
    *,
    doc_kind: DocKind,
    model_client: StructuredModelClient,
    suffix_limit: int,
    reasoning_effort: str | None = None,
    resume: bool = True,
) -> list[TailScanRecord]:
    output_path = doc_dir / SUFFIX_SCAN_FILENAME
    if resume and output_path.exists():
        return _read_suffix_scan(output_path)

    all_pages = read_pages_manifest(doc_dir)
    pages = all_pages[-max(0, suffix_limit) :]
    if not pages:
        write_json(output_path, {"doc_kind": doc_kind.value, "scan_limit": suffix_limit, "pages": []})
        return []

    last_page_no = pages[-1].page_no
    second_last_page_no = pages[-2].page_no if len(pages) >= 2 else None
    prompt_text = build_tail_prompt(doc_kind)
    records: list[TailScanRecord] = []
    for page in pages:
        response = model_client.create_structured(
            task_name="stage1_tail_scan",
            prompt_text=prompt_text,
            schema_name="stage1_tail_scan",
            schema=TAIL_SCAN_SCHEMA,
            image_paths=[page.image_path],
            metadata={
                "doc_kind": doc_kind.value,
                "page_no": page.page_no,
                "page_name": page.page_name,
                "is_last_page": page.page_no == last_page_no,
                "is_second_last_page": second_last_page_no is not None and page.page_no == second_last_page_no,
            },
            reasoning_effort=reasoning_effort,
        )
        page_role = _normalize_tail_role(
            doc_kind=doc_kind,
            page_role=str(response["page_role"]),
            short_title=str(response.get("short_title", "")).strip(),
            reason_codes=[str(item) for item in response.get("reason_codes", [])],
            is_last_page=page.page_no == last_page_no,
        )
        records.append(
            TailScanRecord(
                page_name=page.page_name,
                page_no=page.page_no,
                image_path=page.image_path,
                page_role=page_role,
                short_title=str(response.get("short_title", "")).strip(),
                reason_codes=[str(item) for item in response.get("reason_codes", [])],
                confidence=float(response.get("confidence", 0.0)),
            )
        )

    write_json(output_path, {"doc_kind": doc_kind.value, "scan_limit": suffix_limit, "pages": records})
    return records


def _read_prefix_scan(path: Path) -> list[FrontScanRecord]:
    payload = read_json(path)
    return [
        FrontScanRecord(
            page_name=str(row["page_name"]),
            page_no=int(row["page_no"]),
            image_path=Path(row["image_path"]),
            page_role=str(row["page_role"]),
            is_first_content_page=bool(row["is_first_content_page"]),
            printed_page_no=_coerce_optional_int(row.get("printed_page_no")),
            short_title=str(row.get("short_title", "")),
            reason_codes=[str(item) for item in row.get("reason_codes", [])],
            confidence=float(row.get("confidence", 0.0)),
            toc_entries=[str(item) for item in row.get("toc_entries", [])],
        )
        for row in payload.get("pages", [])
    ]


def _read_suffix_scan(path: Path) -> list[TailScanRecord]:
    payload = read_json(path)
    return [
        TailScanRecord(
            page_name=str(row["page_name"]),
            page_no=int(row["page_no"]),
            image_path=Path(row["image_path"]),
            page_role=str(row["page_role"]),
            short_title=str(row.get("short_title", "")),
            reason_codes=[str(item) for item in row.get("reason_codes", [])],
            confidence=float(row.get("confidence", 0.0)),
        )
        for row in payload.get("pages", [])
    ]


def _normalize_prefix_role(page_role: str) -> str:
    normalized = page_role.strip().lower()
    if normalized == "answer_start":
        return "exercise_start"
    if normalized not in {"toc", "irrelevant", "exercise_start", "unknown"}:
        return "unknown"
    return normalized


def _normalize_tail_role(
    *,
    doc_kind: DocKind,
    page_role: str,
    short_title: str,
    reason_codes: list[str],
    is_last_page: bool,
) -> str:
    normalized = page_role.strip().lower()
    if normalized not in {"normal_content", "irrelevant_tail", "mixed_tail", "unknown"}:
        normalized = "unknown"
    if (
        doc_kind is DocKind.ANSWER
        and is_last_page
        and normalized == "normal_content"
        and _looks_like_answer_listing_tail(short_title, reason_codes)
    ):
        return "irrelevant_tail"
    return normalized


def _looks_like_answer_listing_tail(short_title: str, reason_codes: list[str]) -> bool:
    title = short_title.lower()
    codes = {code.strip().lower() for code in reason_codes}
    title_needles = ["答案汇总", "答案速查", "答案索引", "选项", "速查"]
    code_needles = {
        "answer_key_listing",
        "answer_lookup",
        "index_listing",
        "option_listing",
        "dense_answer_key_content",
        "continuous_page_number_ranges",
    }
    if any(needle.lower() in title for needle in title_needles):
        return True
    return any(needle in codes for needle in code_needles)


def _looks_like_answer_navigation_prefix(
    *,
    doc_kind: DocKind,
    page_role: str,
    short_title: str,
    reason_codes: list[str],
    printed_page_no: int | None,
    toc_entries: list[str],
) -> bool:
    if doc_kind is not DocKind.ANSWER:
        return False
    title = short_title.lower()
    codes = {code.strip().lower() for code in reason_codes}
    title_needles = ["答案速查", "速查", "索引", "目录", "汇总"]
    code_needles = {
        "answer_lookup",
        "navigation_like_listing",
        "contains_dense_answer_entries",
        "answer_key_listing",
        "continuous_page_number_ranges",
    }
    if toc_entries:
        return True
    if any(needle.lower() in title for needle in title_needles):
        return True
    if any(needle in codes for needle in code_needles):
        return True
    return page_role == "exercise_start" and printed_page_no is None and "答案" in short_title and "页" not in short_title


def _coerce_optional_int(value: object) -> int | None:
    if value in (None, ""):
        return None
    return int(value)


def _normalize_question_prefix_records(records: list[FrontScanRecord]) -> list[FrontScanRecord]:
    if not records:
        return records

    toc_indexes = [index for index, record in enumerate(records) if record.page_role == "toc"]
    last_toc_index = toc_indexes[-1] if toc_indexes else -1
    first_exercise_index = next(
        (index for index, record in enumerate(records) if index > last_toc_index and record.page_role == "exercise_start"),
        None,
    )
    if first_exercise_index is None and last_toc_index < 0:
        return records

    cutoff = first_exercise_index if first_exercise_index is not None else len(records)
    normalized: list[FrontScanRecord] = []
    for index, record in enumerate(records):
        if index < cutoff and record.page_role != "toc":
            reason_codes = list(record.reason_codes)
            if "pre_exercise_non_toc" not in reason_codes:
                reason_codes.append("pre_exercise_non_toc")
            normalized.append(
                replace(
                    record,
                    page_role="irrelevant",
                    is_first_content_page=False,
                    reason_codes=reason_codes,
                )
            )
            continue
        normalized.append(record)
    return normalized
