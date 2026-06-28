"""Slice 3 — load version-controlled role prompts from Markdown (never hardcoded)."""

from __future__ import annotations

from pathlib import Path

from ..domain.enums import Role


def load_role_prompt(role: Role, roles_dir: Path) -> str:
    """Read ``roles_dir/<role>.md`` as the agent system prompt."""
    path = roles_dir / f"{role.value}.md"
    if not path.exists():
        raise FileNotFoundError(f"role prompt not found: {path}")
    text = path.read_text(encoding="utf-8")
    if not text.strip():
        raise ValueError(f"role prompt is empty: {path}")
    return text
