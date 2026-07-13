"""Slice 10 - MCP tool service boundary."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel

from ai_team.agents.gateway import FallbackGateway, GatewayResponse, TokenUsage
from ai_team.agents.gateway import GatewayError, FailureType
from ai_team.agents.schemas import RepoScoutResult
from ai_team.domain import TaskContract, ValidationResult, ValidationStatus
from ai_team.implementation import ImplementerPatch
from ai_team.mcp.server import McpToolService, create_tool_manifest
from ai_team.persistence.repository import PersistentOrchestratorStore


class FakeGateway:
    @property
    def model(self) -> str:
        return "fake"

    def complete_structured(
        self, *, system_prompt: str, user_prompt: str, schema_model: type[Any]
    ) -> GatewayResponse[Any]:
        _ = system_prompt, user_prompt
        if schema_model is ImplementerPatch:
            parsed: BaseModel = ImplementerPatch(
                summary="update app",
                unified_diff=(
                    "diff --git a/app.py b/app.py\n"
                    "--- a/app.py\n"
                    "+++ b/app.py\n"
                    "@@ -1 +1 @@\n"
                    "-print('x')\n"
                    "+print('y')\n"
                ),
                confidence=0.8,
            )
        else:
            parsed = RepoScoutResult(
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


def make_service_with_config(
    tmp_path: Path, config_dir: Path, store: PersistentOrchestratorStore | None = None
) -> McpToolService:
    store = store or PersistentOrchestratorStore(tmp_path / "state.db")
    store.init_db()
    return McpToolService(
        config_dir=config_dir,
        roles_dir=Path("config/roles"),
        reports_dir=tmp_path / "reports",
        store=store,
        gateway_factory=lambda: FakeGateway(),
    )


def write_minimal_config(path: Path) -> None:
    path.mkdir()
    (path / "policies.yaml").write_text(
        yaml.safe_dump(
            {
                "execution": {"allowed_commands": ["git", "pytest", "python"]},
                "risk": {"auto_escalate": ["payment"]},
                "validation": {
                    "require": [
                        "worktree_boundary",
                        "changed_files_policy",
                        "diff_size_policy",
                        "forbidden_pattern",
                    ]
                },
            }
        ),
        encoding="utf-8",
    )
    (path / "validators.yaml").write_text(
        yaml.safe_dump(
            {
                "pipeline_order": [
                    "worktree_boundary",
                    "changed_files_policy",
                    "diff_size_policy",
                    "forbidden_pattern",
                ],
                "forbidden_patterns": ["pytest.skip"],
            }
        ),
        encoding="utf-8",
    )


def init_git_repo(path: Path) -> None:
    path.mkdir()
    run_git(path, "init")
    run_git(path, "config", "user.email", "test@example.com")
    run_git(path, "config", "user.name", "Test User")
    (path / "app.py").write_text("print('x')\n", encoding="utf-8")
    run_git(path, "add", ".")
    run_git(path, "commit", "-m", "init")


def run_git(cwd: Path, *args: str) -> None:
    result = subprocess.run(
        ["git", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr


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


def test_delegate_local_readonly_persists_completed_task_and_attempt(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "app.py").write_text("print('x')\n", encoding="utf-8")
    contract_path = tmp_path / "contract.yaml"
    write_contract(contract_path, repo)
    store = PersistentOrchestratorStore(tmp_path / "state.db")
    store.init_db()
    service = make_service(tmp_path, store)

    result = service.delegate_local_readonly(str(contract_path))

    assert result["ok"] is True
    assert service.get_task_status("TASK-1000")["task"]["status"] == "completed"
    attempts = store.attempts("TASK-1000")
    assert len(attempts) == 1
    assert attempts[0].model == "fake"
    assert attempts[0].result is not None
    validations = store.validation_runs("TASK-1000")
    assert len(validations) == 1
    assert validations[0].validator == "read_only_postconditions"
    assert validations[0].status == "passed"
    report = service.get_validation_report("TASK-1000")
    assert report["validation_ok"] is True
    assert report["validation_state"] == "passed"


def test_delegate_local_readonly_persists_failed_postconditions(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    contract_path = tmp_path / "contract.yaml"
    write_contract(contract_path, repo)
    store = PersistentOrchestratorStore(tmp_path / "state.db")
    store.init_db()
    service = McpToolService(
        config_dir=Path("config"),
        roles_dir=Path("config/roles"),
        reports_dir=tmp_path / "reports",
        store=store,
        gateway_factory=lambda: HallucinatingGateway(),
    )

    result = service.delegate_local_readonly(str(contract_path))

    assert result["ok"] is True
    assert result["trustworthy"] is False
    report = service.get_validation_report("TASK-1000")
    assert report["validation_ok"] is False
    assert report["validation_state"] == "failed"
    assert report["results"][0]["validator"] == "read_only_postconditions"


class FailingGateway:
    def complete_structured(self, **_: object) -> GatewayResponse[Any]:
        raise GatewayError(FailureType.TIMEOUT, "worker timed out")


class StructuredFailureGateway:
    @property
    def model(self) -> str:
        return "qwen3.6:35b"

    def complete_structured(self, **_: object) -> GatewayResponse[Any]:
        raise GatewayError(
            FailureType.INVALID_JSON,
            "primary returned markdown",
            model=self.model,
            usage=TokenUsage(prompt_tokens=10, completion_tokens=20, total_tokens=30),
            duration_ms=25.0,
            attempts=1,
        )


class HallucinatingGateway(FakeGateway):
    def complete_structured(
        self, *, system_prompt: str, user_prompt: str, schema_model: type[Any]
    ) -> GatewayResponse[Any]:
        response = super().complete_structured(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            schema_model=schema_model,
        )
        return GatewayResponse(
            parsed=RepoScoutResult(
                summary="repo uncertain",
                candidate_files=["missing.py"],
                confidence=0.4,
            ),
            raw_output=response.raw_output,
            usage=response.usage,
            response_time_ms=response.response_time_ms,
            model=response.model,
            attempts=response.attempts,
        )


def test_delegate_local_readonly_persists_failed_task(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "app.py").write_text("print('x')\n", encoding="utf-8")
    contract_path = tmp_path / "contract.yaml"
    write_contract(contract_path, repo)
    store = PersistentOrchestratorStore(tmp_path / "state.db")
    store.init_db()
    service = McpToolService(
        config_dir=Path("config"),
        roles_dir=Path("config/roles"),
        reports_dir=tmp_path / "reports",
        store=store,
        gateway_factory=lambda: FailingGateway(),
    )

    result = service.delegate_local_readonly(str(contract_path))

    assert result["ok"] is False
    assert result["failure_type"] == "timeout"
    assert service.get_task_status("TASK-1000")["task"]["status"] == "failed"
    assert store.attempts("TASK-1000")[0].failure_type == "timeout"


def test_build_gateway_uses_environment_base_url(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("OLLAMA_BASE_URL", "http://research-server.example:11434/v1")
    store = PersistentOrchestratorStore(tmp_path / "state.db")
    store.init_db()
    service = McpToolService(
        config_dir=Path("config"),
        roles_dir=Path("config/roles"),
        reports_dir=tmp_path / "reports",
        store=store,
    )

    gateway = service._build_gateway()

    assert gateway._gateways[0]._config.base_url == "http://research-server.example:11434/v1"

def test_delegate_local_readonly_persists_primary_failure_and_fallback_success(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "app.py").write_text("print('x')\n", encoding="utf-8")
    contract_path = tmp_path / "contract.yaml"
    write_contract(contract_path, repo)
    store = PersistentOrchestratorStore(tmp_path / "state.db")
    store.init_db()
    service = McpToolService(
        config_dir=Path("config"),
        roles_dir=Path("config/roles"),
        reports_dir=tmp_path / "reports",
        store=store,
        gateway_factory=lambda: FallbackGateway([StructuredFailureGateway(), FakeGateway()]),
    )

    result = service.delegate_local_readonly(str(contract_path))

    assert result["ok"] is True
    assert result["selected_model"] == "qwen3.6:35b"
    assert result["model"] == "fake"
    assert result["fallback_reason"] == "invalid_json"
    attempts = store.attempts("TASK-1000")
    assert [row.model for row in attempts] == ["qwen3.6:35b", "fake"]
    assert attempts[0].failure_type == "invalid_json"
    assert attempts[0].token_usage == {
        "prompt_tokens": 10,
        "completion_tokens": 20,
        "total_tokens": 30,
    }
    assert attempts[1].result is not None
    status = service.get_task_status("TASK-1000")["task"]
    assert status["assigned_model"] == "qwen3.6:35b"
    assert status["selected_model"] == "qwen3.6:35b"
    assert status["actual_model"] == "fake"
    assert status["fallback_reason"] == "invalid_json"
    assert status["attempt_count"] == 2


def test_delegate_local_readonly_rejects_duplicate_task_id(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "app.py").write_text("print('x')\n", encoding="utf-8")
    contract_path = tmp_path / "contract.yaml"
    write_contract(contract_path, repo)
    service = make_service(tmp_path)

    assert service.delegate_local_readonly(str(contract_path))["ok"] is True
    duplicate = service.delegate_local_readonly(str(contract_path))

    assert duplicate["ok"] is False
    assert duplicate["status"] == "rejected"
    assert "already exists" in duplicate["reason"]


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
    assert status["task"]["selected_model"] == "local"
    assert status["task"]["actual_model"] is None
    assert status["task"]["fallback_reason"] is None
    assert status["task"]["attempt_count"] == 0


def test_get_validation_report_distinguishes_not_run(tmp_path: Path) -> None:
    store = PersistentOrchestratorStore(tmp_path / "state.db")
    store.init_db()
    contract_path = tmp_path / "contract.yaml"
    contract = write_contract(contract_path, tmp_path)
    store.create_task(contract)

    report = make_service(tmp_path, store).get_validation_report("TASK-1000")

    assert report["validation_ok"] is False
    assert report["validation_state"] == "not_run"
    assert report["results"] == []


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
    assert report["validation_state"] == "failed"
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


def test_low_risk_implementation_runs_local_implementer(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    init_git_repo(repo)
    config_dir = tmp_path / "config"
    write_minimal_config(config_dir)
    contract_path = tmp_path / "contract.yaml"
    write_contract(contract_path, repo)

    result = make_service_with_config(tmp_path, config_dir).delegate_local_implementation(
        str(contract_path)
    )

    assert result["ok"] is True
    assert result["status"] == "completed"
    assert result["result"]["changed_files"] == ["app.py"]
    assert (repo / "app.py").read_text(encoding="utf-8") == "print('y')\n"


def test_local_implementation_accepts_registered_worktree_root(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    linked = tmp_path / "linked"
    init_git_repo(repo)
    run_git(repo, "worktree", "add", "-b", "task-1000", str(linked))
    config_dir = tmp_path / "config"
    write_minimal_config(config_dir)
    contract_path = tmp_path / "contract.yaml"
    write_contract(contract_path, repo)

    result = make_service_with_config(tmp_path, config_dir).delegate_local_implementation(
        str(contract_path),
        worktree_path=str(linked),
    )

    assert result["ok"] is True
    assert (linked / "app.py").read_text(encoding="utf-8") == "print('y')\n"
    assert (repo / "app.py").read_text(encoding="utf-8") == "print('x')\n"


def test_local_implementation_rejects_repo_subdirectory_worktree_path(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    init_git_repo(repo)
    subdir = repo / "src"
    subdir.mkdir()
    config_dir = tmp_path / "config"
    write_minimal_config(config_dir)
    contract_path = tmp_path / "contract.yaml"
    write_contract(contract_path, repo)

    try:
        make_service_with_config(tmp_path, config_dir).delegate_local_implementation(
            str(contract_path),
            worktree_path=str(subdir),
        )
    except ValueError as exc:
        assert "repository root or a registered worktree root" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("expected subdirectory worktree_path to be rejected")

    assert (repo / "app.py").read_text(encoding="utf-8") == "print('x')\n"


def test_local_implementation_rejects_registered_worktree_subdirectory(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    linked = tmp_path / "linked"
    init_git_repo(repo)
    run_git(repo, "worktree", "add", "-b", "task-1000", str(linked))
    subdir = linked / "src"
    subdir.mkdir()
    config_dir = tmp_path / "config"
    write_minimal_config(config_dir)
    contract_path = tmp_path / "contract.yaml"
    write_contract(contract_path, repo)

    try:
        make_service_with_config(tmp_path, config_dir).delegate_local_implementation(
            str(contract_path),
            worktree_path=str(subdir),
        )
    except ValueError as exc:
        assert "repository root or a registered worktree root" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("expected registered worktree subdirectory to be rejected")

    assert (linked / "app.py").read_text(encoding="utf-8") == "print('x')\n"


def test_local_implementation_rejects_unrelated_worktree_path(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    other = tmp_path / "other"
    init_git_repo(repo)
    init_git_repo(other)
    config_dir = tmp_path / "config"
    write_minimal_config(config_dir)
    contract_path = tmp_path / "contract.yaml"
    write_contract(contract_path, repo)

    try:
        make_service_with_config(tmp_path, config_dir).delegate_local_implementation(
            str(contract_path),
            worktree_path=str(other),
        )
    except ValueError as exc:
        assert "repository root or a registered worktree root" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("expected unrelated worktree_path to be rejected")

    assert (other / "app.py").read_text(encoding="utf-8") == "print('x')\n"


def test_local_implementation_maps_contract_commands_to_required_validators(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    contract = TaskContract.model_validate(
        {
            "task_id": "TASK-CLI",
            "title": "commands",
            "role": "implementer",
            "objective": "validate commands",
            "repository": {"path": str(repo), "base_branch": "main"},
            "allowed_files": ["app.py"],
            "forbidden_files": [".env*"],
            "acceptance_criteria": ["validation passes"],
            "commands": ["ruff check .", "mypy src", "pytest -q"],
            "limits": {
                "max_changed_files": 3,
                "max_diff_lines": 20,
                "max_attempts": 2,
                "timeout_seconds": 5,
            },
            "risk": {"level": "low", "categories": []},
        }
    )

    validators = McpToolService._command_validators(contract)

    assert validators == {
        "lint": "ruff check .",
        "typecheck": "mypy src",
        "unit_tests": "pytest -q",
    }


def test_delegate_local_readonly_rejects_external_log_path(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "app.py").write_text("print('x')\n", encoding="utf-8")
    contract_path = tmp_path / "contract.yaml"
    write_contract(contract_path, repo)
    outside = tmp_path / "outside.log"
    outside.write_text("secret\n", encoding="utf-8")

    try:
        make_service(tmp_path).delegate_local_readonly(str(contract_path), log_path=str(outside))
    except ValueError as exc:
        assert "outside allowed MCP input roots" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("expected external log path to be rejected")


def test_supervisor_prompt_loads(tmp_path: Path) -> None:
    prompt = make_service(tmp_path).supervisor_prompt()

    assert "Task Contract" in prompt
    assert "validation" in prompt.lower()
