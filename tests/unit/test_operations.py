"""Slice 11 - long-running operation controls."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from typer.testing import CliRunner

from ai_team.cli import app
from ai_team.domain import TaskContract
from ai_team.operations.control import LongRunningController, OperationLimits
from ai_team.persistence.models import TaskStatus
from ai_team.persistence.repository import PersistentOrchestratorStore


runner = CliRunner()


def make_contract(task_id: str = "TASK-1100", **overrides: Any) -> TaskContract:
    data: dict[str, Any] = {
        "task_id": task_id,
        "title": "operation",
        "role": "implementer",
        "objective": "run long",
        "repository": {"path": ".", "base_branch": "main"},
        "allowed_files": ["src/**"],
        "forbidden_files": [".env*"],
        "acceptance_criteria": ["safe operation"],
        "commands": ["pytest -q"],
        "limits": {
            "max_changed_files": 3,
            "max_diff_lines": 50,
            "max_attempts": 2,
            "timeout_seconds": 5,
        },
        "risk": {"level": "low", "categories": []},
    }
    data.update(overrides)
    return TaskContract.model_validate(data)


def test_budget_exceeded_stops_new_runs(tmp_path: Path) -> None:
    controller = LongRunningController(
        state_dir=tmp_path / "state",
        limits=OperationLimits(daily_cloud_token_budget=100, daily_cloud_cost_budget_usd=1.0),
    )

    controller.record_cloud_usage(tokens=120, cost_usd=0.25)

    gate = controller.can_start_new_run(running_tasks=0, worktree_count=0)
    assert gate.allowed is False
    assert "token budget" in "; ".join(gate.reasons)


def test_daily_budget_resets_on_new_day(tmp_path: Path) -> None:
    controller = LongRunningController(
        state_dir=tmp_path / "state",
        limits=OperationLimits(daily_cloud_token_budget=100, daily_cloud_cost_budget_usd=1.0),
    )
    day1 = datetime(2026, 1, 1, tzinfo=timezone.utc)
    day2 = datetime(2026, 1, 2, tzinfo=timezone.utc)

    controller.record_cloud_usage(tokens=120, cost_usd=0.25, now=day1)
    gate = controller.can_start_new_run(running_tasks=0, worktree_count=0, now=day2)

    assert gate.allowed is True


def test_worktree_limit_blocks_when_at_limit(tmp_path: Path) -> None:
    controller = LongRunningController(
        state_dir=tmp_path / "state",
        limits=OperationLimits(max_worktrees=2),
    )

    gate = controller.can_start_new_run(running_tasks=0, worktree_count=2)

    assert gate.allowed is False
    assert "worktree limit" in "; ".join(gate.reasons)


def test_heartbeat_and_stale_detection(tmp_path: Path) -> None:
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    controller = LongRunningController(
        state_dir=tmp_path / "state",
        limits=OperationLimits(stale_after_seconds=60),
    )

    controller.heartbeat("worker-1", now=now)
    fresh = controller.detect_stale_workers(now=now + timedelta(seconds=30))
    stale = controller.detect_stale_workers(now=now + timedelta(seconds=90))

    assert fresh == []
    assert stale == ["worker-1"]


def test_log_rotation_keeps_log_bounded(tmp_path: Path) -> None:
    controller = LongRunningController(
        state_dir=tmp_path / "state",
        limits=OperationLimits(max_log_bytes=10),
    )
    log = tmp_path / "ai-team.log"
    log.write_text("x" * 30, encoding="utf-8")

    rotated = controller.rotate_log(log)

    assert rotated is not None
    assert rotated.exists()
    assert log.exists()
    assert log.stat().st_size == 0


def test_stop_flag_is_human_visible(tmp_path: Path) -> None:
    controller = LongRunningController(state_dir=tmp_path / "state")

    result = controller.request_stop(force=False)

    assert result.stop_requested is True
    assert controller.stop_requested() is True
    assert (tmp_path / "state" / "stop.json").exists()


def test_force_stop_recovers_running_tasks(tmp_path: Path) -> None:
    store = PersistentOrchestratorStore(tmp_path / "state.db")
    store.init_db()
    store.create_task(make_contract())
    claimed = store.claim_next_task("worker-1")
    assert claimed is not None
    controller = LongRunningController(state_dir=tmp_path / "state", store=store)

    result = controller.request_stop(force=True)
    task = store.get_task("TASK-1100")

    assert result.force is True
    assert result.recovered_tasks == ["TASK-1100"]
    assert task is not None
    assert task.status is TaskStatus.QUEUED


def test_disk_quota_blocks_new_runs(tmp_path: Path) -> None:
    state = tmp_path / "state"
    state.mkdir()
    (state / "large.bin").write_bytes(b"x" * 30)
    controller = LongRunningController(
        state_dir=state,
        limits=OperationLimits(max_disk_bytes=10),
    )

    gate = controller.can_start_new_run(running_tasks=0, worktree_count=0)

    assert gate.allowed is False
    assert "disk quota" in "; ".join(gate.reasons)


def test_cli_stop_force_recovers_tasks(tmp_path: Path) -> None:
    db = tmp_path / "state.db"
    store = PersistentOrchestratorStore(db)
    store.init_db()
    store.create_task(make_contract())
    assert store.claim_next_task("worker-1") is not None

    result = runner.invoke(
        app,
        [
            "stop",
            "--force",
            "--state-dir",
            str(tmp_path / "state"),
            "--db",
            str(db),
        ],
    )

    assert result.exit_code == 0, result.output
    assert "recovered: TASK-1100" in result.output
    restored = PersistentOrchestratorStore(db)
    restored.init_db()
    task = restored.get_task("TASK-1100")
    assert task is not None
    assert task.status is TaskStatus.QUEUED
