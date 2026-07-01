"""Unified-diff parsing and pre-apply policy checks."""

from __future__ import annotations

import fnmatch
import re
import shlex
from pathlib import PurePosixPath

from pydantic import BaseModel, ConfigDict, Field

from ..domain import TaskContract

_DIFF_GIT_RE = re.compile(r"^diff --git\s+(.+?)\s+(.+)$")


def count_changed_diff_lines(diff_text: str) -> int:
    """Count added/removed lines in a unified diff, excluding file headers.

    Shared by the diff policy check and the validation pipeline so a single
    definition decides diff size everywhere. ``+++``/``---`` file headers are
    excluded; ``@@`` hunk headers and context lines are not counted.
    """
    count = 0
    for line in diff_text.splitlines():
        if line.startswith(("+++", "---")):
            continue
        if line.startswith(("+", "-")):
            count += 1
    return count


class DiffPolicyError(Exception):
    """Raised when a model-produced diff violates local implementation policy."""


class FileEdit(BaseModel):
    """One full-file replacement produced by the implementer model.

    The model emits the *entire* new file content rather than a unified diff;
    the orchestrator writes it and derives the real diff deterministically with
    ``git``. This removes the line-number arithmetic that small local models get
    wrong (missing ``-`` lines, miscounted ``@@`` headers).
    """

    model_config = ConfigDict(extra="forbid")

    path: str
    content: str


class SearchReplaceEdit(BaseModel):
    """One anchor-based edit produced by the implementer model.

    ``search`` is a verbatim snippet to locate in the file (empty == create a new
    file); ``replace`` is what to put in its place (empty == pure deletion). The
    orchestrator locates ``search`` deterministically — no line numbers — and
    derives the real diff with ``git`` afterwards.
    """

    model_config = ConfigDict(extra="forbid")

    path: str
    search: str
    replace: str


def validate_edit_targets(contract: TaskContract, edits: list[FileEdit]) -> None:
    """Validate full-file edit *targets* against contract policy before writing.

    Checks path safety and file scope only. Diff size (``max_diff_lines``) is
    not knowable until the edits are written and diffed, so it is enforced by
    the deterministic validation pipeline, not here.
    """
    if not edits:
        raise DiffPolicyError("no file edits provided")

    paths = [edit.path for edit in edits]
    for path in paths:
        _validate_relative_path(path)

    normalized = [p.replace("\\", "/") for p in paths]
    duplicates = sorted({p for p in normalized if normalized.count(p) > 1})
    if duplicates:
        raise DiffPolicyError(f"duplicate edit paths: {', '.join(duplicates)}")

    violations: list[str] = []
    if len(normalized) > contract.limits.max_changed_files:
        violations.append(
            f"{len(normalized)} changed files exceeds limit "
            f"{contract.limits.max_changed_files}"
        )
    forbidden = [p for p in normalized if _matches_any(p, contract.forbidden_files)]
    if forbidden:
        violations.append(f"forbidden files changed: {', '.join(forbidden)}")
    if contract.allowed_files:
        outside = [p for p in normalized if not _matches_any(p, contract.allowed_files)]
        if outside:
            violations.append(f"files outside allowed scope: {', '.join(outside)}")
    if violations:
        raise DiffPolicyError("; ".join(violations))


def validate_search_replace_targets(
    contract: TaskContract, edits: list["SearchReplaceEdit"]
) -> None:
    """Validate edit *targets* against contract policy before applying.

    Path safety and file scope only. Duplicate paths are allowed (multiple blocks
    may edit one file); count / forbidden / allowed-scope checks operate on the
    set of distinct paths. Diff size is enforced post-apply by the pipeline.
    """
    if not edits:
        raise DiffPolicyError("no file edits provided")
    for edit in edits:
        _validate_relative_path(edit.path)

    distinct = sorted({edit.path.replace("\\", "/") for edit in edits})
    violations: list[str] = []
    if len(distinct) > contract.limits.max_changed_files:
        violations.append(
            f"{len(distinct)} changed files exceeds limit "
            f"{contract.limits.max_changed_files}"
        )
    forbidden = [p for p in distinct if _matches_any(p, contract.forbidden_files)]
    if forbidden:
        violations.append(f"forbidden files changed: {', '.join(forbidden)}")
    if contract.allowed_files:
        outside = [p for p in distinct if not _matches_any(p, contract.allowed_files)]
        if outside:
            violations.append(f"files outside allowed scope: {', '.join(outside)}")
    if violations:
        raise DiffPolicyError("; ".join(violations))


