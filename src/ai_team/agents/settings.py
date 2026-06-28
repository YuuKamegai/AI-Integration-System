"""Slice 3 — settings for read-only agents (input caps, file-collection rules)."""

from __future__ import annotations

from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field

_DEFAULT_EXCLUDE_DIRS = [".git", ".worktrees", "node_modules", "__pycache__", ".venv", "dist", "build"]
_DEFAULT_EXCLUDE_EXTENSIONS = [
    ".png", ".jpg", ".jpeg", ".gif", ".pdf", ".zip", ".gz", ".exe", ".bin", ".so", ".dll",
]


class AgentSettings(BaseModel):
    """Read-only agent configuration. Sourced from ``config/agents.yaml`` (optional)."""

    model_config = ConfigDict(extra="forbid")

    max_input_chars: int = Field(default=24000, gt=0)
    max_file_bytes: int = Field(default=200000, gt=0)
    chunk_chars: int = Field(default=8000, gt=0)
    file_lister: str = "auto"  # auto | git | fs
    exclude_dirs: list[str] = Field(default_factory=lambda: list(_DEFAULT_EXCLUDE_DIRS))
    exclude_extensions: list[str] = Field(default_factory=lambda: list(_DEFAULT_EXCLUDE_EXTENSIONS))

    @classmethod
    def load(cls, config_dir: Path) -> AgentSettings:
        path = config_dir / "agents.yaml"
        if not path.exists():
            return cls()
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        section = data.get("read_only") if isinstance(data, dict) else None
        return cls.model_validate(section or {})
