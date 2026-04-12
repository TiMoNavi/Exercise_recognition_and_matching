from __future__ import annotations

import json
import re
import time
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from GPT.client.responses_client import StructuredModelClient
from stage1.json_io import to_jsonable
from stage3.models import FigureAsset, PendingPlacementJob, PlacementDecision
from stage3.performance.profiler import ProfilingModelClient, consume_last_call_metrics
from stage3.spanize.service import MarkdownSpan as MarkdownBlock
from stage3.spanize.service import split_markdown_spans

from .prompts import render_prompt
from .schemas import FIGURE_PLACEMENT_REVIEW_SCHEMA

PLACEMENT_REVIEW_REASONING_EFFORT = "high"
PLACEMENT_REVIEW_TIMEOUT_SECONDS = 320.0
NEARBY_WINDOW_LENGTHS = (16, 12, 8)
MAX_NEARBY_CANDIDATES = 3


@dataclass(slots=True)
class NearbyCandidate:
    block_index: int
    match_length: int
    matched_excerpt: str
    block_summary: str


@dataclass(slots=True)
class PlacementReviewResult:
    job: PendingPlacementJob
    decisions: dict[str, PlacementDecision]
    log_row: dict[str, Any] = field(default_factory=dict)
    used_llm: bool = False
    used_fallback: bool = False


class PlacementReviewCoordinator:
    def __init__(
        self,
        *,
        doc_kind: str,
        model_client_factory: Callable[[], StructuredModelClient],
        model_request_output_path: Path,
    ) -> None:
        self.doc_kind = doc_kind
        self.model_client_factory = model_client_factory
        self.model_request_output_path = model_request_output_path
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix=f"stage3-placement-{doc_kind}")
        self._futures: dict[tuple[str, str, str], tuple[PendingPlacementJob, Future[PlacementReviewResult]]] = {}

    def submit(
        self,
        *,
        job: PendingPlacementJob,
        page_path: Path,
        markdown: str,
        figures: Sequence[FigureAsset],
        output_dir: Path,
    ) -> None:
        key = _job_key(job)
        if key in self._futures:
            return
        future = self.executor.submit(
            review_page_placements,
            job=job,
            page_path=page_path,
            markdown=markdown,
            figures=list(figures),
            output_dir=output_dir,
            model_client_factory=self.model_client_factory,
            model_request_output_path=self.model_request_output_path,
        )
        self._futures[key] = (job, future)

    def collect_completed(self) -> list[PlacementReviewResult]:
        completed: list[PlacementReviewResult] = []
        for key, (_, future) in list(self._futures.items()):
            if not future.done():
                continue
            completed.append(future.result())
            self._futures.pop(key, None)
        return completed

    def drain(self) -> list[PlacementReviewResult]:
        completed: list[PlacementReviewResult] = []
        for key, (_, future) in list(self._futures.items()):
            completed.append(future.result())
            self._futures.pop(key, None)
        return completed

    def close(self) -> None:
        self.executor.shutdown(wait=True, cancel_futures=False)


def split_markdown_blocks(markdown: str) -> list[MarkdownBlock]:
    return split_markdown_spans(markdown)


