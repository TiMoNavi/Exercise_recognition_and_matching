from __future__ import annotations

import re
from copy import deepcopy
from typing import Any, Sequence

from GPT.client import StructuredModelClient
from stage1.json_io import write_json
from stage2.models import Stage2Context, Stage2RunRecord
from stage2.phase_45_prune_duplicate_views.prompts import render_review_duplicate_views_prompt
from stage2.phase_45_prune_duplicate_views.schemas import REVIEW_DUPLICATE_VIEWS_SCHEMA
from stage2.phase_50_finalize.service import INTERNAL_ENTRY_ID_KEY, INTERNAL_SOURCE_ENTRY_IDS_KEY
from stage2.record import finish_phase, start_phase

TITLE_SIGNAL_RE = re.compile(r"(视角|趋势|索引|总览|考情|范围|觉醒)")
VIEW_CHILD_SIGNAL_RE = re.compile(r"(视角|趋势|索引|总览|专题范围|考情|觉醒)")
STRUCTURAL_WARNING_RE = re.compile(r"(跳层|降级|重复|层级|同父同名|冲突)")
NORMALIZE_TITLE_PATTERNS = [
    re.compile(r"^专题[一二三四五六七八九十百千万零两\d]+\s*"),
    re.compile(r"^考向\d+\s*"),
    re.compile(r"^考点\d+\s*"),
    re.compile(r"^题组\d+\s*"),
    re.compile(r"^思维\d+\s*"),
    re.compile(r"^高考新视角\d+[—\-–]*"),
    re.compile(r"^高考新趋势[—\-–]*"),
    re.compile(r"^[（(]T\d+[)）]\s*"),
]
MIN_CANDIDATE_NODE_COUNT = 6
MIN_CANDIDATE_LEAF_COUNT = 4
MIN_CANDIDATE_SIGNAL_COUNT = 2


def run(
    context: Stage2Context,
    record: Stage2RunRecord,
    *,
    model_client: StructuredModelClient,
    draft_payload: dict[str, Any],
) -> dict[str, Any]:
    phase_name = "phase_45_prune_duplicate_views"
    start_phase(record, phase_name, "reviewing duplicate-view catalogue branches")

    tree = draft_payload.get("tree", [])
    top_level_summaries, candidate_branches = summarize_top_level_branches(tree, draft_payload.get("warnings", []))
    review_path = context.output_dir / "question_dictionary_prune_review.json"

    if not candidate_branches:
        review_payload = {
            "status": "skipped",
            "candidate_branches": [],
            "top_level_summaries": top_level_summaries,
            "compressed_warnings": _compress_review_warnings(draft_payload.get("warnings", [])),
            "model_review": None,
            "applied_removals": [],
            "ignored_removals": [],
            "warnings": [],
        }
        write_json(review_path, review_payload)
        finish_phase(
            record,
            phase_name,
            status="skipped",
            message="no duplicate-view candidates detected",
            details={
                "candidate_count": 0,
                "review_path": str(review_path),
            },
        )
        return draft_payload

    compressed_warnings = _compress_review_warnings(draft_payload.get("warnings", []))
    prompt_text = render_review_duplicate_views_prompt(
        book_name=context.book_name,
        candidate_branches=candidate_branches,
        top_level_summaries=top_level_summaries,
        compressed_warnings=compressed_warnings,
        tree_text_with_ids=render_tree_text_with_ids(tree),
    )
    parsed = model_client.create_structured(
        task_name="stage2_review_duplicate_views",
        prompt_text=prompt_text,
        schema_name="stage2_review_duplicate_views",
        schema=REVIEW_DUPLICATE_VIEWS_SCHEMA,
        metadata={
            "book_name": context.book_name,
            "candidate_node_ids": [item["node_id"] for item in candidate_branches],
            "candidate_titles": [item["title"] for item in candidate_branches],
            "top_level_nodes": [
                {
                    "node_id": item["node_id"],
                    "title": item["title"],
                    "is_candidate": item["node_id"] in {candidate["node_id"] for candidate in candidate_branches},
                }
                for item in top_level_summaries
            ],
        },
    )
    normalized_review = _normalize_review_response(parsed)
    pruned_payload, applied_removals, ignored_removals, audit_warnings = _apply_review_result(
        draft_payload,
        normalized_review,
        candidate_branches,
    )

    review_payload = {
        "status": "completed",
        "candidate_branches": candidate_branches,
        "top_level_summaries": top_level_summaries,
        "compressed_warnings": compressed_warnings,
        "model_review": normalized_review,
        "applied_removals": applied_removals,
        "ignored_removals": ignored_removals,
        "warnings": audit_warnings,
    }
    write_json(review_path, review_payload)

    finish_phase(
        record,
        phase_name,
        status="completed",
        message="reviewed duplicate-view catalogue branches",
        details={
            "candidate_count": len(candidate_branches),
            "applied_removal_count": len(applied_removals),
            "ignored_removal_count": len(ignored_removals),
            "review_path": str(review_path),
        },
    )
    return pruned_payload


