"""Slice 10 - MCP tool service boundary."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel

from ai_team.agents.gateway import GatewayResponse, TokenUsage
from ai_team.agents.schemas import RepoScoutResult
from ai_team.domain import TaskContract, ValidationResult, ValidationStatus
from ai_team.implementation import ImplementerPatch
from ai_team.implementation.diff import SearchReplaceEdit
from ai_team.mcp.server import McpToolService, create_tool_manifest


class FakeGateway:
    def complete_structured(
        self, *, system_prompt: str, user_prompt: str, schema_model: type[Any]
    ) -> GatewayResponse[Any]:
        _ = system_prompt, user_prompt
        if schema_model is ImplementerPatch:
            parsed: BaseModel = ImplementerPatch(
                summary="update app",
                edits=[SearchReplaceEdit(path="app.py", search="print('x')\n", replace="print('y')\n")],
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


def make_service(tmp_path: Path) -> McpToolService:
    return McpToolService(
        config_dir=Path("config"),
        roles_dir=Path("config/roles"),
        gateway_factory=lambda reports_dir: FakeGateway(),
    )


def make_service_with_config(tmp_path: Path, config_dir: Path) -> McpToolService:
    return McpToolService(
        config_dir=config_dir,
        roles_dir=Path("config/roles"),
        gateway_factory=lambda reports_dir: FakeGateway(),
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


def test_get_task_status_from_per_repo_store(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    store = McpToolService._default_store_factory(repo)
    contract_path = tmp_path / "contract.yaml"
    contract = write_contract(contract_path, repo)
    store.create_task(contract, assigned_model="local")

    status = make_service(tmp_path).get_task_status("TASK-1000", repo_path=str(repo))

    assert status["ok"] is True
    assert status["task"]["task_id"] == "TASK-1000"
    assert status["task"]["status"] == "queued"


def test_get_task_status_unknown_repo_returns_not_found(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    status = make_service(tmp_path).get_task_status("TASK-1000", repo_path=str(repo))

    assert status["ok"] is False
    assert "unknown task" in status["reason"]


def test_get_validation_report_never_claims_missing_tests_passed(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    store = McpToolService._default_store_factory(repo)
    contract_path = tmp_path / "contract.yaml"
    contract = write_contract(contract_path, repo)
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

    report = make_service(tmp_path).get_validation_report("TASK-1000", repo_path=str(repo))

    assert report["ok"] is True
    assert report["validation_ok"] is False
    assert report["results"][0]["status"] == "failed"


def test_manifest_status_tools_require_repo_path() -> None:
    manifest = create_tool_manifest()
    by_name = {tool.name: tool for tool in manifest.tools}
    for name in ("get_task_status", "get_validation_report"):
        required = by_name[name].input_schema["required"]
        assert "repo_path" in required


def test_implementation_writes_reports_under_contract_repo(tmp_path: Path) -> None:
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
    assert (repo / ".ai-team" / "reports").is_dir()
    # No state leaks into the linked worktree's own tree.
    assert not (linked / ".ai-team").exists()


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


def test_local_implementation_requires_isolated_worktree(tmp_path: Path) -> None:
    # Omitting worktree_path must never run the implementer on the main checkout.
    repo = tmp_path / "repo"
    init_git_repo(repo)
    config_dir = tmp_path / "config"
    write_minimal_config(config_dir)
    contract_path = tmp_path / "contract.yaml"
    write_contract(contract_path, repo)

    try:
        make_service_with_config(tmp_path, config_dir).delegate_local_implementation(
            str(contract_path)
        )
    except ValueError as exc:
        assert "worktree_path is required" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("expected missing worktree_path to be rejected")

    assert (repo / "app.py").read_text(encoding="utf-8") == "print('x')\n"


def test_local_implementation_rejects_main_checkout_worktree_path(tmp_path: Path) -> None:
    # Explicitly pointing at the main working tree must be rejected, not isolated.
    repo = tmp_path / "repo"
    init_git_repo(repo)
    config_dir = tmp_path / "config"
    write_minimal_config(config_dir)
    contract_path = tmp_path / "contract.yaml"
    write_contract(contract_path, repo)

    try:
        make_service_with_config(tmp_path, config_dir).delegate_local_implementation(
            str(contract_path),
            worktree_path=str(repo),
        )
    except ValueError as exc:
        assert "isolated linked worktree" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("expected main checkout worktree_path to be rejected")

    assert (repo / "app.py").read_text(encoding="utf-8") == "print('x')\n"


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
        assert "registered worktree root" in str(exc)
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
        assert "registered worktree root" in str(exc)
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
        assert "registered worktree root" in str(exc)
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


def test_delegate_local_readonly_rejects_relative_repository_path(
    tmp_path: Path, monkeypatch: Any
) -> None:
    # A relative repository.path (e.g. the template default ".") must never be
    # resolved against the MCP server's arbitrary process CWD — that silently
    # scans/records the wrong repository. Fail closed instead.
    target_repo = tmp_path / "target_repo"
    target_repo.mkdir()
    (target_repo / "app.py").write_text("print('x')\n", encoding="utf-8")
    contract_path = tmp_path / "contract.yaml"
    write_contract(contract_path, Path("."))  # relative path in the contract

    unrelated_cwd = tmp_path / "mcp_server_cwd"
    unrelated_cwd.mkdir()
    monkeypatch.chdir(unrelated_cwd)

    try:
        make_service(tmp_path).delegate_local_readonly(str(contract_path))
    except ValueError as exc:
        assert "absolute" in str(exc).lower()
        assert "repository" in str(exc).lower()
    else:  # pragma: no cover
        raise AssertionError("expected a relative repository.path to be rejected")

    # Nothing must be written under the unrelated CWD.
    assert not (unrelated_cwd / ".ai-team").exists()


def test_delegate_local_implementation_rejects_relative_repository_path(
    tmp_path: Path, monkeypatch: Any
) -> None:
    config_dir = tmp_path / "config"
    write_minimal_config(config_dir)
    contract_path = tmp_path / "contract.yaml"
    write_contract(contract_path, Path("."))  # relative path in the contract

    unrelated_cwd = tmp_path / "mcp_server_cwd"
    unrelated_cwd.mkdir()
    monkeypatch.chdir(unrelated_cwd)

    result = make_service_with_config(tmp_path, config_dir).delegate_local_implementation(
        str(contract_path),
        worktree_path=str(tmp_path / "linked"),
    )

    assert result["ok"] is False
    assert result["status"] == "rejected"
    assert any("absolute" in reason.lower() for reason in result["reasons"])
    assert not (unrelated_cwd / ".ai-team").exists()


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
