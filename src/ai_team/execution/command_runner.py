"""Slice 5 - restricted command runner.

Commands run with ``shell=False``, only from an allowlist, only inside a task
worktree, and with a filtered environment. Full stdout/stderr are persisted to
artifact files; only bounded summaries should be passed onward to LLM agents.
"""

from __future__ import annotations

import os
import shlex
import signal
import subprocess
import time
import uuid
from collections.abc import Collection, Sequence
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field

_SHELL_METACHARACTERS = ("|", "&", ";", ">", "<", "`", "$(", "${", "\n", "&&", "||")
_TRUNCATED_MARKER = "\n[truncated: full output saved to artifact]\n"
_SAFE_ENV_KEYS = frozenset(
    {
        "ALLUSERSPROFILE",
        "APPDATA",
        "COMSPEC",
        "HOME",
        "LOCALAPPDATA",
        "PATH",
        "PATHEXT",
        "PROGRAMDATA",
        "PROGRAMFILES",
        "PROGRAMFILES(X86)",
        "SYSTEMDRIVE",
        "SYSTEMROOT",
        "TEMP",
        "TMP",
        "USERPROFILE",
        "WINDIR",
    }
)


class CommandRunnerError(Exception):
    """Raised when a command cannot be run under the configured policy."""


class CommandRunResult(BaseModel):
    """Result and artifacts for one command execution."""

    model_config = ConfigDict(extra="forbid", arbitrary_types_allowed=True)

    command: list[str]
    cwd: Path
    exit_code: int | None
    timed_out: bool
    duration_ms: float = Field(ge=0.0)
    stdout_path: Path
    stderr_path: Path
    stdout_summary: str
    stderr_summary: str
    stdout_truncated: bool
    stderr_truncated: bool
    env_keys: list[str]


