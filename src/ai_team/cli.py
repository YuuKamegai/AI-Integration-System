"""Typer CLI entry point for ai-team (Slice 0: doctor, config show; Slice 2: task)."""

from __future__ import annotations

from pathlib import Path

import typer
from pydantic import ValidationError

from .domain.contract_history import ContractHistory
from .domain.contract_loader import load_contract, write_template
from .health import run_doctor
from .orchestrator.policy import PolicyEngine
from .settings import Settings

app = typer.Typer(help="AI Coding Team orchestrator CLI", no_args_is_help=True)
config_app = typer.Typer(help="Inspect configuration")
app.add_typer(config_app, name="config")
task_app = typer.Typer(help="Author and validate Task Contracts", no_args_is_help=True)
app.add_typer(task_app, name="task")

_CONFIG_DIR = Path("config")
_CONTRACTS_DIR = Path(".ai-team/task-contracts")
_HISTORY_PATH = _CONTRACTS_DIR / "contract-history.jsonl"


@app.command()
def doctor() -> None:
    """Check that Python, Git and Ollama are available."""
    settings = Settings()
    results = run_doctor(ollama_base_url=settings.ollama_base_url)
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


if __name__ == "__main__":
    app()
