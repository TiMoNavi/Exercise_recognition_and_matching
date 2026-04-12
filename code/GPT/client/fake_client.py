from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Mapping, Sequence


class FakeResponsesClient:
    """Deterministic client for local smoke tests."""

    def create_structured(
        self,
        *,
        task_name: str,
        prompt_text: str,
        schema_name: str,
        schema: Mapping[str, Any],
        image_paths: Sequence[Path] | None = None,
        metadata: Mapping[str, Any] | None = None,
        reasoning_effort: str | None = None,
        max_output_tokens: int | None = None,
    ) -> dict[str, Any]:
        del schema_name, schema, image_paths, reasoning_effort, max_output_tokens
        metadata = dict(metadata or {})

        if task_name == "provider_probe":
            return {"ok": True, "provider": "fake"}

        if task_name == "stage0_classify_unit":
            return _fake_stage0_classify_unit(metadata)

        if task_name == "stage0_pair_groups":
            return _fake_stage0_pair_groups(metadata)

        if task_name == "stage0_page_role":
            return _fake_stage0_page_role(metadata)

        if task_name == "sliding_window_transcribe":
            page_index = int(metadata["page_index"])
            outline_id = str(metadata["outline_id"])
            page_name = str(metadata["current_page_name"])
            next_outline_page_index = metadata.get("next_outline_page_index")
            advance_outline = (
                next_outline_page_index is not None and page_index + 1 >= int(next_outline_page_index)
            )
            return {
                "markdown": f"### {outline_id}\n- synthetic transcript for {page_name}",
                "advance_outline": advance_outline,
                "carryover_to_next_page": True,
                "notes": [f"fake-client processed page {page_index}"],
            }

        if task_name == "stage3_transcribe_question_window":
            page_index = int(metadata.get("page_index", 0) or 0)
            page_name = str(metadata.get("current_page_name", "")).strip() or f"page_{page_index:04d}.png"
            outline_id = str(metadata.get("outline_id", "")).strip() or "outline_unknown"
            return {
                "markdown_increment": f"- synthetic question transcript for {page_name} under {outline_id}",
                "advance_outline": False,
                "carryover_tail": f"synthetic question tail for {page_name}",
                "figure_anchors": [],
                "warnings": [],
            }

        if task_name == "stage3_transcribe_question_page_body":
            page_index = int(metadata.get("page_index", 0) or 0)
            page_name = str(metadata.get("current_page_name", "")).strip() or f"page_{page_index:04d}.png"
            outline_id = str(metadata.get("outline_id", "")).strip() or "outline_unknown"
            return {
                "markdown_increment": f"- synthetic question transcript for {page_name} under {outline_id}",
                "carryover_tail": f"synthetic question tail for {page_name}",
                "warnings": [],
            }

        if task_name == "stage3_review_question_page_structure":
            return {
                "advance_outline": False,
                "figure_anchors": [],
                "warnings": [],
            }

        if task_name == "stage3_transcribe_answer_window":
            page_index = int(metadata.get("page_index", 0) or 0)
            page_name = str(metadata.get("current_page_name", "")).strip() or f"page_{page_index:04d}.png"
            return {
                "markdown_increment": f"- synthetic answer transcript for {page_name}",
                "carryover_tail": f"synthetic answer tail for {page_name}",
                "figure_anchors": [],
                "warnings": [],
            }

        if task_name == "stage3_transcribe_answer_page_body":
            page_index = int(metadata.get("page_index", 0) or 0)
            page_name = str(metadata.get("current_page_name", "")).strip() or f"page_{page_index:04d}.png"
            return {
                "markdown_increment": f"- synthetic answer transcript for {page_name}",
                "carryover_tail": f"synthetic answer tail for {page_name}",
                "warnings": [],
            }

        if task_name == "stage3_review_answer_window":
            page_index = int(metadata.get("page_index", 0) or 0)
            page_name = str(metadata.get("current_page_name", "")).strip() or f"page_{page_index:04d}.png"
            return {
                "carryover_tail": f"synthetic answer tail for {page_name}",
                "figure_anchors": [],
                "warnings": [],
            }

        if task_name == "stage3_review_figure_placement":
            figure_ids = re.findall(r"figure_id=([A-Za-z0-9_]+)", prompt_text)
            return {
                "placements": [
                    {
                        "figure_id": figure_id,
                        "target_block_index": None,
                        "placement_mode": "append_after_chunk",
                        "confidence": 0.5,
                        "reason": "fake append after chunk",
                        "matched_excerpt": "",
                    }
                    for figure_id in figure_ids
                ]
            }

        if task_name == "stage4_locate_question_start":
            return _fake_stage4_locate_question_start(metadata)

        if task_name == "stage4_locate_answer_unit":
            return _fake_stage4_locate_answer_unit(metadata)

        if task_name == "stage4_match_question_window":
            return _fake_stage4_match_question_window(metadata)

        if task_name == "stage1_front_scan":
            return _fake_stage1_front_scan(metadata)

        if task_name == "stage1_tail_scan":
            return _fake_stage1_tail_scan(metadata)

        if task_name == "stage2_extract_catalogue_page":
            return _fake_stage2_extract_catalogue_page(metadata)

        if task_name == "stage2_detect_level_patterns":
            return _fake_stage2_detect_level_patterns(metadata)

        if task_name == "stage2_label_catalogue_entries":
            return _fake_stage2_label_catalogue_entries(prompt_text, metadata)

        if task_name == "stage2_review_duplicate_views":
            return _fake_stage2_review_duplicate_views(metadata)

        raise NotImplementedError(f"Unsupported fake task: {task_name}")


