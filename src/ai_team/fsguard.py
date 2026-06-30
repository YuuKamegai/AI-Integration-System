"""Filesystem boundary helpers (cross-cutting hardening).

Keep file access inside an allowed root, even when symlinks are involved, so a
planted symlink (a leaf pointing outside, or a symlinked directory) cannot leak
files from outside a worktree into an LLM's context. Used by deterministic
file enumeration (read-only agents) and implementer context gathering.

The checks fail closed: a path that cannot be resolved is treated as escaping.
"""

from __future__ import annotations

from pathlib import Path


def is_within(path: Path, root: Path) -> bool:
    """True if ``path`` is ``root`` or lives underneath it (lexical check)."""
    try:
        path.relative_to(root)
    except ValueError:
        return False
    return True


def escapes_root(path: Path, root: Path) -> bool:
    """True if ``path`` resolves (following symlinks) outside ``root``.

    A path that cannot be resolved (broken link, permission error) is treated as
    escaping so the caller skips it rather than risk reading outside the root.
    """
    try:
        resolved = path.resolve()
        resolved_root = root.resolve()
    except OSError:
        return True
    return not is_within(resolved, resolved_root)
