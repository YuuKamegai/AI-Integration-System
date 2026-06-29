"""Slice 4 — Git Worktree Manager.

Isolates agent-driven code changes in a per-task git worktree
(``.worktrees/TASK-ID`` on branch ``ai/TASK-ID``) so the main working directory
is never touched. All git invocations are ``shell=False`` argv lists with a
timeout; never an arbitrary shell string.
"""

from __future__ import annotations

import shutil
import subprocess
from builtins import list as builtins_list
from pathlib import Path

from pydantic import BaseModel

_GIT_TIMEOUT = 60
_BRANCH_PREFIX = "ai/"
_WORKTREES_DIRNAME = ".worktrees"


class WorktreeError(Exception):
    """Raised when a worktree operation cannot be performed safely."""


class WorktreeInfo(BaseModel):
    """Metadata describing a created worktree."""

    task_id: str
    branch: str
    path: Path
    base_branch: str
    base_commit: str


class WorktreeStatus(BaseModel):
    """Post-run state of a worktree: changed files (incl. untracked) and diff."""

    task_id: str
    is_dirty: bool
    changed_files: list[str]
    diff_text: str


class WorktreeManager:
    """Creates, inspects, and cleans up per-task git worktrees."""

    def __init__(self, repo_root: Path) -> None:
        self._repo_root = repo_root.resolve()
        self._worktrees_dir = self._repo_root / _WORKTREES_DIRNAME

    # -- helpers ---------------------------------------------------------------

    @property
    def repo_root(self) -> Path:
        return self._repo_root

    @property
    def worktrees_dir(self) -> Path:
        return self._worktrees_dir

    def _git(self, *args: str, cwd: Path | None = None) -> str:
        try:
            out = subprocess.run(
                ["git", *args],
                cwd=cwd or self._repo_root,
                capture_output=True,
                text=True,
                timeout=_GIT_TIMEOUT,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise WorktreeError(f"git {' '.join(args)} failed to start: {exc}") from exc
        if out.returncode != 0:
            detail = out.stderr.strip() or out.stdout.strip()
            raise WorktreeError(f"git {' '.join(args)} failed: {detail}")
        return out.stdout.rstrip("\n")

    def _ensure_worktrees_ignored(self) -> None:
        """Register ``.worktrees/`` in ``.git/info/exclude`` so the worktree dir
        never appears as a change in the main working tree. Uses the local,
        untracked exclude file rather than a tracked ``.gitignore`` (which would
        itself dirty the working directory)."""
        git_dir = Path(self._git("rev-parse", "--git-dir"))
        if not git_dir.is_absolute():
            git_dir = (self._repo_root / git_dir).resolve()
        exclude = git_dir / "info" / "exclude"
        entry = f"/{_WORKTREES_DIRNAME}/"
        existing = exclude.read_text(encoding="utf-8") if exclude.exists() else ""
        if entry in existing.splitlines():
            return
        exclude.parent.mkdir(parents=True, exist_ok=True)
        prefix = "" if existing == "" or existing.endswith("\n") else "\n"
        with exclude.open("a", encoding="utf-8") as fh:
            fh.write(f"{prefix}{entry}\n")

    def _ensure_git_repo(self) -> None:
        try:
            inside = self._git("rev-parse", "--is-inside-work-tree")
        except WorktreeError as exc:
            raise WorktreeError(f"{self._repo_root} is not a git repository") from exc
        if inside != "true":
            raise WorktreeError(f"{self._repo_root} is not a git working tree")

    def _current_branch(self) -> str:
        return self._git("rev-parse", "--abbrev-ref", "HEAD")

    def _branch_name(self, task_id: str) -> str:
        return f"{_BRANCH_PREFIX}{task_id}"

    def _worktree_path(self, task_id: str) -> Path:
        return self._worktrees_dir / task_id

    # -- create ----------------------------------------------------------------

    def create(self, task_id: str, *, base_branch: str | None = None) -> WorktreeInfo:
        """Create an isolated worktree + ``ai/TASK-ID`` branch for ``task_id``."""
        self._ensure_git_repo()
        self._ensure_worktrees_ignored()

        base = base_branch or self._current_branch()
        dirty = self._git("status", "--porcelain")
        if dirty:
            raise WorktreeError(
                f"base branch {base!r} is not clean; commit or stash changes first"
            )

        path = self._worktree_path(task_id)
        branch = self._branch_name(task_id)
        if path.exists():
            raise WorktreeError(f"worktree already exists for task {task_id!r}: {path}")

        base_commit = self._git("rev-parse", base)
        self._worktrees_dir.mkdir(parents=True, exist_ok=True)
        self._git("worktree", "add", "-b", branch, str(path), base_commit)

        return WorktreeInfo(
            task_id=task_id,
            branch=branch,
            path=path.resolve(),
            base_branch=base,
            base_commit=base_commit,
        )

    # -- inspection ------------------------------------------------------------

    @staticmethod
    def _porcelain_paths(porcelain: str) -> list[str]:
        """Parse ``git status --porcelain`` paths (handles ``orig -> new`` renames)."""
        paths: list[str] = []
        for line in porcelain.splitlines():
            if not line:
                continue
            rest = line[3:].strip().strip('"')
            if " -> " in rest:
                rest = rest.split(" -> ", 1)[1].strip().strip('"')
            paths.append(rest)
        return paths

    def _registered_worktrees(self) -> dict[str, Path]:
        """Map task_id -> path for git-registered worktrees under ``worktrees_dir``."""
        out = self._git("worktree", "list", "--porcelain")
        result: dict[str, Path] = {}
        wt_dir = self._worktrees_dir.resolve()
        for line in out.splitlines():
            if not line.startswith("worktree "):
                continue
            path = Path(line[len("worktree ") :]).resolve()
            if path.parent == wt_dir:
                result[path.name] = path
        return result

    def _require_worktree(self, task_id: str) -> Path:
        path = self._worktree_path(task_id)
        if task_id not in self._registered_worktrees() and not path.exists():
            raise WorktreeError(f"no worktree for task {task_id!r}")
        return path

    def status(self, task_id: str) -> WorktreeStatus:
        """Return changed files (incl. untracked) and a unified diff for the worktree."""
        path = self._require_worktree(task_id)
        porcelain = self._git("status", "--porcelain", cwd=path)
        changed = self._porcelain_paths(porcelain)

        diff_parts: list[str] = []
        tracked = self._git("diff", "HEAD", cwd=path)
        if tracked:
            diff_parts.append(tracked)
        # Untracked files do not appear in ``git diff``; append their contents so
        # the recorded diff reflects the full change set.
        for rel in self._porcelain_paths(
            self._git("status", "--porcelain", "--untracked-files=all", cwd=path)
        ):
            fpath = path / rel
            if (path / ".git").exists() and fpath.exists() and fpath.is_file():
                porc_line = self._git(
                    "status", "--porcelain", "--", rel, cwd=path
                )
                if porc_line.startswith("??"):
                    diff_parts.append(self._render_untracked(rel, fpath))

        return WorktreeStatus(
            task_id=task_id,
            is_dirty=bool(changed),
            changed_files=changed,
            diff_text="\n".join(diff_parts),
        )

    @staticmethod
    def _render_untracked(rel: str, fpath: Path) -> str:
        try:
            content = fpath.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            return f"diff --git a/{rel} b/{rel}\n(new binary or unreadable file)\n"
        body = "".join(f"+{ln}\n" for ln in content.splitlines())
        return (
            f"diff --git a/{rel} b/{rel}\n"
            f"new file\n"
            f"--- /dev/null\n"
            f"+++ b/{rel}\n"
            f"{body}"
        )

    def list(self) -> list[str]:
        """Return task ids for git-registered worktrees under ``worktrees_dir``."""
        return list(self._registered_worktrees().keys())

    def main_dirty_paths(self) -> builtins_list[str]:
        """Paths changed in the main working tree (detects out-of-worktree writes).

        ``.worktrees/`` is excluded via ``.git/info/exclude``, so a non-empty
        result means an agent wrote outside its isolated worktree."""
        self._ensure_git_repo()
        return self._porcelain_paths(self._git("status", "--porcelain"))

    # -- cleanup ---------------------------------------------------------------

    def cleanup(self, task_id: str, *, force: bool = False) -> None:
        """Remove the worktree and its ``ai/TASK-ID`` branch."""
        path = self._require_worktree(task_id)
        args = ["worktree", "remove", str(path)]
        if force:
            args.insert(2, "--force")
        try:
            self._git(*args)
        except WorktreeError:
            # registration may be gone after a crash; fall back to manual removal
            self._git("worktree", "prune")
            if path.exists():
                shutil.rmtree(path, ignore_errors=True)
        branch = self._branch_name(task_id)
        try:
            self._git("branch", "-D", branch)
        except WorktreeError:
            pass

    def cleanup_orphans(self) -> builtins_list[str]:
        """Remove worktree directories no longer registered with git (crash debris)."""
        self._git("worktree", "prune")
        registered = self._registered_worktrees()
        removed: list[str] = []
        if not self._worktrees_dir.exists():
            return removed
        for child in self._worktrees_dir.iterdir():
            if child.is_dir() and child.name not in registered:
                shutil.rmtree(child, ignore_errors=True)
                removed.append(child.name)
        return removed
