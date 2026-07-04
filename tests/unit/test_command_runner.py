"""Slice 5 - restricted command runner."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from ai_team.execution.command_runner import CommandRunner, CommandRunnerError


def make_runner(
    worktree: Path,
    *,
    allowed: set[str] | None = None,
    timeout_seconds: float = 5.0,
    max_output_chars: int = 200,
) -> CommandRunner:
    return CommandRunner(
        worktree_root=worktree,
        output_dir=worktree / ".ai-team" / "command-output",
        allowed_commands=allowed or {"python"},
        timeout_seconds=timeout_seconds,
        max_output_chars=max_output_chars,
    )


def test_runs_allowlisted_command_and_writes_stdout_stderr(tmp_path: Path) -> None:
    runner = make_runner(tmp_path)

    result = runner.run(
        [
            sys.executable,
            "-c",
            "import sys; print('out'); print('err', file=sys.stderr); sys.exit(3)",
        ]
    )

    assert result.exit_code == 3
    assert result.timed_out is False
    assert result.stdout_path.read_text(encoding="utf-8").strip() == "out"
    assert result.stderr_path.read_text(encoding="utf-8").strip() == "err"
    assert result.stdout_summary.strip() == "out"
    assert result.stderr_summary.strip() == "err"


def test_rejects_non_allowlisted_command(tmp_path: Path) -> None:
    runner = make_runner(tmp_path, allowed={"pytest"})

    with pytest.raises(CommandRunnerError, match="not in allowlist"):
        runner.run([sys.executable, "-c", "print('nope')"])


def test_rejects_cwd_outside_worktree(tmp_path: Path) -> None:
    worktree = tmp_path / "worktree"
    outside = tmp_path / "outside"
    worktree.mkdir()
    outside.mkdir()
    runner = make_runner(worktree)

    with pytest.raises(CommandRunnerError, match="outside worktree"):
        runner.run([sys.executable, "-c", "print('nope')"], cwd=outside)


def test_rejects_shell_metacharacters_in_raw_command(tmp_path: Path) -> None:
    runner = make_runner(tmp_path)

    with pytest.raises(CommandRunnerError, match="shell metacharacters"):
        runner.run(f"{sys.executable} -c \"print('x')\" | tee out.txt")


def test_filters_environment(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("AI_TEAM_TEST_SECRET", "secret-value")
    runner = make_runner(tmp_path)

    result = runner.run(
        [
            sys.executable,
            "-c",
            "import os; print(os.getenv('AI_TEAM_TEST_SECRET'))",
        ]
    )

    assert result.stdout_path.read_text(encoding="utf-8").strip() == "None"
    assert "AI_TEAM_TEST_SECRET" not in result.env_keys


def test_decodes_child_output_as_utf8_not_os_locale(tmp_path: Path) -> None:
    # Child writes raw UTF-8 bytes for non-ASCII text. The runner must decode as
    # UTF-8, not the OS locale (cp932 on JP Windows), which would mangle or crash.
    runner = make_runner(tmp_path, max_output_chars=200)

    result = runner.run(
        [
            sys.executable,
            "-c",
            "import sys; sys.stdout.buffer.write('日本語 ☕\\n'.encode('utf-8'))",
        ]
    )

    assert "日本語 ☕" in result.stdout_summary
    assert result.stdout_path.read_text(encoding="utf-8").strip() == "日本語 ☕"


def test_timeout_stops_process(tmp_path: Path) -> None:
    runner = make_runner(tmp_path, timeout_seconds=0.2)

    result = runner.run([sys.executable, "-c", "import time; time.sleep(30)"])

    assert result.timed_out is True
    assert result.exit_code is None
    assert result.duration_ms < 5000


def test_summaries_are_truncated_but_artifacts_keep_full_output(tmp_path: Path) -> None:
    runner = make_runner(tmp_path, max_output_chars=10)

    result = runner.run([sys.executable, "-c", "print('x' * 50)"])

    assert result.stdout_path.read_text(encoding="utf-8").strip() == "x" * 50
    assert result.stdout_summary.startswith("xxxxxxxxxx")
    assert "[truncated" in result.stdout_summary