def summarize_top_level_branches(tree_value: object, warnings_value: object) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    if not isinstance(tree_value, Sequence) or isinstance(tree_value, (str, bytes)):
        return [], []
    nodes = [item for item in tree_value if isinstance(item, dict)]
    branch_stats = [_build_branch_stats(node) for node in nodes]
    dominant_ref_style = _global_dominant_ref_style(branch_stats)
    other_title_sets = {
        item["node_id"]: set().union(*(other["normalized_titles"] for other in branch_stats if other["node_id"] != item["node_id"]))
        for item in branch_stats
    }
    compressed_warnings = _compress_review_warnings(warnings_value)

    summaries: list[dict[str, Any]] = []
    candidates: list[dict[str, Any]] = []
    for branch in branch_stats:
        overlap_titles = sorted(branch["normalized_titles"] & other_title_sets.get(branch["node_id"], set()))
        overlap_examples = overlap_titles[:8]
        overlap_ratio = (
            len(overlap_titles) / len(branch["normalized_titles"])
            if branch["normalized_titles"]
            else 0.0
        )
        backlink_ref_ratio = _backlink_ref_ratio(branch.get("ref_counts", {}))
        signals: list[str] = []
        alternate_index_hints: list[str] = []
        if TITLE_SIGNAL_RE.search(branch["title"]):
            signals.append("title_family_signal")
            alternate_index_hints.append("top_level_title_looks_meta")
        if _has_meta_view_children(branch):
            signals.append("meta_view_children_signal")
            alternate_index_hints.append("children_are_meta_view_labels")
        if _has_distinct_ref_style(branch, dominant_ref_style):
            signals.append("ref_style_signal")
            alternate_index_hints.append("references_look_like_backlinks")
        if len(overlap_titles) >= 3 or overlap_ratio >= 0.2:
            signals.append("leaf_overlap_signal")
            alternate_index_hints.append("titles_overlap_with_main_catalogue")
        if _has_warning_conflict_signal(branch, compressed_warnings):
            signals.append("warning_conflict_signal")

        summary = {
            "node_id": branch["node_id"],
            "title": branch["title"],
            "node_count": branch["node_count"],
            "leaf_count": branch["leaf_count"],
            "top_level_child_titles": branch["top_level_child_titles"],
            "ref_style_distribution": branch["ref_style_distribution"],
            "backlink_ref_ratio": backlink_ref_ratio,
            "overlap_count": len(overlap_titles),
            "sample_refs": branch["sample_refs"],
            "overlap_examples": overlap_examples,
            "candidate_signals": signals,
            "likely_alternate_index_hints": alternate_index_hints,
        }
        summaries.append(summary)

        if (
            branch["node_count"] >= MIN_CANDIDATE_NODE_COUNT
            and branch["leaf_count"] >= MIN_CANDIDATE_LEAF_COUNT
            and len(signals) >= MIN_CANDIDATE_SIGNAL_COUNT
        ):
            candidates.append(summary)
    return summaries, candidates


def render_tree_text_with_ids(nodes_value: object, *, prefix: str = "") -> str:
    if not isinstance(nodes_value, Sequence) or isinstance(nodes_value, (str, bytes)):
        return ""
    node_list = [item for item in nodes_value if isinstance(item, dict)]
    lines: list[str] = []
    for index, node in enumerate(node_list):
        is_last = index == len(node_list) - 1
        branch = "`-- " if is_last else "|-- "
        node_id = str(node.get("node_id", "")).strip() or "(no-id)"
        text = str(node.get("text", "")).strip()
        refs = _render_refs(node.get("page_refs", []))
        lines.append(f"{prefix}{branch}{node_id} {text}{refs}".rstrip())
        child_prefix = prefix + ("    " if is_last else "|   ")
        child_text = render_tree_text_with_ids(node.get("children", []), prefix=child_prefix)
        if child_text:
            lines.append(child_text)
    return "\n".join(lines)


