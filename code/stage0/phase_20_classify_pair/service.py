from __future__ import annotations

import difflib
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path

from stage0.models import (
    BookGroup,
    ClassifiedUnit,
    DocRole,
    PreparedUnit,
    Stage0Context,
    Stage0RunRecord,
    Stage0Status,
)
from stage0.phase_20_classify_pair.prompts import build_classification_prompt, build_pairing_prompt
from stage0.phase_20_classify_pair.schemas import classification_schema, pairing_schema
from stage0.record import finish_phase, start_phase, write_record

INVALID_NAME_CHARS = re.compile(r'[<>:"/\\|?*]+')
BRACKET_TAGS = re.compile(r"[【\[].+?[】\]]")
EXTENSION_RE = re.compile(r"\.[a-z0-9]+$", re.IGNORECASE)
EMPTY_BRACKETS_RE = re.compile(r"[\(\[（【]\s*[\)\]）】]")
SPACE_RE = re.compile(r"\s+")
NON_WORD_RE = re.compile(r"[^\w\u4e00-\u9fff]+")
CHINESE_NUM_RE = re.compile(r"[零一二两三四五六七八九十百]+")
TRAILING_VOLUME_RE = re.compile(r"(?:^|\s)(上册|下册|上卷|下卷)\s*$")
LEADING_YEAR_RE = re.compile(r"^(20\d{2})(?:年)?\s+")

EXPLICIT_MIXED_SUFFIX_RE = re.compile(r"(?i)(?:[_\-\s]+mixed)$")

QUESTION_NAME_HINTS = [
    "习题",
    "题册",
    "题目篇",
    "练习册",
    "空白卷",
    "主书",
    "question",
]
QUESTION_TEXT_HINTS = [
    "习题",
    "题目",
    "试题",
    "试卷",
    "question",
    "exercise",
]
ANSWER_NAME_HINTS = [
    "答案",
    "解析",
    "答案册",
    "解析册",
    "答案及解析",
    "详解",
    "解答",
    "answer",
]
ANSWER_TEXT_HINTS = [
    "答案",
    "解析",
    "解答",
    "answer",
    "solution",
]
SOFT_ROLE_WORDS = [
    "答案及解析",
    "答案册",
    "解析册",
    "答案",
    "解析",
    "解答",
    "详解",
    "习题",
    "题册",
    "题目篇",
    "主书",
    "空白卷",
]
FORMAT_WORDS = [
    "合订本",
    "上册",
    "下册",
    "上卷",
    "下卷",
    "学生用书",
    "教师用书",
]
DISPLAY_NOISE_WORDS = [
    "习题",
    "题册",
    "题目篇",
    "主书",
    "空白卷",
    "练习册",
]
GENERIC_NAMES = {"教材", "教辅", "资料", "文档", "未命名教材"}


@dataclass(slots=True)
class LocalUnitAnalysis:
    aliases: list[str]
    canonical_name: str
    hinted_role: DocRole | None
    explicit_question_paths: list[Path]
    explicit_answer_paths: list[Path]
    explicit_unknown_paths: list[Path]
    reason: str
    explicit_mixed_single_pdf: bool
    is_single_pdf: bool


def run(
    context: Stage0Context,
    record: Stage0RunRecord,
    prepared_units: list[PreparedUnit],
) -> tuple[list[ClassifiedUnit], list[BookGroup]]:
    phase_name = "phase_20_classify_pair"
    start_phase(record, phase_name, "classify units and form book groups")

    classified_units = [_pending_classified_unit(prepared) for prepared in prepared_units]
    record.units = classified_units[:]
    record.progress.update(
        {
            "phase_item_kind": "unit",
            "phase_item_total": len(prepared_units),
            "phase_item_completed": 0,
            "phase_substage": "classify_units",
        }
    )
    write_record(record)

    if context.workers <= 1 or len(prepared_units) <= 1:
        for index, prepared in enumerate(prepared_units):
            classified_units[index] = _classify_unit(context, prepared)
            record.units = classified_units[:]
            record.progress["phase_item_completed"] = index + 1
            write_record(record)
    else:
        completed = 0
        with ThreadPoolExecutor(max_workers=max(1, context.workers)) as executor:
            futures = {
                executor.submit(_classify_unit_worker, context, prepared): index
                for index, prepared in enumerate(prepared_units)
            }
            for future in as_completed(futures):
                index = futures[future]
                classified_units[index] = future.result()
                completed += 1
                record.units = classified_units[:]
                record.progress["phase_item_completed"] = completed
                write_record(record)

    record.progress["phase_substage"] = "pair_groups"
    write_record(record)
    groups = _pair_units_globally(context, classified_units)
    groups = _apply_fuzzy_pairing(groups)
    groups = _finalize_group_metadata(groups)

    record.units = classified_units
    record.groups = groups
    write_record(record)
    finish_phase(
        record,
        phase_name,
        status="completed",
        message=f"classified {len(classified_units)} units",
        details={"group_count": len(groups)},
    )
    return classified_units, groups


def _classify_unit(context: Stage0Context, prepared: PreparedUnit) -> ClassifiedUnit:
    return _classify_unit_with_client(context, prepared, model_client=context.model_client)


