"""Slice 2 — YAML loading and template generation for Task Contracts."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from ai_team.domain import TaskContract
from ai_team.domain.contract_loader import (
    contract_template,
    load_contract,
    write_template,
)


def test_load_valid_contract_from_yaml(tmp_path: Path) -> None:
    path = tmp_path / "TASK-001.yaml"
    write_template(path, "TASK-001")
    contract = load_contract(path)
    assert isinstance(contract, TaskContract)
    assert contract.task_id == "TASK-001"


def test_template_is_itself_a_valid_contract() -> None:
    data = contract_template("TASK-077")
    contract = TaskContract.model_validate(data)
    assert contract.task_id == "TASK-077"


def test_load_rejects_path_traversal_contract(tmp_path: Path) -> None:
    path = tmp_path / "bad.yaml"
    path.write_text(
        "\n".join(
            [
                "task_id: TASK-009",
                "title: bad",
                "role: repository-scout",
                "objective: do",
                "repository: {path: '.', base_branch: main}",
                "allowed_files: ['../secrets/**']",
                "forbidden_files: []",
                "acceptance_criteria: ['x']",
                "commands: []",
                "limits: {max_changed_files: 1, max_diff_lines: 1, "
                "max_attempts: 1, timeout_seconds: 1}",
                "risk: {level: low, categories: []}",
            ]
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValidationError):
        load_contract(path)


def test_load_missing_file_raises(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        load_contract(tmp_path / "nope.yaml")


def test_write_template_does_not_overwrite(tmp_path: Path) -> None:
    path = tmp_path / "TASK-002.yaml"
    write_template(path, "TASK-002")
    with pytest.raises(FileExistsError):
        write_template(path, "TASK-002")
