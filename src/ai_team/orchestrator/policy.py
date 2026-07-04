"""Slice 2 — PolicyEngine: command allowlist + risk classification.

Turns the declarative rules in ``config/policies.yaml`` into machine checks over a
``TaskContract``: which executables are permitted, and whether the task must be
escalated to the cloud supervisor rather than completed by a local LLM alone.
"""

from __future__ import annotations

import shlex
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel

from ..domain.enums import HIGH_RISK_CATEGORIES, RiskLevel
from ..domain.task import TaskContract

# Characters that imply a shell (chaining, piping, redirection, substitution).
# Commands are run with shell=False, so any of these makes a command unrunnable
# and is treated as a policy violation at contract-validation time.
_SHELL_METACHARACTERS = ("|", "&", ";", ">", "<", "`", "$(", "${", "\n", "&&", "||")

# Interpreters whose inline-eval flags turn an allowlisted executable into
# arbitrary code execution, defeating the allowlist. ``-m`` (module) and script
# files stay allowed; only inline source is rejected.
_INTERPRETERS = frozenset({"python", "python3", "node", "deno", "ruby", "perl"})
_INLINE_EXEC_FLAGS = frozenset({"-c", "-e", "--eval", "--exec"})
# Wrapper runners that themselves run another executable (e.g. ``uv run python``,
# ``npx tsx``). An allowlisted wrapper must not become a way to smuggle an
# interpreter's inline-exec flag past the guard, so the wrapped command is
# re-inspected for a nested interpreter invocation.
_RUNNER_WRAPPERS = frozenset({"uv", "uvx", "npx", "npm", "pnpm", "poetry", "pipx"})


class RiskAssessment(BaseModel):
    """Outcome of classifying a contract's risk."""

    level: RiskLevel
    escalate: bool
    reasons: list[str]


class ContractValidationReport(BaseModel):
    """Aggregate result of validating a contract against policy."""

    task_id: str
    content_hash: str
    valid: bool
    command_violations: list[str]
    risk: RiskAssessment


class PolicyEngine:
    """Evaluates Task Contracts against the configured policies."""

    def __init__(self, policies: dict[str, Any]) -> None:
        self._policies = policies
        execution = policies.get("execution", {}) or {}
        risk = policies.get("risk", {}) or {}
        self._command_allowlist = frozenset(execution.get("allowed_commands", []) or [])
        self._auto_escalate = frozenset(risk.get("auto_escalate", []) or [])

    @classmethod
    def from_config_dir(cls, config_dir: Path) -> PolicyEngine:
        path = config_dir / "policies.yaml"
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        if not isinstance(data, dict):
            raise ValueError(f"expected a mapping at top level of {path}")
        return cls(data)

    @property
    def command_allowlist(self) -> frozenset[str]:
        return self._command_allowlist

    @property
    def auto_escalate_categories(self) -> frozenset[str]:
        return self._auto_escalate

    # -- command allowlist -----------------------------------------------------

    def check_commands(self, contract: TaskContract) -> list[str]:
        """Return human-readable violations for commands the contract may not run."""
        violations: list[str] = []
        for raw in contract.commands:
            violation = self._check_one_command(raw)
            if violation is not None:
                violations.append(violation)
        return violations

    def _check_one_command(self, raw: str) -> str | None:
        if any(meta in raw for meta in _SHELL_METACHARACTERS):
            return f"shell metacharacters are not allowed: {raw!r}"
        try:
            tokens = shlex.split(raw, posix=True)
        except ValueError as exc:
            return f"unparseable command {raw!r}: {exc}"
        if not tokens:
            return f"empty command: {raw!r}"
        executable = Path(tokens[0]).name
        if executable not in self._command_allowlist:
            return f"command not in allowlist: {executable!r} (in {raw!r})"
        inline = self._interpreter_inline_flag(executable, tokens[1:])
        if inline is not None:
            return f"inline code execution flag not allowed for {executable!r}: {inline!r} (in {raw!r})"
        return None

    @classmethod
    def _interpreter_inline_flag(cls, executable: str, args: list[str]) -> str | None:
        stem = Path(executable).stem
        if executable in _INTERPRETERS or stem in _INTERPRETERS:
            return cls._find_inline_flag(args)
        # A wrapper runner (uv/npx/...) may invoke an interpreter with an inline
        # flag: scan the wrapped tokens for a nested interpreter and inspect the
        # flags that follow it. ``--`` and wrapper subcommands are just skipped.
        if executable in _RUNNER_WRAPPERS or stem in _RUNNER_WRAPPERS:
            for index, token in enumerate(args):
                if token in _INTERPRETERS or Path(token).stem in _INTERPRETERS:
                    return cls._find_inline_flag(args[index + 1 :])
        return None

    @staticmethod
    def _find_inline_flag(args: list[str]) -> str | None:
        for arg in args:
            if arg in _INLINE_EXEC_FLAGS:
                return arg
        return None

    # -- risk classification ---------------------------------------------------

    def classify_risk(self, contract: TaskContract) -> RiskAssessment:
        reasons: list[str] = []
        if contract.risk.level is RiskLevel.HIGH:
            reasons.append("risk level is 'high'")
        escalate_categories = HIGH_RISK_CATEGORIES | self._auto_escalate
        for category in contract.risk.categories:
            if category in escalate_categories:
                reasons.append(f"category '{category}' requires escalation")
        return RiskAssessment(
            level=contract.risk.level,
            escalate=bool(reasons),
            reasons=reasons,
        )

    # -- aggregate -------------------------------------------------------------

    def validate(self, contract: TaskContract) -> ContractValidationReport:
        command_violations = self.check_commands(contract)
        risk = self.classify_risk(contract)
        return ContractValidationReport(
            task_id=contract.task_id,
            content_hash=contract.content_hash(),
            valid=not command_violations,
            command_violations=command_violations,
            risk=risk,
        )
