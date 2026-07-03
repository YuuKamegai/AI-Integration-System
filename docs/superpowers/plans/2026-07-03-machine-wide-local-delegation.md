# Machine-Wide Local Delegation Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make the `ai-team-local` MCP usable from any Claude session against any target repo, with each repo's orchestrator state (DB + reports) living inside that repo.

**Architecture:** `McpToolService` resolves state per target repo, derived from `contract.repository.path`: DB at `<repo>/.ai-team/ai_team.db`, reports at `<repo>/.ai-team/reports`. Config and role prompts stay central. The two status tools take an explicit `repo_path`. The `mcp serve` CLI drops its fixed `--db`/`--reports-dir`, and both MCP registrations are updated. A user-level `~/.claude/CLAUDE.md` adds the machine-wide routing instruction.

**Tech Stack:** Python 3.12+ (CPython 3.14 via uv), Pydantic v2, Typer, SQLAlchemy+SQLite, pytest, ruff, mypy --strict. Package manager: `uv`.

## Global Constraints

- State root for a target repo is `<repo_root>/.ai-team/`; DB = `<repo_root>/.ai-team/ai_team.db`, reports = `<repo_root>/.ai-team/reports`. `repo_root` = `contract.repository.path` (the main repo root, never the linked worktree).
- `config_dir` and `roles_dir` stay central (constructor args from the CLI). Policies, validators, models, and role prompts are NEVER derived per target repo.
- No central task index. `get_task_status` / `get_validation_report` take a required `repo_path`.
- `delegate_local_implementation` does NOT write the task DB (unchanged) — this work only relocates reports and status-tool DB lookups. Do not add DB persistence to the implementation path.
- Never trust an LLM self-report; deterministic validators still gate completion (unchanged behavior).
- All code must pass `uv run ruff check .` and `uv run mypy` (strict) clean; tests via `uv run pytest`.
- No secrets in logs; command execution stays `shell=False` (unchanged).

---

### Task 1: Per-repo state resolution in `McpToolService`

Rewire the whole service to derive DB and reports from each contract's repo instead of fixed constructor values. This is one atomic refactor: the constructor drops `store` and `reports_dir` (adds a `store_factory`), the `gateway_factory` gains a `reports_dir` argument, the two status tools gain a required `repo_path`, and the manifest advertises it. These are coupled — removing `self._store`/`self._reports_dir` forces updating every method that used them — so they ship together.

**Files:**
- Modify: `src/ai_team/mcp/server.py` (`McpToolService.__init__`; add `_state_root`, `_reports_for`, `_default_store_factory`, `_store_for`; rewire `delegate_local_readonly`, `delegate_local_implementation`, `get_task_status`, `get_validation_report`, `_read_allowed_text`, `_build_gateway`; update `create_tool_manifest` status-tool schemas)
- Test: `tests/unit/test_mcp_tools.py` (update helpers; rewrite the two status tests; add per-repo tests)

**Interfaces:**
- Consumes: `PersistentOrchestratorStore(db_path: Path)` + `.init_db()`, `.get_task(task_id)`, `.validation_runs(task_id)`, `.create_task(contract, assigned_model=...)`, `.record_validation_result(task_id, result)`; `build_agent(role, gateway, settings, roles_dir, reports_dir)`; `ModelConfig.from_models_yaml`; `build_structured_gateway(model_config, audit_log=...)`.
- Produces (relied on by Task 2):
  - `McpToolService.__init__(*, config_dir: Path, roles_dir: Path, store_factory: Callable[[Path], PersistentOrchestratorStore] | None = None, gateway_factory: Callable[[Path], StructuredGateway] | None = None)`
  - `McpToolService._default_store_factory(repo_root: Path) -> PersistentOrchestratorStore` (staticmethod)
  - `McpToolService._store_for(self, repo_root: Path) -> PersistentOrchestratorStore`
  - `McpToolService._reports_for(cls, repo_root: Path) -> Path` (classmethod)
  - `get_task_status(self, task_id: str, repo_path: str) -> dict[str, Any]`
  - `get_validation_report(self, task_id: str, repo_path: str) -> dict[str, Any]`

