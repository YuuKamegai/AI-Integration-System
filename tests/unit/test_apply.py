"""Deterministic search/replace applier."""

from __future__ import annotations

from pathlib import Path

import pytest

from ai_team.implementation.apply import (
    SearchReplaceError,
    apply_search_replace_edits,
)
from ai_team.implementation.diff import SearchReplaceEdit


def edit(path: str, search: str, replace: str) -> SearchReplaceEdit:
    return SearchReplaceEdit(path=path, search=search, replace=replace)


def write(root: Path, rel: str, text: str) -> None:
    target = root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")


def test_exact_unique_match_applies(tmp_path: Path) -> None:
    write(tmp_path, "app.py", "a = 1\nb = 2\nc = 3\n")
    created = apply_search_replace_edits(tmp_path, [edit("app.py", "b = 2\n", "b = 20\n")])
    assert created == []
    assert (tmp_path / "app.py").read_text(encoding="utf-8") == "a = 1\nb = 20\nc = 3\n"


def test_ambiguous_exact_match_hard_fails(tmp_path: Path) -> None:
    write(tmp_path, "app.py", "x = 1\nx = 1\n")
    with pytest.raises(SearchReplaceError, match="ambiguous"):
        apply_search_replace_edits(tmp_path, [edit("app.py", "x = 1\n", "x = 2\n")])
    # Nothing written on failure.
    assert (tmp_path / "app.py").read_text(encoding="utf-8") == "x = 1\nx = 1\n"


def test_no_match_hard_fails(tmp_path: Path) -> None:
    write(tmp_path, "app.py", "a = 1\n")
    with pytest.raises(SearchReplaceError, match="no unique match"):
        apply_search_replace_edits(tmp_path, [edit("app.py", "zzz = 9\n", "q = 0\n")])


def test_whitespace_tier_matches_when_trailing_whitespace_differs(tmp_path: Path) -> None:
    # File line has trailing spaces the model did not reproduce in `search`, so
    # the exact tier misses and the whitespace-normalized tier matches.
    write(tmp_path, "app.py", "a = 1   \nb = 2\n")
    created = apply_search_replace_edits(
        tmp_path, [edit("app.py", "a = 1\n", "a = 10\n")]
    )
    assert created == []
    # Tier 2 replaces the whole matched line with `replace` verbatim.
    assert (tmp_path / "app.py").read_text(encoding="utf-8") == "a = 10\nb = 2\n"


def test_new_file_created_with_empty_search(tmp_path: Path) -> None:
    created = apply_search_replace_edits(
        tmp_path, [edit("pkg/new.py", "", "print('hi')\n")]
    )
    assert created == ["pkg/new.py"]
    assert (tmp_path / "pkg" / "new.py").read_text(encoding="utf-8") == "print('hi')\n"


def test_empty_search_on_existing_file_hard_fails(tmp_path: Path) -> None:
    write(tmp_path, "app.py", "a = 1\n")
    with pytest.raises(SearchReplaceError, match="already exists"):
        apply_search_replace_edits(tmp_path, [edit("app.py", "", "b = 2\n")])


def test_pure_deletion(tmp_path: Path) -> None:
    write(tmp_path, "app.py", "keep = 1\ndrop = 2\n")
    apply_search_replace_edits(tmp_path, [edit("app.py", "drop = 2\n", "")])
    assert (tmp_path / "app.py").read_text(encoding="utf-8") == "keep = 1\n"


def test_noop_search_equals_replace_hard_fails(tmp_path: Path) -> None:
    write(tmp_path, "app.py", "a = 1\n")
    with pytest.raises(SearchReplaceError, match="no-op"):
        apply_search_replace_edits(tmp_path, [edit("app.py", "a = 1\n", "a = 1\n")])


def test_multiple_blocks_same_file_apply_in_order(tmp_path: Path) -> None:
    write(tmp_path, "app.py", "a = 1\nb = 2\n")
    apply_search_replace_edits(
        tmp_path,
        [edit("app.py", "a = 1\n", "a = 10\n"), edit("app.py", "b = 2\n", "b = 20\n")],
    )
    assert (tmp_path / "app.py").read_text(encoding="utf-8") == "a = 10\nb = 20\n"


def test_crlf_file_matched_and_newline_style_preserved(tmp_path: Path) -> None:
    (tmp_path / "app.py").write_bytes(b"a = 1\r\nb = 2\r\n")
    apply_search_replace_edits(tmp_path, [edit("app.py", "b = 2\n", "b = 3\n")])
    assert (tmp_path / "app.py").read_bytes() == b"a = 1\r\nb = 3\r\n"


def test_path_escape_hard_fails(tmp_path: Path) -> None:
    (tmp_path / "inside").mkdir()
    root = tmp_path / "inside"
    with pytest.raises(SearchReplaceError, match="escapes"):
        apply_search_replace_edits(root, [edit("../outside.py", "", "x\n")])


# ---------------------------------------------------------------------------
# Atomic phase-2 write / rollback tests (Fix #1)
# ---------------------------------------------------------------------------

def test_write_failure_rolls_back_existing_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """OSError on the second write must restore the first file to its original content."""
    write(tmp_path, "a.py", "x = 1\n")
    write(tmp_path, "b.py", "y = 2\n")

    call_count = 0
    original_write_text = Path.write_text

    def fake_write_text(
        self: Path,
        data: str,
        encoding: str | None = None,
        errors: str | None = None,
        newline: str | None = None,
    ) -> int:
        nonlocal call_count
        call_count += 1
        if call_count == 2:
            raise OSError("disk full")
        return original_write_text(  # type: ignore[call-arg]
            self, data, encoding=encoding, errors=errors, newline=newline
        )

    monkeypatch.setattr(Path, "write_text", fake_write_text)

    with pytest.raises(SearchReplaceError):
        apply_search_replace_edits(
            tmp_path,
            [edit("a.py", "x = 1\n", "x = 10\n"), edit("b.py", "y = 2\n", "y = 20\n")],
        )

    # a.py was written (call 1) but must be restored to original, not left as edited.
    assert (tmp_path / "a.py").read_text(encoding="utf-8") == "x = 1\n"


def test_write_failure_removes_newly_created_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """OSError on the second write must unlink the newly-created first file."""
    write(tmp_path, "existing.py", "a = 1\n")

    call_count = 0
    original_write_text = Path.write_text

    def fake_write_text(
        self: Path,
        data: str,
        encoding: str | None = None,
        errors: str | None = None,
        newline: str | None = None,
    ) -> int:
        nonlocal call_count
        call_count += 1
        if call_count == 2:
            raise OSError("disk full")
        return original_write_text(  # type: ignore[call-arg]
            self, data, encoding=encoding, errors=errors, newline=newline
        )

    monkeypatch.setattr(Path, "write_text", fake_write_text)

    with pytest.raises(SearchReplaceError):
        apply_search_replace_edits(
            tmp_path,
            [
                edit("new_file.py", "", "content = 1\n"),
                edit("existing.py", "a = 1\n", "a = 10\n"),
            ],
        )

    # new_file.py was created (call 1 succeeded) but must be removed on rollback.
    assert not (tmp_path / "new_file.py").exists()
