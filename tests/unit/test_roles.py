from __future__ import annotations

from pathlib import Path

import pytest

from ai_team.agents.roles import load_role_prompt
from ai_team.domain.enums import Role

_ROLES_DIR = Path("config/roles")


def test_loads_repository_scout_prompt() -> None:
    text = load_role_prompt(Role.REPOSITORY_SCOUT, _ROLES_DIR)
    assert text.strip()
    assert "TODO" not in text  # placeholder must be gone


@pytest.mark.parametrize("role", [Role.REPOSITORY_SCOUT, Role.LOG_ANALYST, Role.REVIEWER])
def test_mvp_role_prompts_have_no_placeholder(role: Role) -> None:
    text = load_role_prompt(role, _ROLES_DIR)
    assert "Placeholder" not in text
    assert "TODO" not in text


def test_missing_role_file_raises(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        load_role_prompt(Role.REVIEWER, tmp_path)