def _classify_unit_worker(context: Stage0Context, prepared: PreparedUnit) -> ClassifiedUnit:
    if context.model_client_factory is None:
        return _classify_unit(context, prepared)
    model_client = context.model_client_factory()
    try:
        return _classify_unit_with_client(context, prepared, model_client=model_client)
    finally:
        if hasattr(model_client, "close"):
            model_client.close()


def _classify_unit_with_client(
    context: Stage0Context,
    prepared: PreparedUnit,
    *,
    model_client,
) -> ClassifiedUnit:
    classified = ClassifiedUnit(
        unit_id=prepared.unit_id,
        source_path=prepared.source_path,
        unit_type=prepared.unit_type,
        original_name=prepared.original_name,
        pdf_paths=prepared.pdf_paths[:],
        samples=prepared.samples[:],
        conversion_records=prepared.conversion_records[:],
        status=prepared.status,
        warnings=prepared.warnings[:],
        errors=prepared.errors[:],
    )
    if prepared.status is not Stage0Status.READY:
        classified.status = Stage0Status.MANUAL_REVIEW
        return classified

    analysis = _analyze_unit_locally(prepared)

    llm_result = model_client.create_structured(
        task_name="stage0_classify_unit",
        prompt_text=build_classification_prompt(prepared),
        schema_name="stage0_classify_unit",
        schema=classification_schema(),
        metadata={
            "unit_name": prepared.original_name,
            "unit_type": prepared.unit_type,
            "pdf_names": [path.name for path in prepared.pdf_paths],
            "relative_pdf_paths": [str(path.relative_to(context.input_root)) for path in prepared.pdf_paths],
            "first_page_texts": [sample.first_page_text for sample in prepared.samples],
            "last_page_texts": [sample.last_page_text for sample in prepared.samples],
            "probe_page_texts": [sample.probe_page_text for sample in prepared.samples],
            "body_page_texts": [sample.body_page_text for sample in prepared.samples],
            "filename_aliases": analysis.aliases,
        },
    )

    role_name = str(llm_result.get("role", "")).strip()
    try:
        llm_role = DocRole(role_name)
    except ValueError:
        classified.status = Stage0Status.MANUAL_REVIEW
        classified.errors.append(f"Unsupported role from classifier: {role_name}")
        return classified

    role, source, reason = _reconcile_role_with_structural_evidence(
        llm_role,
        analysis,
        str(llm_result.get("reason", "")).strip(),
    )

    llm_canonical_raw = str(llm_result.get("canonical_name", "")).strip()
    if analysis.explicit_mixed_single_pdf:
        llm_canonical_raw = _strip_explicit_mixed_marker(llm_canonical_raw)
    alias_names = analysis.aliases[:]
    if llm_canonical_raw:
        alias_names = _merge_aliases(alias_names, _aliases_from_single_name(llm_canonical_raw))

    classified.alias_names = alias_names
    classified.canonical_name = _resolve_unit_canonical_name(
        llm_canonical_raw=llm_canonical_raw,
        local_canonical=analysis.canonical_name,
        aliases=alias_names,
    )
    if prepared.unit_type == "directory" and analysis.hinted_role is DocRole.QUESTION_AND_ANSWER:
        classified.canonical_name = normalize_canonical_name(prepared.original_name, fallback=prepared.original_name)
    classified.role = role
    classified.confidence = float(llm_result.get("confidence", 0.0) or 0.0)
    classified.classification_reason = reason
    classified.classification_source = source
    classified.status = Stage0Status.READY
    return classified


def _pending_classified_unit(prepared: PreparedUnit) -> ClassifiedUnit:
    status = Stage0Status.PENDING if prepared.status is Stage0Status.READY else prepared.status
    return ClassifiedUnit(
        unit_id=prepared.unit_id,
        source_path=prepared.source_path,
        unit_type=prepared.unit_type,
        original_name=prepared.original_name,
        pdf_paths=prepared.pdf_paths[:],
        samples=prepared.samples[:],
        conversion_records=prepared.conversion_records[:],
        status=status,
        warnings=prepared.warnings[:],
        errors=prepared.errors[:],
    )


def _group_units(classified_units: list[ClassifiedUnit]) -> list[BookGroup]:
    group_map: dict[str, BookGroup] = {}
    manual_groups: list[BookGroup] = []

    for unit in classified_units:
        if unit.status is Stage0Status.MANUAL_REVIEW or not unit.canonical_name:
            manual_groups.append(
                BookGroup(
                    canonical_name=normalize_canonical_name(unit.original_name, fallback=unit.original_name),
                    alias_names=unit.alias_names[:],
                    status=Stage0Status.MANUAL_REVIEW,
                    errors=unit.errors[:],
                    warnings=unit.warnings[:],
                    question_units=[unit] if unit.role is DocRole.QUESTION else [],
                    answer_units=[unit] if unit.role is DocRole.ANSWER else [],
                    question_and_answer_units=[unit] if unit.role is DocRole.QUESTION_AND_ANSWER else [],
                    association_type="manual_review",
                )
            )
            continue

        group = group_map.setdefault(
            unit.canonical_name,
            BookGroup(canonical_name=unit.canonical_name, alias_names=unit.alias_names[:]),
        )
        group.alias_names = _merge_aliases(group.alias_names, unit.alias_names)
        if unit.role is DocRole.QUESTION:
            group.question_units.append(unit)
        elif unit.role is DocRole.ANSWER:
            group.answer_units.append(unit)
        elif unit.role is DocRole.QUESTION_AND_ANSWER:
            group.question_and_answer_units.append(unit)
        else:
            group.status = Stage0Status.MANUAL_REVIEW
            group.errors.append(f"Unknown role on unit {unit.unit_id}")

    groups = sorted(group_map.values(), key=lambda item: item.canonical_name.lower())
    for group in groups:
        _refresh_group_status(group)
    return [*groups, *manual_groups]


