"""Typer CLI entry point for ai-team (Slice 0: doctor, config show; Slice 2: task)."""

from __future__ import annotations

from pathlib import Path

import typer
from pydantic import ValidationError

from .domain.contract_history import ContractHistory
from .domain.contract_loader import load_contract, write_template
from .git.worktree import WorktreeError, WorktreeManager
from .health import run_doctor
from .mcp.registration import (
    check_registration_file,
    default_registration_paths,
    serve_option_flags,
)
from .mcp.server import McpToolService
from .mcp.stdio import McpStdioServer
from .orchestrator.policy import PolicyEngine
from .operations.control import LongRunningController
from .persistence.repository import PersistentOrchestratorStore
from .settings import Settings
from .settings import load_config
from .telemetry.optimization import OptimizationConfig, OptimizationReporter

app = typer.Typer(help="AI Coding Team orchestrator CLI", no_args_is_help=True)
config_app = typer.Typer(help="Inspect configuration")
app.add_typer(config_app, name="config")
task_app = typer.Typer(help="Author and validate Task Contracts", no_args_is_help=True)
app.add_typer(task_app, name="task")
worktree_app = typer.Typer(help="Manage isolated git worktrees", no_args_is_help=True)
app.add_typer(worktree_app, name="worktree")
metrics_app = typer.Typer(help="Inspect optimization metrics", no_args_is_help=True)
app.add_typer(metrics_app, name="metrics")
mcp_app = typer.Typer(help="Run MCP transports for local supervisors", no_args_is_help=True)
app.add_typer(mcp_app, name="mcp")

_CONFIG_DIR = Path("config")
_CONTRACTS_DIR = Path(".ai-team/task-contracts")
_HISTORY_PATH = _CONTRACTS_DIR / "contract-history.jsonl"


@app.command()
def doctor() -> None:
    """Check that Python, Git, Ollama and Lemonade are available."""
    settings = Settings()
    results = run_doctor(
        ollama_base_url=settings.ollama_base_url,
        lemonade_base_url=settings.lemonade_base_url,
    )
    for r in results:
        marker = "OK  " if r.ok else "FAIL"
        typer.echo(f"[{marker}] {r.name}: {r.detail}")


@config_app.command("show")
def config_show() -> None:
    """Show effective settings (secrets are masked)."""
    settings = Settings()
    for field_name in type(settings).model_fields:
        value = getattr(settings, field_name)
        typer.echo(f"{field_name} = {value}")


@task_app.command("init")
def task_init(
    task_id: str = typer.Argument(..., help="Task identifier, e.g. TASK-001"),
    path: Path | None = typer.Option(
        None, "--path", help="Output file (default: .ai-team/task-contracts/<id>.yaml)"
    ),
) -> None:
    """Write a fresh, valid Task Contract template."""
    target = path or (_CONTRACTS_DIR / f"{task_id}.yaml")
    try:
        write_template(target, task_id)
    except FileExistsError as exc:
        typer.echo(f"[ERROR] {exc}")
        raise typer.Exit(code=1) from exc
    typer.echo(f"[OK] wrote contract template: {target}")


@task_app.command("validate")
def task_validate(
    path: Path = typer.Argument(..., help="Path to a Task Contract YAML file"),
) -> None:
    """Validate a Task Contract: schema, command allowlist, and risk/escalation."""
    try:
        contract = load_contract(path)
    except FileNotFoundError as exc:
        typer.echo(f"[ERROR] {exc}")
        raise typer.Exit(code=1) from exc
    except ValidationError as exc:
        typer.echo(f"[INVALID] contract failed schema validation:\n{exc}")
        raise typer.Exit(code=1) from exc

    engine = PolicyEngine.from_config_dir(_CONFIG_DIR)
    report = engine.validate(contract)
    ContractHistory(_HISTORY_PATH).record(contract)

    typer.echo(f"task_id: {report.task_id}")
    typer.echo(f"content_hash: {report.content_hash}")
    if report.risk.escalate:
        typer.echo("risk: REQUIRES ESCALATION")
        for reason in report.risk.reasons:
            typer.echo(f"  - {reason}")
    else:
        typer.echo(f"risk: {report.risk.level.value} (no escalation)")

    if report.command_violations:
        typer.echo("[INVALID] command violations:")
        for violation in report.command_violations:
            typer.echo(f"  - {violation}")
        raise typer.Exit(code=1)

    typer.echo("[OK] contract is valid")


