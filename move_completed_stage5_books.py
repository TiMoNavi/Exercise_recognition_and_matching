from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path


DEFAULT_TARGET_ROOT = Path(r"F:\教材结果\试卷")
PAPERS_DIRNAME = "试卷"
SEGMENT_TARGET_NAMES = {
    "source_file": "sourcefile",
    "workspace": "workspace",
    "result": "result",
}
SOURCE_ROOT_RE = re.compile(r"^source_file\d+$")
YEAR_RE = re.compile(r"(20\d{2})")

SUBJECTS = ("语文", "数学", "英语", "物理", "化学", "生物", "政治", "历史", "地理")
REGIONS = (
    "黑龙江、吉林、辽宁、内蒙古",
    "陕西、山西、宁夏、青海",
    "陕西、山西、青海、宁夏",
    "全国甲卷",
    "全国乙卷",
    "全国一卷",
    "全国二卷",
    "新高考Ⅰ卷",
    "新高考Ⅱ卷",
    "新课标Ⅰ卷",
    "新课标Ⅱ卷",
    "新课标卷",
    "北京",
    "天津",
    "上海",
    "重庆",
    "河北",
    "山西",
    "辽宁",
    "吉林",
    "黑龙江",
    "江苏",
    "浙江",
    "安徽",
    "福建",
    "江西",
    "山东",
    "河南",
    "湖北",
    "湖南",
    "广东",
    "广西",
    "海南",
    "四川",
    "贵州",
    "云南",
    "西藏",
    "陕西",
    "甘肃",
    "青海",
    "宁夏",
    "新疆",
    "内蒙古",
)
REGION_ALIASES = (
    ("甲卷", "全国甲卷"),
    ("乙卷", "全国乙卷"),
    ("新课标", "新课标卷"),
    ("课标卷", "新课标卷"),
    ("陕晋宁青", "陕西、山西、宁夏、青海"),
)