def _pair_units_globally(context: Stage0Context, classified_units: list[ClassifiedUnit]) -> list[BookGroup]:
    base_groups = _group_units(classified_units)
    ready_units = [unit for unit in classified_units if unit.status is not Stage0Status.MANUAL_REVIEW]
    if not ready_units:
        return _finalize_group_metadata(base_groups)

    try:
        result = context.model_client.create_structured(
            task_name="stage0_pair_groups",
            prompt_text=build_pairing_prompt(context.input_root, ready_units),
            schema_name="stage0_pair_groups",
            schema=pairing_schema(),
            metadata={
                "source_tree": _serialize_source_tree(context.input_root, ready_units),
                "units": [
                    {
                        "unit_id": unit.unit_id,
                        "source_path": str(unit.source_path),
                        "relative_source_path": str(unit.source_path.relative_to(context.input_root)),
                        "unit_type": unit.unit_type,
                        "original_name": unit.original_name,
                        "role": unit.role.value,
                        "canonical_name": unit.canonical_name or "",
                        "aliases": unit.alias_names,
                        "pdf_names": [path.name for path in unit.pdf_paths],
                        "relative_pdf_paths": [str(path.relative_to(context.input_root)) for path in unit.pdf_paths],
                        "reason": unit.classification_reason,
                    }
                    for unit in ready_units
                ],
            },
        )
    except Exception:
        return _finalize_group_metadata(base_groups)

    groups_payload = result.get("groups", [])
    if not isinstance(groups_payload, list):
        return _finalize_group_metadata(base_groups)

    llm_groups = _build_groups_from_pairing_payload(classified_units, groups_payload)
    return _finalize_group_metadata(llm_groups or base_groups)


def _apply_fuzzy_pairing(groups: list[BookGroup]) -> list[BookGroup]:
    groups = groups[:]
    changed = True
    while changed:
        changed = False
        answer_only_groups = [
            group
            for group in groups
            if group.status is Stage0Status.UNMATCHED
            and group.answer_units
            and not group.question_units
            and not group.question_and_answer_units
        ]
        question_like_groups = [
            group
            for group in groups
            if group.status in {Stage0Status.UNMATCHED, Stage0Status.MATCHED, Stage0Status.NEEDS_SPLIT}
            and (group.question_units or group.question_and_answer_units)
        ]
        for answer_group in answer_only_groups:
            best_target: BookGroup | None = None
            best_score = 0.0
            for candidate in question_like_groups:
                if candidate is answer_group:
                    continue
                score = _group_match_score(candidate, answer_group)
                if score > best_score:
                    best_target = candidate
                    best_score = score
            if best_target is None or best_score < 0.58:
                continue
            if best_target.question_and_answer_units and not best_target.question_units:
                if _group_supports_mixed(best_target):
                    continue
                best_target.question_units.extend(best_target.question_and_answer_units)
                best_target.question_and_answer_units.clear()
                best_target.warnings.append(
                    "Reinterpreted mixed group as question-side because a matching external answer group exists."
                )
            best_target.answer_units.extend(answer_group.answer_units)
            best_target.alias_names = _merge_aliases(best_target.alias_names, answer_group.alias_names)
            best_target.association_type = "fuzzy_question_answer_pair"
            best_target.warnings.append(
                f"Fuzzy-paired answer group '{answer_group.canonical_name}' with score {best_score:.2f}."
            )
            _refresh_group_status(best_target)
            groups.remove(answer_group)
            changed = True
            break

    for group in groups:
        _refresh_group_status(group)
    groups.sort(key=lambda item: item.canonical_name.lower())
    return groups


def _finalize_group_metadata(groups: list[BookGroup]) -> list[BookGroup]:
    finalized: list[BookGroup] = []
    for group in groups:
        group.canonical_name = _choose_group_display_name(group)
        group.alias_names = _merge_aliases(group.alias_names, [group.canonical_name])
        if not group.association_type:
            group.association_type = _infer_association_type(group)
        _refresh_group_status(group)
        finalized.append(group)
    finalized.sort(key=lambda item: item.canonical_name.lower())
    return finalized


def _refresh_group_status(group: BookGroup) -> None:
    average_confidence = _average_confidence(group)
    if group.pairing_confidence <= 0:
        group.pairing_confidence = average_confidence
    elif average_confidence > 0:
        group.pairing_confidence = max(group.pairing_confidence, average_confidence)

    counts_reason = _pairing_reason(group)
    if group.pairing_reason:
        if counts_reason not in group.pairing_reason:
            group.pairing_reason = f"{group.pairing_reason}; {counts_reason}"
    else:
        group.pairing_reason = counts_reason

    if group.status is Stage0Status.MANUAL_REVIEW:
        return
    if group.question_units and group.answer_units:
        group.status = Stage0Status.MATCHED
    elif group.question_and_answer_units:
        group.status = Stage0Status.NEEDS_SPLIT
    else:
        group.status = Stage0Status.UNMATCHED


