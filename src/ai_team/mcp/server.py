"""Slice 10 - MCP tool service boundary.

The concrete stdio/web MCP transport can wrap this service later; the important
security boundary is here: read-only delegation is allowed, implementation
delegation requires a Task Contract, and high-risk implementation is rejected
before any local changes are attempted.
"""

from __future__ import annotations

import shlex
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from ..agents.base import AgentContext, StructuredGateway
from ..agents.gateway import (
    FallbackGateway,
    GatewayAttemptTelemetry,
    GatewayError,
    ModelConfig,
    OllamaGateway,
    model_route_keys,
)
from ..agents.read_only import build_agent
from ..agents.settings import AgentSettings
from ..domain import ValidationResult, ValidationStatus
from ..domain.contract_loader import load_contract
from ..domain.enums import Role
from ..execution.command_runner import CommandRunner
from ..implementation import LocalImplementer
from ..orchestrator.policy import PolicyEngine
from ..persistence.models import TaskStatus
from ..persistence.repository import PersistentOrchestratorStore
from ..settings import load_config, load_runtime_settings
from ..validation.pipeline import ValidationPipeline


class McpToolSpec(BaseModel):
    """Serializable description of one MCP-facing tool."""

    model_config = ConfigDict(extra="forbid")

    name: str
    description: str
    input_schema: dict[str, Any] = Field(default_factory=dict)


class McpToolManifest(BaseModel):
    """Serializable manifest of the tools exposed to supervisors."""

    model_config = ConfigDict(extra="forbid")

    tools: list[McpToolSpec]


def create_tool_manifest() -> McpToolManifest:
    """Return the MCP tool surface without binding a transport."""
    return McpToolManifest(
        tools=[
            McpToolSpec(
                name="delegate_local_readonly",
                description="Run a read-only local agent for a Task Contract.",
                input_schema={
                    "type": "object",
                    "required": ["contract_path"],
                    "properties": {
                        "contract_path": {"type": "string"},
                        "log_path": {"type": "string"},
                        "diff_path": {"type": "string"},
                    },
                },
            ),
            McpToolSpec(
                name="get_task_status",
                description="Return persisted orchestrator task status.",
                input_schema={
                    "type": "object",
                    "required": ["task_id"],
                    "properties": {"task_id": {"type": "string"}},
                },
            ),
            McpToolSpec(
                name="get_validation_report",
                description="Return persisted validation results for a task.",
                input_schema={
                    "type": "object",
                    "required": ["task_id"],
                    "properties": {"task_id": {"type": "string"}},
                },
            ),
            McpToolSpec(
                name="delegate_local_implementation",
                description="Request local implementation; high-risk tasks are auto-rejected.",
                input_schema={
                    "type": "object",
                    "required": ["contract_path"],
                    "properties": {
                        "contract_path": {"type": "string"},
                        "worktree_path": {"type": "string"},
                    },
                },
            ),
        ]
    )