- [ ] **Step 1: Update the test helpers to the new constructor**

In `tests/unit/test_mcp_tools.py`, replace `make_service` and `make_service_with_config` (they no longer take/inject a `store` or `reports_dir`; the gateway factory now takes a `reports_dir` argument):

```python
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
```

- [ ] **Step 2: Write the failing tests**

In `tests/unit/test_mcp_tools.py`: (a) replace `test_get_task_status_from_store` and `test_get_validation_report_never_claims_missing_tests_passed` with the per-repo versions below, (b) add the three new tests below, (c) extend the manifest assertions.

```python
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
```

- [ ] **Step 3: Run the tests to verify they fail**

Run: `uv run pytest tests/unit/test_mcp_tools.py -v`
Expected: the new/rewritten tests FAIL (constructor rejects args / methods reject `repo_path` / manifest lacks `repo_path`). The unrelated tests (worktree guards, `_command_validators`, readonly) should still pass.

- [ ] **Step 4: Rewrite the constructor and add resolvers**

In `src/ai_team/mcp/server.py`, replace `McpToolService.__init__` (lines ~105-118) with the new constructor plus the four helpers:

```python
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
```

`Callable` is already imported at the top of the file (`from collections.abc import Callable`).

- [ ] **Step 5: Rewire `delegate_local_readonly`**

Replace the head of `delegate_local_readonly` (everything before `ctx = AgentContext(`) so it resolves reports from the contract repo and passes it to the gateway factory:

```python
    def delegate_local_readonly(
        self,
        contract_path: str,
        *,
        log_path: str | None = None,
        diff_path: str | None = None,
    ) -> dict[str, Any]:
        """Run one of the read-only local agents for ``contract_path``."""
        contract = load_contract(Path(contract_path))
        reports_dir = self._reports_for(Path(contract.repository.path))
        settings = AgentSettings.load(self._config_dir)
        agent = build_agent(
            contract.role,
            self._gateway_factory(reports_dir),
            settings,
            self._roles_dir,
            reports_dir,
        )
```

Leave the `ctx = AgentContext(...)`, `outcome = agent.run(ctx)`, and return dict unchanged.

- [ ] **Step 6: Rewire `get_task_status` and `get_validation_report`**

Replace both methods:

```python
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
```

- [ ] **Step 7: Rewire `delegate_local_implementation` to per-repo reports**

In `delegate_local_implementation`, after `worktree = self._implementation_worktree(...)`, resolve `repo_root`/`reports_dir` and use them for the runner, pipeline, gateway, and implementer:

```python
        worktree = self._implementation_worktree(contract, worktree_path)
        repo_root = Path(contract.repository.path)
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
```

- [ ] **Step 8: Rewire `_read_allowed_text` and `_build_gateway`**

```python
    def _read_allowed_text(self, raw_path: str, contract: Any) -> str:
        path = Path(raw_path).resolve()
        repo_root = Path(contract.repository.path).resolve()
        reports_root = self._reports_for(Path(contract.repository.path)).resolve()
        if not (
            self._is_relative_to(path, repo_root) or self._is_relative_to(path, reports_root)
        ):
            raise ValueError(f"path is outside allowed MCP input roots: {raw_path}")
        return path.read_text(encoding="utf-8")

    def _build_gateway(self, reports_dir: Path) -> StructuredGateway:
        config = load_config(self._config_dir)
        model_config = ModelConfig.from_models_yaml(config.models, key="local_default")
        return build_structured_gateway(
            model_config, audit_log=reports_dir / "ollama-audit.jsonl"
        )
```

- [ ] **Step 9: Update the manifest schemas for the status tools**

In `create_tool_manifest()`, add a required `repo_path` to `get_task_status` and `get_validation_report`:

```python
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
```

- [ ] **Step 10: Run the full module to verify it passes**

Run: `uv run pytest tests/unit/test_mcp_tools.py -v`
Expected: all pass.

- [ ] **Step 11: Lint and typecheck**

Run: `uv run ruff check src/ai_team/mcp/server.py tests/unit/test_mcp_tools.py && uv run mypy`
Expected: clean. (mypy must not report a missing `self._store` or `self._reports_dir` — all references are gone.)