def _fake_stage2_extract_catalogue_page(metadata: Mapping[str, Any]) -> dict[str, Any]:
    page_name = str(metadata.get("page_name", "")).strip() or "catalogue_page"
    return {
        "markdown": f"- synthetic catalogue extraction for {page_name}",
        "warnings": [],
    }


def _fake_stage2_detect_level_patterns(metadata: Mapping[str, Any]) -> dict[str, Any]:
    book_name = str(metadata.get("book_name", "")).strip() or "未命名目录"
    return {
        "level_patterns": [
            {
                "level": 1,
                "level_name": "level_1",
                "patterns": ["专题x", "第x章"],
                "description": f"{book_name} 的一级标题",
            },
            {
                "level": 2,
                "level_name": "level_2",
                "patterns": ["考向x", "第x节"],
                "description": "二级目录标题",
            },
            {
                "level": 3,
                "level_name": "level_3",
                "patterns": ["考点x", "知识点x", "题组x", "易错x", "能力点x"],
                "description": "核心知识或训练条目",
            },
            {
                "level": 4,
                "level_name": "level_4",
                "patterns": ["具体方法", "思路"],
                "description": "具体方法或思路类条目",
            },
        ],
        "page_ref_rules": [
            {
                "rule_name": "raw_string_refs",
                "examples": ["P066", "090", "大考17", "T7"],
                "description": "按原始字符串顺序保留",
            }
        ],
        "warnings": [],
    }


def _extract_catalogue_lines_from_prompt(prompt_text: str) -> list[str]:
    marker = "完整目录 Markdown："
    if marker not in prompt_text:
        return []
    content = prompt_text.split(marker, 1)[1]
    lines: list[str] = []
    for raw_line in content.splitlines():
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("<!--"):
            continue
        if stripped not in lines:
            lines.append(stripped)
    return lines


def _fake_stage2_label_catalogue_entries(prompt_text: str, metadata: Mapping[str, Any]) -> dict[str, Any]:
    source_page = str(metadata.get("source_page", "")).strip() or "catalogue_page"
    entries: list[dict[str, Any]] = []
    for order_in_source, raw_text in _extract_numbered_catalogue_lines_from_prompt(prompt_text):
        title, page_refs = _split_fake_title_and_refs(raw_text)
        level = _fake_level_from_title(title)
        entries.append(
            {
                "source_page": source_page,
                "order_in_source": order_in_source,
                "raw_text": raw_text,
                "title": title,
                "level": level,
                "level_name": f"level_{level}",
                "page_refs": page_refs,
                "warnings": [],
            }
        )
    return {"entries": entries, "warnings": []}


def _fake_stage2_review_duplicate_views(metadata: Mapping[str, Any]) -> dict[str, Any]:
    del metadata
    return {
        "should_prune": False,
        "removals": [],
        "warnings": [],
    }


def _extract_numbered_catalogue_lines_from_prompt(prompt_text: str) -> list[tuple[int, str]]:
    marker = "当前分段原始目录行："
    if marker not in prompt_text:
        return []
    content = prompt_text.split(marker, 1)[1]
    rows: list[tuple[int, str]] = []
    for raw_line in content.splitlines():
        match = re.match(r"\s*(\d+)\.\s+(.*)", raw_line)
        if match is None:
            continue
        rows.append((int(match.group(1)), match.group(2).strip()))
    return rows