class McpToolService:
    """Implementation of the MCP-facing tools."""

    def __init__(
        self,
        *,
        config_dir: Path,
        roles_dir: Path,
        reports_dir: Path,
        store: PersistentOrchestratorStore,
        gateway_factory: Callable[[], StructuredGateway] | None = None,
    ) -> None:
        self._config_dir = config_dir
        self._roles_dir = roles_dir
        self._reports_dir = reports_dir
        self._store = store
        self._gateway_factory = gateway_factory or self._build_gateway

    def delegate_local_readonly(
        self,
        contract_path: str,
        *,
        log_path: str | None = None,
        diff_path: str | None = None,
    ) -> dict[str, Any]:
        """Run one of the read-only local agents for ``contract_path``."""
        contract = load_contract(Path(contract_path))
        log_text = self._read_allowed_text(log_path, contract) if log_path else None
        diff_text = self._read_allowed_text(diff_path, contract) if diff_path else None
        if self._store.get_task(contract.task_id) is not None:
            return {
                "ok": False,
                "status": "rejected",
                "task_id": contract.task_id,
                "reason": f"task already exists: {contract.task_id}",
            }
        gateway = self._gateway_factory()
        selected_model = getattr(gateway, "model", None)
        self._store.create_task(contract, assigned_model=selected_model)
        self._store.transition_task(contract.task_id, TaskStatus.RUNNING)
        settings = AgentSettings.load(self._config_dir)
        try:
            agent = build_agent(
                contract.role,
                gateway,
                settings,
                self._roles_dir,
                self._reports_dir,
            )
            ctx = AgentContext(
                repo_root=Path(contract.repository.path)
                if contract.role is Role.REPOSITORY_SCOUT
                else None,
                objective=contract.objective,
                log_text=log_text,
                diff_text=diff_text,
            )
            outcome = agent.run(ctx)
        except Exception as exc:
            failure_type = (
                exc.failure_type.value if isinstance(exc, GatewayError) else "internal_error"
            )
            if not self._record_gateway_attempts(contract.task_id, gateway):
                self._store.record_attempt(
                    contract.task_id,
                    attempt_number=1,
                    failure_type=failure_type,
                    summary=str(exc),
                )
            self._store.transition_task(contract.task_id, TaskStatus.FAILED)
            return {
                "ok": False,
                "status": "failed",
                "task_id": contract.task_id,
                "failure_type": failure_type,
                "reason": str(exc),
            }
        result = outcome.result.model_dump(mode="json")
        if not self._record_gateway_attempts(contract.task_id, gateway, result=result):
            self._store.record_attempt(
                contract.task_id,
                attempt_number=1,
                model=outcome.model,
                result=result,
                token_usage=outcome.usage.model_dump(mode="json"),
                duration_ms=outcome.response_time_ms,
                summary=f"{contract.role.value} completed",
            )
        postconditions_ok = outcome.trustworthy and not outcome.hallucinated_files
        self._store.record_validation_result(
            contract.task_id,
            ValidationResult(
                validator="read_only_postconditions",
                status=(
                    ValidationStatus.PASSED
                    if postconditions_ok
                    else ValidationStatus.FAILED
                ),
                exit_code=0 if postconditions_ok else 1,
                summary=(
                    "trusted structured result with verified file references"
                    if postconditions_ok
                    else "untrusted result or hallucinated file references"
                ),
            ),
        )
        self._store.transition_task(contract.task_id, TaskStatus.COMPLETED)
        telemetry = self._gateway_telemetry(gateway)
        fallback_reason = next(
            (row.failure_type.value for row in telemetry if row.failure_type is not None), None
        )
        return {
            "ok": True,
            "task_id": contract.task_id,
            "role": contract.role.value,
            "trustworthy": outcome.trustworthy,
            "hallucinated_files": outcome.hallucinated_files,
            "model": outcome.model,
            "selected_model": selected_model,
            "fallback_reason": fallback_reason,
            "attempts": outcome.attempts,
            "result": result,
        }

    def get_task_status(self, task_id: str) -> dict[str, Any]:
        """Return persisted status for ``task_id``."""
        task = self._store.get_task(task_id)
        if task is None:
            return {"ok": False, "reason": f"unknown task: {task_id}"}
        attempts = self._store.attempts(task_id)
        successful_attempts = [
            row for row in attempts if row.failure_type is None and row.model is not None
        ]
        task_payload = task.model_dump(mode="json")
        task_payload.update(
            {
                "selected_model": task.assigned_model,
                "actual_model": (
                    successful_attempts[-1].model if successful_attempts else None
                ),
                "fallback_reason": next(
                    (row.failure_type for row in attempts if row.failure_type is not None),
                    None,
                ),
                "attempt_count": len(attempts),
            }
        )
        return {"ok": True, "task": task_payload}

    def get_validation_report(self, task_id: str) -> dict[str, Any]:
        """Return persisted validation results; never converts missing/failing tests into success."""
        task = self._store.get_task(task_id)
        if task is None:
            return {"ok": False, "reason": f"unknown task: {task_id}"}
        rows = self._store.validation_runs(task_id)
        validation_ok = bool(rows) and all(row.status == "passed" for row in rows)
        validation_state = (
            "not_run" if not rows else "passed" if validation_ok else "failed"
        )
        return {
            "ok": True,
            "task_id": task_id,
            "validation_ok": validation_ok,
            "validation_state": validation_state,
            "results": [row.model_dump(mode="json") for row in rows],
        }

    def delegate_local_implementation(
        self, contract_path: str | None, *, worktree_path: str | None = None
    ) -> dict[str, Any]:
        """Run the Slice 7 local implementer after contract and risk checks."""
        if not contract_path:
            return {
                "ok": False,
                "status": "rejected",
                "reason": "Task Contract is required before implementation delegation.",
            }
        contract = load_contract(Path(contract_path))
        report = PolicyEngine.from_config_dir(self._config_dir).validate(contract)
        if not report.valid:
            return {
                "ok": False,
                "status": "rejected",
                "task_id": contract.task_id,
                "reasons": report.command_violations,
            }
        if report.risk.escalate:
            return {
                "ok": False,
                "status": "awaiting_approval",
                "task_id": contract.task_id,
                "reasons": report.risk.reasons,
            }
        worktree = self._implementation_worktree(contract, worktree_path)
        runner = CommandRunner.from_config_dir(
            config_dir=self._config_dir,
            worktree_root=worktree,
            output_dir=self._reports_dir / "commands",
            timeout_seconds=contract.limits.timeout_seconds,
        )
        pipeline = ValidationPipeline.from_config_dir(
            config_dir=self._config_dir,
            contract=contract,
            worktree_root=worktree,
            reports_dir=self._reports_dir,
            runner=runner,
            command_validators=self._command_validators(contract),
        )
        result = LocalImplementer(
            self._gateway_factory(),
            roles_dir=self._roles_dir,
            reports_dir=self._reports_dir,
        ).implement(contract=contract, worktree_root=worktree, validation_pipeline=pipeline)
        return {
            "ok": result.ok,
            "status": "completed" if result.ok else "failed",
            "task_id": contract.task_id,
            "attempts": result.attempts,
            "result": result.agent_result.model_dump(mode="json"),
            "validation": result.validation_report.model_dump(mode="json")
            if result.validation_report
            else None,
        }

    def supervisor_prompt(self) -> str:
        """Return the supervisor guidance prompt used by Claude/Codex."""
        return (self._roles_dir / "supervisor.md").read_text(encoding="utf-8")

    def _build_gateway(self) -> StructuredGateway:
        config = load_config(self._config_dir)
        runtime_settings = load_runtime_settings(self._config_dir)
        route = model_route_keys(config.models, "local_default")
        gateways = [
            OllamaGateway(
                ModelConfig.from_models_yaml(config.models, key=key).model_copy(
                    update={"base_url": runtime_settings.ollama_base_url}
                ),
                audit_log=self._reports_dir / "ollama-audit.jsonl",
            )
            for key in route
        ]
        return FallbackGateway(gateways)

    @staticmethod
    def _gateway_telemetry(gateway: StructuredGateway) -> list[GatewayAttemptTelemetry]:
        telemetry = getattr(gateway, "attempt_telemetry", [])
        return list(telemetry) if isinstance(telemetry, list) else []

    def _record_gateway_attempts(
        self,
        task_id: str,
        gateway: StructuredGateway,
        *,
        result: dict[str, Any] | None = None,
    ) -> bool:
        telemetry = self._gateway_telemetry(gateway)
        for number, row in enumerate(telemetry, start=1):
            failure_type = row.failure_type.value if row.failure_type else None
            self._store.record_attempt(
                task_id,
                attempt_number=number,
                model=row.model,
                result=result if row.success else None,
                failure_type=failure_type,
                token_usage=row.usage.model_dump(mode="json"),
                duration_ms=row.duration_ms,
                summary=(
                    "model completed"
                    if row.success
                    else f"model fallback: {failure_type}"
                ),
            )
        return bool(telemetry)

    def _read_allowed_text(self, raw_path: str, contract: Any) -> str:
        path = Path(raw_path).resolve()
        repo_root = Path(contract.repository.path).resolve()
        reports_root = self._reports_dir.resolve()
        if not (
            self._is_relative_to(path, repo_root) or self._is_relative_to(path, reports_root)
        ):
            raise ValueError(f"path is outside allowed MCP input roots: {raw_path}")
        return path.read_text(encoding="utf-8")

    def _implementation_worktree(self, contract: Any, raw_worktree_path: str | None) -> Path:
        repo_root = Path(contract.repository.path).resolve()
        if raw_worktree_path is None:
            return repo_root

        worktree = Path(raw_worktree_path).resolve()
        if worktree == repo_root:
            return worktree

        worktree_top_level = self._git_top_level(worktree)
        if worktree_top_level != worktree:
            raise ValueError(
                "worktree_path must be the repository root or a registered worktree root: "
                f"{raw_worktree_path}"
            )

        repo_common_dir = self._git_common_dir(repo_root)
        worktree_common_dir = self._git_common_dir(worktree)
        registered_worktrees = self._registered_worktree_roots(repo_root)
        if worktree_common_dir == repo_common_dir and worktree in registered_worktrees:
            return worktree
        raise ValueError(
            "worktree_path must be the repository root or a registered worktree root: "
            f"{raw_worktree_path}"
        )

    @staticmethod
    def _registered_worktree_roots(repo_root: Path) -> set[Path]:
        result = subprocess.run(
            ["git", "worktree", "list", "--porcelain"],
            cwd=repo_root,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        if result.returncode != 0:
            detail = result.stderr.strip() or result.stdout.strip()
            raise ValueError(f"cannot list git worktrees for {repo_root}: {detail}")
        roots: set[Path] = set()
        for line in result.stdout.splitlines():
            if line.startswith("worktree "):
                roots.add(Path(line.removeprefix("worktree ")).resolve())
        return roots

    @staticmethod
    def _git_top_level(path: Path) -> Path:
        result = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"],
            cwd=path,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        if result.returncode != 0:
            detail = result.stderr.strip() or result.stdout.strip()
            raise ValueError(f"not a git worktree: {path} ({detail})")
        return Path(result.stdout.strip()).resolve()

    @staticmethod
    def _git_common_dir(path: Path) -> Path:
        result = subprocess.run(
            ["git", "rev-parse", "--git-common-dir"],
            cwd=path,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        if result.returncode != 0:
            detail = result.stderr.strip() or result.stdout.strip()
            raise ValueError(f"not a git worktree: {path} ({detail})")
        raw = Path(result.stdout.strip())
        return raw.resolve() if raw.is_absolute() else (path / raw).resolve()

    @staticmethod
    def _is_relative_to(path: Path, parent: Path) -> bool:
        try:
            path.relative_to(parent)
        except ValueError:
            return False
        return True

    @staticmethod
    def _command_validators(contract: Any) -> dict[str, str]:
        validators: dict[str, str] = {}
        for index, command in enumerate(contract.commands, start=1):
            name = McpToolService._validator_name_for_command(str(command), index)
            if name in validators:
                name = f"{name}_{index}"
            validators[name] = str(command)
        return validators

    @staticmethod
    def _validator_name_for_command(command: str, index: int) -> str:
        try:
            tokens = shlex.split(command, posix=True)
        except ValueError:
            return f"command_{index}"
        if not tokens:
            return f"command_{index}"

        executable = Path(tokens[0]).stem.lower()
        lowered = [token.lower() for token in tokens]
        joined = " ".join(lowered)
        if executable == "ruff":
            return "formatter" if "format" in lowered else "lint"
        if executable == "mypy":
            return "typecheck"
        if executable == "pytest":
            return "integration_tests" if "integration" in joined else "unit_tests"
        if executable in {"python", "uv"} and "pytest" in lowered:
            return "integration_tests" if "integration" in joined else "unit_tests"
        if executable in {"python", "uv"} and "mypy" in lowered:
            return "typecheck"
        if executable in {"python", "uv"} and "ruff" in lowered:
            return "formatter" if "format" in lowered else "lint"
        if executable in {"npm", "pnpm", "npx", "node"}:
            if any("typecheck" in token or token == "tsc" for token in lowered):
                return "typecheck"
            if any("lint" in token for token in lowered):
                return "lint"
            if any("test" in token for token in lowered):
                return "unit_tests"
        return f"command_{index}"