- [ ] **Step 12: Commit**

```bash
git add src/ai_team/mcp/server.py tests/unit/test_mcp_tools.py
git commit -m "feat(mcp): resolve orchestrator state per contract repo"
```

---

### Task 2: `mcp serve` CLI drops fixed state args; update registrations

Remove `--db` and `--reports-dir` from the `mcp serve` command (state is now per-repo) and update both MCP registrations to match.

**Files:**
- Modify: `src/ai_team/cli.py` (`mcp_serve` — lines ~173-193)
- Modify: `.mcp.json` (project registration)
- Modify: `C:\Users\yuu18\.claude.json` (user-scope `mcpServers.ai-team-local.args`)
- Test: `tests/unit/test_cli_mcp_serve.py` (new)

**Interfaces:**
- Consumes: `McpToolService.__init__(*, config_dir, roles_dir, ...)` (Task 1).
- Produces: `mcp serve` accepting only `--config-dir` and `--roles-dir`.

- [ ] **Step 1: Write the failing test**

Create `tests/unit/test_cli_mcp_serve.py`:

```python
from __future__ import annotations

import inspect

from ai_team.cli import mcp_serve


def test_mcp_serve_has_no_db_or_reports_options() -> None:
    params = set(inspect.signature(mcp_serve).parameters)
    assert "config_dir" in params
    assert "roles_dir" in params
    assert "db" not in params
    assert "reports_dir" not in params
```

- [ ] **Step 2: Run to verify it fails**

Run: `uv run pytest tests/unit/test_cli_mcp_serve.py -v`
Expected: FAIL (`db` and `reports_dir` are still parameters).

- [ ] **Step 3: Rewrite `mcp_serve`**

Replace the `mcp_serve` function in `src/ai_team/cli.py`:

```python
def mcp_serve(
    config_dir: Path = typer.Option(Path("config"), "--config-dir", help="Config directory"),
    roles_dir: Path = typer.Option(Path("config/roles"), "--roles-dir", help="Role prompt directory"),
) -> None:
    """Run the ai-team MCP server over stdio for Codex/Claude.

    Orchestrator state (task DB + reports) is resolved per target repo from each
    Task Contract's repository path, so no fixed --db/--reports-dir is needed.
    """

    def build_service() -> McpToolService:
        return McpToolService(
            config_dir=config_dir,
            roles_dir=roles_dir,
        )

    McpStdioServer(build_service).serve()
```

Keep the existing `PersistentOrchestratorStore` import in `cli.py` — the `metrics` and long-running commands still use it (lines ~125, ~158).

- [ ] **Step 4: Run to verify it passes**

Run: `uv run pytest tests/unit/test_cli_mcp_serve.py -v`
Expected: PASS.

- [ ] **Step 5: Verify the server binary still launches with the new args**

Run: `"C:/Users/yuu18/ai-agent-integration/.venv/Scripts/ai-team.exe" mcp serve --help`
Expected: help lists only `--config-dir` and `--roles-dir` (no `--db`, no `--reports-dir`), exit 0.

- [ ] **Step 6: Update the project `.mcp.json`**

Read `.mcp.json`, then set the `ai-team-local` args to drop the two removed pairs (keep config/roles):

```json
{
  "mcpServers": {
    "ai-team-local": {
      "command": "C:\\Users\\yuu18\\ai-agent-integration\\.venv\\Scripts\\ai-team.exe",
      "args": [
        "mcp",
        "serve",
        "--config-dir",
        "C:\\Users\\yuu18\\ai-agent-integration\\config",
        "--roles-dir",
        "C:\\Users\\yuu18\\ai-agent-integration\\config\\roles"
      ]
    }
  }
}
```

- [ ] **Step 7: Update the user-scope registration**

Edit `C:\Users\yuu18\.claude.json` → `mcpServers.ai-team-local.args`: remove the `--reports-dir <path>` and `--db <path>` entries (four array elements total), leaving:

```json
      "args": [
        "mcp",
        "serve",
        "--config-dir",
        "C:\\Users\\yuu18\\ai-agent-integration\\config",
        "--roles-dir",
        "C:\\Users\\yuu18\\ai-agent-integration\\config\\roles"
      ]
```