@dataclass(frozen=True)
class MovePlan:
    book_name: str
    evidence_path: Path
    source_root_name: str
    source_file_dir: Path
    workspace_dir: Path
    result_dir: Path
    target_book_root: Path

    @property
    def target_sourcefile_dir(self) -> Path:
        return self.target_book_root / SEGMENT_TARGET_NAMES["source_file"]

    @property
    def target_workspace_dir(self) -> Path:
        return self.target_book_root / SEGMENT_TARGET_NAMES["workspace"]

    @property
    def target_result_dir(self) -> Path:
        return self.target_book_root / SEGMENT_TARGET_NAMES["result"]


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Move completed stage5 exam-paper books into "
            "<target>/<subject>/<region>/<year>/<book>/sourcefile|workspace|result. "
            "The target can be either the papers root itself or its parent directory."
        )
    )
    parser.add_argument(
        "--target-root",
        default=str(DEFAULT_TARGET_ROOT),
        help=f"Destination root. Default: {DEFAULT_TARGET_ROOT}",
    )
    parser.add_argument(
        "--source-root",
        action="append",
        default=[],
        help=(
            "Source root to scan. Repeat this flag to scan multiple roots. "
            "Default: all source_file<number> roots."
        ),
    )
    parser.add_argument(
        "--book",
        action="append",
        default=[],
        help="Optional book name to move. Repeat this flag to move multiple books.",
    )
    parser.add_argument(
        "--execute",
        action="store_true",
        help="Actually move directories. Without this flag the script only prints the plan.",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    repo_root = Path(__file__).resolve().parent
    target_root = normalize_target_root(repo_root, Path(args.target_root))
    requested_books = {book.strip() for book in args.book if book.strip()}
    source_roots = [normalize_source_root(repo_root, Path(root)) for root in args.source_root]

    plans = build_move_plans(
        repo_root=repo_root,
        target_root=target_root,
        requested_books=requested_books,
        source_roots=source_roots or None,
    )
    if not plans:
        if requested_books:
            print("No requested books are eligible for stage5 move.", file=sys.stderr)
        else:
            print("No completed stage5 books were found.", file=sys.stderr)
        return 1

    print_plan(plans, execute=args.execute)
    validation_errors = validate_plans(repo_root=repo_root, target_root=target_root, plans=plans)
    if validation_errors:
        print("")
        print("Validation failed:")
        for error in validation_errors:
            print(f"  - {error}")
        return 1

    if not args.execute:
        print("")
        print("Dry run only. Re-run with --execute to move the directories.")
        return 0

    target_root.mkdir(parents=True, exist_ok=True)
    for plan in plans:
        move_book(plan)

    print("")
    print(f"Moved {len(plans)} completed book(s) into {target_root}")
    return 0


def normalize_target_root(repo_root: Path, raw_target_root: Path) -> Path:
    if raw_target_root.is_absolute():
        resolved_root = raw_target_root
    else:
        resolved_root = (repo_root / raw_target_root).resolve()
    if resolved_root.name == PAPERS_DIRNAME:
        return resolved_root
    return resolved_root / PAPERS_DIRNAME


def normalize_source_root(repo_root: Path, raw_source_root: Path) -> Path:
    if raw_source_root.is_absolute():
        return raw_source_root
    return (repo_root / raw_source_root).resolve()


def build_move_plans(
    *,
    repo_root: Path,
    target_root: Path,
    requested_books: set[str],
    source_roots: list[Path] | None,
) -> list[MovePlan]:
    workspace_root = repo_root / "workspace"
    result_root = repo_root / "result"
    roots = source_roots or discover_default_source_roots(repo_root)

    plans: list[MovePlan] = []
    seen_books: set[str] = set()
    for source_root in roots:
        if not source_root.is_dir():
            continue
        source_dirs = sorted((path for path in source_root.iterdir() if path.is_dir()), key=lambda item: item.name)
        for source_file_dir in source_dirs:
            book_name = source_file_dir.name
            if requested_books and book_name not in requested_books:
                continue
            if book_name in seen_books:
                continue
            seen_books.add(book_name)

            workspace_dir = workspace_root / book_name
            result_dir = result_root / book_name
            completed, evidence_path = detect_stage5_completed(
                workspace_dir=workspace_dir,
                result_dir=result_dir,
            )
            if not completed or evidence_path is None:
                continue

            subject = detect_subject(book_name)
            region = detect_region(book_name)
            year = detect_year(book_name)
            plans.append(
                MovePlan(
                    book_name=book_name,
                    evidence_path=evidence_path,
                    source_root_name=source_root.name,
                    source_file_dir=source_file_dir,
                    workspace_dir=workspace_dir,
                    result_dir=result_dir,
                    target_book_root=target_root / subject / region / year / book_name,
                )
            )

    return plans


def discover_default_source_roots(repo_root: Path) -> list[Path]:
    return sorted(
        (
            path
            for path in repo_root.iterdir()
            if path.is_dir() and SOURCE_ROOT_RE.match(path.name)
        ),
        key=lambda item: int(item.name.replace("source_file", "")),
    )


def detect_subject(book_name: str) -> str:
    for subject in SUBJECTS:
        if subject in book_name:
            return subject
    return "未知学科"


def detect_year(book_name: str) -> str:
    match = YEAR_RE.search(book_name)
    if match is None:
        return "未知年份"
    return match.group(1)


def detect_region(book_name: str) -> str:
    for region in REGIONS:
        if region in book_name:
            return region
    for alias, canonical_region in REGION_ALIASES:
        if alias in book_name:
            return canonical_region
    return "未知省份"


def detect_stage5_completed(*, workspace_dir: Path, result_dir: Path) -> tuple[bool, Path | None]:
    task_state_path = workspace_dir / "_task" / "task_state.json"
    task_state = read_json_if_exists(task_state_path)
    if task_state is not None:
        runtime = task_state.get("runtime") or {}
        stage5 = runtime.get("stage5") or {}
        if normalize_status(stage5.get("status")) == "completed":
            return True, task_state_path

    stage5_record_path = result_dir / "stage5_record.json"
    stage5_record = read_json_if_exists(stage5_record_path)
    if stage5_record is not None and normalize_status(stage5_record.get("status")) == "completed":
        return True, stage5_record_path

    return False, None


def read_json_if_exists(path: Path) -> dict | None:
    if not path.is_file():
        return None
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def normalize_status(value: object) -> str:
    return str(value or "").strip().lower()


def print_plan(plans: list[MovePlan], *, execute: bool) -> None:
    mode_label = "EXECUTE" if execute else "DRY RUN"
    print(f"{mode_label}: {len(plans)} completed book(s)")
    for plan in plans:
        print("")
        print(f"[{plan.book_name}]")
        print(f"  source root: {plan.source_root_name}")
        print(f"  evidence   : {plan.evidence_path}")
        print(f"  source     : {plan.source_file_dir} -> {plan.target_sourcefile_dir}")
        print(f"  workspace  : {plan.workspace_dir} -> {plan.target_workspace_dir}")
        print(f"  result     : {plan.result_dir} -> {plan.target_result_dir}")


def validate_plans(*, repo_root: Path, target_root: Path, plans: list[MovePlan]) -> list[str]:
    errors: list[str] = []
    repo_root_resolved = safe_resolve(repo_root)
    target_root_resolved = safe_resolve(target_root)

    if is_relative_to(target_root_resolved, repo_root_resolved):
        errors.append(f"Target root must not live inside the repo root: {target_root_resolved}")

    target_book_roots: set[Path] = set()
    for plan in plans:
        target_book_root = safe_resolve(plan.target_book_root)
        if target_book_root in target_book_roots:
            errors.append(f"{plan.book_name}: duplicate target folder in this move plan: {plan.target_book_root}")
            continue
        target_book_roots.add(target_book_root)

        missing_segments = []
        for label, path in (
            ("source_file", plan.source_file_dir),
            ("workspace", plan.workspace_dir),
            ("result", plan.result_dir),
        ):
            if not path.is_dir():
                missing_segments.append(f"{label}={path}")
        if missing_segments:
            errors.append(f"{plan.book_name}: missing required source directories: {', '.join(missing_segments)}")
            continue

        for source_path in (plan.source_file_dir, plan.workspace_dir, plan.result_dir):
            source_resolved = safe_resolve(source_path)
            if not is_relative_to(source_resolved, repo_root_resolved):
                errors.append(f"{plan.book_name}: source path is outside repo root: {source_resolved}")

        if plan.target_book_root.exists():
            try:
                has_entries = any(plan.target_book_root.iterdir())
            except OSError as exc:
                errors.append(f"{plan.book_name}: cannot inspect target folder {plan.target_book_root}: {exc}")
                continue
            if has_entries:
                errors.append(f"{plan.book_name}: target folder already exists and is not empty: {plan.target_book_root}")
                continue

        for target_path in (plan.target_sourcefile_dir, plan.target_workspace_dir, plan.target_result_dir):
            if target_path.exists():
                errors.append(f"{plan.book_name}: target path already exists: {target_path}")

    return errors


def safe_resolve(path: Path) -> Path:
    try:
        return path.resolve()
    except OSError:
        return path


def is_relative_to(path: Path, other: Path) -> bool:
    try:
        path.relative_to(other)
        return True
    except ValueError:
        return False


def move_book(plan: MovePlan) -> None:
    print("")
    print(f"Moving {plan.book_name}")
    plan.target_book_root.mkdir(parents=True, exist_ok=True)
    move_dir(plan.source_file_dir, plan.target_sourcefile_dir)
    move_dir(plan.workspace_dir, plan.target_workspace_dir)
    move_dir(plan.result_dir, plan.target_result_dir)


def move_dir(source_dir: Path, target_dir: Path) -> None:
    target_dir.parent.mkdir(parents=True, exist_ok=True)
    print(f"  {source_dir} -> {target_dir}")
    shutil.move(str(source_dir), str(target_dir))


if __name__ == "__main__":
    raise SystemExit(main())
