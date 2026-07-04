"""Self-diagnostic for MCP-registration drift.

``mcp serve``'s option set is the contract every launcher (Claude and Codex,
project- and user-scope) must match. When that contract changes but a
registration file is missed, the server crashes at startup and the whole local
delegation channel dies *silently* — the exact failure that took Codex offline.

This module lets ``ai-team mcp doctor`` compare each registration's ``mcp serve``
argv against the *live* command's options, so drift surfaces as an actionable
error instead of a dead channel. The valid-option set is introspected from the
CLI itself, so the checker can never go stale on its own.
"""

from __future__ import annotations

import json
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

import typer

# Both spellings occur: JSON launchers use the hyphenated MCP server name,
# Codex TOML uses an underscored table key.
_SERVER_KEYS = ("ai-team-local", "ai_team_local")


@dataclass(frozen=True)
class RegistrationCheck:
    """Result of checking one registration file's ``mcp serve`` invocation."""

    path: Path
    found: bool
    unknown_options: list[str] = field(default_factory=list)
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.error is None and self.found and not self.unknown_options


def serve_option_flags(app: typer.Typer) -> set[str]:
    """Return the ``--flags`` the live ``mcp serve`` command accepts."""
    command = typer.main.get_command(app)
    serve = command.commands["mcp"].commands["serve"]  # type: ignore[attr-defined]
    flags: set[str] = set()
    for param in serve.params:
        if getattr(param, "param_type_name", "") == "option":
            flags.update(getattr(param, "opts", []))
            flags.update(getattr(param, "secondary_opts", []))
    return flags


def extract_serve_args(text: str, fmt: str) -> list[str] | None:
    """Pull the ai-team server's ``args`` list from a registration file's text.

    Returns ``None`` when the file has no ai-team-local server block.
    """
    if fmt == "json":
        servers = _as_mapping(json.loads(text)).get("mcpServers")
    elif fmt == "toml":
        servers = _as_mapping(tomllib.loads(text)).get("mcp_servers")
    else:  # pragma: no cover - guarded by _format_for
        raise ValueError(f"unknown config format: {fmt}")

    for key in _SERVER_KEYS:
        block = _as_mapping(servers).get(key)
        args = _as_mapping(block).get("args")
        if isinstance(args, list):
            return [str(a) for a in args]
    return None


def unknown_serve_options(argv: list[str], valid_flags: set[str]) -> list[str]:
    """Return the ``--options`` in ``argv`` the current command does not accept."""
    unknown: list[str] = []
    for token in argv:
        if not token.startswith("--"):
            continue
        name = token.split("=", 1)[0]
        if name not in valid_flags and name not in unknown:
            unknown.append(name)
    return unknown


def check_registration_file(path: Path, valid_flags: set[str]) -> RegistrationCheck:
    """Check one registration file for ``mcp serve`` option drift."""
    fmt = _format_for(path)
    if fmt is None:
        return RegistrationCheck(path=path, found=False, error="unsupported file type")
    try:
        text = path.read_text(encoding="utf-8")
        argv = extract_serve_args(text, fmt)
    except (OSError, ValueError) as exc:
        return RegistrationCheck(path=path, found=False, error=str(exc))
    if argv is None:
        return RegistrationCheck(path=path, found=False)
    return RegistrationCheck(
        path=path,
        found=True,
        unknown_options=unknown_serve_options(argv, valid_flags),
    )


def default_registration_paths(*, repo_root: Path, home: Path) -> list[Path]:
    """The four launchers that must stay in sync with ``mcp serve``."""
    return [
        repo_root / ".mcp.json",  # Claude, project scope
        repo_root / ".codex" / "config.toml",  # Codex, project scope
        home / ".codex" / "config.toml",  # Codex, user scope (what Codex actually runs)
        home / ".claude.json",  # Claude, user scope
    ]


def _format_for(path: Path) -> str | None:
    suffix = path.suffix.lower()
    if suffix == ".json":
        return "json"
    if suffix == ".toml":
        return "toml"
    return None


def _as_mapping(value: object) -> dict[str, object]:
    return value if isinstance(value, dict) else {}
