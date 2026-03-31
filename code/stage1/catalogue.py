from __future__ import annotations

import shutil
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from common.page_naming import format_page_number
from stage1.json_io import write_json
from stage1.models import CatalogueSplitResult, FrontScanRecord


def split_catalogue_pages(
    *,
    book_name: str,
    question_doc_dir: Path | None,
    question_prefix_records: list[FrontScanRecord] | None,
    catalogue_dir: Path,
    move_pages: bool = True,
) -> CatalogueSplitResult:
    if catalogue_dir.exists():
        shutil.rmtree(catalogue_dir)
    catalogue_dir.mkdir(parents=True, exist_ok=True)

    toc_records = sorted(
        [record for record in (question_prefix_records or []) if record.page_role == "toc"],
        key=lambda item: item.page_no,
    )
    operations: list[dict[str, str]] = []
    moved_page_nos: list[int] = []
    if toc_records and question_doc_dir is not None:
        for record in toc_records:
            source_path = question_doc_dir / record.page_name
            target_path = catalogue_dir / f"习题_page_{format_page_number(record.page_no)}.png"
            if move_pages:
                source_path.rename(target_path)
                operation_name = "move"
            else:
                shutil.copy2(source_path, target_path)
                operation_name = "copy"
            operations.append(
                {
                    "operation": operation_name,
                    "source_path": str(source_path),
                    "target_path": str(target_path),
                }
            )
            moved_page_nos.append(record.page_no)
        catalogue_page_count = len(toc_records)
    else:
        target_path = catalogue_dir / "习题_page_0001.png"
        _create_catalogue_placeholder(target_path, book_name)
        operations.append(
            {
                "operation": "placeholder",
                "source_path": "",
                "target_path": str(target_path),
            }
        )
        catalogue_page_count = 0

    manifest_path = catalogue_dir / "catalogue_manifest.json"
    write_json(
        manifest_path,
        {
            "catalogue_dir": catalogue_dir,
            "catalogue_page_count": catalogue_page_count,
            "move_pages": move_pages,
            "operations": operations,
        },
    )
    return CatalogueSplitResult(
        catalogue_manifest_path=manifest_path,
        catalogue_dir=catalogue_dir,
        catalogue_page_count=catalogue_page_count,
        moved_page_nos=moved_page_nos,
    )


def _create_catalogue_placeholder(path: Path, book_name: str) -> None:
    image = Image.new("RGB", (1600, 2200), color="white")
    draw = ImageDraw.Draw(image)
    font = _load_font()
    text_box = draw.textbbox((0, 0), book_name, font=font)
    width = text_box[2] - text_box[0]
    height = text_box[3] - text_box[1]
    draw.text(((1600 - width) / 2, (2200 - height) / 2), book_name, fill="black", font=font)
    image.save(path)


def _load_font() -> ImageFont.ImageFont | ImageFont.FreeTypeFont:
    candidate_paths = [
        Path("C:/Windows/Fonts/msyh.ttc"),
        Path("C:/Windows/Fonts/simhei.ttf"),
        Path("C:/Windows/Fonts/arial.ttf"),
    ]
    for candidate in candidate_paths:
        if candidate.exists():
            try:
                return ImageFont.truetype(str(candidate), 72)
            except OSError:
                continue
    return ImageFont.load_default()
