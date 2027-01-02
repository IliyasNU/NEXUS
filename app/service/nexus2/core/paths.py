"""Which folder a path really means. Text says little on Windows: case, 8.3 names, junctions, `\\\\?\\`."""

from __future__ import annotations

import os
from pathlib import Path

from .util import AppError


def final(path: str) -> Path:
    """The folder as Windows knows it, after all links."""
    if not path.strip() or not os.path.isabs(path):
        raise AppError(422, "path_not_absolute", "Нужен полный путь к папке.")
    try:
        real = Path(_plain(os.path.realpath(path, strict=True)))
        is_folder = real.is_dir()
    except (OSError, ValueError):
        raise AppError(404, "folder_not_found", "Такой папки нет или она недоступна.") from None
    if not is_folder:
        raise AppError(422, "not_a_folder", "Это файл, а нужна папка.")
    return real


def _plain(path: str) -> str:
    """Without `\\\\?\\`, which Python keeps if it was given: the same folder would have two names."""
    if path.startswith("\\\\?\\UNC\\"):
        return "\\\\" + path[8:]
    return path.removeprefix("\\\\?\\")


def key(path: Path) -> str:
    """Equal for equal folders."""
    return os.path.normcase(str(path)).rstrip("\\/")


def overlap(a: str, b: str) -> bool:
    """Whether two keys are the same folder or one lies inside the other."""
    return a == b or a.startswith(b + os.sep) or b.startswith(a + os.sep)


def refuse_too_wide(path: Path, data: Path) -> None:
    """An agent may change everything in a project, so a project cannot be a whole disk or the profile of the user."""
    here = key(path)
    wide = [Path(path.anchor), Path.home(), *([Path(root)] if (root := os.environ.get("SYSTEMROOT")) else [])]
    if any(key(w) == here or key(w).startswith(here + os.sep) for w in wide):
        raise AppError(422, "folder_too_wide", "Эта папка слишком большая для проекта. Выберите папку внутри неё.")
    if overlap(here, key(data)):
        raise AppError(422, "folder_of_nexus", "В этой папке NEXUS хранит чаты. Выберите другую.")