def _average_confidence(group: BookGroup) -> float:
    scores = [unit.confidence for unit in group.all_units() if unit.confidence > 0]
    if not scores:
        return 0.0
    return sum(scores) / len(scores)


def _pairing_reason(group: BookGroup) -> str:
    question_count = len(group.question_units)
    answer_count = len(group.answer_units)
    qa_count = len(group.question_and_answer_units)
    return f"question={question_count}, answer={answer_count}, question_and_answer={qa_count}"


def _analyze_unit_locally(prepared: PreparedUnit) -> LocalUnitAnalysis:
    explicit_question_paths: list[Path] = []
    explicit_answer_paths: list[Path] = []
    explicit_unknown_paths: list[Path] = []

    for pdf_path, sample in zip(prepared.pdf_paths, prepared.samples, strict=False):
        role = _role_hint_from_name_and_samples(pdf_path.name, sample)
        if role is DocRole.QUESTION:
            explicit_question_paths.append(pdf_path)
        elif role is DocRole.ANSWER:
            explicit_answer_paths.append(pdf_path)
        else:
            explicit_unknown_paths.append(pdf_path)

    explicit_mixed_single_pdf = _has_explicit_mixed_single_pdf_suffix(prepared.pdf_paths)
    aliases = build_aliases(prepared.original_name, [path.name for path in prepared.pdf_paths])
    if explicit_mixed_single_pdf:
        aliases = _drop_explicit_mixed_marker_aliases(aliases)
        aliases = _merge_aliases(
            aliases,
            [
                alias
                for raw_name in [prepared.original_name, *[path.name for path in prepared.pdf_paths]]
                for alias in _aliases_from_single_name(_strip_explicit_mixed_marker(raw_name))
            ],
        )
    canonical_name = choose_canonical_name(prepared.original_name, [path.name for path in prepared.pdf_paths], aliases)
    hinted_role: DocRole | None = None
    reason = "Local evidence was ambiguous."

    if explicit_mixed_single_pdf:
        hinted_role = DocRole.QUESTION_AND_ANSWER
        reason = "Filename suffix _mixed explicitly marks this single PDF as mixed."
    elif explicit_question_paths and explicit_answer_paths:
        hinted_role = DocRole.QUESTION_AND_ANSWER
        reason = "Directory or unit names already contain explicit question-side and answer-side PDFs."
    elif prepared.unit_type == "directory" and explicit_answer_paths and explicit_unknown_paths:
        hinted_role = DocRole.QUESTION_AND_ANSWER
        reason = "Directory contains explicit answer-side PDFs plus unlabeled main-book PDFs."
    elif explicit_answer_paths and not explicit_question_paths and not explicit_unknown_paths:
        hinted_role = DocRole.ANSWER
        reason = "Filename/text hints explicitly indicate answer-side material."
    elif explicit_question_paths and not explicit_answer_paths and not explicit_unknown_paths:
        hinted_role = DocRole.QUESTION
        reason = "Filename/text hints explicitly indicate question-side material."
    elif explicit_answer_paths and not explicit_question_paths:
        hinted_role = DocRole.ANSWER
        reason = "Answer-side hints dominate ambiguous PDFs."
    elif explicit_question_paths and not explicit_answer_paths:
        hinted_role = DocRole.QUESTION
        reason = "Question-side hints dominate ambiguous PDFs."

    return LocalUnitAnalysis(
        aliases=aliases,
        canonical_name=canonical_name,
        hinted_role=hinted_role,
        explicit_question_paths=explicit_question_paths,
        explicit_answer_paths=explicit_answer_paths,
        explicit_unknown_paths=explicit_unknown_paths,
        reason=reason,
        explicit_mixed_single_pdf=explicit_mixed_single_pdf,
        is_single_pdf=len(prepared.pdf_paths) == 1,
    )


def _role_hint_from_name_and_samples(name: str, sample) -> DocRole:
    name_lower = name.lower()
    answer_by_name = any(keyword.lower() in name_lower for keyword in ANSWER_NAME_HINTS)
    question_by_name = any(keyword.lower() in name_lower for keyword in QUESTION_NAME_HINTS)
    if answer_by_name and not question_by_name:
        return DocRole.ANSWER
    if question_by_name and not answer_by_name:
        return DocRole.QUESTION

    text_blob = " ".join(
        [
            sample.first_page_text,
            sample.last_page_text,
            sample.probe_page_text,
            sample.body_page_text,
        ]
    ).lower()
    answer_by_text = any(keyword.lower() in text_blob for keyword in ANSWER_TEXT_HINTS)
    question_by_text = any(keyword.lower() in text_blob for keyword in QUESTION_TEXT_HINTS)
    if answer_by_text and not question_by_text:
        return DocRole.ANSWER
    if question_by_text and not answer_by_text:
        return DocRole.QUESTION
    return DocRole.UNKNOWN


def _group_supports_mixed(group: BookGroup) -> bool:
    if len(group.question_and_answer_units) != 1:
        return False
    unit = group.question_and_answer_units[0]
    if unit.unit_type == "directory" or len(unit.pdf_paths) > 1:
        return True
    return _has_explicit_mixed_single_pdf_suffix(unit.pdf_paths)


def _has_explicit_mixed_single_pdf_suffix(pdf_paths: list[Path]) -> bool:
    return len(pdf_paths) == 1 and _has_explicit_mixed_suffix_name(pdf_paths[0].stem)


