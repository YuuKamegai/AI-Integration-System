"""Typer CLI entry point for ai-team (Slice 0: doctor, config show)."""

from __future__ import annotations

import typer

from .health import run_doctor
from .settings import Settings

app = typer.Typer(help="AI Coding Team orchestrator CLI", no_args_is_help=True)
config_app = typer.Typer(help="Inspect configuration")
app.add_typer(config_app, name="config")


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


if __name__ == "__main__":
    app()