def _build_branch_stats(node: dict[str, Any]) -> dict[str, Any]:
    node_count = 0
    leaf_count = 0
    sample_refs: list[str] = []
    ref_counts: dict[str, int] = {}
    titles: list[str] = []
    top_level_child_titles: list[str] = []
    stack = [(node, 0)]
    while stack:
        current, depth = stack.pop()
        node_count += 1
        title = str(current.get("text", "")).strip()
        if title:
            titles.append(title)
            if depth == 1 and title not in top_level_child_titles and len(top_level_child_titles) < 8:
                top_level_child_titles.append(title)
        refs = current.get("page_refs", [])
        if isinstance(refs, Sequence) and not isinstance(refs, (str, bytes)):
            for ref in refs:
                text = str(ref).strip()
                if not text:
                    continue
                if len(sample_refs) < 8 and text not in sample_refs:
                    sample_refs.append(text)
                category = _categorize_ref(text)
                ref_counts[category] = ref_counts.get(category, 0) + 1
        children = [child for child in current.get("children", []) if isinstance(child, dict)]
        if not children:
            leaf_count += 1
        for child in reversed(children):
            stack.append((child, depth + 1))
    total_refs = sum(ref_counts.values())
    if total_refs:
        ref_style_distribution = {
            key: round(value / total_refs, 3)
            for key, value in sorted(ref_counts.items(), key=lambda item: (-item[1], item[0]))
        }
    else:
        ref_style_distribution = {}
    return {
        "node_id": str(node.get("node_id", "")).strip(),
        "title": str(node.get("text", "")).strip(),
        "node_count": node_count,
        "leaf_count": leaf_count,
        "sample_refs": sample_refs,
        "ref_counts": ref_counts,
        "ref_style_distribution": ref_style_distribution,
        "titles": titles,
        "normalized_titles": {_normalize_title(title) for title in titles if _normalize_title(title)},
        "top_level_child_titles": top_level_child_titles,
    }


def _global_dominant_ref_style(branch_stats: Sequence[dict[str, Any]]) -> str | None:
    counts: dict[str, int] = {}
    for branch in branch_stats:
        for key, value in branch.get("ref_counts", {}).items():
            counts[key] = counts.get(key, 0) + int(value)
    if not counts:
        return None
    return max(counts.items(), key=lambda item: item[1])[0]


def _has_distinct_ref_style(branch: dict[str, Any], dominant_ref_style: str | None) -> bool:
    if dominant_ref_style is None:
        return False
    ref_counts = branch.get("ref_counts", {})
    if not ref_counts:
        return False
    branch_style, branch_count = max(ref_counts.items(), key=lambda item: item[1])
    total_refs = sum(int(value) for value in ref_counts.values())
    if total_refs < 4:
        return False
    return (
        (branch_style != dominant_ref_style and (branch_count / total_refs) >= 0.35)
        or _backlink_ref_ratio(ref_counts) >= 0.65
    )


def _has_meta_view_children(branch: dict[str, Any]) -> bool:
    children = branch.get("top_level_child_titles", [])
    if not isinstance(children, Sequence) or isinstance(children, (str, bytes)):
        return False
    return sum(1 for child in children if VIEW_CHILD_SIGNAL_RE.search(str(child).strip())) >= 2


def _has_warning_conflict_signal(branch: dict[str, Any], warnings: Sequence[str]) -> bool:
    if not warnings:
        return False
    title = branch.get("title", "")
    family_tokens = {
        token
        for token in ["专题", "考向", "考点", "题组", "思维", "觉醒集训", "专题素养专练", "高考新视角", "高考新趋势", "考情"]
        if token in title or any(token in child for child in branch.get("top_level_child_titles", []))
    }
    if not family_tokens:
        return False
    for warning in warnings:
        text = str(warning).strip()
        if not text or STRUCTURAL_WARNING_RE.search(text) is None:
            continue
        if any(token in text for token in family_tokens):
            return True
    return False