def _has_explicit_mixed_suffix_name(raw_name: str) -> bool:
    return bool(EXPLICIT_MIXED_SUFFIX_RE.search(EXTENSION_RE.sub("", raw_name.strip())))


def _drop_explicit_mixed_marker_aliases(aliases: list[str]) -> list[str]:
    return [alias for alias in aliases if not _has_explicit_mixed_suffix_name(alias)]


def _strip_explicit_mixed_marker(raw_name: str) -> str:
    extension = ""
    if EXTENSION_RE.search(raw_name):
        extension = Path(raw_name).suffix
    base_name = EXTENSION_RE.sub("", raw_name.strip())
    stripped = EXPLICIT_MIXED_SUFFIX_RE.sub("", base_name).strip(" _-")
    if not stripped:
        stripped = base_name
    return f"{stripped}{extension}" if extension else stripped


def build_aliases(original_name: str, pdf_names: list[str]) -> list[str]:
    raw_names = [original_name, *pdf_names]
    aliases: list[str] = []
    for raw_name in raw_names:
        aliases.extend(_aliases_from_single_name(raw_name))
    return _merge_aliases([], aliases)


def choose_canonical_name(original_name: str, pdf_names: list[str], aliases: list[str]) -> str:
    best_alias = _best_alias_for_display(aliases)
    if best_alias:
        return best_alias
    preferred_names = [original_name, *pdf_names]
    for raw_name in preferred_names:
        primary = normalize_canonical_name(raw_name, fallback=raw_name)
        if primary:
            return primary
    return aliases[0] if aliases else normalize_canonical_name(original_name, fallback=original_name)


def normalize_canonical_name(raw_name: str, *, fallback: str) -> str:
    aliases = _aliases_from_single_name(raw_name)
    best = _best_alias_for_display(aliases)
    if best:
        return best
    fallback_clean = _clean_name_preserving_content(fallback) or fallback.strip() or "未命名教材"
    return fallback_clean


def _aliases_from_single_name(raw_name: str) -> list[str]:
    candidate = _clean_name_preserving_content(raw_name)
    if not candidate:
        return []

    aliases = [candidate]
    softened = _soften_name_for_pairing(candidate)
    if softened and softened != candidate:
        aliases.append(softened)

    compact = SPACE_RE.sub("", softened or candidate)
    if compact and compact not in aliases:
        aliases.append(compact)

    yearless = LEADING_YEAR_RE.sub("", softened or candidate).strip()
    if yearless and yearless not in aliases:
        aliases.append(yearless)
    return _merge_aliases([], aliases)


def _clean_name_preserving_content(raw_name: str) -> str:
    candidate = raw_name.strip()
    if not candidate:
        return ""
    candidate = EXTENSION_RE.sub("", candidate)
    candidate = BRACKET_TAGS.sub(" ", candidate)
    candidate = (
        candidate.replace("•", " ")
        .replace("·", " ")
        .replace("《", " ")
        .replace("》", " ")
        .replace("—", " ")
        .replace("―", " ")
        .replace("+", " ")
        .replace("_", " ")
        .replace("-", " ")
    )
    candidate = _normalize_chinese_numbers(candidate)
    candidate = _strip_empty_brackets(candidate)
    candidate = INVALID_NAME_CHARS.sub(" ", candidate)
    candidate = SPACE_RE.sub(" ", candidate).strip().strip(".")
    return candidate


def _soften_name_for_pairing(candidate: str) -> str:
    softened = _remove_tokens(candidate, SOFT_ROLE_WORDS)
    softened = _remove_tokens(softened, FORMAT_WORDS)
    softened = TRAILING_VOLUME_RE.sub("", softened)
    softened = SPACE_RE.sub(" ", softened).strip().strip(".")
    return softened


def _best_alias_for_display(aliases: list[str]) -> str | None:
    best_alias: str | None = None
    best_score = float("-inf")
    for alias in aliases:
        score = _display_name_score(alias)
        if score > best_score:
            best_score = score
            best_alias = alias
    return best_alias


def _display_name_score(name: str) -> float:
    compact = SPACE_RE.sub("", name)
    if not compact:
        return float("-inf")
    score = min(len(compact), 24) / 8
    if compact in GENERIC_NAMES:
        score -= 3.0
    score -= _display_penalty(name)
    return score


def _resolve_unit_canonical_name(
    *,
    llm_canonical_raw: str,
    local_canonical: str,
    aliases: list[str],
) -> str:
    llm_canonical = normalize_canonical_name(llm_canonical_raw, fallback="") if llm_canonical_raw else ""
    candidate_pool = _merge_aliases([], aliases)
    if llm_canonical:
        candidate_pool = _merge_aliases(candidate_pool, [llm_canonical])
    if local_canonical:
        candidate_pool = _merge_aliases(candidate_pool, [local_canonical])

    if not candidate_pool:
        return llm_canonical or local_canonical or "未命名教材"

    best_candidate = candidate_pool[0]
    best_score = float("-inf")
    for candidate in candidate_pool:
        score = _display_name_score(candidate)
        if llm_canonical:
            score += 0.9 * _string_similarity_score(candidate, llm_canonical)
        if local_canonical:
            score += 0.7 * _string_similarity_score(candidate, local_canonical)
        if llm_canonical and candidate == llm_canonical:
            score += 0.4
        if local_canonical and candidate == local_canonical:
            score += 0.2
        if score > best_score:
            best_score = score
            best_candidate = candidate
    return best_candidate


