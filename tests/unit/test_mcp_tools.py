"""Slice 10 - MCP tool service boundary."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel

from ai_team.agents.gateway import GatewayResponse, TokenUsage
from ai_team.agents.schemas import RepoScoutResult
from ai_team.domain import TaskContract, ValidationResult, ValidationStatus
from ai_team.mcp.server import McpToolService, create_tool_manifest
from ai_team.persistence.repository import PersistentOrchestratorStore


class FakeGateway:
    def complete_structured(
        self, *, system_prompt: str, user_prompt: str, schema_model: type[Any]
    ) -> GatewayResponse[Any]:
        parsed: BaseModel = RepoScoutResult(
            summary="repo ok",
            candidate_files=["app.py"],
            confidence=0.8,
        )
        return GatewayResponse(
            parsed=parsed,
            raw_output="{}",
            usage=TokenUsage(),
            response_time_ms=1.0,
            model="fake",
            attempts=1,
        )


def write_contract(path: Path, repo: Path, *, high_risk: bool = False) -> TaskContract:
    data: dict[str, Any] = {
        "task_id": "TASK-1000",
        "title": "mcp",
        "role": "repository-scout",
        "objective": "find app",
        "repository": {"path": str(repo), "base_branch": "main"},
        "allowed_files": ["app.py"],
        "forbidden_files": [".env*"],
        "acceptance_criteria": ["ok"],
        "commands": ["pytest -q"],
        "limits": {
            "max_changed_files": 3,
            "max_diff_lines": 50,
            "max_attempts": 2,
            "timeout_seconds": 5,
        },
        "risk": {"level": "high" if high_risk else "low", "categories": ["payment"] if high_risk else []},
    }
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return TaskContract.model_validate(data)


def make_service(tmp_path: Path, store: PersistentOrchestratorStore | None = None) -> McpToolService:
    store = store or PersistentOrchestratorStore(tmp_path / "state.db")
    store.init_db()
    return McpToolService(
        config_dir=Path("config"),
        roles_dir=Path("config/roles"),
        reports_dir=tmp_path / "reports",
        store=store,
        gateway_factory=lambda: FakeGateway(),
    )


def test_manifest_exposes_required_tools() -> None:
    manifest = create_tool_manifest()
    names = {tool.name for tool in manifest.tools}

    assert {
        "delegate_local_readonly",
        "get_task_status",
        "get_validation_report",
        "delegate_local_implementation",
    } <= names


def test_delegate_local_readonly_runs_agent(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "app.py").write_text("print('x')\n", encoding="utf-8")
    contract_path = tmp_path / "contract.yaml"
    write_contract(contract_path, repo)

    result = make_service(tmp_path).delegate_local_readonly(str(contract_path))

    assert result["ok"] is True
    assert result["role"] == "repository-scout"
    assert result["trustworthy"] is True
    assert result["result"]["candidate_files"] == ["app.py"]


def test_get_task_status_from_store(tmp_path: Path) -> None:
    store = PersistentOrchestratorStore(tmp_path / "state.db")
    store.init_db()
    contract_path = tmp_path / "contract.yaml"
    contract = write_contract(contract_path, tmp_path)
    store.create_task(contract, assigned_model="local")

    status = make_service(tmp_path, store).get_task_status("TASK-1000")

    assert status["ok"] is True
    assert status["task"]["task_id"] == "TASK-1000"
    assert status["task"]["status"] == "queued"


def test_get_validation_report_never_claims_missing_tests_passed(tmp_path: Path) -> None:
    store = PersistentOrchestratorStore(tmp_path / "state.db")
    store.init_db()
    contract_path = tmp_path / "contract.yaml"
    contract = write_contract(contract_path, tmp_path)
    store.create_task(contract)
    store.record_validation_result(
        "TASK-1000",
        ValidationResult(
            validator="unit_tests",
            status=ValidationStatus.FAILED,
            exit_code=1,
            summary="1 failed",
        ),
    )

    report = make_service(tmp_path, store).get_validation_report("TASK-1000")

    assert report["ok"] is True
    assert report["validation_ok"] is False
    assert report["results"][0]["status"] == "failed"


def test_implementation_tool_requires_contract(tmp_path: Path) -> None:
    result = make_service(tmp_path).delegate_local_implementation(None)

    assert result["ok"] is False
    assert "Task Contract" in result["reason"]


def test_high_risk_implementation_is_auto_rejected(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    contract_path = tmp_path / "contract.yaml"
    write_contract(contract_path, repo, high_risk=True)

    result = make_service(tmp_path).delegate_local_implementation(str(contract_path))

    assert result["ok"] is False
    assert result["status"] == "awaiting_approval"
    assert "requires escalation" in " ".join(result["reasons"]).lower()


def test_low_risk_implementation_tool_is_present_but_deferred(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    contract_path = tmp_path / "contract.yaml"
    write_contract(contract_path, repo)

    result = make_service(tmp_path).delegate_local_implementation(str(contract_path))

    assert result["ok"] is False
    assert result["status"] == "not_implemented"
    assert "Slice 7" in result["reason"]


def test_supervisor_prompt_loads(tmp_path: Path) -> None:
    prompt = make_service(tmp_path).supervisor_prompt()

    assert "Task Contract" in prompt
    assert "validation" in prompt.lower()
