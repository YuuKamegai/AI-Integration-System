from __future__ import annotations

from pathlib import Path

from ai_team.agents.eval import compute_input_hash, read_eval_runs, record_run
from ai_team.domain.enums import Role


def test_same_input_same_hash() -> None:
    a = compute_input_hash(Role.REVIEWER, "sys", "user")
    b = compute_input_hash(Role.REVIEWER, "sys", "user")
    assert a == b and len(a) == 64


def test_different_input_different_hash() -> None:
    a = compute_input_hash(Role.REVIEWER, "sys", "user")
    b = compute_input_hash(Role.REVIEWER, "sys", "USER2")
    assert a != b


def test_two_runs_same_input_produce_two_records(tmp_path: Path) -> None:
    h = compute_input_hash(Role.REPOSITORY_SCOUT, "sys", "user")
    record_run(tmp_path, Role.REPOSITORY_SCOUT, h, {"confidence": 0.4})
    record_run(tmp_path, Role.REPOSITORY_SCOUT, h, {"confidence": 0.6})
    runs = read_eval_runs(tmp_path, Role.REPOSITORY_SCOUT, h)
    assert len(runs) == 2
    assert [r["confidence"] for r in runs] == [0.4, 0.6]


def test_read_missing_returns_empty(tmp_path: Path) -> None:
    assert read_eval_runs(tmp_path, Role.REVIEWER, "deadbeef") == []