def _group_match_score(question_group: BookGroup, answer_group: BookGroup) -> float:
    question_aliases = question_group.alias_names or [question_group.canonical_name]
    answer_aliases = answer_group.alias_names or [answer_group.canonical_name]
    exact = _alias_exact_score(question_aliases, answer_aliases)
    if exact >= 0.9:
        return exact
    return max(
        _string_similarity_score(question_alias, answer_alias)
        for question_alias in question_aliases
        for answer_alias in answer_aliases
    )


def _alias_exact_score(left_aliases: list[str], right_aliases: list[str]) -> float:
    left_norm = {SPACE_RE.sub("", alias) for alias in left_aliases if alias}
    right_norm = {SPACE_RE.sub("", alias) for alias in right_aliases if alias}
    if left_norm & right_norm:
        return 1.0
    for left in left_norm:
        for right in right_norm:
            shorter, longer = sorted((left, right), key=len)
            if len(shorter) >= 3 and shorter in longer:
                return 0.92
    return 0.0


def _string_similarity_score(left: str, right: str) -> float:
    left_compact = SPACE_RE.sub("", left)
    right_compact = SPACE_RE.sub("", right)
    if not left_compact or not right_compact:
        return 0.0
    ratio = difflib.SequenceMatcher(None, left_compact, right_compact).ratio()
    left_tokens = set(_tokenize_alias(left))
    right_tokens = set(_tokenize_alias(right))
    if not left_tokens or not right_tokens:
        return ratio
    overlap = len(left_tokens & right_tokens) / min(len(left_tokens), len(right_tokens))
    return max(ratio, overlap)


def _tokenize_alias(alias: str) -> list[str]:
    normalized = NON_WORD_RE.sub(" ", _normalize_chinese_numbers(alias))
    tokens = [token for token in normalized.split() if token]
    return [token.lower() for token in tokens if len(token) >= 2]


def _merge_aliases(existing: list[str], new_aliases: list[str]) -> list[str]:
    seen: set[str] = {SPACE_RE.sub("", alias) for alias in existing}
    merged = existing[:]
    for alias in new_aliases:
        compact = SPACE_RE.sub("", alias)
        if not alias or compact in seen:
            continue
        seen.add(compact)
        merged.append(alias)
    return merged


def _remove_tokens(text: str, tokens: list[str]) -> str:
    result = text
    for token in tokens:
        result = re.sub(re.escape(token), " ", result, flags=re.IGNORECASE)
    return result


def _strip_empty_brackets(text: str) -> str:
    previous = None
    current = text
    while previous != current:
        previous = current
        current = EMPTY_BRACKETS_RE.sub(" ", current)
    return current


def _normalize_chinese_numbers(text: str) -> str:
    patterns = [
        re.compile(r"第([零一二两三四五六七八九十百]+)(章|册|卷|单元|课|讲)"),
        re.compile(r"(选修|必修)([零一二两三四五六七八九十百]+)"),
    ]

    normalized = text
    for pattern in patterns:
        normalized = pattern.sub(_replace_targeted_chinese_number, normalized)
    return normalized


def _replace_targeted_chinese_number(match: re.Match[str]) -> str:
    groups = match.groups()
    if len(groups) == 2 and groups[0] in {"选修", "必修"}:
        prefix, chinese_number = groups
        value = _parse_chinese_number(chinese_number)
        return f"{prefix}{value}" if value > 0 else match.group(0)
    if len(groups) == 2:
        chinese_number, suffix = groups
        value = _parse_chinese_number(chinese_number)
        return f"第{value}{suffix}" if value > 0 else match.group(0)
    return match.group(0)


