"""Slice 2 — load Task Contracts from YAML and generate templates."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from .task import TaskContract


def load_contract(path: Path) -> TaskContract:
    """Parse a YAML file into a validated ``TaskContract``.

    Pydantic enforces the path/conflict/risk rules, so an invalid contract raises
    ``pydantic.ValidationError`` here rather than being silently accepted.
    """
    if not path.exists():
        raise FileNotFoundError(f"contract file not found: {path}")
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return TaskContract.model_validate(data)


def contract_template(task_id: str) -> dict[str, Any]:
    """Return a minimal, *valid* contract skeleton for ``task_id``."""
    return {
        "task_id": task_id,
        "title": "TODO: one-line description",
        "role": "repository-scout",
        "objective": "TODO: the single objective for this task",
        "repository": {"path": ".", "base_branch": "main"},
        "allowed_files": [],
        "forbidden_files": [".env", ".env.*"],
        "acceptance_criteria": ["TODO: a machine-checkable criterion"],
        "commands": [],
        "limits": {
            "max_changed_files": 3,
            "max_diff_lines": 300,
            "max_attempts": 2,
            "timeout_seconds": 900,
        },
        "risk": {"level": "low", "categories": []},
    }


def write_template(path: Path, task_id: str) -> None:
    """Write a fresh contract template to ``path`` (never overwrites)."""
    if path.exists():
        raise FileExistsError(f"refusing to overwrite existing file: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        yaml.safe_dump(contract_template(task_id), sort_keys=False, allow_unicode=True),
        encoding="utf-8",
    )
