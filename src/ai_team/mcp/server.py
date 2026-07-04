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
from ..agents.gateway import ModelConfig, build_structured_gateway
from ..agents.read_only import build_agent
from ..agents.settings import AgentSettings
from ..domain.contract_loader import load_contract
from ..domain.enums import Role
from ..execution.command_runner import CommandRunner
from ..implementation import LocalImplementer
from ..orchestrator.policy import PolicyEngine
from ..persistence.repository import PersistentOrchestratorStore
from ..settings import load_config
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
                    "required": ["task_id", "repo_path"],
                    "properties": {
                        "task_id": {"type": "string"},
                        "repo_path": {"type": "string"},
                    },
                },
            ),
            McpToolSpec(
                name="get_validation_report",
                description="Return persisted validation results for a task.",
                input_schema={
                    "type": "object",
                    "required": ["task_id", "repo_path"],
                    "properties": {
                        "task_id": {"type": "string"},
                        "repo_path": {"type": "string"},
                    },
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
        store_factory: Callable[[Path], PersistentOrchestratorStore] | None = None,
        gateway_factory: Callable[[Path], StructuredGateway] | None = None,
    ) -> None:
        self._config_dir = config_dir
        self._roles_dir = roles_dir
        self._store_factory = store_factory or self._default_store_factory
        self._gateway_factory = gateway_factory or self._build_gateway
        self._stores: dict[Path, PersistentOrchestratorStore] = {}

    @staticmethod
    def _state_root(repo_root: Path) -> Path:
        return repo_root.resolve() / ".ai-team"

    @classmethod
    def _reports_for(cls, repo_root: Path) -> Path:
        return cls._state_root(repo_root) / "reports"

    @staticmethod
    def _default_store_factory(repo_root: Path) -> PersistentOrchestratorStore:
        db_path = repo_root.resolve() / ".ai-team" / "ai_team.db"
        db_path.parent.mkdir(parents=True, exist_ok=True)
        store = PersistentOrchestratorStore(db_path)
        store.init_db()
        return store

    def _store_for(self, repo_root: Path) -> PersistentOrchestratorStore:
        key = repo_root.resolve()
        store = self._stores.get(key)
        if store is None:
            store = self._store_factory(key)
            self._stores[key] = store
        return store

    def delegate_local_readonly(
        self,
        contract_path: str,
        *,
        log_path: str | None = None,
        diff_path: str | None = None,
    ) -> dict[str, Any]:
        """Run one of the read-only local agents for ``contract_path``."""
        contract = load_contract(Path(contract_path))
        repo_root = self._require_repo_root(contract)
        reports_dir = self._reports_for(repo_root)
        settings = AgentSettings.load(self._config_dir)
        agent = build_agent(
            contract.role,
            self._gateway_factory(reports_dir),
            settings,
            self._roles_dir,
            reports_dir,
        )
        ctx = AgentContext(
            repo_root=repo_root if contract.role is Role.REPOSITORY_SCOUT else None,
            objective=contract.objective,
            log_text=self._read_allowed_text(log_path, repo_root) if log_path else None,
            diff_text=self._read_allowed_text(diff_path, repo_root) if diff_path else None,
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

    def get_task_status(self, task_id: str, repo_path: str) -> dict[str, Any]:
        """Return persisted status for ``task_id`` from the given repo's store."""
        store = self._store_for(Path(repo_path))
        task = store.get_task(task_id)
        if task is None:
            return {"ok": False, "reason": f"unknown task: {task_id}"}
        return {"ok": True, "task": task.model_dump(mode="json")}

    def get_validation_report(self, task_id: str, repo_path: str) -> dict[str, Any]:
        """Return persisted validation results; never converts missing/failing tests into success."""
        store = self._store_for(Path(repo_path))
        task = store.get_task(task_id)
        if task is None:
            return {"ok": False, "reason": f"unknown task: {task_id}"}
        rows = store.validation_runs(task_id)
        validation_ok = bool(rows) and all(row.status == "passed" for row in rows)
        return {
            "ok": True,
            "task_id": task_id,
            "validation_ok": validation_ok,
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
        try:
            repo_root = self._require_repo_root(contract)
        except ValueError as exc:
            return {
                "ok": False,
                "status": "rejected",
                "task_id": contract.task_id,
                "reasons": [str(exc)],
            }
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
        worktree = self._implementation_worktree(repo_root, worktree_path)
        reports_dir = self._reports_for(repo_root)
        runner = CommandRunner.from_config_dir(
            config_dir=self._config_dir,
            worktree_root=worktree,
            output_dir=reports_dir / "commands",
            timeout_seconds=contract.limits.timeout_seconds,
        )
        pipeline = ValidationPipeline.from_config_dir(
            config_dir=self._config_dir,
            contract=contract,
            worktree_root=worktree,
            reports_dir=reports_dir,
            runner=runner,
            command_validators=self._command_validators(contract),
        )
        result = LocalImplementer(
            self._gateway_factory(reports_dir),
            roles_dir=self._roles_dir,
            reports_dir=reports_dir,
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

    def _build_gateway(self, reports_dir: Path) -> StructuredGateway:
        config = load_config(self._config_dir)
        model_config = ModelConfig.from_models_yaml(config.models, key="local_default")
        return build_structured_gateway(
            model_config, audit_log=reports_dir / "ollama-audit.jsonl"
        )

    @staticmethod
    def _require_repo_root(contract: Any) -> Path:
        """Resolve the contract's target repo, refusing ambiguous relative paths.

        The MCP server runs at *user scope* with no meaningful working directory,
        so a relative ``repository.path`` (e.g. the contract template's default
        ``"."``) would resolve against whatever CWD the server happened to launch
        in — silently scanning and recording state for the wrong repository. Fail
        closed and demand an absolute path instead.
        """
        raw = contract.repository.path
        if not Path(raw).is_absolute():
            raise ValueError(
                "repository.path must be an absolute path for MCP delegation; the "
                "MCP server has no meaningful working directory, so a relative path "
                f"would be resolved against the wrong repository. Got: {raw!r}"
            )
        return Path(raw).resolve()

    def _read_allowed_text(self, raw_path: str, repo_root: Path) -> str:
        path = Path(raw_path).resolve()
        reports_root = self._reports_for(repo_root).resolve()
        if not (
            self._is_relative_to(path, repo_root) or self._is_relative_to(path, reports_root)
        ):
            raise ValueError(f"path is outside allowed MCP input roots: {raw_path}")
        return path.read_text(encoding="utf-8")

    def _implementation_worktree(self, repo_root: Path, raw_worktree_path: str | None) -> Path:
        if raw_worktree_path is None:
            raise ValueError(
                "worktree_path is required: local implementation must run in an "
                "isolated git worktree, never the main working tree."
            )

        worktree = Path(raw_worktree_path).resolve()
        worktree_top_level = self._git_top_level(worktree)
        if worktree_top_level != worktree:
            raise ValueError(
                "worktree_path must be a registered worktree root: "
                f"{raw_worktree_path}"
            )

        repo_common_dir = self._git_common_dir(repo_root)
        worktree_common_dir = self._git_common_dir(worktree)
        registered_worktrees = self._registered_worktree_roots(repo_root)
        if worktree_common_dir == repo_common_dir and worktree in registered_worktrees:
            # Reject the main checkout: a *linked* worktree has its own git-dir
            # (``.git/worktrees/<name>``) distinct from the shared common dir.
            if self._git_dir(worktree) == worktree_common_dir:
                raise ValueError(
                    "worktree_path must be an isolated linked worktree, not the main "
                    f"working tree: {raw_worktree_path}"
                )
            return worktree
        raise ValueError(
            "worktree_path must be a registered worktree root: "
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
    def _git_dir(path: Path) -> Path:
        result = subprocess.run(
            ["git", "rev-parse", "--absolute-git-dir"],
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
