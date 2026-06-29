"""Slice 12 - optimization metrics and routing."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from typer.testing import CliRunner

from ai_team.cli import app
from ai_team.domain import TaskContract
from ai_team.persistence.repository import PersistentOrchestratorStore
from ai_team.telemetry.optimization import (
    OptimizationConfig,
    OptimizationReporter,
    RoutingOptimizer,
)


runner = CliRunner()


def make_contract(task_id: str = "TASK-1200", **overrides: Any) -> TaskContract:
    data: dict[str, Any] = {
        "task_id": task_id,
        "title": "optimize",
        "role": "implementer",
        "objective": "measure routing",
        "repository": {"path": ".", "base_branch": "main"},
        "allowed_files": ["src/**"],
        "forbidden_files": [".env*"],
        "acceptance_criteria": ["metrics are visible"],
        "commands": ["pytest -q"],
        "limits": {
            "max_changed_files": 3,
            "max_diff_lines": 50,
            "max_attempts": 2,
            "timeout_seconds": 5,
        },
        "risk": {"level": "low", "categories": ["backend"]},
    }
    data.update(overrides)
    return TaskContract.model_validate(data)


def make_store(tmp_path: Path) -> PersistentOrchestratorStore:
    store = PersistentOrchestratorStore(tmp_path / "state.db")
    store.init_db()
    return store


def test_dashboard_summarizes_per_model_success_and_tokens(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    store.create_task(make_contract("TASK-A"), assigned_model="local_default")
    store.create_task(make_contract("TASK-B"), assigned_model="cloud_implementer")
    store.record_attempt(
        "TASK-A",
        attempt_number=1,
        model="local_default",
        result={"success": True},
        token_usage={"total_tokens": 1000},
        summary="passed",
    )
    store.record_attempt(
        "TASK-B",
        attempt_number=1,
        model="cloud_implementer",
        result={"success": False, "escalation_reason": "validation_failed"},
        failure_type="validation_failed",
        token_usage={"total_tokens": 2000},
        summary="failed",
    )
    config = OptimizationConfig.model_validate(
        {
            "models": {
                "local_default": {"provider": "ollama", "model": "qwen"},
                "cloud_implementer": {"provider": "openai", "model": "gpt"},
            },
            "optimization": {
                "cloud_cost_per_1k_tokens_usd": 0.02,
                "local_cost_per_1k_tokens_usd": 0.0,
            },
        }
    )

    dashboard = OptimizationReporter(store, config).build_dashboard()

    assert dashboard.total_attempts == 2
    assert dashboard.model_stats["local_default"].success_rate == 1.0
    assert dashboard.model_stats["cloud_implementer"].success_rate == 0.0
    assert dashboard.cloud_tokens == 2000
    assert dashboard.token_savings.estimated_net_savings_usd == 0.02
    assert dashboard.escalation_reasons["validation_failed"] == 1
    assert "backend" in dashboard.task_tags


def test_routing_uses_yaml_ab_test_without_code_changes() -> None:
    config = OptimizationConfig.model_validate(
        {
            "models": {
                "local_default": {"provider": "ollama", "model": "qwen"},
                "cloud_implementer": {"provider": "openai", "model": "gpt"},
            },
            "routing": {"implementer_low_risk": "local_default"},
            "optimization": {
                "ab_tests": {
                    "implementer_low_risk": {
                        "variants": [
                            {"model": "local_default", "weight": 0},
                            {"model": "cloud_implementer", "weight": 100},
                        ]
                    }
                }
            },
        }
    )

    decision = RoutingOptimizer(config).choose_model("implementer_low_risk", task_id="TASK-1200")

    assert decision.model == "cloud_implementer"
    assert decision.reason == "ab_test"


def test_low_quality_model_is_auto_disabled(tmp_path: Path) -> None:
    config = OptimizationConfig.model_validate(
        {
            "models": {"local_default": {"provider": "ollama", "model": "qwen"}},
            "optimization": {
                "min_attempts_for_disable": 3,
                "failure_rate_disable_threshold": 0.75,
            },
        }
    )
    reporter = OptimizationReporter(make_store(tmp_path), config)

    disabled = reporter.auto_disabled_models(
        {
            "local_default": {"attempts": 4, "successes": 1},
            "new_model": {"attempts": 2, "successes": 0},
        }
    )
    reasons = reporter.auto_stop_reasons(
        {
            "local_default": {"attempts": 4, "successes": 1},
            "new_model": {"attempts": 2, "successes": 0},
        }
    )

    assert disabled == ["local_default"]
    assert reasons == ["failure-rate spike: local_default failure_rate=0.75 attempts=4"]


def test_cli_metrics_dashboard_shows_model_success(tmp_path: Path) -> None:
    db = tmp_path / "state.db"
    store = PersistentOrchestratorStore(db)
    store.init_db()
    store.create_task(make_contract(), assigned_model="local_default")
    store.record_attempt(
        "TASK-1200",
        attempt_number=1,
        model="local_default",
        result={"success": True},
        token_usage={"total_tokens": 500},
        summary="passed",
    )

    result = runner.invoke(
        app,
        [
            "metrics",
            "dashboard",
            "--db",
            str(db),
            "--config-dir",
            str(Path("config")),
        ],
    )

    assert result.exit_code == 0, result.output
    assert "local_default" in result.output
    assert "success_rate=1.00" in result.output
