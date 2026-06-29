"""Slice 9 - persistent orchestrator store."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import inspect, text

from ai_team.domain import TaskContract, ValidationResult, ValidationStatus
from ai_team.persistence.repository import PersistenceError, PersistentOrchestratorStore
from ai_team.persistence.models import TaskStatus


def make_contract(task_id: str = "TASK-900", **overrides: Any) -> TaskContract:
    data: dict[str, Any] = {
        "task_id": task_id,
        "title": "persist",
        "role": "implementer",
        "objective": "persist state",
        "repository": {"path": ".", "base_branch": "main"},
        "allowed_files": ["src/**"],
        "forbidden_files": [".env*"],
        "acceptance_criteria": ["state survives restart"],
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


def make_store(tmp_path: Path) -> PersistentOrchestratorStore:
    store = PersistentOrchestratorStore(tmp_path / "state.db")
    store.init_db()
    return store


def test_sqlite_schema_has_expected_tables(tmp_path: Path) -> None:
    store = make_store(tmp_path)

    tables = set(inspect(store.engine).get_table_names())

    assert {"tasks", "attempts", "validation_runs"} <= tables


def test_init_db_migrates_task_tags_column(tmp_path: Path) -> None:
    store = PersistentOrchestratorStore(tmp_path / "state.db")
    with store.engine.begin() as connection:
        connection.execute(
            text(
                """
                CREATE TABLE tasks (
                    id VARCHAR(128) PRIMARY KEY,
                    title VARCHAR(256) NOT NULL,
                    status VARCHAR(64) NOT NULL,
                    priority INTEGER NOT NULL,
                    parent_id VARCHAR(128),
                    dependency_ids JSON,
                    assigned_role VARCHAR(128) NOT NULL,
                    assigned_model VARCHAR(256),
                    contract_hash VARCHAR(64) NOT NULL,
                    base_commit VARCHAR(128),
                    worktree_path TEXT,
                    checkpoint_path TEXT,
                    locked_by VARCHAR(256),
                    locked_at DATETIME,
                    created_at DATETIME NOT NULL,
                    updated_at DATETIME NOT NULL
                )
                """
            )
        )

    store.init_db()

    columns = {column["name"] for column in inspect(store.engine).get_columns("tasks")}
    assert "tags" in columns


def test_create_and_load_task(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    contract = make_contract()

    created = store.create_task(contract, assigned_model="local", worktree_path=".worktrees/TASK-900")
    loaded = store.get_task("TASK-900")

    assert created.task_id == "TASK-900"
    assert loaded is not None
    assert loaded.status is TaskStatus.QUEUED
    assert loaded.contract_hash == contract.content_hash()
    assert loaded.assigned_model == "local"
    assert loaded.worktree_path == ".worktrees/TASK-900"


def test_claim_next_task_prevents_double_exec(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    store.create_task(make_contract())

    first = store.claim_next_task("worker-1")
    second = store.claim_next_task("worker-2")

    assert first is not None
    assert first.task_id == "TASK-900"
    assert first.status is TaskStatus.RUNNING
    assert first.locked_by == "worker-1"
    assert second is None


def test_dependencies_block_until_completed(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    store.create_task(make_contract("TASK-A"))
    store.create_task(make_contract("TASK-B"), dependency_ids=["TASK-A"])

    first = store.claim_next_task("worker")
    assert first is not None
    assert first.task_id == "TASK-A"

    assert store.claim_next_task("worker") is None
    store.transition_task("TASK-A", TaskStatus.COMPLETED)

    second = store.claim_next_task("worker")
    assert second is not None
    assert second.task_id == "TASK-B"


def test_invalid_state_transition_is_rejected(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    store.create_task(make_contract())

    with pytest.raises(PersistenceError, match="invalid transition"):
        store.transition_task("TASK-900", TaskStatus.COMPLETED)


def test_recover_running_tasks_after_restart(tmp_path: Path) -> None:
    db_path = tmp_path / "state.db"
    store = PersistentOrchestratorStore(db_path)
    store.init_db()
    store.create_task(make_contract())
    claimed = store.claim_next_task("worker-1")
    assert claimed is not None

    restarted = PersistentOrchestratorStore(db_path)
    restarted.init_db()
    recovered = restarted.recover_running_tasks()
    loaded = restarted.get_task("TASK-900")

    assert recovered == ["TASK-900"]
    assert loaded is not None
    assert loaded.status is TaskStatus.QUEUED
    assert loaded.locked_by is None


def test_attempt_and_validation_history_persist(tmp_path: Path) -> None:
    db_path = tmp_path / "state.db"
    store = PersistentOrchestratorStore(db_path)
    store.init_db()
    store.create_task(make_contract())
    store.record_attempt(
        "TASK-900",
        attempt_number=1,
        model="local",
        result={"summary": "failed"},
        failure_type="validation_failed",
        token_usage={"input": 10},
        duration_ms=25.0,
        summary="unit failed",
    )
    store.record_validation_result(
        "TASK-900",
        ValidationResult(
            validator="unit_tests",
            status=ValidationStatus.FAILED,
            exit_code=1,
            summary="1 failed",
            artifact_path="reports/unit.txt",
        ),
    )

    restarted = PersistentOrchestratorStore(db_path)
    restarted.init_db()

    assert restarted.attempts("TASK-900")[0].summary == "unit failed"
    assert restarted.validation_runs("TASK-900")[0].summary == "1 failed"


def test_backup_copies_database(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    store.create_task(make_contract())
    backup = tmp_path / "backup.db"

    store.backup(backup)

    restored = PersistentOrchestratorStore(backup)
    restored.init_db()
    assert restored.get_task("TASK-900") is not None
