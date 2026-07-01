"""Launch the on-demand 30B escalation model with the tested startup recipe.

The 30B coder (Qwen3-Coder-30B-A3B, ~17.3 GB Q4) does not fit a full GPU
offload on the Radeon 860M (17.3 GB VRAM), and the Lemonade daemon has no
per-model llama.cpp args. This script pins the recipe that was benchmarked to
work (~10 tok/s):

  1. free memory  -- unload the resident Lemonade LLM (the 7B-Hybrid default)
                     and any resident Ollama model, so VRAM/RAM is available;
  2. launch       -- a standalone llama.cpp (Vulkan/iGPU) server with
                     n_gpu_layers capped and a bounded context, mmap on;
  3. wait         -- poll /health until the model is loaded, then print the
                     OpenAI-compatible base_url to point a client at.

All tunables (model checkpoint, port, n_gpu_layers, ctx) come from the
``local_escalation`` entry in config/models.yaml -- never hardcoded here.

Usage:
    uv run python scripts/dev/serve_escalation_30b.py            # start
    uv run python scripts/dev/serve_escalation_30b.py --stop     # stop it
    uv run python scripts/dev/serve_escalation_30b.py --config-dir config
"""

from __future__ import annotations

import argparse
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import httpx
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]

LEMONADE_UNLOAD_URL = "http://localhost:13305/api/v1/unload"
OLLAMA_PS_URL = "http://localhost:11434/api/ps"
OLLAMA_GENERATE_URL = "http://localhost:11434/api/generate"


# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------


def load_escalation_config(config_dir: Path) -> dict[str, Any]:
    """Read the ``local_escalation`` model entry from models.yaml."""
    models_yaml = config_dir / "models.yaml"
    data = yaml.safe_load(models_yaml.read_text(encoding="utf-8"))
    try:
        entry: dict[str, Any] = data["models"]["local_escalation"]
    except (KeyError, TypeError) as exc:
        raise SystemExit(
            f"models.local_escalation not found in {models_yaml}"
        ) from exc
    return entry


def port_from_base_url(base_url: str) -> int:
    """Extract the port from a base_url like http://localhost:8055/v1."""
    host_port = base_url.split("//", 1)[-1].split("/", 1)[0]
    if ":" not in host_port:
        raise SystemExit(f"base_url has no explicit port: {base_url}")
    return int(host_port.rsplit(":", 1)[1])


# ---------------------------------------------------------------------------
# Path resolution
# ---------------------------------------------------------------------------


def resolve_gguf(checkpoint: str) -> Path:
    """Resolve a HuggingFace checkpoint id (``repo:file.gguf``) to a local path.

    Looks under the HF hub cache for the snapshot the Lemonade pull produced.
    """
    if ":" not in checkpoint:
        raise SystemExit(f"checkpoint must be 'repo:file.gguf', got: {checkpoint}")
    repo, filename = checkpoint.split(":", 1)
    hub = Path.home() / ".cache" / "huggingface" / "hub"
    repo_dir = hub / ("models--" + repo.replace("/", "--"))
    matches = sorted(repo_dir.glob(f"snapshots/*/{filename}"))
    if not matches:
        raise SystemExit(
            f"GGUF not found: {repo_dir}\\snapshots\\*\\{filename} "
            f"(has it finished downloading via 'lemonade pull'?)"
        )
    return matches[-1]


def resolve_llama_server() -> Path:
    """Find the llama.cpp server binary bundled with Lemonade (prefer Vulkan)."""
    base = Path.home() / ".cache" / "lemonade" / "bin" / "llamacpp"
    candidates = sorted(base.glob("**/llama-server.exe"))
    if not candidates:
        raise SystemExit(f"llama-server.exe not found under {base}")
    for c in candidates:
        if "vulkan" in c.parts:
            return c
    return candidates[0]


# ---------------------------------------------------------------------------
# Memory freeing
# ---------------------------------------------------------------------------


def free_memory() -> None:
    """Best-effort unload of resident Lemonade + Ollama models."""
    try:
        httpx.post(LEMONADE_UNLOAD_URL, timeout=20.0)
        print("  - Lemonade LLM unloaded (7B-Hybrid default released)")
    except httpx.HTTPError as exc:
        print(f"  - Lemonade unload skipped ({exc.__class__.__name__})")

    try:
        resp = httpx.get(OLLAMA_PS_URL, timeout=10.0)
        for model in resp.json().get("models", []):
            name = model.get("name") or model.get("model")
            if not name:
                continue
            httpx.post(
                OLLAMA_GENERATE_URL,
                json={"model": name, "keep_alive": 0},
                timeout=30.0,
            )
            print(f"  - Ollama model unloaded: {name}")
    except httpx.HTTPError:
        pass  # Ollama not running / nothing resident