def build_local_placement_decisions(
    *,
    page_name: str,
    page_no: int,
    outline_id: str | None,
    figures: Sequence[FigureAsset],
    markdown: str,
) -> dict[str, PlacementDecision]:
    blocks = split_markdown_blocks(markdown)
    decisions: dict[str, PlacementDecision] = {}
    last_block_index = -1
    for figure in figures:
        nearby_text = str((figure.anchor_payload or {}).get("nearby_text", "")).strip()
        if figure.asset_kind != "cropped_from_page" or not figure.relative_path:
            decisions[figure.figure_id] = PlacementDecision(
                figure_id=figure.figure_id,
                page_name=page_name,
                page_no=page_no,
                outline_id=outline_id,
                target_block_index=None,
                placement_mode="placeholder_note",
                confidence=0.0,
                reason=figure.fallback_reason or "crop_placeholder",
                matched_excerpt="",
            )
            continue

        candidates = build_nearby_candidates(nearby_text, blocks)
        chosen = _choose_ordered_candidate(candidates, last_block_index)
        if chosen is None:
            decisions[figure.figure_id] = PlacementDecision(
                figure_id=figure.figure_id,
                page_name=page_name,
                page_no=page_no,
                outline_id=outline_id,
                target_block_index=None,
                placement_mode="append_after_chunk",
                confidence=0.0,
                reason="nearby_text_no_match",
                matched_excerpt="",
            )
            continue

        last_block_index = max(last_block_index, chosen.block_index)
        nearby_normalized = _normalize_for_match(nearby_text)
        confidence = 0.0
        if nearby_normalized:
            confidence = min(1.0, chosen.match_length / max(len(nearby_normalized), 1))
        decisions[figure.figure_id] = PlacementDecision(
            figure_id=figure.figure_id,
            page_name=page_name,
            page_no=page_no,
            outline_id=outline_id,
            target_block_index=chosen.block_index,
            placement_mode="nearby_fallback",
            confidence=confidence,
            reason="matched nearby_text locally",
            matched_excerpt=chosen.matched_excerpt or chosen.block_summary,
        )
    return decisions


def build_nearby_candidates(nearby_text: str, blocks: Sequence[MarkdownBlock]) -> list[NearbyCandidate]:
    normalized_nearby = _normalize_for_match(nearby_text)
    if not normalized_nearby:
        return []
    candidates: list[NearbyCandidate] = []
    for block in blocks:
        match_length, matched_excerpt = _score_nearby_against_block(normalized_nearby, block.normalized_text)
        if match_length <= 0:
            continue
        candidates.append(
            NearbyCandidate(
                block_index=block.block_index,
                match_length=match_length,
                matched_excerpt=matched_excerpt,
                block_summary=block.summary,
            )
        )
    candidates.sort(key=lambda item: (-item.match_length, item.block_index))
    return candidates[:MAX_NEARBY_CANDIDATES]