class ParsedDiff(BaseModel):
    """Paths and sizes extracted from a unified diff."""

    model_config = ConfigDict(extra="forbid")

    changed_files: list[str] = Field(default_factory=list)
    deleted_files: list[str] = Field(default_factory=list)
    changed_lines: int = 0


def parse_unified_diff(diff_text: str) -> ParsedDiff:
    """Parse paths and changed-line counts from a unified diff."""
    if not diff_text.strip():
        raise DiffPolicyError("empty unified diff")

    changed: set[str] = set()
    deleted: set[str] = set()
    previous_minus: str | None = None

    for line in diff_text.splitlines():
        if line.startswith(("+++", "---")):
            path = _header_path(line[4:].strip())
            if line.startswith("---"):
                previous_minus = path
            elif path is None and previous_minus is not None:
                deleted.add(previous_minus)
            elif path is not None:
                changed.add(path)
            continue

        match = _DIFF_GIT_RE.match(line)
        if match:
            for token in match.groups():
                path = _header_path(token)
                if path is not None:
                    changed.add(path)
            previous_minus = None
            continue

    if not changed and not deleted:
        raise DiffPolicyError("diff contains no changed file headers")
    for path in changed | deleted:
        _validate_relative_path(path)
    return ParsedDiff(
        changed_files=sorted(changed | deleted),
        deleted_files=sorted(deleted),
        changed_lines=count_changed_diff_lines(diff_text),
    )


def enforce_diff_policy(contract: TaskContract, parsed: ParsedDiff) -> None:
    """Apply Task Contract file and size policy before touching the worktree."""
    violations: list[str] = []
    if len(parsed.changed_files) > contract.limits.max_changed_files:
        violations.append(
            f"{len(parsed.changed_files)} changed files exceeds limit "
            f"{contract.limits.max_changed_files}"
        )
    if parsed.changed_lines > contract.limits.max_diff_lines:
        violations.append(
            f"{parsed.changed_lines} changed diff lines exceeds limit "
            f"{contract.limits.max_diff_lines}"
        )
    forbidden = [
        path for path in parsed.changed_files if _matches_any(path, contract.forbidden_files)
    ]
    if forbidden:
        violations.append(f"forbidden files changed: {', '.join(forbidden)}")
    if contract.allowed_files:
        outside = [
            path for path in parsed.changed_files if not _matches_any(path, contract.allowed_files)
        ]
        if outside:
            violations.append(f"files outside allowed scope: {', '.join(outside)}")
    deleted_tests = [path for path in parsed.deleted_files if _is_test_file(path)]
    if deleted_tests:
        violations.append(f"existing test deletion: {', '.join(deleted_tests)}")
    if violations:
        raise DiffPolicyError("; ".join(violations))


def _header_path(raw: str) -> str | None:
    token = raw.split("\t", 1)[0].strip()
    if not token:
        return None
    try:
        parts = shlex.split(token, posix=True)
    except ValueError:
        parts = [token.strip('"')]
    token = parts[0] if parts else token.strip('"')
    if token == "/dev/null":
        return None
    if token.startswith(("a/", "b/")):
        token = token[2:]
    return token.replace("\\", "/")


def _validate_relative_path(path: str) -> None:
    normalized = path.replace("\\", "/")
    posix = PurePosixPath(normalized)
    if posix.is_absolute() or normalized.startswith("/"):
        raise DiffPolicyError(f"diff path must be relative: {path!r}")
    if ".." in posix.parts:
        raise DiffPolicyError(f"diff path traversal is not allowed: {path!r}")


def _matches_any(path: str, patterns: list[str]) -> bool:
    normalized = path.replace("\\", "/")
    return any(fnmatch.fnmatch(normalized, pattern.replace("\\", "/")) for pattern in patterns)


def _is_test_file(path: str) -> bool:
    normalized = path.replace("\\", "/")
    name = PurePosixPath(normalized).name
    return (
        normalized.startswith("tests/")
        or name.startswith("test_")
        or name.endswith("_test.py")
        or ".test." in name
        or ".spec." in name
    )
