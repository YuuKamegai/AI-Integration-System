"""Slice 0 — doctor / health-check tests."""

from ai_team.health import CheckResult, check_git, check_lemonade, check_ollama, check_python, run_doctor


def test_check_python_ok() -> None:
    r = check_python()
    assert isinstance(r, CheckResult)
    assert r.ok is True
    assert "3." in r.detail


def test_check_git_reports_result() -> None:
    r = check_git()
    assert r.name == "git"
    # git is available in this environment
    assert r.ok is True


def test_check_ollama_ok_when_probe_succeeds() -> None:
    r = check_ollama("http://localhost:11434/v1", probe=lambda url: True)
    assert r.ok is True


def test_check_ollama_not_ok_when_probe_raises() -> None:
    def boom(url: str) -> bool:
        raise ConnectionError("refused")

    r = check_ollama("http://localhost:11434/v1", probe=boom)
    assert r.ok is False
    assert "refused" in r.detail


def test_run_doctor_returns_all_checks() -> None:
    results = run_doctor(ollama_probe=lambda url: True, lemonade_probe=lambda _url: True)
    names = {r.name for r in results}
    assert {"python", "git", "ollama"} <= names


def test_check_lemonade_ok_when_probe_true() -> None:
    result = check_lemonade("http://localhost:13305/v1", probe=lambda _url: True)
    assert result.name == "lemonade"
    assert result.ok is True
    assert "reachable" in result.detail


def test_check_lemonade_not_ok_when_probe_raises() -> None:
    def boom(_url: str) -> bool:
        raise RuntimeError("refused")

    result = check_lemonade("http://localhost:13305/v1", probe=boom)
    assert result.ok is False
    assert "refused" in result.detail


def test_run_doctor_includes_lemonade_check() -> None:
    results = run_doctor(
        ollama_probe=lambda _url: True,
        lemonade_probe=lambda _url: True,
    )
    names = [r.name for r in results]
    assert names == ["python", "git", "ollama", "lemonade"]