class CommandRunner:
    """Run allowlisted commands inside a worktree with bounded artifacts."""

    def __init__(
        self,
        *,
        worktree_root: Path,
        output_dir: Path,
        allowed_commands: Collection[str],
        timeout_seconds: float,
        max_output_chars: int = 8000,
        env_allowlist: Collection[str] = _SAFE_ENV_KEYS,
    ) -> None:
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        if max_output_chars <= 0:
            raise ValueError("max_output_chars must be positive")
        self._worktree_root = worktree_root.resolve()
        self._output_dir = output_dir.resolve()
        self._allowed_commands = frozenset(allowed_commands)
        self._timeout_seconds = timeout_seconds
        self._max_output_chars = max_output_chars
        self._env_allowlist = frozenset(env_allowlist)

    @classmethod
    def from_config_dir(
        cls,
        *,
        config_dir: Path,
        worktree_root: Path,
        output_dir: Path,
        timeout_seconds: float | None = None,
        max_output_chars: int = 8000,
    ) -> CommandRunner:
        """Build a runner from ``config/policies.yaml`` execution settings."""
        path = config_dir / "policies.yaml"
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        if not isinstance(data, dict):
            raise ValueError(f"expected a mapping at top level of {path}")
        execution = data.get("execution", {}) or {}
        if not isinstance(execution, dict):
            raise ValueError(f"expected execution mapping in {path}")
        allowed = execution.get("allowed_commands", []) or []
        default_timeout = float(execution.get("default_timeout_seconds", 900))
        return cls(
            worktree_root=worktree_root,
            output_dir=output_dir,
            allowed_commands=[str(cmd) for cmd in allowed],
            timeout_seconds=timeout_seconds or default_timeout,
            max_output_chars=max_output_chars,
        )

    @property
    def worktree_root(self) -> Path:
        return self._worktree_root

    def run(self, command: Sequence[str] | str, *, cwd: Path | None = None) -> CommandRunResult:
        """Run ``command`` and persist stdout/stderr artifacts.

        String commands are parsed with ``shlex`` after rejecting shell
        metacharacters. Sequence commands are passed directly to subprocess with
        ``shell=False``.
        """
        argv = self._argv(command)
        self._ensure_allowed(argv)
        run_cwd = self._resolve_cwd(cwd)
        env = self._filtered_env()
        self._output_dir.mkdir(parents=True, exist_ok=True)
        run_id = uuid.uuid4().hex
        stdout_path = self._output_dir / f"{run_id}.stdout.txt"
        stderr_path = self._output_dir / f"{run_id}.stderr.txt"

        start = time.monotonic()
        process = self._start_process(argv, run_cwd, env)
        timed_out = False
        exit_code: int | None
        try:
            stdout, stderr = process.communicate(timeout=self._timeout_seconds)
            exit_code = process.returncode
        except subprocess.TimeoutExpired:
            timed_out = True
            self._kill_process_tree(process)
            stdout, stderr = process.communicate()
            exit_code = None
        duration_ms = (time.monotonic() - start) * 1000

        stdout_path.write_text(stdout, encoding="utf-8")
        stderr_path.write_text(stderr, encoding="utf-8")
        stdout_summary, stdout_truncated = self._summarize(stdout)
        stderr_summary, stderr_truncated = self._summarize(stderr)

        return CommandRunResult(
            command=argv,
            cwd=run_cwd,
            exit_code=exit_code,
            timed_out=timed_out,
            duration_ms=duration_ms,
            stdout_path=stdout_path,
            stderr_path=stderr_path,
            stdout_summary=stdout_summary,
            stderr_summary=stderr_summary,
            stdout_truncated=stdout_truncated,
            stderr_truncated=stderr_truncated,
            env_keys=sorted(env),
        )

    def _argv(self, command: Sequence[str] | str) -> list[str]:
        if isinstance(command, str):
            if any(meta in command for meta in _SHELL_METACHARACTERS):
                raise CommandRunnerError(f"shell metacharacters are not allowed: {command!r}")
            try:
                argv = shlex.split(command, posix=True)
            except ValueError as exc:
                raise CommandRunnerError(f"unparseable command {command!r}: {exc}") from exc
        else:
            argv = [str(part) for part in command]
        if not argv:
            raise CommandRunnerError("empty command")
        return argv

    def _ensure_allowed(self, argv: Sequence[str]) -> None:
        executable = Path(argv[0]).name
        candidates = {executable, Path(executable).stem}
        if not (candidates & self._allowed_commands):
            raise CommandRunnerError(f"command not in allowlist: {executable!r}")

    def _resolve_cwd(self, cwd: Path | None) -> Path:
        run_cwd = (cwd or self._worktree_root).resolve()
        if not self._is_relative_to(run_cwd, self._worktree_root):
            raise CommandRunnerError(f"cwd is outside worktree: {run_cwd}")
        return run_cwd

    @staticmethod
    def _is_relative_to(path: Path, parent: Path) -> bool:
        try:
            path.relative_to(parent)
        except ValueError:
            return False
        return True

    def _filtered_env(self) -> dict[str, str]:
        return {
            key: value
            for key, value in os.environ.items()
            if key.upper() in self._env_allowlist
        }

    def _start_process(
        self, argv: Sequence[str], cwd: Path, env: dict[str, str]
    ) -> subprocess.Popen[str]:
        kwargs: dict[str, Any] = {}
        if os.name == "nt":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        else:
            kwargs["start_new_session"] = True
        try:
            return subprocess.Popen(
                list(argv),
                cwd=cwd,
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                # Decode child output as UTF-8 regardless of the OS locale.
                # The default (locale, e.g. cp932 on JP Windows) raises
                # UnicodeDecodeError on UTF-8 tool output, crashing the run.
                encoding="utf-8",
                errors="replace",
                shell=False,
                **kwargs,
            )
        except OSError as exc:
            raise CommandRunnerError(f"command failed to start: {exc}") from exc

    def _kill_process_tree(self, process: subprocess.Popen[str]) -> None:
        if process.poll() is not None:
            return
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(process.pid)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )
            if process.poll() is None:
                process.kill()
            return
        killpg = getattr(os, "killpg")
        sigkill = getattr(signal, "SIGKILL")
        killpg(process.pid, sigkill)

    def _summarize(self, text: str) -> tuple[str, bool]:
        if len(text) <= self._max_output_chars:
            return text, False
        return text[: self._max_output_chars] + _TRUNCATED_MARKER, True
