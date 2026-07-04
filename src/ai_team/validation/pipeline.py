"""Slice 6 - deterministic validation pipeline.

The pipeline decides success from measured checks, not from an agent's claim.
Required validators that fail or do not run make the report fail.
"""

from __future__ import annotations

import fnmatch
import json
import re
import uuid
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict

from ..domain import TaskContract, ValidationResult, ValidationStatus
from ..execution.command_runner import CommandRunner, CommandRunnerError

_DEFAULT_ORDER = [
    "worktree_boundary",
    "changed_files_policy",
    "diff_size_policy",
    "forbidden_pattern",
    "formatter",
    "lint",
    "typecheck",
    "unit_tests",
    "integration_tests",
    "security_scan",
    "local_reviewer",
    "cloud_review_if_required",
]
_DEFAULT_REQUIRED = [
    "worktree_boundary",
    "changed_files_policy",
    "diff_size_policy",
    "forbidden_pattern",
]
# Regular expressions matched against *added* diff lines. Descriptive English
# phrases (e.g. "hardcoded api key") never appear in real code, so each pattern
# below is an actual code signature.
_DEFAULT_FORBIDDEN_PATTERNS = [
    r"pytest\.skip",
    r"@unittest\.skip",
    r"\bxfail\b",
    r"(?i)(api[_-]?key|secret|token|password)\s*[:=]\s*[\"'][^\"']+[\"']",
    r"(?i)except[^\n:]*:\s*pass",
]
_RETRYABLE_VALIDATORS = frozenset(
    {
        "formatter",
        "lint",
        "typecheck",
        "unit_tests",
        "integration_tests",
        "security_scan",
    }
)


class ValidationReport(BaseModel):
    """Aggregate validation outcome with a persisted report artifact."""

    model_config = ConfigDict(extra="forbid", arbitrary_types_allowed=True)

    task_id: str
    ok: bool
    retryable: bool
    results: list[ValidationResult]
    missing_required: list[str]
    artifact_path: Path


