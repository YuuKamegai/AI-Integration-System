"""Slice 8 - retry and escalation policy."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ai_team.domain import TaskContract, ValidationResult, ValidationStatus
from ai_team.orchestrator.escalation import (
    AttemptRecord,
    EscalationManager,
    FailureType,
    RetryAction,
)
from ai_team.validation.pipeline import ValidationReport


def make_contract(**overrides: Any) -> TaskContract:
    data: dict[str, Any] = {
        "task_id": "TASK-800",
        "title": "retry",
        "role": "implementer",
        "objective": "fix the bug",
        "repository": {"path": ".", "base_branch": "main"},
        "allowed_files": ["src/**", "tests/**"],
        "forbidden_files": [".env*"],
        "acceptance_criteria": ["tests pass"],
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


def attempt(
    *,
    number: int,
    fingerprint: str,
    retryable: bool = True,
    failure_type: FailureType = FailureType.VALIDATION_FAILED,
    summary: str = "tests failed",
) -> AttemptRecord:
    return AttemptRecord(
        attempt_number=number,
        failure_type=failure_type,
        retryable=retryable,
        summary=summary,
        fingerprint=fingerprint,
        changed_files=["src/app.py"],
        diff_lines=10,
        validation_summaries={"unit_tests": summary},
    )


def test_retry_allowed_for_first_retryable_failure(tmp_path: Path) -> None:
    manager = EscalationManager(tmp_path)
    contract = make_contract()

    decision = manager.decide(contract, [attempt(number=1, fingerprint="a")])

    assert decision.action is RetryAction.RETRY
    assert decision.retry_allowed is True
    assert "Previous failure summary" in decision.next_prompt_context
    assert "tests failed" in decision.next_prompt_context


def test_pre_implementation_high_risk_goes_to_approval(tmp_path: Path) -> None:
    manager = EscalationManager(tmp_path)
    contract = make_contract(risk={"level": "high", "categories": ["authentication"]})

    decision = manager.decide(contract, [])

    assert decision.action is RetryAction.AWAIT_APPROVAL
    assert decision.escalate is True
    assert any("high-risk" in reason for reason in decision.reasons)


def test_identical_retry_is_escalated(tmp_path: Path) -> None:
    manager = EscalationManager(tmp_path)
    contract = make_contract()

    decision = manager.decide(
        contract,
        [
            attempt(number=1, fingerprint="same"),
            attempt(number=2, fingerprint="same"),
        ],
    )

    assert decision.action is RetryAction.ESCALATE
    assert any("identical" in reason for reason in decision.reasons)


def test_max_attempts_enforced(tmp_path: Path) -> None:
    manager = EscalationManager(tmp_path)
    contract = make_contract()

    decision = manager.decide(
        contract,
        [
            attempt(number=1, fingerprint="a"),
            attempt(number=2, fingerprint="b"),
        ],
    )

    assert decision.action is RetryAction.ESCALATE
    assert any("max attempts" in reason for reason in decision.reasons)


def test_non_retryable_failure_escalates(tmp_path: Path) -> None:
    manager = EscalationManager(tmp_path)
    contract = make_contract()

    decision = manager.decide(
        contract,
        [
            attempt(
                number=1,
                fingerprint="policy",
                retryable=False,
                failure_type=FailureType.POLICY_VIOLATION,
                summary="forbidden file changed",
            )
        ],
    )

    assert decision.action is RetryAction.ESCALATE
    assert any("not retryable" in reason for reason in decision.reasons)


def test_validation_report_classifies_retryable_failure(tmp_path: Path) -> None:
    manager = EscalationManager(tmp_path)
    report = ValidationReport(
        task_id="TASK-800",
        ok=False,
        retryable=True,
        results=[
            ValidationResult(
                validator="unit_tests",
                status=ValidationStatus.FAILED,
                exit_code=1,
                summary="assertion failed",
            )
        ],
        missing_required=[],
        artifact_path=tmp_path / "validation.json",
    )

    record = manager.record_from_validation_report(1, report, changed_files=["src/app.py"], diff_text="+x\n")

    assert record.failure_type is FailureType.VALIDATION_FAILED
    assert record.retryable is True
    assert record.validation_summaries == {"unit_tests": "assertion failed"}


def test_cloud_payload_is_compressed_and_has_no_full_logs(tmp_path: Path) -> None:
    manager = EscalationManager(tmp_path)
    contract = make_contract()

    payload = manager.build_payload(
        contract,
        attempts=[attempt(number=1, fingerprint="a", summary="x" * 2000)],
        decision_required="Review failure and propose next action.",
        diff_path=Path(".ai-team/reports/TASK-800.patch"),
    )
    dumped = payload.model_dump(mode="json")

    assert dumped["task_id"] == "TASK-800"
    assert dumped["attempts"] == 1
    assert len(dumped["failure_summary"]) < 700
    assert "full_log" not in dumped
    assert "raw_output" not in dumped
    assert dumped["diff_path"] == ".ai-team/reports/TASK-800.patch"


def test_approval_pending_state_is_persisted_and_restored(tmp_path: Path) -> None:
    manager = EscalationManager(tmp_path)
    contract = make_contract(risk={"level": "high", "categories": ["payment"]})
    decision = manager.decide(contract, [])
    payload = manager.build_payload(
        contract,
        attempts=[],
        decision_required="Human approval required before implementation.",
        diff_path=None,
    )

    state = manager.persist_approval_pending(contract, decision.reasons, payload)
    restored = manager.load_approval_pending(contract.task_id)

    assert restored == state
    raw = json.loads((tmp_path / "TASK-800.approval.json").read_text(encoding="utf-8"))
    assert raw["status"] == "awaiting_approval"
    assert "payment" in raw["payload"]["risk_categories"]
