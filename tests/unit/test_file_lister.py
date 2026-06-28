# tests/unit/test_file_lister.py
from __future__ import annotations

from pathlib import Path

from ai_team.agents.file_lister import list_files
from ai_team.agents.settings import AgentSettings


def _make_tree(root: Path) -> None:
    (root / "src").mkdir()
    (root / "src" / "app.py").write_text("print('hi')", encoding="utf-8")
    (root / "README.md").write_text("# readme", encoding="utf-8")
    (root / ".env").write_text("SECRET=1", encoding="utf-8")
    (root / ".hidden").mkdir()
    (root / ".hidden" / "x.py").write_text("x", encoding="utf-8")
    (root / "__pycache__").mkdir()
    (root / "__pycache__" / "c.pyc").write_text("c", encoding="utf-8")
    (root / "logo.png").write_text("binary", encoding="utf-8")


def test_lists_only_safe_text_files_sorted(tmp_path: Path) -> None:
    _make_tree(tmp_path)
    files = list_files(tmp_path, AgentSettings())
    assert files == ["README.md", "src/app.py"]


def test_excludes_secrets_hidden_and_binary(tmp_path: Path) -> None:
    _make_tree(tmp_path)
    files = list_files(tmp_path, AgentSettings())
    assert ".env" not in files
    assert ".hidden/x.py" not in files
    assert "__pycache__/c.pyc" not in files
    assert "logo.png" not in files


def test_respects_max_file_bytes(tmp_path: Path) -> None:
    (tmp_path / "big.txt").write_text("a" * 50, encoding="utf-8")
    (tmp_path / "small.txt").write_text("a", encoding="utf-8")
    files = list_files(tmp_path, AgentSettings(max_file_bytes=10))
    assert files == ["small.txt"]


def test_excludes_dotenv_named_directory_contents(tmp_path: Path) -> None:
    """A directory literally named .env must not leak its contents to the LLM."""
    dot_env_dir = tmp_path / ".env"
    dot_env_dir.mkdir()
    (dot_env_dir / "config.json").write_text('{"key": "secret"}', encoding="utf-8")
    files = list_files(tmp_path, AgentSettings())
    assert ".env/config.json" not in files


def test_excludes_dotenv_dotted_variant(tmp_path: Path) -> None:
    """.env.local (a leaf file with a secret name) must be excluded."""
    (tmp_path / ".env.local").write_text("SECRET=local", encoding="utf-8")
    files = list_files(tmp_path, AgentSettings())
    assert ".env.local" not in files
