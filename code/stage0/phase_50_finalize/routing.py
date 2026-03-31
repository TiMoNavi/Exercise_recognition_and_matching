from __future__ import annotations

import shutil
from pathlib import Path


def ensure_clean_dir(path: Path, trash_root: Path) -> None:
    if path.exists():
        trash_target = unique_destination(trash_root / path.name)
        path.rename(trash_target)
    path.mkdir(parents=True, exist_ok=True)


def move_to_category(source_path: Path, category_dir: Path) -> Path:
    category_dir.mkdir(parents=True, exist_ok=True)
    destination = unique_destination(category_dir / source_path.name)
    source_path.rename(destination)
    return destination


def move_to_trash(source_path: Path, trash_root: Path) -> Path:
    trash_root.mkdir(parents=True, exist_ok=True)
    destination = unique_destination(trash_root / source_path.name)
    source_path.rename(destination)
    return destination


def unique_destination(path: Path) -> Path:
    if not path.exists():
        return path
    stem = path.stem
    suffix = path.suffix
    counter = 1
    while True:
        candidate = path.with_name(f"{stem}_{counter}{suffix}")
        if not candidate.exists():
            return candidate
        counter += 1


def move_artifact(source_path: Path, destination_path: Path) -> Path:
    destination_path.parent.mkdir(parents=True, exist_ok=True)
    if destination_path.exists():
        if destination_path.is_dir():
            shutil.rmtree(destination_path)
        else:
            destination_path.unlink()
    source_path.rename(destination_path)
    return destination_path
