from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Callable

import pytest
from PIL import Image, ImageDraw

CODE_ROOT = Path(__file__).resolve().parents[1] / "code"
if str(CODE_ROOT) not in sys.path:
    sys.path.insert(0, str(CODE_ROOT))

from GPT.client import FakeResponsesClient
from GPT.client.responses_client import ResponsesAPIError
from stage1.json_io import read_json, write_json
from stage2.page_naming import catalogue_page_sort_key, parse_catalogue_page_number
from stage2.phase_10_extract_catalogue_pages import service as phase_10_service
from stage2.phase_40_review_tree.service import split_merged_markdown_into_chunks
from stage2.service import process_book_root


def _make_png(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    image = Image.new("RGB", (800, 1200), color="white")
    draw = ImageDraw.Draw(image)
    draw.text((48, 48), text, fill="black")
    image.save(path)


def _prepare_book_root(
    book_root: Path,
    *,
    page_names: list[str],
    catalogue_page_count: int,
    manifest_workspace_root: Path | None = None,
) -> Path:
    book_name = book_root.name
    catalogue_dir = book_root / "00_cut_raw_image" / f"{book_name}_目录"
    manifest_root = book_root / "01_manifest"
    manifest_root.mkdir(parents=True, exist_ok=True)
    for page_name in page_names:
        _make_png(catalogue_dir / page_name, page_name)

    declared_workspace_root = (manifest_workspace_root or book_root).resolve()
    declared_catalogue_dir = declared_workspace_root / "00_cut_raw_image" / f"{book_name}_目录"
    write_json(
        catalogue_dir / "catalogue_manifest.json",
        {
            "catalogue_dir": str(declared_catalogue_dir),
            "catalogue_page_count": catalogue_page_count,
            "move_pages": True,
            "operations": [],
        },
    )
    write_json(
        manifest_root / "stage1_manifest.json",
        {
            "book_name": book_name,
            "workspace_root": str(declared_workspace_root),
            "status": "completed",
            "docs": [
                {
                    "doc_kind": "question",
                    "catalogue_split_path": str(declared_catalogue_dir / "catalogue_manifest.json"),
                    "catalogue_page_count": catalogue_page_count,
                }
            ],
        },
    )
    return catalogue_dir


class StructuredStage2Client(FakeResponsesClient):
    def __init__(
        self,
        *,
        extract_markdown: dict[str, str] | None = None,
        rules_payload: dict[str, Any] | None = None,
        entry_payloads: dict[tuple[str, int], dict[str, Any]] | None = None,
        prune_review_payload: dict[str, Any] | None = None,
        prune_review_resolver: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
    ) -> None:
        self.extract_markdown = dict(extract_markdown or {})
        self.rules_payload = dict(rules_payload or {})
        self.entry_payloads = dict(entry_payloads or {})
        self.prune_review_payload = dict(prune_review_payload or {})
        self.prune_review_resolver = prune_review_resolver

    def create_structured(self, **kwargs):  # type: ignore[override]
        task_name = kwargs["task_name"]
        metadata = kwargs.get("metadata", {}) or {}
        if task_name == "stage2_extract_catalogue_page":
            page_name = str(metadata.get("page_name", ""))
            return {
                "markdown": self.extract_markdown.get(page_name, f"- extracted {page_name}"),
                "warnings": [],
            }
        if task_name == "stage2_detect_level_patterns":
            return self.rules_payload
        if task_name == "stage2_label_catalogue_entries":
            source_page = str(metadata.get("source_page", ""))
            chunk_index = int(metadata.get("chunk_index", 1) or 1)
            return self.entry_payloads[(source_page, chunk_index)]
        if task_name == "stage2_review_duplicate_views":
            if self.prune_review_resolver is not None:
                return self.prune_review_resolver(dict(metadata))
            if self.prune_review_payload:
                return dict(self.prune_review_payload)
            return {
                "should_prune": False,
                "removals": [],
                "warnings": [],
            }
        return super().create_structured(**kwargs)


def test_catalogue_page_sort_key_orders_prefixed_negative_to_zero() -> None:
    names = [
        "习题_page_0000.png",
        "习题_page_-0001.png",
        "习题_page_-0003.png",
        "习题_page_-0002.png",
    ]

    assert sorted(names, key=catalogue_page_sort_key) == [
        "习题_page_-0003.png",
        "习题_page_-0002.png",
        "习题_page_-0001.png",
        "习题_page_0000.png",
    ]
    assert parse_catalogue_page_number("习题_page_-0003.png") == -3


def test_split_merged_markdown_into_chunks_preserves_source_page_and_order() -> None:
    merged_text = "<!-- source: 习题_page_0000.png -->\n" + "\n".join(f"目录行 {index:03d}" for index in range(1, 83))
    chunks = split_merged_markdown_into_chunks(merged_text)

    assert len(chunks) == 2
    assert chunks[0].source_page == "习题_page_0000.png"
    assert len(chunks[0].lines) == 80
    assert chunks[0].lines[0].order_in_source == 1
    assert chunks[1].lines[0].order_in_source == 81
    assert chunks[1].lines[1].raw_text == "目录行 082"


def test_stage2_uses_current_book_root_when_stage1_manifest_paths_are_stale(tmp_path: Path) -> None:
    book_root = tmp_path / "workspace" / "SampleBook"
    stale_root = tmp_path / "workspace_for_test" / "SampleBook"
    output_root = tmp_path / "output" / "SampleBook"
    _prepare_book_root(
        book_root,
        page_names=["习题_page_-0001.png", "习题_page_0000.png"],
        catalogue_page_count=2,
        manifest_workspace_root=stale_root,
    )

    client = StructuredStage2Client(
        extract_markdown={
            "习题_page_-0001.png": "专题一 细胞的结构\n考向1 组成细胞的元素与化合物 001",
            "习题_page_0000.png": "专题二 细胞的代谢\n考向1 物质的输入和输出 P066",
        },
        rules_payload=_rules_payload(),
        entry_payloads={
            ("习题_page_-0001.png", 1): {
                "entries": [
                    _entry("习题_page_-0001.png", 1, "专题一 细胞的结构", "专题一 细胞的结构", 1, []),
                    _entry("习题_page_-0001.png", 2, "考向1 组成细胞的元素与化合物 001", "考向1 组成细胞的元素与化合物", 2, ["001"]),
                ],
                "warnings": [],
            },
            ("习题_page_0000.png", 1): {
                "entries": [
                    _entry("习题_page_0000.png", 1, "专题二 细胞的代谢", "专题二 细胞的代谢", 1, []),
                    _entry("习题_page_0000.png", 2, "考向1 物质的输入和输出 P066", "考向1 物质的输入和输出", 2, ["P066"]),
                ],
                "warnings": [],
            },
        },
    )

    summary = process_book_root(
        book_root,
        output_book_root=output_root,
        resume=False,
        model_client_factory=lambda: client,
    )

    final_payload = read_json(output_root / "02_dictionary" / "question_dictionary.json")
    assert summary["output_dir"] == str(output_root / "02_dictionary")
    assert final_payload["source_markdown"] == str(output_root / "02_dictionary" / "raw_dictionary_md" / "merged_raw_dictionary.md")
    assert (output_root / "02_dictionary" / "raw_dictionary_md" / "习题_page_-0001.md").exists()
    assert (output_root / "02_dictionary" / "raw_dictionary_md" / "习题_page_0000.md").exists()


def test_stage2_emits_single_level_directory_when_no_real_catalogue_exists(tmp_path: Path) -> None:
    book_root = tmp_path / "workspace" / "NoCatalogue"
    output_root = tmp_path / "output" / "NoCatalogue"
    _prepare_book_root(
        book_root,
        page_names=["习题_page_0001.png"],
        catalogue_page_count=0,
    )

    summary = process_book_root(
        book_root,
        output_book_root=output_root,
        resume=False,
        model_client_factory=lambda: FakeResponsesClient(),
    )

    final_payload = read_json(output_root / "02_dictionary" / "question_dictionary.json")
    assert summary["status"] == "completed_with_warning"
    assert final_payload["tree"][0]["text"] == "NoCatalogue"
    assert final_payload["tree"][0]["children"] == []
    assert final_payload["warnings"]


def test_stage2_builds_tree_markdown_and_preserves_refs_with_local_finalize(tmp_path: Path) -> None:
    book_root = tmp_path / "workspace" / "BiologyBook"
    output_root = tmp_path / "output" / "BiologyBook"
    _prepare_book_root(
        book_root,
        page_names=["习题_page_-0003.png", "习题_page_-0002.png", "习题_page_-0001.png", "习题_page_0000.png"],
        catalogue_page_count=4,
    )

    client = StructuredStage2Client(
        extract_markdown={
            "习题_page_-0003.png": "\n".join(
                [
                    "专题一 细胞的结构",
                    "考向1 组成细胞的元素与化合物 001",
                    "考点1 细胞中的元素和无机物 001",
                    "平抛位移的求解思路 002",
                ]
            ),
            "习题_page_-0002.png": "\n".join(
                [
                    "专题一 细胞的结构 002",
                    "考向2 细胞及其多样性和统一性 002",
                    "考点2 细胞中的糖类和脂质 002",
                ]
            ),
            "习题_page_-0001.png": "\n".join(
                [
                    "专题二 细胞的代谢 P066",
                    "考向1 物质的输入和输出 090 + 大考17",
                    "考点1 渗透作用原理和应用 090",
                ]
            ),
            "习题_page_0000.png": "\n".join(
                [
                    "高考新视角1——注重创新 P110",
                    "模型创新思路 T7",
                ]
            ),
        },
        rules_payload=_rules_payload(),
        entry_payloads={
            ("习题_page_-0003.png", 1): {
                "entries": [
                    _entry("习题_page_-0003.png", 1, "专题一 细胞的结构", "专题一 细胞的结构", 1, []),
                    _entry("习题_page_-0003.png", 2, "考向1 组成细胞的元素与化合物 001", "考向1 组成细胞的元素与化合物", 2, ["001"]),
                    _entry("习题_page_-0003.png", 3, "考点1 细胞中的元素和无机物 001", "考点1 细胞中的元素和无机物", 3, ["001"]),
                    _entry("习题_page_-0003.png", 4, "平抛位移的求解思路 002", "平抛位移的求解思路", 4, ["002"]),
                ],
                "warnings": [],
            },
            ("习题_page_-0002.png", 1): {
                "entries": [
                    _entry("习题_page_-0002.png", 1, "专题一 细胞的结构 002", "专题一 细胞的结构", 1, ["002"]),
                    _entry("习题_page_-0002.png", 2, "考向2 细胞及其多样性和统一性 002", "考向2 细胞及其多样性和统一性", 2, ["002"]),
                    _entry("习题_page_-0002.png", 3, "考点2 细胞中的糖类和脂质 002", "考点2 细胞中的糖类和脂质", 3, ["002"]),
                ],
                "warnings": [],
            },
            ("习题_page_-0001.png", 1): {
                "entries": [
                    _entry("习题_page_-0001.png", 1, "专题二 细胞的代谢 P066", "专题二 细胞的代谢", 1, ["P066"]),
                    _entry("习题_page_-0001.png", 2, "考向1 物质的输入和输出 090 + 大考17", "考向1 物质的输入和输出", 2, ["090", "大考17"]),
                    _entry("习题_page_-0001.png", 3, "考点1 渗透作用原理和应用 090", "考点1 渗透作用原理和应用", 3, ["090"]),
                ],
                "warnings": [],
            },
            ("习题_page_0000.png", 1): {
                "entries": [
                    _entry("习题_page_0000.png", 1, "高考新视角1——注重创新 P110", "高考新视角1——注重创新", 2, ["P110"]),
                    _entry("习题_page_0000.png", 2, "模型创新思路 T7", "模型创新思路", 4, ["T7"]),
                ],
                "warnings": [],
            },
        },
    )

    summary = process_book_root(
        book_root,
        output_book_root=output_root,
        resume=False,
        model_client_factory=lambda: client,
    )

    final_payload = read_json(output_root / "02_dictionary" / "question_dictionary.json")
    prune_review = read_json(output_root / "02_dictionary" / "question_dictionary_prune_review.json")
    record_payload = read_json(output_root / "02_dictionary" / "stage2_record.json")
    assert summary["status"] == "completed_with_warning"
    assert [item["level_name"] for item in final_payload["level_patterns"]] == [
        "level_1",
        "level_2",
        "level_3",
        "level_4",
    ]

    entry_by_raw = {item["raw_text"]: item for item in final_payload["entries"]}
    assert entry_by_raw["专题二 细胞的代谢 P066"]["page_refs"] == ["P066"]
    assert entry_by_raw["考向1 物质的输入和输出 090 + 大考17"]["page_refs"] == ["090", "大考17"]
    assert entry_by_raw["模型创新思路 T7"]["level_name"] == "level_3"

    topic1 = _find_node(final_payload["tree"], "专题一 细胞的结构")
    topic2 = _find_node(final_payload["tree"], "专题二 细胞的代谢")
    assert topic1["page_refs"] == ["002"]
    assert topic2["page_refs"] == ["P066"]
    assert "同父同名目录项" in "\n".join(final_payload["warnings"])

    question_md = (output_root / "02_dictionary" / "BiologyBook_习题_question_dictionary.md").read_text(encoding="utf-8")
    skeleton_md = (output_root / "02_dictionary" / "BiologyBook_习题_目录文档骨架.md").read_text(encoding="utf-8")
    assert "## 摘要" in question_md
    assert "## 树形图" in question_md
    assert "## 层级模式" in question_md
    assert "[P066]" in question_md
    assert "[090 | 大考17]" in question_md
    assert "## 专题一 细胞的结构" in skeleton_md
    assert "> refs: P066" in skeleton_md
    assert prune_review["status"] == "skipped"
    assert prune_review["candidate_branches"] == []
    assert record_payload["phase_results"]["phase_45_prune_duplicate_views"]["status"] == "skipped"


def test_stage2_keeps_duplicate_view_candidate_when_phase_45_votes_keep(tmp_path: Path) -> None:
    book_root = tmp_path / "workspace" / "DuplicateKeepBook"
    output_root = tmp_path / "output" / "DuplicateKeepBook"
    _prepare_book_root(
        book_root,
        page_names=["习题_page_-0001.png", "习题_page_0000.png"],
        catalogue_page_count=2,
    )
    extract_markdown, entry_payloads = _duplicate_view_fixture()
    client = StructuredStage2Client(
        extract_markdown=extract_markdown,
        rules_payload=_rules_payload(),
        entry_payloads=entry_payloads,
        prune_review_payload={
            "should_prune": False,
            "removals": [],
            "warnings": [],
        },
    )

    process_book_root(
        book_root,
        output_book_root=output_root,
        resume=False,
        model_client_factory=lambda: client,
    )

    final_payload = read_json(output_root / "02_dictionary" / "question_dictionary.json")
    review_payload = read_json(output_root / "02_dictionary" / "question_dictionary_prune_review.json")
    record_payload = read_json(output_root / "02_dictionary" / "stage2_record.json")

    assert _find_node(final_payload["tree"], "考情觉醒")
    assert review_payload["candidate_branches"]
    assert review_payload["candidate_branches"][0]["title"] == "考情觉醒"
    assert review_payload["applied_removals"] == []
    assert record_payload["phase_results"]["phase_45_prune_duplicate_views"]["status"] == "completed"


def test_stage2_prunes_duplicate_view_candidate_when_phase_45_returns_medium_confidence(tmp_path: Path) -> None:
    book_root = tmp_path / "workspace" / "DuplicatePruneBook"
    output_root = tmp_path / "output" / "DuplicatePruneBook"
    _prepare_book_root(
        book_root,
        page_names=["习题_page_-0001.png", "习题_page_0000.png"],
        catalogue_page_count=2,
    )
    extract_markdown, entry_payloads = _duplicate_view_fixture()
    client = StructuredStage2Client(
        extract_markdown=extract_markdown,
        rules_payload=_rules_payload(),
        entry_payloads=entry_payloads,
        prune_review_resolver=_prune_first_candidate,
    )

    process_book_root(
        book_root,
        output_book_root=output_root,
        resume=False,
        model_client_factory=lambda: client,
    )

    final_payload = read_json(output_root / "02_dictionary" / "question_dictionary.json")
    review_payload = read_json(output_root / "02_dictionary" / "question_dictionary_prune_review.json")

    assert not _find_node(final_payload["tree"], "考情觉醒")
    assert "考情觉醒" not in [item["title"] for item in final_payload["entries"]]
    assert "已移除重复视角目录：考情觉醒。" in final_payload["warnings"]
    assert "duplicate main catalogue" not in "\n".join(final_payload["warnings"])
    assert review_payload["applied_removals"][0]["title"] == "考情觉醒"
    assert review_payload["ignored_removals"] == []


def test_stage2_ignores_invalid_phase_45_removal_requests(tmp_path: Path) -> None:
    book_root = tmp_path / "workspace" / "DuplicateInvalidBook"
    output_root = tmp_path / "output" / "DuplicateInvalidBook"
    _prepare_book_root(
        book_root,
        page_names=["习题_page_-0001.png", "习题_page_0000.png"],
        catalogue_page_count=2,
    )
    extract_markdown, entry_payloads = _duplicate_view_fixture()
    client = StructuredStage2Client(
        extract_markdown=extract_markdown,
        rules_payload=_rules_payload(),
        entry_payloads=entry_payloads,
        prune_review_resolver=_prune_non_candidate_top_level,
    )

    process_book_root(
        book_root,
        output_book_root=output_root,
        resume=False,
        model_client_factory=lambda: client,
    )

    final_payload = read_json(output_root / "02_dictionary" / "question_dictionary.json")
    review_payload = read_json(output_root / "02_dictionary" / "question_dictionary_prune_review.json")

    assert _find_node(final_payload["tree"], "考情觉醒")
    assert review_payload["applied_removals"] == []
    assert review_payload["ignored_removals"]
    assert "non-candidate or non-top-level node" in "\n".join(review_payload["warnings"])


def test_stage2_retries_timeout_in_phase_10_and_continues(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    book_root = tmp_path / "workspace" / "RetryBook"
    output_root = tmp_path / "output" / "RetryBook"
    _prepare_book_root(
        book_root,
        page_names=["习题_page_-0001.png"],
        catalogue_page_count=1,
    )

    class RetryOnceClient(FakeResponsesClient):
        def __init__(self) -> None:
            self.extract_attempts = 0

        def create_structured(self, **kwargs):  # type: ignore[override]
            task_name = kwargs["task_name"]
            if task_name == "stage2_extract_catalogue_page":
                self.extract_attempts += 1
                if self.extract_attempts == 1:
                    raise ResponsesAPIError("Provider request failed: timed out")
                return {"markdown": "专题一 细胞的结构\n考向1 组成细胞的元素与化合物 001", "warnings": []}
            if task_name == "stage2_detect_level_patterns":
                return _rules_payload()
            if task_name == "stage2_label_catalogue_entries":
                source_page = str(kwargs.get("metadata", {}).get("source_page", ""))
                return {
                    "entries": [
                        _entry(source_page, 1, "专题一 细胞的结构", "专题一 细胞的结构", 1, []),
                        _entry(source_page, 2, "考向1 组成细胞的元素与化合物 001", "考向1 组成细胞的元素与化合物", 2, ["001"]),
                    ],
                    "warnings": [],
                }
            return super().create_structured(**kwargs)

    monkeypatch.setattr(phase_10_service.time, "sleep", lambda *_args, **_kwargs: None)
    client = RetryOnceClient()

    summary = process_book_root(
        book_root,
        output_book_root=output_root,
        resume=False,
        model_client_factory=lambda: client,
    )

    record_payload = read_json(output_root / "02_dictionary" / "stage2_record.json")
    assert summary["status"] in {"completed", "completed_with_warning"}
    assert client.extract_attempts == 2
    assert record_payload["phase_results"]["phase_10_extract_catalogue_pages"]["details"]["retry_count"] == 1


def test_stage2_marks_phase_10_failed_after_exhausting_timeout_retries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    book_root = tmp_path / "workspace" / "TimeoutBook"
    output_root = tmp_path / "output" / "TimeoutBook"
    _prepare_book_root(
        book_root,
        page_names=["习题_page_-0001.png"],
        catalogue_page_count=1,
    )

    class AlwaysTimeoutClient(FakeResponsesClient):
        def __init__(self) -> None:
            self.extract_attempts = 0

        def create_structured(self, **kwargs):  # type: ignore[override]
            if kwargs["task_name"] == "stage2_extract_catalogue_page":
                self.extract_attempts += 1
                raise ResponsesAPIError("Provider request failed: timed out")
            return super().create_structured(**kwargs)

    monkeypatch.setattr(phase_10_service.time, "sleep", lambda *_args, **_kwargs: None)
    client = AlwaysTimeoutClient()

    with pytest.raises(ResponsesAPIError):
        process_book_root(
            book_root,
            output_book_root=output_root,
            resume=False,
            model_client_factory=lambda: client,
        )

    record_payload = read_json(output_root / "02_dictionary" / "stage2_record.json")
    phase_payload = record_payload["phase_results"]["phase_10_extract_catalogue_pages"]
    assert client.extract_attempts == 3
    assert record_payload["overall_status"] == "failed"
    assert phase_payload["status"] == "failed"
    assert phase_payload["details"]["failed_page"] == "习题_page_-0001.png"
    assert phase_payload["details"]["retry_count"] == 2


def _duplicate_view_fixture() -> tuple[dict[str, str], dict[tuple[str, int], dict[str, Any]]]:
    extract_markdown = {
        "习题_page_-0001.png": "\n".join(
            [
                "专题一 细胞的结构",
                "考向1 组成细胞的元素与化合物 001",
                "考点1 细胞中的元素和无机物 001",
                "专题二 细胞的代谢 010",
                "考向1 物质的输入和输出 010",
                "考点1 渗透作用原理和应用 010",
                "专题三 细胞的生命历程 020",
                "考向1 有丝分裂和减数分裂 020",
                "考点1 细胞周期 020",
                "专题四 古典遗传学 030",
                "考向1 遗传学的基本规律及应用 030",
                "考点1 常染色体上单对等位基因的遗传 030",
            ]
        ),
        "习题_page_0000.png": "\n".join(
            [
                "考情觉醒",
                "专题一 细胞的结构 P066",
                "考向1 组成细胞的元素与化合物 （T7）",
                "专题二 细胞的代谢 P110",
                "考向1 物质的输入和输出 （T12）",
                "专题三 细胞的生命历程 P119",
                "考向1 有丝分裂和减数分裂 （T18）",
                "专题四 古典遗传学 P143",
                "考向1 遗传学的基本规律及应用 （T22）",
            ]
        ),
    }
    entry_payloads = {
        ("习题_page_-0001.png", 1): {
            "entries": [
                _entry("习题_page_-0001.png", 1, "专题一 细胞的结构", "专题一 细胞的结构", 1, []),
                _entry("习题_page_-0001.png", 2, "考向1 组成细胞的元素与化合物 001", "考向1 组成细胞的元素与化合物", 2, ["001"]),
                _entry("习题_page_-0001.png", 3, "考点1 细胞中的元素和无机物 001", "考点1 细胞中的元素和无机物", 3, ["001"]),
                _entry("习题_page_-0001.png", 4, "专题二 细胞的代谢 010", "专题二 细胞的代谢", 1, ["010"]),
                _entry("习题_page_-0001.png", 5, "考向1 物质的输入和输出 010", "考向1 物质的输入和输出", 2, ["010"]),
                _entry("习题_page_-0001.png", 6, "考点1 渗透作用原理和应用 010", "考点1 渗透作用原理和应用", 3, ["010"]),
                _entry("习题_page_-0001.png", 7, "专题三 细胞的生命历程 020", "专题三 细胞的生命历程", 1, ["020"]),
                _entry("习题_page_-0001.png", 8, "考向1 有丝分裂和减数分裂 020", "考向1 有丝分裂和减数分裂", 2, ["020"]),
                _entry("习题_page_-0001.png", 9, "考点1 细胞周期 020", "考点1 细胞周期", 3, ["020"]),
                _entry("习题_page_-0001.png", 10, "专题四 古典遗传学 030", "专题四 古典遗传学", 1, ["030"]),
                _entry("习题_page_-0001.png", 11, "考向1 遗传学的基本规律及应用 030", "考向1 遗传学的基本规律及应用", 2, ["030"]),
                _entry("习题_page_-0001.png", 12, "考点1 常染色体上单对等位基因的遗传 030", "考点1 常染色体上单对等位基因的遗传", 3, ["030"]),
            ],
            "warnings": [],
        },
        ("习题_page_0000.png", 1): {
            "entries": [
                _entry("习题_page_0000.png", 1, "考情觉醒", "考情觉醒", 1, []),
                _entry("习题_page_0000.png", 2, "专题一 细胞的结构 P066", "专题一 细胞的结构", 2, ["P066"]),
                _entry("习题_page_0000.png", 3, "考向1 组成细胞的元素与化合物 （T7）", "考向1 组成细胞的元素与化合物", 3, ["（T7）"]),
                _entry("习题_page_0000.png", 4, "专题二 细胞的代谢 P110", "专题二 细胞的代谢", 2, ["P110"]),
                _entry("习题_page_0000.png", 5, "考向1 物质的输入和输出 （T12）", "考向1 物质的输入和输出", 3, ["（T12）"]),
                _entry("习题_page_0000.png", 6, "专题三 细胞的生命历程 P119", "专题三 细胞的生命历程", 2, ["P119"]),
                _entry("习题_page_0000.png", 7, "考向1 有丝分裂和减数分裂 （T18）", "考向1 有丝分裂和减数分裂", 3, ["（T18）"]),
                _entry("习题_page_0000.png", 8, "专题四 古典遗传学 P143", "专题四 古典遗传学", 2, ["P143"]),
                _entry("习题_page_0000.png", 9, "考向1 遗传学的基本规律及应用 （T22）", "考向1 遗传学的基本规律及应用", 3, ["（T22）"]),
            ],
            "warnings": [],
        },
    }
    return extract_markdown, entry_payloads


def _prune_first_candidate(metadata: dict[str, Any]) -> dict[str, Any]:
    candidate_node_id = str(metadata["candidate_node_ids"][0])
    candidate_title = str(metadata["candidate_titles"][0])
    return {
        "should_prune": True,
        "removals": [
            {
                "node_id": candidate_node_id,
                "confidence": "medium",
                "reason": "duplicate main catalogue rendered from a second navigation perspective",
                "duplicate_with_titles": ["专题一 细胞的结构", "专题二 细胞的代谢"],
            }
        ],
        "warnings": [],
    }


def _prune_non_candidate_top_level(metadata: dict[str, Any]) -> dict[str, Any]:
    for item in metadata.get("top_level_nodes", []):
        if not item.get("is_candidate"):
            return {
                "should_prune": True,
                "removals": [
                    {
                        "node_id": str(item["node_id"]),
                        "confidence": "high",
                        "reason": "incorrectly trying to prune a non-candidate branch",
                        "duplicate_with_titles": [],
                    }
                ],
                "warnings": [],
            }
    return {
        "should_prune": False,
        "removals": [],
        "warnings": [],
    }


def _rules_payload() -> dict[str, Any]:
    return {
        "level_patterns": [
            {
                "level": 1,
                "level_name": "level_1",
                "patterns": ["专题x"],
                "description": "专题级标题",
            },
            {
                "level": 2,
                "level_name": "level_2",
                "patterns": ["考向x", "高考新视角x"],
                "description": "二级主题",
            },
            {
                "level": 3,
                "level_name": "level_3",
                "patterns": ["考点x", "题组x", "觉醒集训", "专题素养专练"],
                "description": "知识或训练条目",
            },
            {
                "level": 4,
                "level_name": "level_4",
                "patterns": ["具体方法", "思路"],
                "description": "具体方法/思路题名类条目",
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


def _entry(
    source_page: str,
    order_in_source: int,
    raw_text: str,
    title: str,
    level: int,
    page_refs: list[str],
) -> dict[str, Any]:
    return {
        "source_page": source_page,
        "order_in_source": order_in_source,
        "raw_text": raw_text,
        "title": title,
        "level": level,
        "level_name": f"level_{level}",
        "page_refs": page_refs,
        "warnings": [],
    }


def _find_node(nodes: list[dict[str, Any]], text: str) -> dict[str, Any]:
    for node in nodes:
        if node.get("text") == text:
            return node
        children = node.get("children", [])
        if isinstance(children, list):
            found = _find_node(children, text)
            if found:
                return found
    return {}
