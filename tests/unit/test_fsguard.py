"""Filesystem boundary helpers (cross-cutting hardening)."""

from __future__ import annotations

from pathlib import Path

from ai_team.fsguard import escapes_root, is_within


def test_is_within_accepts_nested_path(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    (root / "src").mkdir(parents=True)
    assert is_within(root / "src" / "app.py", root) is True


def test_is_within_rejects_sibling_path(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    outside = tmp_path / "other" / "x.py"
    assert is_within(outside, root) is False


def test_escapes_root_false_for_real_child(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    child = root / "app.py"
    root.mkdir()
    child.write_text("x\n", encoding="utf-8")
    assert escapes_root(child, root) is False


def test_escapes_root_true_for_outside_path(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    outside = tmp_path / "secret.txt"
    outside.write_text("secret\n", encoding="utf-8")
    assert escapes_root(outside, root) is True


def test_escapes_root_true_for_parent_traversal(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    (root / "src").mkdir(parents=True)
    assert escapes_root(root / "src" / ".." / ".." / "secret.txt", root) is True
