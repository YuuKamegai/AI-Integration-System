# tests/unit/test_agent_settings.py
from __future__ import annotations

from pathlib import Path

from ai_team.agents.settings import AgentSettings


def test_defaults_when_file_absent(tmp_path: Path) -> None:
    s = AgentSettings.load(tmp_path)
    assert s.max_input_chars == 24000
    assert s.file_lister == "auto"
    assert ".git" in s.exclude_dirs
    assert ".png" in s.exclude_extensions


def test_loads_read_only_section(tmp_path: Path) -> None:
    (tmp_path / "agents.yaml").write_text(
        "read_only:\n  max_input_chars: 100\n  file_lister: fs\n",
        encoding="utf-8",
    )
    s = AgentSettings.load(tmp_path)
    assert s.max_input_chars == 100
    assert s.file_lister == "fs"
    # untouched keys keep defaults
    assert s.chunk_chars == 8000
