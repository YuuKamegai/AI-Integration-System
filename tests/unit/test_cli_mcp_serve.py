from __future__ import annotations

import inspect

from ai_team.cli import mcp_serve


def test_mcp_serve_has_no_db_or_reports_options() -> None:
    params = set(inspect.signature(mcp_serve).parameters)
    assert "config_dir" in params
    assert "roles_dir" in params
    assert "db" not in params
    assert "reports_dir" not in params