class ValidationPipeline:
    """Run ordered validators over a task worktree and its measured diff."""

    def __init__(
        self,
        *,
        contract: TaskContract,
        worktree_root: Path,
        reports_dir: Path,
        runner: CommandRunner | None = None,
        order: Sequence[str] = _DEFAULT_ORDER,
        required_validators: Sequence[str] = _DEFAULT_REQUIRED,
        forbidden_patterns: Sequence[str] = _DEFAULT_FORBIDDEN_PATTERNS,
        command_validators: Mapping[str, Sequence[str] | str] | None = None,
    ) -> None:
        self._contract = contract
        self._worktree_root = worktree_root.resolve()
        self._reports_dir = reports_dir.resolve()
        self._runner = runner
        self._order = list(order)
        self._required = list(required_validators)
        self._forbidden_patterns = list(forbidden_patterns)
        self._command_validators = dict(command_validators or {})

    @classmethod
    def from_config_dir(
        cls,
        *,
        config_dir: Path,
        contract: TaskContract,
        worktree_root: Path,
        reports_dir: Path,
        runner: CommandRunner | None = None,
        command_validators: Mapping[str, Sequence[str] | str] | None = None,
    ) -> ValidationPipeline:
        """Build the pipeline from ``config/validators.yaml``."""
        path = config_dir / "validators.yaml"
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        if not isinstance(data, dict):
            raise ValueError(f"expected a mapping at top level of {path}")
        order = data.get("pipeline_order", _DEFAULT_ORDER) or _DEFAULT_ORDER
        patterns = data.get("forbidden_patterns", _DEFAULT_FORBIDDEN_PATTERNS) or []
        required = _required_validators_from_config(config_dir)
        full_order = [str(item) for item in order]
        for name in command_validators or {}:
            if name not in full_order:
                full_order.append(name)
        return cls(
            contract=contract,
            worktree_root=worktree_root,
            reports_dir=reports_dir,
            runner=runner,
            order=full_order,
            required_validators=required,
            forbidden_patterns=[str(item) for item in patterns],
            command_validators=command_validators,
        )

    def run(
        self,
        *,
        changed_files: Sequence[str],
        diff_text: str,
        agent_claim: Mapping[str, Any] | None = None,
    ) -> ValidationReport:
        """Run deterministic validators and persist an aggregate report."""
        _ = agent_claim  # kept for caller traceability; success never depends on it.
        results_by_name: dict[str, ValidationResult] = {}
        results: list[ValidationResult] = []

        for name in self._order:
            result = self._run_one(name, changed_files, diff_text)
            if result is None:
                continue
            results_by_name[name] = result
            results.append(result)

        missing = [name for name in self._required if name not in results_by_name]
        for name in missing:
            result = ValidationResult(
                validator=name,
                status=ValidationStatus.SKIPPED,
                summary="required validator did not run",
            )
            results_by_name[name] = result
            results.append(result)

        # Success requires every *required* validator to pass AND no validator
        # that actually ran to have failed/errored. Without the second clause a
        # command validator whose mapped name is not in the required set (e.g.
        # 'security_scan', 'integration_tests', or an unmapped 'command_N') could
        # fail while the report still reported success — a fail-open hole.
        ran_failure = any(
            result.status in (ValidationStatus.FAILED, ValidationStatus.ERROR)
            for result in results
        )
        ok = all(results_by_name[name].ok for name in self._required) and not ran_failure
        retryable = any(
            (not result.ok)
            and (
                result.validator in _RETRYABLE_VALIDATORS
                or "timeout" in result.summary.lower()
            )
            for result in results
        )
        artifact_path = self._write_report(results, missing, ok, retryable)
        return ValidationReport(
            task_id=self._contract.task_id,
            ok=ok,
            retryable=retryable,
            results=results,
            missing_required=missing,
            artifact_path=artifact_path,
        )

    def _run_one(
        self, name: str, changed_files: Sequence[str], diff_text: str
    ) -> ValidationResult | None:
        if name == "worktree_boundary":
            return self._check_worktree_boundary(changed_files)
        if name == "changed_files_policy":
            return self._check_changed_files_policy(changed_files)
        if name == "diff_size_policy":
            return self._check_diff_size(diff_text)
        if name == "forbidden_pattern":
            return self._check_forbidden_patterns(diff_text)
        command = self._command_validators.get(name)
        if command is not None:
            return self._run_command_validator(name, command)
        return None

    def _check_worktree_boundary(self, changed_files: Sequence[str]) -> ValidationResult:
        escaped = []
        for raw in changed_files:
            path = Path(raw)
            if not path.is_absolute():
                continue
            resolved = path.resolve()
            if not self._is_relative_to(resolved, self._worktree_root):
                escaped.append(raw)
        if escaped:
            return ValidationResult(
                validator="worktree_boundary",
                status=ValidationStatus.FAILED,
                summary=f"changed files outside worktree: {', '.join(escaped)}",
            )
        return ValidationResult(
            validator="worktree_boundary",
            status=ValidationStatus.PASSED,
            summary="all changed files are inside the worktree",
        )

    def _check_changed_files_policy(self, changed_files: Sequence[str]) -> ValidationResult:
        rel_paths = [self._normalize_changed_path(path) for path in changed_files]
        violations: list[str] = []
        if len(rel_paths) > self._contract.limits.max_changed_files:
            violations.append(
                f"{len(rel_paths)} changed files exceeds limit "
                f"{self._contract.limits.max_changed_files}"
            )
        forbidden = [
            path for path in rel_paths if self._matches_any(path, self._contract.forbidden_files)
        ]
        if forbidden:
            violations.append(f"forbidden files changed: {', '.join(forbidden)}")
        if self._contract.allowed_files:
            outside_allowed = [
                path for path in rel_paths if not self._matches_any(path, self._contract.allowed_files)
            ]
            if outside_allowed:
                violations.append(f"files outside allowed scope: {', '.join(outside_allowed)}")
        if violations:
            return ValidationResult(
                validator="changed_files_policy",
                status=ValidationStatus.FAILED,
                summary="; ".join(violations),
            )
        return ValidationResult(
            validator="changed_files_policy",
            status=ValidationStatus.PASSED,
            summary=f"{len(rel_paths)} changed file(s) within policy",
        )

    def _check_diff_size(self, diff_text: str) -> ValidationResult:
        changed_lines = self._changed_diff_lines(diff_text)
        if changed_lines > self._contract.limits.max_diff_lines:
            return ValidationResult(
                validator="diff_size_policy",
                status=ValidationStatus.FAILED,
                summary=(
                    f"{changed_lines} changed diff lines exceeds limit "
                    f"{self._contract.limits.max_diff_lines}"
                ),
            )
        return ValidationResult(
            validator="diff_size_policy",
            status=ValidationStatus.PASSED,
            summary=f"{changed_lines} changed diff lines within limit",
        )

    def _check_forbidden_patterns(self, diff_text: str) -> ValidationResult:
        # Only scan newly added lines; context/removed lines are not new risk.
        added = "\n".join(
            line[1:]
            for line in diff_text.splitlines()
            if line.startswith("+") and not line.startswith("+++")
        )
        hits: list[str] = []
        for pattern in self._forbidden_patterns:
            match = re.search(pattern, added)
            if match:
                hits.append(match.group(0))
        if hits:
            return ValidationResult(
                validator="forbidden_pattern",
                status=ValidationStatus.FAILED,
                summary=f"forbidden patterns found: {', '.join(hits)}",
            )
        return ValidationResult(
            validator="forbidden_pattern",
            status=ValidationStatus.PASSED,
            summary="no forbidden patterns found",
        )

    def _run_command_validator(
        self, name: str, command: Sequence[str] | str
    ) -> ValidationResult:
        if self._runner is None:
            return ValidationResult(
                validator=name,
                status=ValidationStatus.SKIPPED,
                summary="command runner not configured",
            )
        try:
            run = self._runner.run(command)
        except CommandRunnerError as exc:
            return ValidationResult(
                validator=name,
                status=ValidationStatus.ERROR,
                summary=str(exc),
            )
        status = ValidationStatus.PASSED if run.exit_code == 0 and not run.timed_out else ValidationStatus.FAILED
        if run.timed_out:
            status = ValidationStatus.ERROR
        summary = run.stderr_summary or run.stdout_summary or "command completed with no output"
        if run.timed_out:
            summary = f"timeout after command validator {name}"
        return ValidationResult(
            validator=name,
            status=status,
            exit_code=run.exit_code,
            summary=summary,
            artifact_path=str(run.stdout_path),
        )

    def _normalize_changed_path(self, raw: str) -> str:
        path = Path(raw)
        if path.is_absolute():
            try:
                return path.resolve().relative_to(self._worktree_root).as_posix()
            except ValueError:
                return path.as_posix()
        return raw.replace("\\", "/")

    @staticmethod
    def _matches_any(path: str, patterns: Sequence[str]) -> bool:
        normalized = path.replace("\\", "/")
        return any(fnmatch.fnmatch(normalized, pattern.replace("\\", "/")) for pattern in patterns)

    @staticmethod
    def _changed_diff_lines(diff_text: str) -> int:
        # Lazy import avoids an import cycle: implementation.local depends on
        # this module, so we cannot import the package at module load time.
        from ..implementation.diff import count_changed_diff_lines

        return count_changed_diff_lines(diff_text)

    @staticmethod
    def _is_relative_to(path: Path, parent: Path) -> bool:
        try:
            path.relative_to(parent)
        except ValueError:
            return False
        return True

    def _write_report(
        self,
        results: Sequence[ValidationResult],
        missing_required: Sequence[str],
        ok: bool,
        retryable: bool,
    ) -> Path:
        self._reports_dir.mkdir(parents=True, exist_ok=True)
        path = self._reports_dir / f"{self._contract.task_id}-{uuid.uuid4().hex}.validation.json"
        payload = {
            "task_id": self._contract.task_id,
            "ok": ok,
            "retryable": retryable,
            "missing_required": list(missing_required),
            "results": [result.model_dump(mode="json") for result in results],
        }
        path.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
        return path


def _required_validators_from_config(config_dir: Path) -> list[str]:
    policy_path = config_dir / "policies.yaml"
    if not policy_path.exists():
        return list(_DEFAULT_REQUIRED)
    data = yaml.safe_load(policy_path.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        raise ValueError(f"expected a mapping at top level of {policy_path}")
    validation = data.get("validation", {}) or {}
    if not isinstance(validation, dict):
        raise ValueError(f"expected validation mapping in {policy_path}")
    required = validation.get("require", _DEFAULT_REQUIRED) or _DEFAULT_REQUIRED
    return [str(item) for item in required]
