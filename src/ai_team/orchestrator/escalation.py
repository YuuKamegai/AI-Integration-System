"""Slice 8 - retry and escalation policy.

This module is deliberately state-light: it makes retry/escalation decisions from
attempt records and persists approval-pending handoff state as JSON. The durable
task database arrives later in Slice 9.
"""

from __future__ import annotations

import hashlib
import json
from enum import Enum
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from ..domain import TaskContract, ValidationStatus
from ..validation.pipeline import ValidationReport

_SUMMARY_LIMIT = 640


class FailureType(str, Enum):
    """Coarse failure taxonomy for retry/escalation decisions."""

    VALIDATION_FAILED = "validation_failed"
    COMMAND_TIMEOUT = "command_timeout"
    COMMAND_FAILED = "command_failed"
    GATEWAY_TIMEOUT = "gateway_timeout"
    GATEWAY_INVALID_OUTPUT = "gateway_invalid_output"
    POLICY_VIOLATION = "policy_violation"
    HIGH_RISK = "high_risk"
    REPEATED_IDENTICAL_FAILURE = "repeated_identical_failure"
    MAX_ATTEMPTS_EXCEEDED = "max_attempts_exceeded"
    UNKNOWN = "unknown"


class RetryAction(str, Enum):
    """Next orchestrator action after an attempt failure."""

    RETRY = "retry"
    ESCALATE = "escalate"
    AWAIT_APPROVAL = "await_approval"
    FAIL = "fail"


class AttemptRecord(BaseModel):
    """Minimal immutable record of one failed attempt."""

    model_config = ConfigDict(extra="forbid")

    attempt_number: int = Field(gt=0)
    failure_type: FailureType
    retryable: bool
    summary: str
    fingerprint: str
    changed_files: list[str] = Field(default_factory=list)
    diff_lines: int = Field(ge=0, default=0)
    validation_report_path: str | None = None
    validation_summaries: dict[str, str] = Field(default_factory=dict)


class RetryDecision(BaseModel):
    """Decision about whether another local attempt is allowed."""

    model_config = ConfigDict(extra="forbid")

    action: RetryAction
    retry_allowed: bool
    escalate: bool
    reasons: list[str]
    next_prompt_context: str = ""


class EscalationPayload(BaseModel):
    """Compressed cloud/human handoff payload. No full logs or raw outputs."""

    model_config = ConfigDict(extra="forbid")

    task_id: str
    objective: str
    attempts: int
    changed_files: list[str]
    validation: dict[str, str]
    failure_summary: str
    decision_required: str
    diff_path: str | None = None
    risk_level: str
    risk_categories: list[str]


class ApprovalState(BaseModel):
    """Persisted approval-pending state."""

    model_config = ConfigDict(extra="forbid")

    task_id: str
    status: str
    reasons: list[str]
    payload: EscalationPayload


