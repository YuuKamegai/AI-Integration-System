"""Slice 0 — domain model tests (TaskContract, AgentResult, ValidationResult)."""

import pytest
from pydantic import ValidationError

from ai_team.domain import (
    AgentResult,
    Role,
    RiskLevel,
    TaskContract,
    ValidationResult,
    ValidationStatus,
)


def _valid_contract_dict() -> dict:
    return {
        "task_id": "TASK-042",
        "title": "Add refresh-token rotation tests",
        "role": "test-engineer",
        "objective": "Add unit tests for refresh-token rotation.",
        "repository": {"path": "C:/projects/example", "base_branch": "main"},
        "allowed_files": ["tests/auth/**", "src/auth/token.py"],
        "forbidden_files": ["pyproject.toml", "migrations/**"],
        "acceptance_criteria": ["Existing tests remain green"],
        "commands": ["pytest tests/auth -q", "ruff check ."],
        "limits": {
            "max_changed_files": 4,
            "max_diff_lines": 300,
            "max_attempts": 2,
            "timeout_seconds": 900,
        },
        "risk": {"level": "medium", "categories": ["authentication"]},
    }


class TestTaskContract:
    def test_parses_valid_contract(self) -> None:
        c = TaskContract.model_validate(_valid_contract_dict())
        assert c.task_id == "TASK-042"
        assert c.role is Role.TEST_ENGINEER
        assert c.risk.level is RiskLevel.MEDIUM
        assert c.limits.max_attempts == 2

    def test_missing_required_field_raises(self) -> None:
        data = _valid_contract_dict()
        del data["objective"]
        with pytest.raises(ValidationError):
            TaskContract.model_validate(data)

    def test_rejects_path_traversal_in_allowed_files(self) -> None:
        data = _valid_contract_dict()
        data["allowed_files"] = ["../secrets/**"]
        with pytest.raises(ValidationError):
            TaskContract.model_validate(data)

    def test_rejects_absolute_path_in_allowed_files(self) -> None:
        data = _valid_contract_dict()
        data["allowed_files"] = ["/etc/passwd"]
        with pytest.raises(ValidationError):
            TaskContract.model_validate(data)

    def test_rejects_allowed_forbidden_conflict(self) -> None:
        data = _valid_contract_dict()
        data["allowed_files"] = ["src/auth/token.py"]
        data["forbidden_files"] = ["src/auth/token.py"]
        with pytest.raises(ValidationError):
            TaskContract.model_validate(data)

    def test_stable_content_hash(self) -> None:
        c1 = TaskContract.model_validate(_valid_contract_dict())
        c2 = TaskContract.model_validate(_valid_contract_dict())
        assert c1.content_hash() == c2.content_hash()
        assert len(c1.content_hash()) == 64  # sha256 hex

    def test_high_risk_category_forces_escalation(self) -> None:
        data = _valid_contract_dict()
        data["risk"] = {"level": "low", "categories": ["payment"]}
        c = TaskContract.model_validate(data)
        assert c.requires_escalation() is True

    def test_low_risk_no_escalation(self) -> None:
        data = _valid_contract_dict()
        data["risk"] = {"level": "low", "categories": []}
        c = TaskContract.model_validate(data)
        assert c.requires_escalation() is False


class TestAgentResult:
    def test_parses_valid_result(self) -> None:
        r = AgentResult.model_validate(
            {
                "summary": "Added 3 tests.",
                "changed_files": ["tests/auth/test_token.py"],
                "commands_run": ["pytest -q"],
                "unresolved_issues": [],
                "confidence": 0.8,
            }
        )
        assert r.confidence == 0.8
        assert r.changed_files == ["tests/auth/test_token.py"]

    def test_confidence_out_of_range_raises(self) -> None:
        with pytest.raises(ValidationError):
            AgentResult.model_validate({"summary": "x", "confidence": 1.5})


class TestValidationResult:
    def test_passed_result(self) -> None:
        v = ValidationResult(validator="ruff", status=ValidationStatus.PASSED, exit_code=0)
        assert v.ok is True

    def test_failed_result_not_ok(self) -> None:
        v = ValidationResult(validator="pytest", status=ValidationStatus.FAILED, exit_code=1)
        assert v.ok is False
