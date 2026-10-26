"""Resolve versioned Prom portal category seed files."""

from __future__ import annotations

from pathlib import Path

_CANDIDATE_REL = Path("migrations") / "data" / "prom" / "portal_categories_seed.json"
_CABINET_REL = Path("migrations") / "data" / "prom" / "portal_categories_cabinet.json"


def _walk_up(start: Path) -> list[Path]:
    parts = [start, *start.parents]
    return parts


def resolve_repo_root() -> Path:
    """Find repository root (directory containing ``migrations/``)."""
    anchor = Path(__file__).resolve()
    seen: set[Path] = set()
    for base in _walk_up(anchor) + _walk_up(Path.cwd()):
        if base in seen:
            continue
        seen.add(base)
        if (base / "migrations").is_dir():
            return base
    raise FileNotFoundError("Could not locate repository root (migrations/)")


def resolve_repo_file(relative: Path) -> Path:
    """Find ``relative`` by walking up from this module and cwd."""
    anchor = Path(__file__).resolve()
    seen: set[Path] = set()
    for base in _walk_up(anchor) + _walk_up(Path.cwd()):
        if base in seen:
            continue
        seen.add(base)
        candidate = base / relative
        if candidate.is_file():
            return candidate
    raise FileNotFoundError(f"Could not locate {relative}")


def default_seed_path() -> Path:
    try:
        return resolve_repo_file(_CANDIDATE_REL)
    except FileNotFoundError:
        return resolve_repo_root() / _CANDIDATE_REL


def default_cabinet_seed_path() -> Path:
    try:
        return resolve_repo_file(_CABINET_REL)
    except FileNotFoundError:
        return resolve_repo_root() / _CABINET_REL


__all__ = [
    "default_cabinet_seed_path",
    "default_seed_path",
    "resolve_repo_file",
    "resolve_repo_root",
]