def _categorize_ref(ref: str) -> str:
    if re.fullmatch(r"\d{1,4}", ref):
        return "numeric"
    if re.fullmatch(r"P\d+", ref, flags=re.IGNORECASE):
        return "p_prefixed"
    if re.fullmatch(r"T\d+", ref, flags=re.IGNORECASE):
        return "t_prefixed"
    if re.fullmatch(r"[（(]T\d+[)）]", ref, flags=re.IGNORECASE):
        return "paren_t_prefixed"
    if ref.startswith("大考"):
        return "exam_prefixed"
    if ref.startswith("大招"):
        return "strategy_prefixed"
    if "→" in ref:
        return "mixed_arrow"
    return "other"


def _backlink_ref_ratio(ref_counts: dict[str, int]) -> float:
    total = sum(int(value) for value in ref_counts.values())
    if total <= 0:
        return 0.0
    backlink_total = sum(
        int(ref_counts.get(key, 0))
        for key in ("p_prefixed", "t_prefixed", "paren_t_prefixed", "other")
    )
    return round(backlink_total / total, 3)


def _normalize_title(title: str) -> str:
    working = " ".join(title.split()).strip().lower()
    if not working:
        return ""
    for pattern in NORMALIZE_TITLE_PATTERNS:
        working = pattern.sub("", working)
    working = re.sub(r"\s+", " ", working).strip(" -—–")
    return working


def _compress_review_warnings(value: object) -> list[str]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        return []
    compressed: list[str] = []
    merged_count = 0
    structural_count = 0
    backfilled_count = 0
    for item in value:
        text = str(item).strip()
        if not text:
            continue
        if text.startswith("Stage1 manifest absolute paths are treated as advisory only;"):
            continue
        if text.startswith("Merged duplicate catalogue node under "):
            merged_count += 1
            continue
        if text.startswith("Adjusted jump level for '") or text.startswith("Downgraded unstable level_4 entry '"):
            structural_count += 1
            continue
        if "backfilled locally" in text or text.startswith("Missing model annotation;"):
            backfilled_count += 1
            continue
        if text not in compressed:
            compressed.append(text)
    if structural_count:
        compressed.append(f"本地层级修正 {structural_count} 次。")
    if merged_count:
        compressed.append(f"本地合并同父同名目录项 {merged_count} 次。")
    if backfilled_count:
        compressed.append(f"本地回填模型漏标目录行 {backfilled_count} 行。")
    return compressed


def _normalize_review_response(value: object) -> dict[str, Any]:
    normalized = {
        "should_prune": False,
        "removals": [],
        "warnings": [],
    }
    if not isinstance(value, dict):
        return normalized
    normalized["should_prune"] = bool(value.get("should_prune", False))
    normalized["warnings"] = _normalize_warning_list(value.get("warnings", []))
    removals = value.get("removals", [])
    if isinstance(removals, Sequence) and not isinstance(removals, (str, bytes)):
        for item in removals:
            if not isinstance(item, dict):
                continue
            node_id = str(item.get("node_id", "")).strip()
            confidence = str(item.get("confidence", "")).strip().lower()
            reason = str(item.get("reason", "")).strip()
            duplicate_with_titles = _normalize_warning_list(item.get("duplicate_with_titles", []))
            if confidence not in {"low", "medium", "high"}:
                confidence = "low"
            if not node_id:
                continue
            normalized["removals"].append(
                {
                    "node_id": node_id,
                    "confidence": confidence,
                    "reason": reason,
                    "duplicate_with_titles": duplicate_with_titles,
                }
            )
    if normalized["removals"]:
        normalized["should_prune"] = normalized["should_prune"] or any(
            item["confidence"] in {"medium", "high"} for item in normalized["removals"]
        )
    return normalized


