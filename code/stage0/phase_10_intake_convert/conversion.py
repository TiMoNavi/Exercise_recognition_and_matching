from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

import fitz

from stage0.models import FileConversionRecord

DOC_EXTENSIONS = {".doc", ".docx"}
INVALID_FILENAME_CHARS = re.compile(r'[<>:"/\\|?*]+')
LIBREOFFICE_ENV_VARS = ("STAGE0_LIBREOFFICE_PATH", "LIBREOFFICE_PATH")
LIBREOFFICE_WINDOWS_CANDIDATES = (
    Path("C:/Program Files/LibreOffice/program/soffice.com"),
    Path("C:/Program Files/LibreOffice/program/soffice.exe"),
    Path("C:/Program Files (x86)/LibreOffice/program/soffice.com"),
    Path("C:/Program Files (x86)/LibreOffice/program/soffice.exe"),
)


def list_office_documents(unit_path: Path) -> list[Path]:
    if unit_path.is_file() and unit_path.suffix.lower() in DOC_EXTENSIONS:
        return [unit_path]
    if not unit_path.is_dir():
        return []
    return sorted(
        (
            path
            for path in unit_path.rglob("*")
            if path.is_file() and path.suffix.lower() in DOC_EXTENSIONS
        ),
        key=lambda item: str(item).lower(),
    )


def list_pdf_documents(unit_path: Path) -> list[Path]:
    if unit_path.is_file() and unit_path.suffix.lower() == ".pdf":
        return [unit_path]
    if not unit_path.is_dir():
        return []
    return sorted(
        (path for path in unit_path.rglob("*.pdf") if path.is_file()),
        key=lambda item: str(item).lower(),
    )


def convert_office_document(source_path: Path) -> FileConversionRecord:
    source_path = source_path.resolve()
    pdf_path = source_path.with_suffix(".pdf")
    attempts = (
        _convert_with_word_com,
        _convert_with_libreoffice,
    )
    errors: list[str] = []

    for attempt in attempts:
        try:
            output_path, strategy = attempt(source_path, pdf_path)
            if output_path is None or not output_path.exists():
                raise RuntimeError("converter reported success but no PDF was created")
            _validate_generated_pdf(output_path)
        except Exception as exc:
            pdf_path.unlink(missing_ok=True)
            errors.append(f"{attempt.__name__}: {exc}")
            continue

        source_path.unlink()
        return FileConversionRecord(
            source_path=source_path,
            output_path=output_path,
            status="converted",
            strategy=strategy,
            deleted_original=True,
        )

    return FileConversionRecord(
        source_path=source_path,
        output_path=None,
        status="failed",
        strategy="unavailable",
        deleted_original=False,
        error=" | ".join(errors) if errors else "no conversion strategy succeeded",
    )


def _convert_with_word_com(source_path: Path, pdf_path: Path) -> tuple[Path | None, str]:
    if source_path.suffix.lower() not in DOC_EXTENSIONS:
        return None, "word_com"
    try:
        import win32com.client  # type: ignore[import-not-found]
    except Exception as exc:
        raise RuntimeError(f"win32com unavailable: {exc}") from exc

    pdf_path.unlink(missing_ok=True)

    word = win32com.client.DispatchEx("Word.Application")
    word.Visible = False
    word.DisplayAlerts = 0
    document = None
    try:
        document = word.Documents.Open(str(source_path), ReadOnly=True, AddToRecentFiles=False)
        document.ExportAsFixedFormat(str(pdf_path), 17)
    finally:
        if document is not None:
            document.Close(False)
        word.Quit()
    return pdf_path, "word_com"


def _convert_with_libreoffice(source_path: Path, pdf_path: Path) -> tuple[Path | None, str]:
    executable = _find_libreoffice_executable()
    if executable is None:
        raise RuntimeError("LibreOffice executable was not found")

    pdf_path.unlink(missing_ok=True)

    with TemporaryDirectory(prefix="stage0_lo_profile_") as profile_dir:
        profile_uri = Path(profile_dir).resolve().as_uri()
        result = subprocess.run(
            [
                str(executable),
                f"-env:UserInstallation={profile_uri}",
                "--headless",
                "--convert-to",
                "pdf:writer_pdf_Export",
                "--outdir",
                str(source_path.parent),
                str(source_path),
            ],
            capture_output=True,
            text=True,
            check=False,
        )

    if result.returncode != 0 or not pdf_path.exists():
        raise RuntimeError((result.stderr or result.stdout or "LibreOffice conversion failed").strip())
    return pdf_path, "libreoffice"


def _find_libreoffice_executable() -> Path | None:
    for env_name in LIBREOFFICE_ENV_VARS:
        configured = os.environ.get(env_name, "").strip()
        if configured:
            candidate = Path(configured).expanduser()
            if candidate.exists():
                return candidate

    for name in ("soffice.com", "soffice", "libreoffice"):
        resolved = shutil.which(name)
        if resolved:
            return Path(resolved)

    for candidate in LIBREOFFICE_WINDOWS_CANDIDATES:
        if candidate.exists():
            return candidate
    return None


def _validate_generated_pdf(pdf_path: Path) -> None:
    if not pdf_path.exists():
        raise RuntimeError("generated PDF was not found")
    if pdf_path.stat().st_size <= 0:
        raise RuntimeError("generated PDF is empty")

    document = fitz.open(pdf_path)
    try:
        if document.page_count <= 0:
            raise RuntimeError("generated PDF has no pages")

        for page_index in _sample_page_indexes(document.page_count):
            page = document.load_page(page_index)
            if page.get_text("text").strip():
                return
            pixmap = page.get_pixmap(matrix=fitz.Matrix(0.5, 0.5), alpha=False)
            if pixmap.samples and min(pixmap.samples) < 245:
                return
    finally:
        document.close()

    raise RuntimeError("generated PDF appears visually blank")


def _sample_page_indexes(page_count: int) -> list[int]:
    indexes = {0, page_count - 1, page_count // 2}
    return sorted(index for index in indexes if 0 <= index < page_count)


def sanitize_name(name: str) -> str:
    cleaned = INVALID_FILENAME_CHARS.sub("_", name).strip().strip(".")
    return cleaned or "unnamed"