Do not change `command`, `type`, or `env`. This file is machine config outside the repo — not committed.

- [ ] **Step 8: Lint, typecheck, commit**

Run: `uv run ruff check src/ai_team/cli.py tests/unit/test_cli_mcp_serve.py && uv run mypy`
Expected: clean.

```bash
git add src/ai_team/cli.py tests/unit/test_cli_mcp_serve.py .mcp.json
git commit -m "feat(cli): mcp serve derives state per repo; drop --db/--reports-dir"
```

---

### Task 3: Decision layer + docs

Add the machine-wide routing instruction and document the per-repo state / gitignore recommendation. No code; verification is by inspection.

**Files:**
- Create: `C:\Users\yuu18\.claude\CLAUDE.md` (user-level, outside repo, not committed)
- Modify: `docs/local-mcp-setup.md` (per-repo state + gitignore note)

**Interfaces:** none (docs/config only).

- [ ] **Step 1: Create the user-level `~/.claude/CLAUDE.md`**

Write `C:\Users\yuu18\.claude\CLAUDE.md`:

```markdown
# User-level guidance (all sessions on this machine)

## Local LLM delegation via the `ai-team-local` MCP

The `ai-team-local` MCP (registered user-scope) delegates bounded repo work to
local Ollama/Lemonade models to cut cloud token spend. State is per target repo
(`<repo>/.ai-team/`). When executing a plan or per-task dispatch loop, extend
your per-task model-selection with a local-vs-cloud routing decision:

- Read-only work (exploration, log/diff summarization, first-pass review) ->
  `mcp__ai-team-local__delegate_local_readonly`. Usable in any repo.
- Cheap-tier implementation (1-2 files, complete spec, mechanical, low risk) ->
  `mcp__ai-team-local__delegate_local_implementation`. Requires a validated Task
  Contract whose `repository.path` is the target repo, and a registered linked
  git worktree in that repo (never the main working tree).
- High-risk / multi-file / design tasks -> cloud implementer as usual. The MCP
  fails closed and returns high-risk tasks for approval.
- Status: `get_task_status` / `get_validation_report` require `repo_path`.
- Never trust the local agent's self-report - gate on the real diff + validators;
  escalate to cloud on invalid_json or repeated failure.
```

- [ ] **Step 2: Verify the file exists and is valid Markdown**

Read `C:\Users\yuu18\.claude\CLAUDE.md` back and confirm it is well-formed. It loads into every session automatically; no command needed.

- [ ] **Step 3: Document per-repo state + gitignore in `docs/local-mcp-setup.md`**

Read `docs/local-mcp-setup.md`, then append a short "Per-repo state" section stating:
- State for a delegated repo lives at `<repo>/.ai-team/` (DB `ai_team.db`, reports `reports/`), derived from the contract's `repository.path`.
- Recommend the target repo add `.ai-team/` to its `.gitignore` (the server does not modify the target's `.gitignore`).
- `mcp serve` no longer takes `--db` / `--reports-dir`; those paths are derived per repo.

- [ ] **Step 4: Commit the repo doc**

```bash
git add docs/local-mcp-setup.md
git commit -m "docs: per-repo delegation state and gitignore recommendation"
```

(`C:\Users\yuu18\.claude\CLAUDE.md` is outside the repo and is not committed.)

---

## Final Verification (after all tasks)

- [ ] Full suite: `uv run pytest -q` — all green.
- [ ] Lint + types: `uv run ruff check . && uv run mypy` — clean.
- [ ] Manual cross-repo smoke test: create a throwaway second repo (`git init`, one commit, `git worktree add -b task-x <linked>`), author a low-risk Task Contract whose `repository.path` is that repo, and call `delegate_local_implementation` through the live MCP. Confirm: (a) state landed under `<second-repo>/.ai-team/`, (b) nothing new under `ai-agent-integration/.ai-team/`, (c) validators went green.
- [ ] (If a non-Python target is handy) repeat the smoke test against a JS/TS repo whose contract carries `npm run lint` / `npm test`, and confirm the commands map to the right validator names.
