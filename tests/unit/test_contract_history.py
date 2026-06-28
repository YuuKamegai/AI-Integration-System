"""Slice 2 — contract change-history tracking."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ai_team.domain import TaskContract
from ai_team.domain.contract_history import ContractHistory


def make_contract(title: str = "first") -> TaskContract:
    data: dict[str, Any] = {
        "task_id": "TASK-200",
        "title": title,
        "role": "reviewer",
        "objective": "o",
        "repository": {"path": ".", "base_branch": "main"},
        "allowed_files": ["src/**"],
        "forbidden_files": [],
        "acceptance_criteria": ["x"],
        "commands": [],
        "limits": {
            "max_changed_files": 1,
            "max_diff_lines": 1,
            "max_attempts": 1,
            "timeout_seconds": 1,
        },
        "risk": {"level": "low", "categories": []},
    }
    return TaskContract.model_validate(data)


def test_first_record_is_a_change(tmp_path: Path) -> None:
    hist = ContractHistory(tmp_path / "history.jsonl")
    entry = hist.record(make_contract())
    assert entry.changed is True
    assert entry.content_hash == make_contract().content_hash()


def test_unchanged_contract_not_recorded_twice(tmp_path: Path) -> None:
    hist = ContractHistory(tmp_path / "history.jsonl")
    hist.record(make_contract("same"))
    second = hist.record(make_contract("same"))
    assert second.changed is False
    assert len(hist.entries("TASK-200")) == 1


def test_modified_contract_appends_new_entry(tmp_path: Path) -> None:
    hist = ContractHistory(tmp_path / "history.jsonl")
    hist.record(make_contract("v1"))
    entry = hist.record(make_contract("v2"))
    assert entry.changed is True
    assert len(hist.entries("TASK-200")) == 2


def test_history_persists_across_instances(tmp_path: Path) -> None:
    path = tmp_path / "history.jsonl"
    ContractHistory(path).record(make_contract("v1"))
    # new instance reads prior state from disk
    reloaded = ContractHistory(path)
    assert reloaded.last_hash("TASK-200") == make_contract("v1").content_hash()
    unchanged = reloaded.record(make_contract("v1"))
    assert unchanged.changed is False