def _split_fake_title_and_refs(raw_text: str) -> tuple[str, list[str]]:
    refs: list[str] = []
    working = raw_text.rstrip()
    while True:
        match = re.search(r"(P\d+|T\d+|大考\d+|大招\d+|\d{1,4})\s*$", working)
        if match is None:
            break
        refs.insert(0, match.group(1))
        working = working[: match.start()].rstrip()
        working = re.sub(r"[\s\u3000]*(?:→|\+|/|、|，|,|;|；)?\s*$", "", working)
    return working.strip() or raw_text, refs


def _fake_level_from_title(title: str) -> int:
    if title.startswith("专题") or re.match(r"^第.+章", title):
        return 1
    if title.startswith("考向") or title.startswith("高考新视角") or re.match(r"^第.+节", title):
        return 2
    if title.startswith(("考点", "知识点", "能力点", "易错", "答题模板", "题组", "思维", "觉醒集训", "专题素养专练")):
        return 3
    return 3


def _fake_stage1_front_scan(metadata: Mapping[str, Any]) -> dict[str, Any]:
    doc_kind = str(metadata.get("doc_kind", "")).strip().lower()
    scan_position = int(metadata.get("scan_position", 0) or 0)

    if doc_kind == "question":
        if scan_position == 1:
            return {
                "page_role": "irrelevant",
                "is_first_content_page": False,
                "printed_page_no": None,
                "short_title": "front matter",
                "reason_codes": ["front_matter"],
                "confidence": 0.98,
                "toc_entries": [],
            }
        if scan_position == 2:
            return {
                "page_role": "toc",
                "is_first_content_page": False,
                "printed_page_no": None,
                "short_title": "catalogue",
                "reason_codes": ["toc_layout"],
                "confidence": 0.98,
                "toc_entries": ["目录项A", "目录项B"],
            }
        if scan_position == 3:
            return {
                "page_role": "exercise_start",
                "is_first_content_page": True,
                "printed_page_no": 1,
                "short_title": "exercise start",
                "reason_codes": ["exercise_keywords", "page_number_visible"],
                "confidence": 0.98,
                "toc_entries": [],
            }
        return {
            "page_role": "unknown",
            "is_first_content_page": False,
            "printed_page_no": None,
            "short_title": "question page",
            "reason_codes": ["body_content"],
            "confidence": 0.6,
            "toc_entries": [],
        }

    if doc_kind == "answer":
        if scan_position == 1:
            return {
                "page_role": "irrelevant",
                "is_first_content_page": False,
                "printed_page_no": None,
                "short_title": "answer front matter",
                "reason_codes": ["front_matter"],
                "confidence": 0.98,
                "toc_entries": [],
            }
        if scan_position == 2:
            return {
                "page_role": "exercise_start",
                "is_first_content_page": True,
                "printed_page_no": 1,
                "short_title": "answer start",
                "reason_codes": ["answer_keywords", "page_number_visible"],
                "confidence": 0.98,
                "toc_entries": [],
            }
        return {
            "page_role": "unknown",
            "is_first_content_page": False,
            "printed_page_no": None,
            "short_title": "answer page",
            "reason_codes": ["body_content"],
            "confidence": 0.6,
            "toc_entries": [],
        }

    raise NotImplementedError(f"Unsupported stage1 front scan doc_kind: {doc_kind}")


def _fake_stage1_tail_scan(metadata: Mapping[str, Any]) -> dict[str, Any]:
    doc_kind = str(metadata.get("doc_kind", "")).strip().lower()
    is_last_page = bool(metadata.get("is_last_page", False))
    is_second_last_page = bool(metadata.get("is_second_last_page", False))

    if is_last_page:
        return {
            "page_role": "irrelevant_tail",
            "short_title": "tail matter",
            "reason_codes": ["tail_cover"],
            "confidence": 0.98,
        }

    if doc_kind == "question" and is_second_last_page:
        return {
            "page_role": "mixed_tail",
            "short_title": "boundary page",
            "reason_codes": ["mixed_content"],
            "confidence": 0.75,
        }

    return {
        "page_role": "normal_content",
        "short_title": "body page",
        "reason_codes": ["body_content"],
        "confidence": 0.85,
    }


