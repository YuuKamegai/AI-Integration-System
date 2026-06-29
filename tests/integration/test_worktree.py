"""Slice 4 — Git Worktree Manager integration tests (real git subprocesses)."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from typer.testing import CliRunner

from ai_team.cli import app
from ai_team.git.worktree import WorktreeError, WorktreeManager

runner = CliRunner()


def _git(repo: Path, *args: str) -> str:
    out = subprocess.run(
        ["git", *args],
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
    )
    return out.stdout.strip()


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A fresh git repo with one commit on the default branch."""
    root = tmp_path / "project"
    root.mkdir()
    _git(root, "init", "-b", "main")
    _git(root, "config", "user.email", "test@example.com")
    _git(root, "config", "user.name", "Test")
    (root / "README.md").write_text("hello\n", encoding="utf-8")
    _git(root, "add", "README.md")
    _git(root, "commit", "-m", "initial")
    return root


def test_create_makes_isolated_worktree_and_branch(repo: Path) -> None:
    mgr = WorktreeManager(repo)
    info = mgr.create("TASK-001")

    assert info.task_id == "TASK-001"
    assert info.branch == "ai/TASK-001"
    assert info.path == (repo / ".worktrees" / "TASK-001").resolve()
    assert info.path.is_dir()
    # base commit recorded == current HEAD of the repo
    assert info.base_commit == _git(repo, "rev-parse", "HEAD")
    # the new branch exists and points at base commit
    assert _git(repo, "rev-parse", "ai/TASK-001") == info.base_commit


def test_create_does_not_touch_main_working_dir(repo: Path) -> None:
    mgr = WorktreeManager(repo)
    mgr.create("TASK-001")
    # README untouched, no new tracked changes in the main working tree
    assert (repo / "README.md").read_text(encoding="utf-8") == "hello\n"
    assert _git(repo, "status", "--porcelain") == ""


def test_create_rejects_non_git_directory(tmp_path: Path) -> None:
    plain = tmp_path / "plain"
    plain.mkdir()
    mgr = WorktreeManager(plain)
    with pytest.raises(WorktreeError, match="not a git repository"):
        mgr.create("TASK-001")


def test_create_rejects_dirty_base_branch(repo: Path) -> None:
    (repo / "README.md").write_text("edited\n", encoding="utf-8")
    mgr = WorktreeManager(repo)
    with pytest.raises(WorktreeError, match="not clean"):
        mgr.create("TASK-001")


def test_create_rejects_duplicate_task_id(repo: Path) -> None:
    mgr = WorktreeManager(repo)
    mgr.create("TASK-001")
    with pytest.raises(WorktreeError, match="already exists"):
        mgr.create("TASK-001")


def test_status_reports_tracked_and_untracked_changes(repo: Path) -> None:
    mgr = WorktreeManager(repo)
    info = mgr.create("TASK-001")
    # modify a tracked file and add an untracked one inside the worktree
    (info.path / "README.md").write_text("changed\n", encoding="utf-8")
    (info.path / "new.py").write_text("print('hi')\n", encoding="utf-8")

    status = mgr.status("TASK-001")
    assert status.is_dirty is True
    assert "README.md" in status.changed_files
    assert "new.py" in status.changed_files  # untracked counted
    # diff text includes both the tracked edit and the untracked file contents
    assert "changed" in status.diff_text
    assert "print('hi')" in status.diff_text


def test_status_clean_when_no_changes(repo: Path) -> None:
    mgr = WorktreeManager(repo)
    mgr.create("TASK-001")
    status = mgr.status("TASK-001")
    assert status.is_dirty is False
    assert status.changed_files == []


def test_list_returns_task_ids(repo: Path) -> None:
    mgr = WorktreeManager(repo)
    mgr.create("TASK-001")
    mgr.create("TASK-002")
    assert sorted(mgr.list()) == ["TASK-001", "TASK-002"]


def test_main_dirty_paths_detects_out_of_worktree_write(repo: Path) -> None:
    mgr = WorktreeManager(repo)
    mgr.create("TASK-001")
    assert mgr.main_dirty_paths() == []
    # an agent that escaped its worktree and wrote into the main checkout
    (repo / "leak.txt").write_text("oops\n", encoding="utf-8")
    assert "leak.txt" in mgr.main_dirty_paths()


def test_cleanup_removes_worktree_and_branch(repo: Path) -> None:
    mgr = WorktreeManager(repo)
    info = mgr.create("TASK-001")
    mgr.cleanup("TASK-001")
    assert not info.path.exists()
    assert mgr.list() == []
    # branch is gone too
    branches = _git(repo, "branch", "--list", "ai/TASK-001")
    assert branches == ""


def test_cleanup_unknown_task_is_error(repo: Path) -> None:
    mgr = WorktreeManager(repo)
    with pytest.raises(WorktreeError, match="no worktree"):
        mgr.cleanup("TASK-404")


def test_cleanup_orphans_removes_stale_worktree_dirs(repo: Path) -> None:
    mgr = WorktreeManager(repo)
    info = mgr.create("TASK-001")
    # simulate a crash: the worktree dir survives but git's registration is gone
    _git(repo, "worktree", "remove", "--force", str(info.path))
    info.path.mkdir(parents=True, exist_ok=True)
    (info.path / "leftover.txt").write_text("stale\n", encoding="utf-8")

    removed = mgr.cleanup_orphans()
    assert "TASK-001" in removed
    assert not info.path.exists()


def test_worktree_cli_create_status_list_and_cleanup(repo: Path) -> None:
    create = runner.invoke(app, ["worktree", "create", "TASK-001", "--repo", str(repo)])
    assert create.exit_code == 0, create.output
    assert "branch: ai/TASK-001" in create.output
    assert "base_commit:" in create.output

    worktree = repo / ".worktrees" / "TASK-001"
    (worktree / "README.md").write_text("changed\n", encoding="utf-8")
    (worktree / "new.py").write_text("print('hi')\n", encoding="utf-8")

    status = runner.invoke(app, ["worktree", "status", "TASK-001", "--repo", str(repo)])
    assert status.exit_code == 0, status.output
    assert "dirty: True" in status.output
    assert "README.md" in status.output
    assert "new.py" in status.output

    listed = runner.invoke(app, ["worktree", "list", "--repo", str(repo)])
    assert listed.exit_code == 0, listed.output
    assert "TASK-001" in listed.output

    cleanup = runner.invoke(
        app, ["worktree", "cleanup", "TASK-001", "--repo", str(repo), "--force"]
    )
    assert cleanup.exit_code == 0, cleanup.output
    assert not worktree.exists()