class EscalationManager:
    """Decide retry/escalation and persist approval-pending handoff state."""

    def __init__(self, state_dir: Path) -> None:
        self._state_dir = state_dir

    def decide(self, contract: TaskContract, attempts: list[AttemptRecord]) -> RetryDecision:
        """Return the next action for a task given failed attempts so far."""
        if contract.requires_escalation() and not attempts:
            categories = ", ".join(contract.risk.categories) or contract.risk.level.value
            return RetryDecision(
                action=RetryAction.AWAIT_APPROVAL,
                retry_allowed=False,
                escalate=True,
                reasons=[f"high-risk task requires pre-implementation approval: {categories}"],
            )

        if not attempts:
            return RetryDecision(
                action=RetryAction.RETRY,
                retry_allowed=True,
                escalate=False,
                reasons=["no failed attempts recorded"],
            )

        latest = attempts[-1]
        reasons: list[str] = []
        if len(attempts) >= contract.limits.max_attempts:
            reasons.append(f"max attempts reached: {len(attempts)}/{contract.limits.max_attempts}")
        if self._has_identical_retry(attempts):
            reasons.append("identical failure fingerprint repeated; refusing infinite retry")
        if not latest.retryable:
            reasons.append(f"failure is not retryable: {latest.failure_type.value}")

        if reasons:
            return RetryDecision(
                action=RetryAction.ESCALATE,
                retry_allowed=False,
                escalate=True,
                reasons=reasons,
            )

        return RetryDecision(
            action=RetryAction.RETRY,
            retry_allowed=True,
            escalate=False,
            reasons=[f"retryable failure: {latest.failure_type.value}"],
            next_prompt_context=self._retry_context(latest),
        )

    def record_from_validation_report(
        self,
        attempt_number: int,
        report: ValidationReport,
        *,
        changed_files: list[str],
        diff_text: str,
    ) -> AttemptRecord:
        """Create an attempt record from measured validation results."""
        summaries = {result.validator: result.summary for result in report.results}
        summary = self._summarize_validation(summaries)
        if any(result.status is ValidationStatus.ERROR for result in report.results):
            failure_type = FailureType.COMMAND_TIMEOUT if "timeout" in summary.lower() else FailureType.COMMAND_FAILED
        else:
            failure_type = FailureType.VALIDATION_FAILED
        return AttemptRecord(
            attempt_number=attempt_number,
            failure_type=failure_type,
            retryable=report.retryable,
            summary=summary,
            fingerprint=self._fingerprint(changed_files, diff_text, summaries),
            changed_files=changed_files,
            diff_lines=self._changed_diff_lines(diff_text),
            validation_report_path=str(report.artifact_path),
            validation_summaries=summaries,
        )

    def build_payload(
        self,
        contract: TaskContract,
        *,
        attempts: list[AttemptRecord],
        decision_required: str,
        diff_path: Path | None,
    ) -> EscalationPayload:
        """Build a compressed payload suitable for cloud/human escalation."""
        changed_files: list[str] = []
        validation: dict[str, str] = {}
        for record in attempts:
            for path in record.changed_files:
                if path not in changed_files:
                    changed_files.append(path)
            validation.update(
                {key: self._truncate(value) for key, value in record.validation_summaries.items()}
            )
        failure_summary = self._truncate(
            "\n".join(record.summary for record in attempts) or "pre-implementation escalation"
        )
        return EscalationPayload(
            task_id=contract.task_id,
            objective=contract.objective,
            attempts=len(attempts),
            changed_files=changed_files,
            validation=validation,
            failure_summary=failure_summary,
            decision_required=decision_required,
            diff_path=diff_path.as_posix() if diff_path is not None else None,
            risk_level=contract.risk.level.value,
            risk_categories=list(contract.risk.categories),
        )

    def persist_approval_pending(
        self,
        contract: TaskContract,
        reasons: list[str],
        payload: EscalationPayload,
    ) -> ApprovalState:
        """Persist approval-pending state so it can be restored after restart."""
        self._state_dir.mkdir(parents=True, exist_ok=True)
        state = ApprovalState(
            task_id=contract.task_id,
            status="awaiting_approval",
            reasons=reasons,
            payload=payload,
        )
        self._state_path(contract.task_id).write_text(
            json.dumps(state.model_dump(mode="json"), indent=2, sort_keys=True),
            encoding="utf-8",
        )
        return state

    def load_approval_pending(self, task_id: str) -> ApprovalState:
        """Load approval-pending state for ``task_id``."""
        data = json.loads(self._state_path(task_id).read_text(encoding="utf-8"))
        return ApprovalState.model_validate(data)

    def _state_path(self, task_id: str) -> Path:
        return self._state_dir / f"{task_id}.approval.json"

    @staticmethod
    def _has_identical_retry(attempts: list[AttemptRecord]) -> bool:
        seen: set[str] = set()
        for record in attempts:
            if record.fingerprint in seen:
                return True
            seen.add(record.fingerprint)
        return False

    @staticmethod
    def _retry_context(record: AttemptRecord) -> str:
        return (
            "Previous failure summary:\n"
            f"- type: {record.failure_type.value}\n"
            f"- summary: {record.summary}\n"
            f"- changed_files: {', '.join(record.changed_files) or '(none)'}\n"
        )

    @classmethod
    def _summarize_validation(cls, summaries: dict[str, str]) -> str:
        if not summaries:
            return "validation failed"
        return cls._truncate(
            "; ".join(f"{validator}: {summary}" for validator, summary in summaries.items())
        )

    @staticmethod
    def _fingerprint(
        changed_files: list[str],
        diff_text: str,
        validation_summaries: dict[str, str],
    ) -> str:
        payload: dict[str, Any] = {
            "changed_files": sorted(changed_files),
            "diff": diff_text,
            "validation": validation_summaries,
        }
        canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    @staticmethod
    def _changed_diff_lines(diff_text: str) -> int:
        count = 0
        for line in diff_text.splitlines():
            if line.startswith(("+++", "---")):
                continue
            if line.startswith(("+", "-")):
                count += 1
        return count

    @staticmethod
    def _truncate(text: str) -> str:
        if len(text) <= _SUMMARY_LIMIT:
            return text
        return text[:_SUMMARY_LIMIT] + "\n[truncated]"