def _fake_stage0_classify_unit(metadata: Mapping[str, Any]) -> dict[str, Any]:
    unit_name = str(metadata.get("unit_name", "")).strip()
    pdf_names = [str(item) for item in metadata.get("pdf_names", [])]
    text_blob = " ".join(
        [
            unit_name,
            *pdf_names,
            *[str(item) for item in metadata.get("first_page_texts", [])],
            *[str(item) for item in metadata.get("last_page_texts", [])],
            *[str(item) for item in metadata.get("probe_page_texts", [])],
            *[str(item) for item in metadata.get("body_page_texts", [])],
        ]
    ).lower()
    canonical_name = _normalize_stage0_name(unit_name or (pdf_names[0] if pdf_names else "未命名"))

    has_answer = _contains_any(text_blob, ["答案", "解析", "解答", "answer"])
    has_question = _contains_any(text_blob, ["习题", "题目", "空白卷", "试题", "真题", "question"])

    if has_answer and has_question and len(pdf_names) == 1:
        role = "question_and_answer"
        reason = "single pdf contains both question and answer signals"
    elif has_answer and not has_question:
        role = "answer"
        reason = "answer keywords detected"
    elif has_question:
        role = "question"
        reason = "question keywords detected"
    else:
        role = "question"
        reason = "defaulted to question because no strong answer signal"

    return {
        "canonical_name": canonical_name,
        "role": role,
        "confidence": 0.92,
        "reason": reason,
    }


def _fake_stage0_page_role(metadata: Mapping[str, Any]) -> dict[str, Any]:
    page_text = str(metadata.get("page_text", "")).strip().lower()
    if _contains_any(page_text, ["答案", "解析", "解答", "answer"]):
        return {"role": "answer", "reason": "answer keywords detected"}
    if _contains_any(page_text, ["习题", "题目", "空白卷", "试题", "真题", "question"]):
        return {"role": "question", "reason": "question keywords detected"}
    return {"role": "unknown", "reason": "no strong keyword"}


def _fake_stage0_pair_groups(metadata: Mapping[str, Any]) -> dict[str, Any]:
    units = [dict(item) for item in metadata.get("units", []) if isinstance(item, Mapping)]
    groups: list[dict[str, Any]] = []
    used_ids: set[str] = set()

    for unit in units:
        unit_id = str(unit.get("unit_id", ""))
        if not unit_id or unit_id in used_ids:
            continue
        role = str(unit.get("role", ""))
        aliases = _compact_aliases(unit.get("aliases", []))
        best_answer_matches: list[str] = []
        for other in units:
            other_id = str(other.get("unit_id", ""))
            if not other_id or other_id == unit_id or other_id in used_ids:
                continue
            other_role = str(other.get("role", ""))
            if role == "answer" or other_role != "answer":
                continue
            other_aliases = _compact_aliases(other.get("aliases", []))
            if _alias_sets_match(aliases, other_aliases):
                best_answer_matches.append(other_id)
        group = {
            "canonical_name": str(unit.get("canonical_name", "")).strip() or str(unit.get("original_name", "")).strip(),
            "question_unit_ids": [],
            "answer_unit_ids": [],
            "question_and_answer_unit_ids": [],
            "confidence": 0.94,
            "reason": "fake global pairing by aliases",
        }
        if role == "question":
            group["question_unit_ids"].append(unit_id)
            group["answer_unit_ids"].extend(best_answer_matches)
        elif role == "answer":
            if any(unit_id in group_payload["answer_unit_ids"] for group_payload in groups):
                used_ids.add(unit_id)
                continue
            group["answer_unit_ids"].append(unit_id)
        elif role == "question_and_answer":
            group["question_and_answer_unit_ids"].append(unit_id)
        else:
            group["question_unit_ids"].append(unit_id)
        used_ids.add(unit_id)
        used_ids.update(best_answer_matches)
        groups.append(group)

    return {"groups": groups}


def _normalize_stage0_name(name: str) -> str:
    candidate = re.sub(r"\.pdf$", "", name, flags=re.IGNORECASE)
    candidate = re.sub(r"[【\[].+?[】\]]", " ", candidate)
    for token in ["习题", "答案", "解析", "解析卷", "空白卷", "题目篇", "解析篇", "待切分"]:
        candidate = candidate.replace(token, " ")
    candidate = candidate.replace("+", " ").replace("_", " ").replace("-", " ")
    candidate = re.sub(r"\s+", " ", candidate).strip()
    return candidate or "未命名教辅"


