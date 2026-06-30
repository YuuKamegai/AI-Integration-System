"""Slice 3 — deterministic repository file enumeration.

File lists come from the filesystem, never from an LLM (CLAUDE.md §2). Hidden
files/dirs, configured exclude dirs/extensions, ``.env*`` and oversized files are
skipped so secrets and binaries never reach the model.
"""

from __future__ import annotations

from pathlib import Path

from ..fsguard import escapes_root
from .settings import AgentSettings


def _is_secret_name(name: str) -> bool:
    return name == ".env" or name.startswith(".env.")


def list_files(root: Path, settings: AgentSettings) -> list[str]:
    """Return sorted relative POSIX paths of collectable text files under ``root``."""
    exclude_dirs = set(settings.exclude_dirs)
    exclude_exts = {e.lower() for e in settings.exclude_extensions}
    results: list[str] = []

    for path in root.rglob("*"):
        if not path.is_file():
            continue
        # Never enumerate files reached via a symlink that escapes the root
        # (a leaf link or a symlinked directory pointing outside).
        if path.is_symlink() or escapes_root(path, root):
            continue
        rel_parts = path.relative_to(root).parts
        # skip if any path segment is hidden, a secret, or an excluded dir
        if any(part.startswith(".") for part in rel_parts[:-1]):
            continue
        if any(part in exclude_dirs for part in rel_parts[:-1]):
            continue
        name = path.name
        if name.startswith(".") and not _is_secret_name(name):
            continue
        if _is_secret_name(name):
            continue
        if path.suffix.lower() in exclude_exts:
            continue
        try:
            if path.stat().st_size > settings.max_file_bytes:
                continue
        except OSError:
            continue
        results.append("/".join(rel_parts))

    return sorted(results)