# ---------------------------------------------------------------------------
# Process control
# ---------------------------------------------------------------------------


def find_running(port: int) -> list[int]:
    """Return PIDs of llama-server processes bound to ``port`` (via netstat)."""
    result = subprocess.run(
        ["netstat", "-ano", "-p", "TCP"],
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    pids: set[int] = set()
    needle = f":{port} "
    for line in result.stdout.splitlines():
        if needle in line and "LISTENING" in line:
            parts = line.split()
            if parts and parts[-1].isdigit():
                pids.add(int(parts[-1]))
    return sorted(pids)


def stop(port: int) -> None:
    pids = find_running(port)
    if not pids:
        print(f"No server listening on port {port}.")
        return
    for pid in pids:
        subprocess.run(
            ["taskkill", "/F", "/PID", str(pid)],
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
        print(f"Stopped PID {pid} (port {port}).")


def wait_healthy(port: int, timeout_s: float) -> bool:
    url = f"http://127.0.0.1:{port}/health"
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            resp = httpx.get(url, timeout=5.0)
            if resp.status_code == 200 and resp.json().get("status") == "ok":
                return True
        except httpx.HTTPError:
            pass
        time.sleep(5.0)
    return False


def launch(cfg: dict[str, Any], config_dir: Path) -> int:
    port = port_from_base_url(cfg["base_url"])

    already = find_running(port)
    if already:
        print(f"Already running on port {port} (PID {already[0]}). Use --stop first.")
        return 0

    launch_cfg: dict[str, Any] = cfg.get("launch") or {}
    n_gpu_layers = int(launch_cfg.get("n_gpu_layers", 40))
    ctx = int(cfg.get("max_context_tokens", 4096))
    gguf = resolve_gguf(cfg["model"])
    exe = resolve_llama_server()

    if launch_cfg.get("free_memory_first", True):
        print("Freeing memory before launch:")
        free_memory()
        time.sleep(3.0)

    log_dir = REPO_ROOT / ".ai-team" / "reports"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / "escalation-30b.log"

    args = [
        str(exe),
        "-m",
        str(gguf),
        "--host",
        "127.0.0.1",
        "--port",
        str(port),
        "--ctx-size",
        str(ctx),
        "-ngl",
        str(n_gpu_layers),
        "--no-webui",
    ]
    print(f"Launching: {exe.name} -ngl {n_gpu_layers} --ctx-size {ctx} (port {port})")
    print(f"  model: {gguf.name}")
    print(f"  log:   {log_path}")

    detached = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    with open(log_path, "w", encoding="utf-8") as log:
        proc = subprocess.Popen(  # noqa: S603
            args,
            stdout=log,
            stderr=subprocess.STDOUT,
            creationflags=detached,
            close_fds=True,
        )

    print(f"Started PID {proc.pid}; waiting for model load...")
    if wait_healthy(port, timeout_s=float(cfg.get("timeout_seconds", 600))):
        print("\nREADY.")
        print(f"  base_url: {cfg['base_url']}")
        print(f"  model:    {cfg['model'].split(':', 1)[0]}  (any model name is accepted)")
        print("  Note: the 7B-Hybrid default was unloaded; it auto-reloads on next use.")
        return 0

    print("\nFAILED to become healthy. Last log lines:")
    tail = log_path.read_text(encoding="utf-8", errors="replace").splitlines()[-15:]
    print("\n".join(tail))
    stop(port)
    return 1


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--config-dir",
        default=str(REPO_ROOT / "config"),
        help="Path to the config dir holding models.yaml (default: repo config/).",
    )
    parser.add_argument(
        "--stop",
        action="store_true",
        help="Stop the escalation server instead of starting it.",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    config_dir = Path(args.config_dir).resolve()
    cfg = load_escalation_config(config_dir)
    port = port_from_base_url(cfg["base_url"])
    if args.stop:
        stop(port)
        return 0
    return launch(cfg, config_dir)


if __name__ == "__main__":
    sys.exit(main())