def _contains_any(text: str, needles: list[str]) -> bool:
    return any(needle.lower() in text for needle in needles)


def _compact_aliases(raw_aliases: object) -> set[str]:
    if not isinstance(raw_aliases, list):
        return set()
    aliases = {re.sub(r"\s+", "", str(alias)) for alias in raw_aliases if str(alias).strip()}
    return aliases


def _alias_sets_match(left: set[str], right: set[str]) -> bool:
    if not left or not right:
        return False
    if left & right:
        return True
    for left_item in left:
        for right_item in right:
            shorter, longer = sorted((left_item, right_item), key=len)
            if len(shorter) >= 3 and shorter in longer:
                return True
    return False


def _fake_stage4_locate_answer_unit(metadata: Mapping[str, Any]) -> dict[str, Any]:
    window_lines = [dict(item) for item in metadata.get("window_lines", []) if isinstance(item, Mapping)]
    is_end_of_document = bool(metadata.get("is_end_of_document", False))
    candidate_starts = [index for index, item in enumerate(window_lines) if _is_answer_label_line(str(item.get("text", "")))]
    if not candidate_starts:
        return {
            "decision": "at_end" if is_end_of_document else "need_more_answer_context",
            "block_kind": "unknown",
            "candidate": None,
            "consumed_range": None,
            "reason": "no answer label found in window",
            "warnings": [],
        }

    start_idx = candidate_starts[0]
    next_idx = candidate_starts[1] if len(candidate_starts) > 1 else None
    if next_idx is None and not is_end_of_document:
        return {
            "decision": "need_more_answer_context",
            "block_kind": "unknown",
            "candidate": None,
            "consumed_range": None,
            "reason": "need another answer label to stabilize current boundary",
            "warnings": [],
        }

    end_idx = (next_idx - 1) if next_idx is not None else (len(window_lines) - 1)
    candidate_lines = window_lines[start_idx : end_idx + 1]
    raw_label_line = str(candidate_lines[0].get("text", "")).strip()
    raw_label, answer_excerpt = _split_answer_label_line(raw_label_line)
    analysis_excerpt = ""
    for item in candidate_lines[1:]:
        text = str(item.get("text", "")).strip()
        if not text or text.startswith("<!--"):
            continue
        if text.startswith("!["):
            continue
        analysis_excerpt = text.replace("【解析】", "", 1).strip()
        break
    start_line = int(candidate_lines[0].get("line_no", 1) or 1)
    end_line = int(candidate_lines[-1].get("line_no", start_line) or start_line)
    return {
        "decision": "candidate_ready",
        "block_kind": "matchable_answer_unit",
        "candidate": {
            "raw_label": raw_label,
            "answer_excerpt": answer_excerpt,
            "analysis_excerpt": analysis_excerpt,
            "source_range": {
                "start_line": start_line,
                "end_line": end_line,
            },
            "unit_confidence": 0.96,
            "boundary_confidence": 0.91 if next_idx is not None or is_end_of_document else 0.72,
        },
        "consumed_range": {
            "start_line": start_line,
            "end_line": end_line,
        },
        "reason": "fake answer locator matched nearest bold answer block",
        "warnings": [],
    }


def _fake_stage4_locate_question_start(metadata: Mapping[str, Any]) -> dict[str, Any]:
    window_lines = [dict(item) for item in metadata.get("window_lines", []) if isinstance(item, Mapping)]
    is_end_of_document = bool(metadata.get("is_end_of_document", False))
    for item in window_lines:
        text = str(item.get("text", "")).strip()
        if _is_question_start_line(text):
            line_no = int(item.get("line_no", 1) or 1)
            return {
                "decision": "found_start",
                "start_line": line_no,
                "confidence": 0.97,
                "reason": "fake prefix scanner found the first exercise-like block",
                "evidence": [text[:80]],
            }
    return {
        "decision": "use_document_start" if is_end_of_document else "need_more_question_prefix",
        "start_line": 1,
        "confidence": 0.35 if is_end_of_document else 0.0,
        "reason": "fake prefix scanner did not find an exercise-like block in the current prefix",
        "evidence": [],
    }