def review_page_placements(
    *,
    job: PendingPlacementJob,
    page_path: Path,
    markdown: str,
    figures: Sequence[FigureAsset],
    output_dir: Path,
    model_client_factory: Callable[[], StructuredModelClient],
    model_request_output_path: Path,
) -> PlacementReviewResult:
    started = time.perf_counter()
    blocks = split_markdown_blocks(markdown)
    fallback_decisions = build_local_placement_decisions(
        page_name=job.page_name,
        page_no=job.page_no,
        outline_id=job.outline_id,
        figures=figures,
        markdown=markdown,
    )
    cropped_figures = [figure for figure in figures if figure.asset_kind == "cropped_from_page" and figure.relative_path]
    if not blocks or not cropped_figures:
        return PlacementReviewResult(
            job=job,
            decisions=fallback_decisions,
            log_row=_build_log_row(
                job=job,
                status="fallback_only",
                error="",
                blocks=blocks,
                cropped_figures=cropped_figures,
                used_llm=False,
                used_fallback=True,
                total_seconds=time.perf_counter() - started,
                model_metrics={},
            ),
            used_llm=False,
            used_fallback=True,
        )

    candidate_lookup = {
        figure.figure_id: build_nearby_candidates(str((figure.anchor_payload or {}).get("nearby_text", "")).strip(), blocks)
        for figure in cropped_figures
    }
    block_payloads = [
        {
            "block_index": block.block_index,
            "summary": block.summary,
            "text": block.text,
        }
        for block in blocks
    ]
    image_paths = [page_path]
    figure_payloads: list[dict[str, object]] = []
    for offset, figure in enumerate(cropped_figures, start=2):
        image_paths.append(output_dir / figure.relative_path)
        figure_payloads.append(
            {
                "figure_id": figure.figure_id,
                "attached_image_index": offset,
                "label": figure.label,
                "position_hint": figure.position_hint,
                "nearby_text": str((figure.anchor_payload or {}).get("nearby_text", "")).strip(),
                "candidate_blocks": [
                    {
                        "block_index": item.block_index,
                        "match_length": item.match_length,
                        "matched_excerpt": item.matched_excerpt,
                        "block_summary": item.block_summary,
                    }
                    for item in candidate_lookup.get(figure.figure_id, [])
                ],
            }
        )

    prompt_text = render_prompt(
        doc_kind=job.doc_kind,
        page_name=job.page_name,
        page_no=job.page_no,
        page_image_label=page_path.name,
        block_payloads=block_payloads,
        figure_payloads=figure_payloads,
    )
    metadata = {
        "page_name": job.page_name,
        "page_no": job.page_no,
        "doc_kind": job.doc_kind,
        "task": "placement_review",
    }
    profiling_client = ProfilingModelClient(model_client_factory(), output_path=model_request_output_path)
    try:
        parsed = profiling_client.create_structured(
            task_name="stage3_review_figure_placement",
            prompt_text=prompt_text,
            schema_name="stage3_review_figure_placement",
            schema=FIGURE_PLACEMENT_REVIEW_SCHEMA,
            image_paths=image_paths,
            metadata=metadata,
            reasoning_effort=PLACEMENT_REVIEW_REASONING_EFFORT,
        )
        model_metrics = consume_last_call_metrics(profiling_client)
    except Exception as exc:
        model_metrics = consume_last_call_metrics(profiling_client)
        profiling_client.close()
        return PlacementReviewResult(
            job=job,
            decisions=fallback_decisions,
            log_row=_build_log_row(
                job=job,
                status="fallback_due_to_error",
                error=str(exc),
                blocks=blocks,
                cropped_figures=cropped_figures,
                used_llm=False,
                used_fallback=True,
                total_seconds=time.perf_counter() - started,
                model_metrics=model_metrics,
            ),
            used_llm=False,
            used_fallback=True,
        )
    finally:
        try:
            profiling_client.close()
        except Exception:
            pass

    decisions = dict(fallback_decisions)
    try:
        validated = _validate_llm_placements(
            placements=parsed.get("placements", []),
            job=job,
            blocks=blocks,
            figures=cropped_figures,
        )
        decisions.update(validated)
        status = "completed"
        used_fallback = False
    except Exception as exc:
        status = "fallback_due_to_invalid_output"
        used_fallback = True
        decisions = fallback_decisions
        return PlacementReviewResult(
            job=job,
            decisions=decisions,
            log_row=_build_log_row(
                job=job,
                status=status,
                error=str(exc),
                blocks=blocks,
                cropped_figures=cropped_figures,
                used_llm=False,
                used_fallback=True,
                total_seconds=time.perf_counter() - started,
                model_metrics=model_metrics,
            ),
            used_llm=False,
            used_fallback=True,
        )

    return PlacementReviewResult(
        job=job,
        decisions=decisions,
        log_row=_build_log_row(
            job=job,
            status=status,
            error="",
            blocks=blocks,
            cropped_figures=cropped_figures,
            used_llm=True,
            used_fallback=used_fallback,
            total_seconds=time.perf_counter() - started,
            model_metrics=model_metrics,
        ),
        used_llm=True,
        used_fallback=used_fallback,
    )


def _build_log_row(
    *,
    job: PendingPlacementJob,
    status: str,
    error: str,
    blocks: Sequence[MarkdownBlock],
    cropped_figures: Sequence[FigureAsset],
    used_llm: bool,
    used_fallback: bool,
    total_seconds: float,
    model_metrics: Mapping[str, Any],
) -> dict[str, Any]:
    return {
        "phase_name": f"placement_review_{job.doc_kind}",
        "doc_kind": job.doc_kind,
        "status": status,
        "error": error,
        "page_name": job.page_name,
        "page_no": job.page_no,
        "outline_id": job.outline_id,
        "block_count": len(blocks),
        "figure_count": len(cropped_figures),
        "used_llm": used_llm,
        "used_fallback": used_fallback,
        "total_seconds": total_seconds,
        "model_request": dict(model_metrics or {}),
    }


