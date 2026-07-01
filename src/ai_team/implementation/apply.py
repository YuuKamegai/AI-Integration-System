"""Deterministic search/replace application for local implementer edits.

The implementer model emits ``{path, search, replace}`` blocks instead of a
unified diff or a full-file rewrite. This module resolves each block against the
file with a two-tier match (exact substring, then whitespace-normalized line
block), computes every new file's content in memory, and writes only if *all*
blocks resolve to a unique target. Any non-unique / no match / new-file-exists /
no-op raises ``SearchReplaceError`` with a precise reason — never a silent guess.
"""

from __future__ import annotations

from pathlib import Path

from ..fsguard import escapes_root
from .diff import SearchReplaceEdit


class SearchReplaceError(Exception):
    """Raised when a search/replace edit cannot be applied deterministically."""


def apply_search_replace_edits(worktree: Path, edits: list[SearchReplaceEdit]) -> list[str]:
    """Apply edits in order; return newly-created relative posix paths.

    Two-phase: resolve every block in memory first (raising on any failure so no
    partial write happens), then commit all buffers to disk.
    """
    root = worktree.resolve()
    buffers: dict[Path, str | None] = {}
    eols: dict[Path, str] = {}
    order: list[Path] = []
    created_flag: dict[Path, bool] = {}
    originals: dict[Path, str | None] = {}

    for index, edit in enumerate(edits):
        target = (root / edit.path).resolve()
        if escapes_root(target, root):
            raise SearchReplaceError(f"path {edit.path!r}: escapes the worktree")
        if target not in buffers:
            order.append(target)
            if target.exists():
                if not target.is_file():
                    raise SearchReplaceError(f"path {edit.path!r}: not a regular file")
                try:
                    raw = target.read_text(encoding="utf-8")
                except (OSError, UnicodeDecodeError) as exc:
                    raise SearchReplaceError(
                        f"path {edit.path!r}: cannot read as UTF-8 text: {exc}"
                    ) from exc
                originals[target] = raw  # save original text before any normalisation
                eols[target] = _detect_eol(raw)
                buffers[target] = raw.replace("\r\n", "\n")
                created_flag[target] = False
            else:
                eols[target] = "\n"
                buffers[target] = None
                created_flag[target] = True
                originals[target] = None
        try:
            buffers[target] = _apply_one(edit.search, edit.replace, buffers[target])
        except SearchReplaceError as exc:
            raise SearchReplaceError(f"path {edit.path}, block {index}: {exc}") from exc

    created: list[str] = []
    try:
        for target in order:
            text = buffers[target]
            if text is None:  # pragma: no cover - defensive; resolved above
                raise SearchReplaceError("internal: unresolved buffer")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(_restore_eol(text, eols[target]), encoding="utf-8")
            if created_flag[target]:
                created.append(target.relative_to(root).as_posix())
    except OSError as exc:
        # Roll back every target: remove newly-created files; restore existing ones.
        for rb_target in order:
            try:
                if created_flag[rb_target]:
                    if rb_target.exists():
                        rb_target.unlink()
                else:
                    orig = originals[rb_target]
                    if orig is not None:
                        rb_target.write_text(orig, encoding="utf-8")
            except OSError:
                pass  # best-effort; leave worktree for human inspection
        raise SearchReplaceError(f"failed to write {target}: {exc}") from exc
    return created


def _apply_one(search: str, replace: str, current: str | None) -> str:
    if search == "":
        if current is not None:
            raise SearchReplaceError("empty search but file already exists")
        if replace == "":
            raise SearchReplaceError("empty search and empty replace (no-op)")
        return replace.replace("\r\n", "\n")
    if current is None:
        raise SearchReplaceError("search given but file does not exist")

    search_lf = search.replace("\r\n", "\n")
    replace_lf = replace.replace("\r\n", "\n")
    if search_lf == replace_lf:
        raise SearchReplaceError("search equals replace (no-op)")

    occurrences = current.count(search_lf)
    if occurrences == 1:
        return current.replace(search_lf, replace_lf)
    if occurrences > 1:
        raise SearchReplaceError(f"{occurrences} exact matches (ambiguous)")
    return _match_normalized(current, search_lf, replace_lf)


def _match_normalized(current: str, search_lf: str, replace_lf: str) -> str:
    cur_lines = current.split("\n")
    search_lines = _strip_trailing_blank(search_lf.split("\n"))
    if not search_lines:
        raise SearchReplaceError("no unique match (search blank after normalization)")
    norm_search = [line.strip() for line in search_lines]
    window = len(search_lines)
    starts = [
        i
        for i in range(0, len(cur_lines) - window + 1)
        if [line.strip() for line in cur_lines[i : i + window]] == norm_search
    ]
    if len(starts) != 1:
        raise SearchReplaceError(
            f"no unique match ({len(starts)} whitespace-normalized)"
        )
    start = starts[0]
    replace_lines = _strip_trailing_blank(replace_lf.split("\n"))
    new_lines = cur_lines[:start] + replace_lines + cur_lines[start + window :]
    return "\n".join(new_lines)


def _strip_trailing_blank(lines: list[str]) -> list[str]:
    out = list(lines)
    while out and out[-1] == "":
        out.pop()
    return out


def _detect_eol(raw: str) -> str:
    return "\r\n" if "\r\n" in raw else "\n"


def _restore_eol(text_lf: str, eol: str) -> str:
    return text_lf.replace("\n", "\r\n") if eol == "\r\n" else text_lf