def _worktree_manager(repo: Path) -> WorktreeManager:
    return WorktreeManager(repo)


@metrics_app.command("dashboard")
def metrics_dashboard(
    db: Path = typer.Option(Path(".ai-team/ai_team.db"), "--db", help="Orchestrator SQLite DB"),
    config_dir: Path = typer.Option(Path("config"), "--config-dir", help="Config directory"),
) -> None:
    """Show model success rates, cloud-token usage and savings estimates."""
    store = PersistentOrchestratorStore(db)
    store.init_db()
    config = OptimizationConfig.model_validate(load_config(config_dir).models)
    dashboard = OptimizationReporter(store, config).build_dashboard()

    typer.echo(f"total_attempts={dashboard.total_attempts}")
    typer.echo(f"cloud_tokens={dashboard.cloud_tokens}")
    typer.echo(f"local_tokens={dashboard.local_tokens}")
    typer.echo(f"estimated_net_savings_usd={dashboard.token_savings.estimated_net_savings_usd:.6f}")
    typer.echo("models:")
    for model, stats in sorted(dashboard.model_stats.items()):
        typer.echo(
            f"  {model}: attempts={stats.attempts} success_rate={stats.success_rate:.2f} "
            f"tokens={stats.total_tokens}"
        )
    if dashboard.auto_disabled_models:
        typer.echo("auto_disabled_models:")
        for model in dashboard.auto_disabled_models:
            typer.echo(f"  - {model}")
    if dashboard.auto_stop_reasons:
        typer.echo("auto_stop_reasons:")
        for reason in dashboard.auto_stop_reasons:
            typer.echo(f"  - {reason}")


@app.command("stop")
def stop(
    force: bool = typer.Option(False, "--force", help="Recover running tasks and orphan worktrees"),
    state_dir: Path = typer.Option(Path(".ai-team"), "--state-dir", help="Operational state dir"),
    db: Path = typer.Option(Path(".ai-team/ai_team.db"), "--db", help="Orchestrator SQLite DB"),
    repo: Path | None = typer.Option(None, "--repo", help="Repository root for worktree recovery"),
) -> None:
    """Request workers to stop; --force also recovers durable running state."""
    store = PersistentOrchestratorStore(db)
    store.init_db()
    controller = LongRunningController(state_dir=state_dir, store=store, repo_root=repo)
    result = controller.request_stop(force=force)

    typer.echo("[OK] stop requested")
    if result.force:
        typer.echo("[OK] force recovery complete")
    for task_id in result.recovered_tasks:
        typer.echo(f"recovered: {task_id}")
    for task_id in result.orphan_worktrees:
        typer.echo(f"orphan-worktree: {task_id}")


@mcp_app.command("serve")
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


@mcp_app.command("doctor")
def mcp_doctor(
    paths: list[Path] = typer.Argument(
        None, help="Registration files to check (default: the four known launchers)"
    ),
) -> None:
    """Check that every MCP launcher's ``mcp serve`` args match this CLI.

    Guards against the drift that silently killed the Codex connection: a removed
    option (e.g. ``--db``) left in a registration crashes the server at startup.
    """
    valid_flags = serve_option_flags(app)
    targets = list(paths) if paths else default_registration_paths(
        repo_root=Path.cwd(), home=Path.home()
    )

    any_fail = False
    checked = 0
    for path in targets:
        if not path.exists():
            continue
        checked += 1
        result = check_registration_file(path, valid_flags)
        if result.error is not None:
            any_fail = True
            typer.echo(f"[FAIL] {path}: {result.error}")
        elif not result.found:
            typer.echo(f"[SKIP] {path}: no ai-team-local server block")
        elif result.ok:
            typer.echo(f"[OK  ] {path}")
        else:
            any_fail = True
            unknown = ", ".join(result.unknown_options)
            typer.echo(f"[FAIL] {path}: unknown 'mcp serve' options: {unknown}")

    if checked == 0:
        typer.echo("[SKIP] no registration files found to check")
    if any_fail:
        typer.echo("Fix: remove the flagged options so they match `ai-team mcp serve --help`.")
        raise typer.Exit(code=1)