def _parse_chinese_number(value: str) -> int:
    digits = {"零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
    if not value:
        return 0
    if value == "十":
        return 10
    total = 0
    current = 0
    for char in value:
        if char == "百":
            current = max(current, 1) * 100
            total += current
            current = 0
            continue
        if char == "十":
            current = max(current, 1) * 10
            total += current
            current = 0
            continue
        current += digits.get(char, 0)
    return total + current


def _reconcile_role_with_structural_evidence(
    llm_role: DocRole,
    analysis: LocalUnitAnalysis,
    llm_reason: str,
) -> tuple[DocRole, str, str]:
    reason = llm_reason or analysis.reason
    if analysis.explicit_mixed_single_pdf:
        return (
            DocRole.QUESTION_AND_ANSWER,
            "filename_mixed_suffix",
            "Filename suffix _mixed explicitly marks this single PDF as mixed.",
        )
    if analysis.hinted_role is DocRole.QUESTION_AND_ANSWER and llm_role is not DocRole.QUESTION_AND_ANSWER:
        return (
            DocRole.QUESTION_AND_ANSWER,
            "llm+structural_guard",
            "Directory already contains explicit question-side and answer-side PDFs.",
        )
    if analysis.hinted_role is DocRole.ANSWER and llm_role in {DocRole.QUESTION, DocRole.QUESTION_AND_ANSWER}:
        return (
            DocRole.ANSWER,
            "llm+filename_guard",
            "Explicit answer-side naming outweighed an inconsistent LLM role.",
        )
    if analysis.hinted_role is DocRole.QUESTION and llm_role in {DocRole.ANSWER, DocRole.QUESTION_AND_ANSWER}:
        return (
            DocRole.QUESTION,
            "llm+filename_guard",
            "Explicit question-side naming outweighed an inconsistent LLM role.",
        )
    if analysis.is_single_pdf and llm_role is DocRole.QUESTION_AND_ANSWER:
        downgraded_role = analysis.hinted_role if analysis.hinted_role in {DocRole.QUESTION, DocRole.ANSWER} else DocRole.QUESTION
        return (
            downgraded_role,
            "llm+mixed_suffix_guard",
            "Single PDFs enter split logic only when the filename ends with _mixed.",
        )
    return llm_role, "llm", reason


def _build_groups_from_pairing_payload(
    classified_units: list[ClassifiedUnit],
    groups_payload: list[object],
) -> list[BookGroup]:
    unit_map = {unit.unit_id: unit for unit in classified_units}
    grouped_unit_ids: set[str] = set()
    groups: list[BookGroup] = []

    for item in groups_payload:
        if not isinstance(item, dict):
            continue
        question_units = _collect_units(unit_map, item.get("question_unit_ids", []), grouped_unit_ids)
        answer_units = _collect_units(unit_map, item.get("answer_unit_ids", []), grouped_unit_ids)
        qa_units = _collect_units(unit_map, item.get("question_and_answer_unit_ids", []), grouped_unit_ids)
        if not question_units and not answer_units and not qa_units:
            continue
        canonical_raw = str(item.get("canonical_name", "")).strip()
        canonical_name = normalize_canonical_name(
            canonical_raw or _choose_group_name(question_units, answer_units, qa_units),
            fallback="未命名教材",
        )
        group = BookGroup(
            canonical_name=canonical_name,
            alias_names=_merge_aliases(
                [],
                [alias for unit in [*question_units, *answer_units, *qa_units] for alias in unit.alias_names],
            ),
            association_type=str(item.get("association_type", "")).strip(),
            question_units=question_units,
            answer_units=answer_units,
            question_and_answer_units=qa_units,
            pairing_confidence=float(item.get("confidence", 0.0) or 0.0),
            pairing_reason=str(item.get("reason", "")).strip(),
        )
        _refresh_group_status(group)
        groups.append(group)

    for unit in classified_units:
        if unit.unit_id in grouped_unit_ids:
            continue
        if unit.status is Stage0Status.MANUAL_REVIEW or unit.canonical_name is None:
            groups.append(
                BookGroup(
                    canonical_name=normalize_canonical_name(unit.original_name, fallback=unit.original_name),
                    alias_names=unit.alias_names[:],
                    status=Stage0Status.MANUAL_REVIEW,
                    errors=unit.errors[:],
                    warnings=unit.warnings[:],
                    association_type="manual_review",
                    question_units=[unit] if unit.role is DocRole.QUESTION else [],
                    answer_units=[unit] if unit.role is DocRole.ANSWER else [],
                    question_and_answer_units=[unit] if unit.role is DocRole.QUESTION_AND_ANSWER else [],
                )
            )
            continue
        group = BookGroup(
            canonical_name=unit.canonical_name,
            alias_names=unit.alias_names[:],
            association_type=_infer_association_type_from_unit(unit),
            question_units=[unit] if unit.role is DocRole.QUESTION else [],
            answer_units=[unit] if unit.role is DocRole.ANSWER else [],
            question_and_answer_units=[unit] if unit.role is DocRole.QUESTION_AND_ANSWER else [],
        )
        _refresh_group_status(group)
        groups.append(group)

    groups.sort(key=lambda item: item.canonical_name.lower())
    return groups


def _collect_units(
    unit_map: dict[str, ClassifiedUnit],
    unit_ids: object,
    grouped_unit_ids: set[str],
) -> list[ClassifiedUnit]:
    if not isinstance(unit_ids, list):
        return []
    units: list[ClassifiedUnit] = []
    for unit_id in unit_ids:
        unit = unit_map.get(str(unit_id))
        if unit is None or unit.unit_id in grouped_unit_ids:
            continue
        grouped_unit_ids.add(unit.unit_id)
        units.append(unit)
    return units


def _choose_group_name(
    question_units: list[ClassifiedUnit],
    answer_units: list[ClassifiedUnit],
    qa_units: list[ClassifiedUnit],
) -> str:
    preferred = question_units or qa_units or answer_units
    if not preferred:
        return "未命名教材"
    return preferred[0].canonical_name or preferred[0].original_name


def _choose_group_display_name(group: BookGroup) -> str:
    llm_hint = group.canonical_name
    candidates: list[str] = []
    if llm_hint:
        candidates = _merge_aliases(candidates, _aliases_from_single_name(llm_hint) or [llm_hint])
    for unit in [*group.question_units, *group.question_and_answer_units, *group.answer_units]:
        candidates = _merge_aliases(candidates, _candidate_names_for_unit(unit))
    if not candidates:
        return normalize_canonical_name(llm_hint or "未命名教材", fallback="未命名教材")

    best_candidate = candidates[0]
    best_score = float("-inf")
    for candidate in candidates:
        score = _score_group_name_candidate(candidate, group, llm_hint)
        if score > best_score:
            best_score = score
            best_candidate = candidate
    candidate_year = _leading_year(best_candidate)
    if candidate_year and group.answer_units:
        answer_has_same_year = any(
            _leading_year(alias) == candidate_year
            for unit in group.answer_units
            for alias in _candidate_names_for_unit(unit)
        )
        if not answer_has_same_year:
            yearless = LEADING_YEAR_RE.sub("", best_candidate).strip()
            if yearless and yearless in candidates:
                return yearless
    return best_candidate


def _candidate_names_for_unit(unit: ClassifiedUnit) -> list[str]:
    explicit_mixed_single_pdf = _has_explicit_mixed_single_pdf_suffix(unit.pdf_paths)
    names: list[str] = []
    if unit.canonical_name:
        names = _merge_aliases(names, _aliases_from_single_name(unit.canonical_name) or [unit.canonical_name])
    names = _merge_aliases(names, unit.alias_names)
    original_name = _strip_explicit_mixed_marker(unit.original_name) if explicit_mixed_single_pdf else unit.original_name
    names = _merge_aliases(names, _aliases_from_single_name(original_name))
    for pdf_path in unit.pdf_paths:
        pdf_name = _strip_explicit_mixed_marker(pdf_path.name) if explicit_mixed_single_pdf else pdf_path.name
        names = _merge_aliases(names, _aliases_from_single_name(pdf_name))
    return names


def _score_group_name_candidate(candidate: str, group: BookGroup, llm_hint: str) -> float:
    score = _display_name_score(candidate)
    if llm_hint:
        score += 1.0 * _string_similarity_score(candidate, llm_hint)
        if candidate == llm_hint:
            score += 0.5

    question_units = group.question_units or group.question_and_answer_units
    answer_units = group.answer_units
    if question_units:
        score += 1.8 * _best_similarity_to_units(candidate, question_units)
    if answer_units:
        score += 1.2 * _best_similarity_to_units(candidate, answer_units)

    top_level_names = {
        normalize_canonical_name(unit.original_name, fallback=unit.original_name)
        for unit in group.all_units()
        if unit.original_name
    }
    if candidate in top_level_names:
        score += 0.65

    if _contains_any(candidate.lower(), [token.lower() for token in ANSWER_NAME_HINTS]):
        score -= 0.8
    if _contains_any(candidate.lower(), [token.lower() for token in FORMAT_WORDS]):
        score -= 0.6
    candidate_year = _leading_year(candidate)
    if candidate_year and answer_units:
        answer_has_same_year = any(
            _leading_year(alias) == candidate_year
            for unit in answer_units
            for alias in _candidate_names_for_unit(unit)
        )
        if not answer_has_same_year:
            score -= 1.0
    return score


def _best_similarity_to_units(candidate: str, units: list[ClassifiedUnit]) -> float:
    best = 0.0
    for unit in units:
        unit_best = 0.0
        for alias in _candidate_names_for_unit(unit):
            unit_best = max(unit_best, _string_similarity_score(candidate, alias))
        best = max(best, unit_best)
    return best


def _display_penalty(name: str) -> float:
    lowered = name.lower()
    penalty = 0.0
    if _contains_any(lowered, [token.lower() for token in ANSWER_NAME_HINTS]):
        penalty += 1.1
    if _contains_any(lowered, [token.lower() for token in DISPLAY_NOISE_WORDS]):
        penalty += 0.9
    if _contains_any(lowered, [token.lower() for token in FORMAT_WORDS]):
        penalty += 0.7
    if SPACE_RE.sub("", name) in GENERIC_NAMES:
        penalty += 2.0
    return penalty


def _infer_association_type(group: BookGroup) -> str:
    if group.question_units and group.answer_units:
        if any(unit.unit_type == "directory" for unit in group.question_units + group.answer_units):
            return "tree_level_pair"
        return "question_answer_pair"
    if group.question_and_answer_units:
        if any(unit.unit_type == "directory" or len(unit.pdf_paths) > 1 for unit in group.question_and_answer_units):
            return "directory_internal_pair"
        return "mixed_single_pdf"
    if group.status is Stage0Status.MANUAL_REVIEW:
        return "manual_review"
    return "unmatched_single"


def _infer_association_type_from_unit(unit: ClassifiedUnit) -> str:
    if unit.role is DocRole.QUESTION_AND_ANSWER:
        if unit.unit_type == "directory" or len(unit.pdf_paths) > 1:
            return "directory_internal_pair"
        return "mixed_single_pdf"
    if unit.role is DocRole.ANSWER:
        return "answer_only"
    if unit.role is DocRole.QUESTION:
        return "question_only"
    return "unmatched_single"


def _serialize_source_tree(input_root: Path, units: list[ClassifiedUnit]) -> list[dict[str, object]]:
    tree: list[dict[str, object]] = []
    for unit in units:
        tree.append(
            {
                "unit_id": unit.unit_id,
                "unit_type": unit.unit_type,
                "relative_source_path": str(unit.source_path.relative_to(input_root)),
                "pdfs": [str(path.relative_to(input_root)) for path in unit.pdf_paths],
                "role": unit.role.value,
                "canonical_name": unit.canonical_name or "",
                "aliases": unit.alias_names,
            }
        )
    return tree


def _contains_any(text: str, needles: list[str]) -> bool:
    return any(needle in text for needle in needles)


def _leading_year(text: str) -> str | None:
    match = LEADING_YEAR_RE.match(text)
    if match is None:
        return None
    return match.group(1)
