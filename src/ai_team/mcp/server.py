"""Slice 10 - MCP tool service boundary.

The concrete stdio/web MCP transport can wrap this service later; the important
security boundary is here: read-only delegation is allowed, implementation
delegation requires a Task Contract, and high-risk implementation is rejected
before any local changes are attempted.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from ..agents.base import AgentContext, StructuredGateway
from ..agents.gateway import ModelConfig, OllamaGateway
from ..agents.read_only import build_agent
from ..agents.settings import AgentSettings
from ..domain.contract_loader import load_contract
from ..domain.enums import Role
from ..orchestrator.policy import PolicyEngine
from ..persistence.repository import PersistentOrchestratorStore
from ..settings import load_config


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
                    "properties": {"contract_path": {"type": "string"}},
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
        settings = AgentSettings.load(self._config_dir)
        agent = build_agent(
            contract.role,
            self._gateway_factory(),
            settings,
            self._roles_dir,
            self._reports_dir,
        )
        ctx = AgentContext(
            repo_root=Path(contract.repository.path) if contract.role is Role.REPOSITORY_SCOUT else None,
            objective=contract.objective,
            log_text=Path(log_path).read_text(encoding="utf-8") if log_path else None,
            diff_text=Path(diff_path).read_text(encoding="utf-8") if diff_path else None,
        )
        outcome = agent.run(ctx)
        return {
            "ok": True,
            "task_id": contract.task_id,
            "role": contract.role.value,
            "trustworthy": outcome.trustworthy,
            "hallucinated_files": outcome.hallucinated_files,
            "model": outcome.model,
            "attempts": outcome.attempts,
            "result": outcome.result.model_dump(mode="json"),
        }

    def get_task_status(self, task_id: str) -> dict[str, Any]:
        """Return persisted status for ``task_id``."""
        task = self._store.get_task(task_id)
        if task is None:
            return {"ok": False, "reason": f"unknown task: {task_id}"}
        return {"ok": True, "task": task.model_dump(mode="json")}

    def get_validation_report(self, task_id: str) -> dict[str, Any]:
        """Return persisted validation results; never converts missing/failing tests into success."""
        task = self._store.get_task(task_id)
        if task is None:
            return {"ok": False, "reason": f"unknown task: {task_id}"}
        rows = self._store.validation_runs(task_id)
        validation_ok = bool(rows) and all(row.status == "passed" for row in rows)
        return {
            "ok": True,
            "task_id": task_id,
            "validation_ok": validation_ok,
            "results": [row.model_dump(mode="json") for row in rows],
        }

    def delegate_local_implementation(self, contract_path: str | None) -> dict[str, Any]:
        """Implementation tool placeholder with Slice 10 safety checks.

        Slice 7 is intentionally deferred in the current branch, so low-risk tasks
        are acknowledged but not run. High-risk tasks are rejected before any local
        implementation attempt.
        """
        if not contract_path:
            return {
                "ok": False,
                "status": "rejected",
                "reason": "Task Contract is required before implementation delegation.",
            }
        contract = load_contract(Path(contract_path))
        report = PolicyEngine.from_config_dir(self._config_dir).validate(contract)
        if report.risk.escalate:
            return {
                "ok": False,
                "status": "awaiting_approval",
                "task_id": contract.task_id,
                "reasons": report.risk.reasons,
            }
        return {
            "ok": False,
            "status": "not_implemented",
            "task_id": contract.task_id,
            "reason": "Local implementation is deferred until Slice 7 is implemented.",
        }

    def supervisor_prompt(self) -> str:
        """Return the supervisor guidance prompt used by Claude/Codex."""
        return (self._roles_dir / "supervisor.md").read_text(encoding="utf-8")

    def _build_gateway(self) -> StructuredGateway:
        config = load_config(self._config_dir)
        model_config = ModelConfig.from_models_yaml(config.models, key="local_default")
        return OllamaGateway(model_config, audit_log=self._reports_dir / "ollama-audit.jsonl")
