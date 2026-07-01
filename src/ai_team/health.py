"""Environment health checks backing ``ai-team doctor`` (Slice 0)."""

from __future__ import annotations

import platform
import shutil
import subprocess
from collections.abc import Callable

import httpx
from pydantic import BaseModel


class CheckResult(BaseModel):
    """Result of a single environment check."""

    name: str
    ok: bool
    detail: str


OllamaProbe = Callable[[str], bool]


def check_python() -> CheckResult:
    version = platform.python_version()
    ok = sys_version_tuple() >= (3, 12)
    return CheckResult(name="python", ok=ok, detail=f"Python {version}")


def sys_version_tuple() -> tuple[int, int]:
    import sys

    return (sys.version_info.major, sys.version_info.minor)


def check_git() -> CheckResult:
    git_path = shutil.which("git")
    if git_path is None:
        return CheckResult(name="git", ok=False, detail="git not found on PATH")
    try:
        out = subprocess.run(
            [git_path, "--version"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return CheckResult(name="git", ok=False, detail=f"git failed: {exc}")
    detail = out.stdout.strip() or out.stderr.strip()
    return CheckResult(name="git", ok=out.returncode == 0, detail=detail)


def _http_probe(base_url: str) -> bool:
    """Default Ollama probe: GET the server root, return True on any HTTP response."""
    root = base_url.rstrip("/")
    if root.endswith("/v1"):
        root = root[: -len("/v1")]
    resp = httpx.get(root or base_url, timeout=5.0)
    return resp.status_code < 500


def check_ollama(base_url: str, *, probe: OllamaProbe = _http_probe) -> CheckResult:
    try:
        reachable = probe(base_url)
    except Exception as exc:  # noqa: BLE001 - report any probe failure as not-ok
        return CheckResult(name="ollama", ok=False, detail=f"{base_url}: {exc}")
    detail = f"reachable at {base_url}" if reachable else f"no response from {base_url}"
    return CheckResult(name="ollama", ok=reachable, detail=detail)


def check_lemonade(base_url: str, *, probe: OllamaProbe = _http_probe) -> CheckResult:
    try:
        reachable = probe(base_url)
    except Exception as exc:  # noqa: BLE001 - report any probe failure as not-ok
        return CheckResult(name="lemonade", ok=False, detail=f"{base_url}: {exc}")
    detail = f"reachable at {base_url}" if reachable else f"no response from {base_url}"
    return CheckResult(name="lemonade", ok=reachable, detail=detail)


def run_doctor(
    *,
    ollama_base_url: str = "http://localhost:11434/v1",
    ollama_probe: OllamaProbe = _http_probe,
    lemonade_base_url: str = "http://localhost:13305/v1",
    lemonade_probe: OllamaProbe = _http_probe,
) -> list[CheckResult]:
    return [
        check_python(),
        check_git(),
        check_ollama(ollama_base_url, probe=ollama_probe),
        check_lemonade(lemonade_base_url, probe=lemonade_probe),
    ]
