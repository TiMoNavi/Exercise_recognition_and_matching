from __future__ import annotations

import shutil
from pathlib import Path

import fitz
from PIL import Image

from common.page_naming import build_page_filename
from stage1.json_io import read_jsonl, write_jsonl
from stage1.models import RenderedPage

PAGES_MANIFEST_NAME = "pages_manifest.jsonl"
DEFAULT_MAX_PAGE_LONG_EDGE_PX = 2600


def read_pages_manifest(doc_dir: Path) -> list[RenderedPage]:
    manifest_path = doc_dir / PAGES_MANIFEST_NAME
    pages: list[RenderedPage] = []
    for row in read_jsonl(manifest_path):
        pages.append(
            RenderedPage(
                page_no=int(row["page_no"]),
                image_path=Path(row["image_path"]),
                rendered_pdf_page_no=int(row["rendered_pdf_page_no"]),
                original_page_no=int(row.get("original_page_no", row["page_no"])),
                image_width_px=_optional_int(row.get("image_width_px")),
                image_height_px=_optional_int(row.get("image_height_px")),
                render_dpi=_optional_int(row.get("render_dpi")),
                max_page_long_edge_px=_optional_int(row.get("max_page_long_edge_px")),
            )
        )
    return sorted(pages, key=lambda item: item.page_no)


def write_pages_manifest(doc_dir: Path, pages: list[RenderedPage]) -> Path:
    manifest_path = doc_dir / PAGES_MANIFEST_NAME
    write_jsonl(
        manifest_path,
        [
            {
                "page_no": page.page_no,
                "image_path": page.image_path,
                "rendered_pdf_page_no": page.rendered_pdf_page_no,
                "original_page_no": page.original_page_no,
                "image_width_px": page.image_width_px,
                "image_height_px": page.image_height_px,
                "render_dpi": page.render_dpi,
                "max_page_long_edge_px": page.max_page_long_edge_px,
            }
            for page in sorted(pages, key=lambda item: item.page_no)
        ],
    )
    return manifest_path


def remove_pages_from_manifest(doc_dir: Path, page_nos: set[int]) -> list[RenderedPage]:
    remaining = [page for page in read_pages_manifest(doc_dir) if page.page_no not in page_nos]
    write_pages_manifest(doc_dir, remaining)
    return remaining


def render_pdf(
    pdf_path: Path,
    doc_dir: Path,
    *,
    dpi: int = 200,
    max_page_long_edge_px: int | None = DEFAULT_MAX_PAGE_LONG_EDGE_PX,
    resume: bool = True,
) -> list[RenderedPage]:
    normalized_max_long_edge_px = _normalize_max_page_long_edge_px(max_page_long_edge_px)
    if resume and _render_output_is_complete(
        doc_dir,
        expected_render_dpi=dpi,
        expected_max_page_long_edge_px=normalized_max_long_edge_px,
    ):
        return read_pages_manifest(doc_dir)

    if doc_dir.exists():
        shutil.rmtree(doc_dir)
    doc_dir.mkdir(parents=True, exist_ok=True)

    scale = dpi / 72.0
    matrix = fitz.Matrix(scale, scale)
    document = fitz.open(pdf_path)
    try:
        pages: list[RenderedPage] = []
        for page_index in range(document.page_count):
            page = document.load_page(page_index)
            pixmap = page.get_pixmap(matrix=matrix, alpha=False)
            page_no = page_index + 1
            image_path = doc_dir / build_page_filename(page_no)
            image = _pixmap_to_image(pixmap)
            normalized_image = _normalize_image_long_edge(image, normalized_max_long_edge_px)
            normalized_image.save(image_path, format="PNG", optimize=True)
            width_px, height_px = normalized_image.size
            normalized_image.close()
            image.close()
            pages.append(
                RenderedPage(
                    page_no=page_no,
                    image_path=image_path.resolve(),
                    rendered_pdf_page_no=page_no,
                    original_page_no=page_no,
                    image_width_px=width_px,
                    image_height_px=height_px,
                    render_dpi=dpi,
                    max_page_long_edge_px=normalized_max_long_edge_px,
                )
            )
    finally:
        document.close()

    write_pages_manifest(doc_dir, pages)
    return pages


def _render_output_is_complete(
    doc_dir: Path,
    *,
    expected_render_dpi: int,
    expected_max_page_long_edge_px: int | None,
) -> bool:
    manifest_path = doc_dir / PAGES_MANIFEST_NAME
    if not doc_dir.exists() or not manifest_path.exists():
        return False
    try:
        pages = read_pages_manifest(doc_dir)
    except Exception:
        return False
    if not pages:
        return False
    return all(
        page.image_path.exists()
        and page.render_dpi == expected_render_dpi
        and page.max_page_long_edge_px == expected_max_page_long_edge_px
        for page in pages
    )


def _normalize_max_page_long_edge_px(value: int | None) -> int | None:
    if value is None:
        return None
    try:
        normalized = int(value)
    except (TypeError, ValueError):
        return None
    return normalized if normalized > 0 else None


def _optional_int(value: object) -> int | None:
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _pixmap_to_image(pixmap: fitz.Pixmap) -> Image.Image:
    if pixmap.alpha:
        return Image.frombytes("RGBA", (pixmap.width, pixmap.height), pixmap.samples)
    return Image.frombytes("RGB", (pixmap.width, pixmap.height), pixmap.samples)


def _normalize_image_long_edge(image: Image.Image, max_page_long_edge_px: int | None) -> Image.Image:
    if max_page_long_edge_px is None:
        return image.copy()
    width_px, height_px = image.size
    long_edge = max(width_px, height_px)
    if long_edge <= max_page_long_edge_px:
        return image.copy()
    scale = max_page_long_edge_px / float(long_edge)
    resized_size = (
        max(1, int(round(width_px * scale))),
        max(1, int(round(height_px * scale))),
    )
    return image.resize(resized_size, Image.Resampling.LANCZOS)
