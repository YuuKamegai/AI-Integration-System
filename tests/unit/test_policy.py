"""Slice 2 — PolicyEngine: command allowlist + risk classification."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ai_team.domain import RiskLevel, TaskContract
from ai_team.orchestrator.policy import PolicyEngine

REPO_ROOT = Path(__file__).resolve().parents[2]


def make_contract(commands: list[str] | None = None, risk: dict[str, Any] | None = None) -> TaskContract:
    data: dict[str, Any] = {
        "task_id": "TASK-100",
        "title": "t",
        "role": "implementer",
        "objective": "o",
        "repository": {"path": ".", "base_branch": "main"},
        "allowed_files": ["src/**"],
        "forbidden_files": [".env"],
        "acceptance_criteria": ["x"],
        "commands": commands if commands is not None else ["pytest -q"],
        "limits": {
            "max_changed_files": 3,
            "max_diff_lines": 100,
            "max_attempts": 2,
            "timeout_seconds": 600,
        },
        "risk": risk or {"level": "low", "categories": []},
    }
    return TaskContract.model_validate(data)


def engine(**over: Any) -> PolicyEngine:
    policies: dict[str, Any] = {
        "execution": {"allowed_commands": ["git", "pytest", "ruff", "python"]},
        "risk": {"auto_escalate": ["payment", "custom_sensitive"]},
    }
    policies.update(over)
    return PolicyEngine(policies)


# --- command allowlist ---------------------------------------------------------


def test_allowlisted_commands_pass() -> None:
    violations = engine().check_commands(make_contract(["pytest -q", "ruff check ."]))
    assert violations == []


def test_non_allowlisted_command_flagged() -> None:
    violations = engine().check_commands(make_contract(["curl http://evil"]))
    assert len(violations) == 1
    assert "curl" in violations[0]


def test_shell_chaining_rejected() -> None:
    violations = engine().check_commands(make_contract(["pytest | tee out.log"]))
    assert violations  # piping implies a shell, which is forbidden


def test_command_substitution_rejected() -> None:
    violations = engine().check_commands(make_contract(["python $(whoami).py"]))
    assert violations


def test_empty_command_flagged() -> None:
    violations = engine().check_commands(make_contract(["   "]))
    assert violations


def test_python_inline_code_flag_rejected() -> None:
    # `python -c <code>` is arbitrary code execution and defeats the allowlist.
    violations = engine().check_commands(make_contract(["python -c print(1)"]))
    assert len(violations) == 1
    assert "inline code execution" in violations[0]


def test_python_module_flag_still_allowed() -> None:
    # `-m` runs an installed module (e.g. pytest); it must remain allowed.
    violations = engine().check_commands(make_contract(["python -m pytest -q"]))
    assert violations == []


def test_uv_run_python_inline_flag_rejected() -> None:
    # `uv run python -c <code>` smuggles inline execution past the allowlist:
    # `uv` is allowlisted, so the guard must inspect the wrapped interpreter.
    violations = engine(
        execution={"allowed_commands": ["git", "pytest", "ruff", "python", "uv"]}
    ).check_commands(make_contract(["uv run python -c print(1)"]))
    assert len(violations) == 1
    assert "inline code execution" in violations[0]


def test_uv_run_double_dash_python_inline_flag_rejected() -> None:
    violations = engine(
        execution={"allowed_commands": ["git", "pytest", "ruff", "python", "uv"]}
    ).check_commands(make_contract(["uv run -- python -c print(1)"]))
    assert len(violations) == 1
    assert "inline code execution" in violations[0]


def test_uv_run_pytest_still_allowed() -> None:
    # Legitimate wrapper use (no interpreter inline flag) must not be flagged.
    violations = engine(
        execution={"allowed_commands": ["git", "pytest", "ruff", "python", "uv"]}
    ).check_commands(make_contract(["uv run pytest -q"]))
    assert violations == []


def test_node_eval_flag_rejected() -> None:
    violations = engine(
        execution={"allowed_commands": ["git", "pytest", "ruff", "python", "node"]}
    ).check_commands(make_contract(["node -e console.log(1)"]))
    assert len(violations) == 1
    assert "inline code execution" in violations[0]


# --- risk classification -------------------------------------------------------


def test_high_level_forces_escalation() -> None:
    a = engine().classify_risk(make_contract(risk={"level": "high", "categories": []}))
    assert a.escalate is True
    assert a.level is RiskLevel.HIGH
    assert any("level" in r for r in a.reasons)


def test_enum_high_risk_category_escalates() -> None:
    a = engine().classify_risk(make_contract(risk={"level": "low", "categories": ["payment"]}))
    assert a.escalate is True
    assert any("payment" in r for r in a.reasons)


def test_policy_only_category_escalates() -> None:
    # "custom_sensitive" is not a built-in high-risk category, only a policy one
    a = engine().classify_risk(
        make_contract(risk={"level": "low", "categories": ["custom_sensitive"]})
    )
    assert a.escalate is True
    assert any("custom_sensitive" in r for r in a.reasons)


def test_low_risk_does_not_escalate() -> None:
    a = engine().classify_risk(make_contract(risk={"level": "low", "categories": []}))
    assert a.escalate is False
    assert a.reasons == []


# --- aggregate validate --------------------------------------------------------


def test_validate_clean_contract_is_valid() -> None:
    report = engine().validate(make_contract(["pytest -q"], {"level": "low", "categories": []}))
    assert report.valid is True
    assert report.command_violations == []
    assert report.risk.escalate is False
    assert len(report.content_hash) == 64


def test_validate_flags_bad_command() -> None:
    report = engine().validate(make_contract(["curl x"]))
    assert report.valid is False
    assert report.command_violations


def test_from_config_dir_loads_real_policies() -> None:
    eng = PolicyEngine.from_config_dir(REPO_ROOT / "config")
    assert "pytest" in eng.command_allowlist
    assert "payment" in eng.auto_escalate_categories
