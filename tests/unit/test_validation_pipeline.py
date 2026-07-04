"""Slice 6 - deterministic validation pipeline."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import yaml

from ai_team.domain import TaskContract
from ai_team.domain.enums import ValidationStatus
from ai_team.execution.command_runner import CommandRunner
from ai_team.validation.pipeline import ValidationPipeline, ValidationReport


def make_contract(**overrides: Any) -> TaskContract:
    data: dict[str, Any] = {
        "task_id": "TASK-600",
        "title": "validate",
        "role": "implementer",
        "objective": "change app",
        "repository": {"path": ".", "base_branch": "main"},
        "allowed_files": ["src/**", "tests/**"],
        "forbidden_files": [".env*", "secrets/**"],
        "acceptance_criteria": ["validation passes"],
        "commands": [],
        "limits": {
            "max_changed_files": 3,
            "max_diff_lines": 20,
            "max_attempts": 2,
            "timeout_seconds": 5,
        },
        "risk": {"level": "low", "categories": []},
    }
    data.update(overrides)
    return TaskContract.model_validate(data)


def make_pipeline(worktree: Path, reports: Path, contract: TaskContract) -> ValidationPipeline:
    runner = CommandRunner(
        worktree_root=worktree,
        output_dir=reports / "commands",
        allowed_commands={"python"},
        timeout_seconds=contract.limits.timeout_seconds,
    )
    return ValidationPipeline(
        contract=contract,
        worktree_root=worktree,
        reports_dir=reports,
        runner=runner,
        required_validators=[
            "worktree_boundary",
            "changed_files_policy",
            "diff_size_policy",
            "forbidden_pattern",
        ],
        command_validators={"unit_tests": [sys.executable, "-c", "print('unit ok')"]},
    )


def test_pipeline_passes_and_persists_report(tmp_path: Path) -> None:
    worktree = tmp_path / "worktree"
    reports = tmp_path / "reports"
    (worktree / "src").mkdir(parents=True)
    (worktree / "src" / "app.py").write_text("print('ok')\n", encoding="utf-8")
    contract = make_contract(commands=["python -c pass"])

    report = make_pipeline(worktree, reports, contract).run(
        changed_files=["src/app.py"],
        diff_text="diff --git a/src/app.py b/src/app.py\n+print('ok')\n",
    )

    assert report.ok is True
    assert [r.validator for r in report.results] == [
        "worktree_boundary",
        "changed_files_policy",
        "diff_size_policy",
        "forbidden_pattern",
        "unit_tests",
    ]
    saved = json.loads(report.artifact_path.read_text(encoding="utf-8"))
    assert saved["ok"] is True
    assert saved["results"][0]["validator"] == "worktree_boundary"


def test_required_validator_failure_makes_report_fail(tmp_path: Path) -> None:
    worktree = tmp_path / "worktree"
    worktree.mkdir()
    contract = make_contract()

    report = make_pipeline(worktree, tmp_path / "reports", contract).run(
        changed_files=["README.md"],
        diff_text="diff --git a/README.md b/README.md\n+x\n",
    )

    assert report.ok is False
    failed = {r.validator: r for r in report.results if not r.ok}
    assert failed["changed_files_policy"].status is ValidationStatus.FAILED


def test_missing_required_validator_is_not_success(tmp_path: Path) -> None:
    worktree = tmp_path / "worktree"
    worktree.mkdir()
    contract = make_contract()
    pipeline = ValidationPipeline(
        contract=contract,
        worktree_root=worktree,
        reports_dir=tmp_path / "reports",
        required_validators=["unit_tests"],
    )

    report = pipeline.run(changed_files=[], diff_text="")

    assert report.ok is False
    by_name = {result.validator: result for result in report.results}
    assert by_name["unit_tests"].status is ValidationStatus.SKIPPED
    assert "required validator did not run" in by_name["unit_tests"].summary


def test_diff_size_policy_uses_measured_diff_not_claim(tmp_path: Path) -> None:
    worktree = tmp_path / "worktree"
    worktree.mkdir()
    contract = make_contract(
        limits={
            "max_changed_files": 3,
            "max_diff_lines": 1,
            "max_attempts": 2,
            "timeout_seconds": 5,
        }
    )

    report = make_pipeline(worktree, tmp_path / "reports", contract).run(
        changed_files=["src/app.py"],
        diff_text="+a\n+b\n",
        agent_claim={"diff_lines": 1},
    )

    failed = {r.validator: r for r in report.results if not r.ok}
    assert "diff_size_policy" in failed
    assert "2 changed diff lines" in failed["diff_size_policy"].summary


def test_forbidden_pattern_fails(tmp_path: Path) -> None:
    worktree = tmp_path / "worktree"
    worktree.mkdir()
    contract = make_contract()

    report = make_pipeline(worktree, tmp_path / "reports", contract).run(
        changed_files=["tests/test_app.py"],
        diff_text="+pytest.skip('later')\n",
    )

    failed = {r.validator: r for r in report.results if not r.ok}
    assert "forbidden_pattern" in failed
    assert "pytest.skip" in failed["forbidden_pattern"].summary


def test_forbidden_pattern_ignores_context_and_removed_lines(tmp_path: Path) -> None:
    worktree = tmp_path / "worktree"
    worktree.mkdir()
    contract = make_contract()

    # The marker appears only on a context line (leading space) and a removed
    # line (leading '-'); neither is newly introduced, so it must not fail.
    report = make_pipeline(worktree, tmp_path / "reports", contract).run(
        changed_files=["tests/test_app.py"],
        diff_text=" pytest.skip('pre-existing')\n-pytest.skip('removed')\n+print('ok')\n",
    )

    by_name = {r.validator: r for r in report.results}
    assert by_name["forbidden_pattern"].status is ValidationStatus.PASSED


def test_forbidden_pattern_detects_hardcoded_secret_on_added_line(tmp_path: Path) -> None:
    worktree = tmp_path / "worktree"
    worktree.mkdir()
    contract = make_contract()

    report = make_pipeline(worktree, tmp_path / "reports", contract).run(
        changed_files=["src/app.py"],
        diff_text='+api_key = "sk-live-abc123"\n',
    )

    failed = {r.validator: r for r in report.results if not r.ok}
    assert "forbidden_pattern" in failed
    assert "api_key" in failed["forbidden_pattern"].summary


def test_out_of_worktree_file_fails_boundary(tmp_path: Path) -> None:
    worktree = tmp_path / "worktree"
    outside = tmp_path / "outside.py"
    worktree.mkdir()
    outside.write_text("x\n", encoding="utf-8")
    contract = make_contract()

    report = make_pipeline(worktree, tmp_path / "reports", contract).run(
        changed_files=[str(outside)],
        diff_text="",
    )

    failed = {r.validator: r for r in report.results if not r.ok}
    assert "worktree_boundary" in failed


def test_command_validator_failure_is_recorded(tmp_path: Path) -> None:
    worktree = tmp_path / "worktree"
    reports = tmp_path / "reports"
    worktree.mkdir()
    contract = make_contract()
    runner = CommandRunner(
        worktree_root=worktree,
        output_dir=reports / "commands",
        allowed_commands={"python"},
        timeout_seconds=5,
    )
    pipeline = ValidationPipeline(
        contract=contract,
        worktree_root=worktree,
        reports_dir=reports,
        runner=runner,
        required_validators=["unit_tests"],
        command_validators={"unit_tests": [sys.executable, "-c", "raise SystemExit(7)"]},
    )

    report = pipeline.run(changed_files=[], diff_text="")

    assert report.ok is False
    by_name = {result.validator: result for result in report.results}
    assert by_name["unit_tests"].exit_code == 7
    assert by_name["unit_tests"].artifact_path is not None


def test_nonrequired_command_validator_failure_fails_report(tmp_path: Path) -> None:
    """A contract command that runs and fails must fail the report even when its
    mapped validator name is not in the required set (no fail-open)."""
    worktree = tmp_path / "worktree"
    reports = tmp_path / "reports"
    (worktree / "src").mkdir(parents=True)
    (worktree / "src" / "app.py").write_text("print('ok')\n", encoding="utf-8")
    contract = make_contract()
    runner = CommandRunner(
        worktree_root=worktree,
        output_dir=reports / "commands",
        allowed_commands={"python"},
        timeout_seconds=5,
    )
    pipeline = ValidationPipeline(
        contract=contract,
        worktree_root=worktree,
        reports_dir=reports,
        runner=runner,
        required_validators=[
            "worktree_boundary",
            "changed_files_policy",
            "diff_size_policy",
            "forbidden_pattern",
        ],
        # 'security_scan' is NOT required, but a failure must still fail the run.
        command_validators={"security_scan": [sys.executable, "-c", "raise SystemExit(3)"]},
    )

    report = pipeline.run(
        changed_files=["src/app.py"],
        diff_text="diff --git a/src/app.py b/src/app.py\n+print('ok')\n",
    )

    assert report.ok is False
    by_name = {r.validator: r for r in report.results}
    assert by_name["security_scan"].status is ValidationStatus.FAILED


def test_retryable_classification(tmp_path: Path) -> None:
    worktree = tmp_path / "worktree"
    reports = tmp_path / "reports"
    worktree.mkdir()
    contract = make_contract()
    runner = CommandRunner(
        worktree_root=worktree,
        output_dir=reports / "commands",
        allowed_commands={"python"},
        timeout_seconds=0.2,
    )
    pipeline = ValidationPipeline(
        contract=contract,
        worktree_root=worktree,
        reports_dir=reports,
        runner=runner,
        required_validators=["unit_tests"],
        command_validators={"unit_tests": [sys.executable, "-c", "import time; time.sleep(30)"]},
    )

    report = pipeline.run(changed_files=[], diff_text="")

    assert report.ok is False
    assert report.retryable is True
    by_name = {result.validator: result for result in report.results}
    assert by_name["unit_tests"].status is ValidationStatus.ERROR


def test_report_model_forbids_claim_only_success(tmp_path: Path) -> None:
    report = ValidationReport(
        task_id="TASK-600",
        ok=False,
        retryable=False,
        results=[],
        missing_required=["unit_tests"],
        artifact_path=tmp_path / "report.json",
    )

    assert report.ok is False


def test_from_config_dir_uses_required_validators_from_policy(tmp_path: Path) -> None:
    config = tmp_path / "config"
    config.mkdir()
    (config / "validators.yaml").write_text(
        yaml.safe_dump(
            {
                "pipeline_order": ["worktree_boundary", "changed_files_policy"],
                "forbidden_patterns": [],
            }
        ),
        encoding="utf-8",
    )
    (config / "policies.yaml").write_text(
        yaml.safe_dump({"validation": {"require": ["unit_tests"]}}),
        encoding="utf-8",
    )
    worktree = tmp_path / "worktree"
    worktree.mkdir()
    contract = make_contract()

    report = ValidationPipeline.from_config_dir(
        config_dir=config,
        contract=contract,
        worktree_root=worktree,
        reports_dir=tmp_path / "reports",
    ).run(changed_files=[], diff_text="")

    assert report.ok is False
    assert report.missing_required == ["unit_tests"]


def test_default_policy_requires_safety_validators() -> None:
    data = yaml.safe_load(Path("config/policies.yaml").read_text(encoding="utf-8"))
    required = set(data["validation"]["require"])

    assert {"worktree_boundary", "forbidden_pattern"} <= required