def _validate_llm_placements(
    *,
    placements: object,
    job: PendingPlacementJob,
    blocks: Sequence[MarkdownBlock],
    figures: Sequence[FigureAsset],
) -> dict[str, PlacementDecision]:
    if not isinstance(placements, Sequence) or isinstance(placements, (str, bytes)):
        raise ValueError("placements must be a list")
    figure_lookup = {figure.figure_id: figure for figure in figures}
    validated: dict[str, PlacementDecision] = {}
    for item in placements:
        if not isinstance(item, dict):
            raise ValueError("placement row must be an object")
        figure_id = str(item.get("figure_id", "")).strip()
        if figure_id not in figure_lookup:
            raise ValueError(f"unknown figure_id: {figure_id}")
        placement_mode = str(item.get("placement_mode", "")).strip()
        if placement_mode not in {"llm_verified", "append_after_chunk"}:
            raise ValueError(f"invalid placement_mode: {placement_mode}")
        raw_target_block_index = item.get("target_block_index")
        if placement_mode == "llm_verified":
            if raw_target_block_index is None:
                raise ValueError(f"llm_verified requires target_block_index for {figure_id}")
            try:
                target_block_index = int(raw_target_block_index)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"invalid target_block_index for {figure_id}") from exc
            if target_block_index < 0 or target_block_index >= len(blocks):
                raise ValueError(f"target_block_index out of range for {figure_id}")
        else:
            target_block_index = None
        validated[figure_id] = PlacementDecision(
            figure_id=figure_id,
            page_name=job.page_name,
            page_no=job.page_no,
            outline_id=job.outline_id,
            target_block_index=target_block_index,
            placement_mode=placement_mode,
            confidence=item.get("confidence", 0.0),
            reason=str(item.get("reason", "")).strip(),
            matched_excerpt=str(item.get("matched_excerpt", "")).strip(),
        )
    missing = sorted(set(figure_lookup) - set(validated))
    if missing:
        raise ValueError(f"missing placement rows: {missing}")
    return validated


def _normalize_for_match(text: str) -> str:
    cleaned = re.sub(r"[`*_>#~\-\[\]{}()!]", "", str(text or ""))
    kept: list[str] = []
    for char in cleaned:
        if char.isspace():
            continue
        if char.isalnum():
            kept.append(char.lower())
            continue
        codepoint = ord(char)
        if 0x4E00 <= codepoint <= 0x9FFF:
            kept.append(char)
    return "".join(kept)


def _score_nearby_against_block(nearby_text: str, block_text: str) -> tuple[int, str]:
    if not nearby_text or not block_text:
        return 0, ""
    if nearby_text in block_text:
        return len(nearby_text), nearby_text[:32]
    for window_length in NEARBY_WINDOW_LENGTHS:
        if len(nearby_text) < window_length:
            continue
        seen: set[str] = set()
        for start in range(0, len(nearby_text) - window_length + 1):
            excerpt = nearby_text[start : start + window_length]
            if excerpt in seen:
                continue
            seen.add(excerpt)
            if excerpt in block_text:
                return window_length, excerpt
    return 0, ""


def _choose_ordered_candidate(
    candidates: Sequence[NearbyCandidate],
    last_block_index: int,
) -> NearbyCandidate | None:
    if not candidates:
        return None
    for candidate in candidates:
        if candidate.block_index >= last_block_index:
            return candidate
    return candidates[0]


def _job_key(job: PendingPlacementJob) -> tuple[str, str, str]:
    return (job.doc_kind, job.page_name, job.outline_id or "")


def append_jsonl_row(path: Path, row: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(to_jsonable(row), ensure_ascii=False))
        handle.write("\n")