def _fake_stage4_match_question_window(metadata: Mapping[str, Any]) -> dict[str, Any]:
    window_lines = [dict(item) for item in metadata.get("window_lines", []) if isinstance(item, Mapping)]
    answer_label = _normalize_match_label(str(metadata.get("answer_label", "")))
    is_end_of_document = bool(metadata.get("is_end_of_document", False))
    candidates = _extract_question_candidates(window_lines)
    exact_candidates = [candidate for candidate in candidates if _normalize_match_label(candidate["raw_label"]) == answer_label]
    if len(exact_candidates) == 1:
        candidate = exact_candidates[0]
        return {
            "decision": "accept_exact",
            "matched_range": {
                "start_line": candidate["start_line"],
                "end_line": candidate["end_line"],
            },
            "candidate_kind": "exercise",
            "confidence": 0.96,
            "score_gap": 0.42,
            "reason": "fake question matcher matched question label inside current window",
            "evidence": [f"answer_label={answer_label}", f"question_label={candidate['raw_label']}"],
            "suspicion_flags": [],
        }
    if len(exact_candidates) > 1:
        return {
            "decision": "ambiguous",
            "matched_range": None,
            "candidate_kind": "unknown",
            "confidence": 0.51,
            "score_gap": 0.03,
            "reason": "multiple same-label candidates in current window",
            "evidence": [candidate["raw_label"] for candidate in exact_candidates[:2]],
            "suspicion_flags": ["duplicate_label_in_window"],
        }
    if not candidates and not is_end_of_document:
        return {
            "decision": "need_more_question_context",
            "matched_range": None,
            "candidate_kind": "unknown",
            "confidence": 0.0,
            "score_gap": 0.0,
            "reason": "no question candidate found in current window",
            "evidence": [],
            "suspicion_flags": [],
        }
    return {
        "decision": "overshot_suspected" if is_end_of_document else "no_match_yet",
        "matched_range": None,
        "candidate_kind": "unknown",
        "confidence": 0.12,
        "score_gap": 0.0,
        "reason": "answer label not found in current question window",
        "evidence": [f"answer_label={answer_label}"],
        "suspicion_flags": [],
    }


def _extract_question_candidates(window_lines: list[dict[str, Any]]) -> list[dict[str, Any]]:
    starts = [index for index, item in enumerate(window_lines) if _is_question_label_line(str(item.get("text", "")))]
    candidates: list[dict[str, Any]] = []
    for offset, start_idx in enumerate(starts):
        end_idx = (starts[offset + 1] - 1) if offset + 1 < len(starts) else (len(window_lines) - 1)
        start_line = int(window_lines[start_idx].get("line_no", 1) or 1)
        end_line = int(window_lines[end_idx].get("line_no", start_line) or start_line)
        candidates.append(
            {
                "raw_label": _extract_bold_inner_text(str(window_lines[start_idx].get("text", ""))),
                "start_line": start_line,
                "end_line": end_line,
            }
        )
    return candidates


def _is_answer_label_line(text: str) -> bool:
    inner = _extract_bold_inner_text(text)
    if not inner:
        return False
    return bool(re.search(r"(?:[A-Z]|\u221a|\u00d7)\s*$", inner))


def _is_question_label_line(text: str) -> bool:
    inner = _extract_bold_inner_text(text)
    if not inner:
        return False
    if _is_answer_label_line(text):
        return False
    normalized = _normalize_match_label(inner)
    return bool(normalized)


def _is_question_start_line(text: str) -> bool:
    inner = _extract_bold_inner_text(text)
    if not inner:
        return False
    if _is_answer_label_line(text):
        return False
    if re.match(r"^\s*\u4f8b\b", inner):
        return True
    return bool(_normalize_match_label(inner))


def _extract_bold_inner_text(text: str) -> str:
    match = re.match(r"^\s*\*\*(.+?)\*\*\s*$", str(text or ""))
    return match.group(1).strip() if match is not None else ""


def _split_answer_label_line(text: str) -> tuple[str, str]:
    inner = _extract_bold_inner_text(text)
    if not inner:
        return "", ""
    match = re.match(r"^\s*([^\s　]+)\s*[　 ]*(.*)\s*$", inner)
    if match is None:
        return inner, ""
    return match.group(1).strip(), match.group(2).strip()


def _normalize_match_label(text: str) -> str:
    inner = _extract_bold_inner_text(text) or str(text or "").strip()
    match = re.search(r"((?:\u53d8\u5f0f)\s*\d+|\d+(?:-\d+)?)", inner)
    if match is not None:
        return match.group(1).replace(" ", "").lower()
    return inner.replace("　", " ").strip().lower()