def _apply_review_result(
    draft_payload: dict[str, Any],
    review_payload: dict[str, Any],
    candidate_branches: Sequence[dict[str, Any]],
) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]], list[str]]:
    pruned_payload = deepcopy(draft_payload)
    tree = [item for item in pruned_payload.get("tree", []) if isinstance(item, dict)]
    entries = [item for item in pruned_payload.get("entries", []) if isinstance(item, dict)]
    candidate_by_id = {item["node_id"]: item for item in candidate_branches}
    top_level_by_id = {item.get("node_id"): item for item in tree}

    applied_removals: list[dict[str, Any]] = []
    ignored_removals: list[dict[str, Any]] = []
    audit_warnings: list[str] = []
    removed_entry_ids: set[str] = set()
    removed_node_ids: set[str] = set()

    for removal in review_payload.get("removals", []):
        node_id = str(removal.get("node_id", "")).strip()
        confidence = str(removal.get("confidence", "")).strip().lower()
        reason = str(removal.get("reason", "")).strip()
        candidate = candidate_by_id.get(node_id)
        top_level_node = top_level_by_id.get(node_id)
        if candidate is None or top_level_node is None:
            message = f"Ignored prune request for non-candidate or non-top-level node: {node_id or '(missing)'}."
            ignored_removals.append(
                {
                    "node_id": node_id,
                    "confidence": confidence,
                    "reason": reason,
                    "message": message,
                }
            )
            audit_warnings.append(message)
            continue
        if not reason:
            message = f"Ignored prune request for {candidate['title']} because the model did not provide a reason."
            ignored_removals.append(
                {
                    "node_id": node_id,
                    "confidence": confidence,
                    "reason": reason,
                    "message": message,
                }
            )
            audit_warnings.append(message)
            continue
        if confidence not in {"medium", "high"}:
            ignored_removals.append(
                {
                    "node_id": node_id,
                    "confidence": confidence,
                    "reason": reason,
                    "message": f"Kept {candidate['title']} because prune confidence was {confidence or 'low'}.",
                }
            )
            continue
        if node_id in removed_node_ids:
            continue
        removed_node_ids.add(node_id)
        removed_entry_ids.update(_collect_source_entry_ids(top_level_node))
        applied_removals.append(
            {
                "node_id": node_id,
                "title": candidate["title"],
                "confidence": confidence,
                "reason": reason,
                "duplicate_with_titles": removal.get("duplicate_with_titles", []),
            }
        )

    if removed_node_ids:
        pruned_payload["tree"] = [item for item in tree if item.get("node_id") not in removed_node_ids]
        pruned_payload["entries"] = [
            item for item in entries if str(item.get(INTERNAL_ENTRY_ID_KEY, "")).strip() not in removed_entry_ids
        ]
        removed_titles = [item["title"] for item in applied_removals]
        pruned_payload["warnings"] = _filter_warnings_after_prune(pruned_payload.get("warnings", []), removed_titles)
        note = f"已移除重复视角目录：{'、'.join(removed_titles)}。"
        pruned_payload["warnings"] = _merge_unique(pruned_payload.get("warnings", []), [note])
    else:
        pruned_payload["tree"] = tree
        pruned_payload["entries"] = entries

    return pruned_payload, applied_removals, ignored_removals, audit_warnings


def _collect_source_entry_ids(node: dict[str, Any]) -> set[str]:
    collected: set[str] = set()
    stack = [node]
    while stack:
        current = stack.pop()
        source_entry_ids = current.get(INTERNAL_SOURCE_ENTRY_IDS_KEY, [])
        if isinstance(source_entry_ids, Sequence) and not isinstance(source_entry_ids, (str, bytes)):
            for entry_id in source_entry_ids:
                text = str(entry_id).strip()
                if text:
                    collected.add(text)
        for child in current.get("children", []):
            if isinstance(child, dict):
                stack.append(child)
    return collected


def _render_refs(value: object) -> str:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        return ""
    refs = [str(item).strip() for item in value if str(item).strip()]
    if not refs:
        return ""
    return f" [{' | '.join(refs)}]"


def _filter_warnings_after_prune(warnings_value: object, removed_titles: Sequence[str]) -> list[str]:
    if not isinstance(warnings_value, Sequence) or isinstance(warnings_value, (str, bytes)):
        return []
    removed_markers = [str(title).strip() for title in removed_titles if str(title).strip()]
    filtered: list[str] = []
    for item in warnings_value:
        text = str(item).strip()
        if not text:
            continue
        if any(marker in text for marker in removed_markers):
            continue
        if text not in filtered:
            filtered.append(text)
    return filtered


def _normalize_warning_list(value: object) -> list[str]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        return []
    warnings: list[str] = []
    for item in value:
        text = str(item).strip()
        if text and text not in warnings:
            warnings.append(text)
    return warnings


def _merge_unique(left_value: object, right_value: object) -> list[str]:
    merged: list[str] = []
    for value in (left_value, right_value):
        if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
            continue
        for item in value:
            text = str(item).strip()
            if text and text not in merged:
                merged.append(text)
    return merged
