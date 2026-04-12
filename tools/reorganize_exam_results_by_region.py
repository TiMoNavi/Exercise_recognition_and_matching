from __future__ import annotations

import argparse
import re
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path


DEFAULT_EXAM_ROOT = Path(r"F:\教材结果\试卷")
YEAR_RE = re.compile(r"^20\d{2}$")
BOOK_YEAR_RE = re.compile(r"(20\d{2})")
REGIONS = (
    "陕西、山西、青海、宁夏",
    "陕西、山西、宁夏、青海",
    "黑龙江、吉林、辽宁、内蒙古",
    "辽宁、黑龙江、吉林、内蒙古",
    "全国甲卷",
    "全国乙卷",
    "全国一卷",
    "全国二卷",
    "全国卷",
    "新高考Ⅰ卷",
    "新高考Ⅱ卷",
    "新课标Ⅰ",
    "新课标Ⅱ",
    "新课标",
    "课标卷",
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


@dataclass(frozen=True)
class ReorgPlan:
    subject: str
    year: str
    region: str
    book_name: str
    source_dir: Path
    target_dir: Path


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Reorganize F:/教材结果/试卷 from 学科/年份/试卷名 to 学科/省份/年份/试卷名."
    )
    parser.add_argument("--exam-root", type=Path, default=DEFAULT_EXAM_ROOT)
    parser.add_argument("--execute", action="store_true")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    exam_root = args.exam_root.resolve()
    plans = build_plans(exam_root)
    if not plans:
        print("No old-layout exam result folders were found.", file=sys.stderr)
        return 1

    print_plan(plans, execute=args.execute)
    errors = validate_plans(exam_root, plans)
    if errors:
        print("")
        print("Validation failed:")
        for error in errors:
            print(f"  - {error}")
        return 1

    if not args.execute:
        print("")
        print("Dry run only. Re-run with --execute to move the directories.")
        return 0

    for plan in plans:
        print(f"{plan.source_dir} -> {plan.target_dir}")
        plan.target_dir.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(plan.source_dir), str(plan.target_dir))

    cleanup_empty_year_dirs(exam_root)
    print("")
    print(f"Moved {len(plans)} exam result folder(s).")
    return 0


def build_plans(exam_root: Path) -> list[ReorgPlan]:
    plans: list[ReorgPlan] = []
    if not exam_root.is_dir():
        return plans
    for subject_dir in sorted((path for path in exam_root.iterdir() if path.is_dir()), key=lambda item: item.name):
        subject = subject_dir.name
        for year_dir in sorted((path for path in subject_dir.iterdir() if path.is_dir()), key=lambda item: item.name):
            if not YEAR_RE.match(year_dir.name):
                continue
            year = year_dir.name
            for book_dir in sorted((path for path in year_dir.iterdir() if path.is_dir()), key=lambda item: item.name):
                book_name = book_dir.name
                region = detect_region(book_name)
                detected_year = detect_year(book_name) or year
                plans.append(
                    ReorgPlan(
                        subject=subject,
                        year=detected_year,
                        region=region,
                        book_name=book_name,
                        source_dir=book_dir,
                        target_dir=subject_dir / region / detected_year / book_name,
                    )
                )
    return plans


def detect_region(book_name: str) -> str:
    for region in REGIONS:
        if region in book_name:
            return normalize_region(region)
    return "未知省份"


def normalize_region(region: str) -> str:
    if region == "新课标Ⅰ":
        return "新课标Ⅰ卷"
    if region == "新课标Ⅱ":
        return "新课标Ⅱ卷"
    if region == "新课标":
        return "新课标卷"
    if region == "课标卷":
        return "新课标卷"
    return region


def detect_year(book_name: str) -> str | None:
    match = BOOK_YEAR_RE.search(book_name)
    return match.group(1) if match else None


def print_plan(plans: list[ReorgPlan], *, execute: bool) -> None:
    print(f"{'EXECUTE' if execute else 'DRY RUN'}: {len(plans)} folder(s)")
    by_bucket: dict[tuple[str, str, str], int] = {}
    for plan in plans:
        key = (plan.subject, plan.region, plan.year)
        by_bucket[key] = by_bucket.get(key, 0) + 1
    for (subject, region, year), count in sorted(by_bucket.items()):
        print(f"- {subject}/{region}/{year}: {count}")
    print("")
    for plan in plans[:30]:
        print(f"{plan.source_dir} -> {plan.target_dir}")
    if len(plans) > 30:
        print(f"... and {len(plans) - 30} more")


def validate_plans(exam_root: Path, plans: list[ReorgPlan]) -> list[str]:
    errors: list[str] = []
    exam_root = exam_root.resolve()
    targets: set[Path] = set()
    for plan in plans:
        source = plan.source_dir.resolve()
        target = plan.target_dir.resolve()
        if not is_relative_to(source, exam_root):
            errors.append(f"Source is outside exam root: {source}")
        if not is_relative_to(target, exam_root):
            errors.append(f"Target is outside exam root: {target}")
        if target in targets:
            errors.append(f"Duplicate target path: {target}")
        targets.add(target)
        if target.exists():
            errors.append(f"Target already exists: {target}")
        if not {"sourcefile", "workspace", "result"}.issubset({path.name for path in plan.source_dir.iterdir() if path.is_dir()}):
            errors.append(f"Folder does not look like a moved book result: {plan.source_dir}")
    return errors


def cleanup_empty_year_dirs(exam_root: Path) -> None:
    for subject_dir in sorted((path for path in exam_root.iterdir() if path.is_dir()), key=lambda item: item.name):
        for year_dir in sorted((path for path in subject_dir.iterdir() if path.is_dir()), key=lambda item: item.name):
            if YEAR_RE.match(year_dir.name) and not any(year_dir.iterdir()):
                year_dir.rmdir()


def is_relative_to(path: Path, other: Path) -> bool:
    try:
        path.relative_to(other)
        return True
    except ValueError:
        return False


if __name__ == "__main__":
    raise SystemExit(main())