@worktree_app.command("create")
def worktree_create(
    task_id: str = typer.Argument(..., help="Task identifier, e.g. TASK-001"),
    repo: Path = typer.Option(Path("."), "--repo", help="Repository root"),
    base_branch: str | None = typer.Option(None, "--base-branch", help="Base branch/ref"),
) -> None:
    """Create .worktrees/TASK-ID on branch ai/TASK-ID."""
    try:
        info = _worktree_manager(repo).create(task_id, base_branch=base_branch)
    except WorktreeError as exc:
        typer.echo(f"[ERROR] {exc}")
        raise typer.Exit(code=1) from exc

    typer.echo(f"[OK] created worktree: {info.path}")
    typer.echo(f"task_id: {info.task_id}")
    typer.echo(f"branch: {info.branch}")
    typer.echo(f"base_branch: {info.base_branch}")
    typer.echo(f"base_commit: {info.base_commit}")


@worktree_app.command("status")
def worktree_status(
    task_id: str = typer.Argument(..., help="Task identifier, e.g. TASK-001"),
    repo: Path = typer.Option(Path("."), "--repo", help="Repository root"),
) -> None:
    """Show dirty state, changed files and diff for a task worktree."""
    try:
        status = _worktree_manager(repo).status(task_id)
    except WorktreeError as exc:
        typer.echo(f"[ERROR] {exc}")
        raise typer.Exit(code=1) from exc

    typer.echo(f"task_id: {status.task_id}")
    typer.echo(f"dirty: {status.is_dirty}")
    typer.echo("changed_files:")
    for path in status.changed_files:
        typer.echo(f"  - {path}")
    if status.diff_text:
        typer.echo("diff:")
        typer.echo(status.diff_text)


@worktree_app.command("list")
def worktree_list(
    repo: Path = typer.Option(Path("."), "--repo", help="Repository root"),
) -> None:
    """List task IDs with registered worktrees."""
    try:
        task_ids = _worktree_manager(repo).list()
    except WorktreeError as exc:
        typer.echo(f"[ERROR] {exc}")
        raise typer.Exit(code=1) from exc
    for task_id in sorted(task_ids):
        typer.echo(task_id)


@worktree_app.command("cleanup")
def worktree_cleanup(
    task_id: str = typer.Argument(..., help="Task identifier, e.g. TASK-001"),
    repo: Path = typer.Option(Path("."), "--repo", help="Repository root"),
    force: bool = typer.Option(False, "--force", help="Force-remove a dirty worktree"),
) -> None:
    """Remove a task worktree and its ai/TASK-ID branch."""
    try:
        _worktree_manager(repo).cleanup(task_id, force=force)
    except WorktreeError as exc:
        typer.echo(f"[ERROR] {exc}")
        raise typer.Exit(code=1) from exc
    typer.echo(f"[OK] cleaned up worktree: {task_id}")


@worktree_app.command("cleanup-orphans")
def worktree_cleanup_orphans(
    repo: Path = typer.Option(Path("."), "--repo", help="Repository root"),
) -> None:
    """Remove stale .worktrees/* directories no longer registered with git."""
    try:
        removed = _worktree_manager(repo).cleanup_orphans()
    except WorktreeError as exc:
        typer.echo(f"[ERROR] {exc}")
        raise typer.Exit(code=1) from exc
    for task_id in removed:
        typer.echo(task_id)
    typer.echo(f"[OK] removed {len(removed)} orphan worktree(s)")


if __name__ == "__main__":
    app()
