# Lemonade NPU+iGPU Local Inference Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Run local LLM inference on the Ryzen AI 7 350 NPU+iGPU via AMD Lemonade (OpenAI-compatible) instead of 100% CPU, to raise local success rate and cut cloud-token spend — gated behind a hardware verification spike.

**Architecture:** The orchestrator already isolates the model behind an OpenAI-compatible `OllamaGateway` (`StructuredGateway`) configured by `ModelConfig`. Lemonade serves the same `/v1/chat/completions` API on `localhost:13305`, so integration is a config `base_url`/`model` change plus a small provider-validating factory and a `doctor` health check. No new orchestrator module.

**Tech Stack:** Python 3.12+, Pydantic v2, httpx, structlog, pytest; AMD Lemonade Server (external process); Ollama retained as fallback.

## Global Constraints

- Model names are **config-only, never hardcoded** (`config/models.yaml`).
- Never treat an LLM self-report ("done") as success — deterministic validation decides.
- Secrets never enter logs; the gateway already omits headers from the audit log — keep it so.
- Priority order for all decisions: **token-reduction > accuracy > speed**.
- Retain the Ollama config entry as a fallback; do not delete it.
- Python 3.12+ floor; `uv`-managed venv. Run tools via `.venv/Scripts` on PATH (Windows).
- Package manager: `uv`. Run tests with `.venv/Scripts/python.exe -m pytest`.

---

## File Structure

- `src/ai_team/agents/gateway.py` — add `build_structured_gateway(config, ...)` factory that validates the local provider and returns the existing OpenAI-compatible gateway. (Gateway transport is already provider-neutral.)
- `src/ai_team/mcp/server.py` — `_build_gateway` delegates to the new factory.
- `src/ai_team/health.py` — add `check_lemonade(base_url, probe)`; extend `run_doctor` to include it.
- `src/ai_team/settings.py` — add `lemonade_base_url` setting.
- `src/ai_team/cli.py` — pass `lemonade_base_url` into `run_doctor`.
- `config/models.yaml` — add a non-default `local_lemonade` entry (Task 1); flip `local_default` only in Task 4 if the adoption gate is met.
- `scripts/dev/bench_local_model.py` — committed, reproducible E2E benchmark (Task 4).
- Tests: `tests/unit/test_gateway_config.py`, `tests/unit/test_health.py`.

---

## Task 0: Verification spike (HARD GATE — exploratory, not TDD)

**This task is manual/exploratory. Do not proceed to Task 1 unless all pass criteria are met.** Its purpose is to prove this specific chip (gfx1150 iGPU + XDNA2 NPU, Krackan) is actually accelerated by Lemonade before writing integration code.

**Files:** none (records findings only).

- [ ] **Step 1: Install Lemonade Server (Windows 11)**

Follow https://github.com/lemonade-sdk/lemonade (AMD playbook: https://developer.amd.com/playbooks/lemonade-getting-started/). Install the native server package.

- [ ] **Step 2: Confirm accelerator detection**

Run Lemonade's hardware/device listing (e.g. `lemonade-server status` or the web UI device panel). Record whether it reports **NPU and/or iGPU** (not CPU-only).

- [ ] **Step 3: Serve a coding model in the best backend for this chip**

Try, in order, whichever the tool offers for this device:
- NPU path: `flm` (FastFlowLM) or `ryzenai-llm`/`onnx` coding model
- iGPU path: `llamacpp` GGUF + Vulkan (e.g. a Qwen coder GGUF)

Record the model id and backend actually used.

- [ ] **Step 4: Structured-JSON smoke test**

```bash
curl -s --max-time 240 http://localhost:13305/v1/chat/completions \
  -H "Content-Type: application/json" \
  -d '{"model":"<served-model-id>","messages":[{"role":"user","content":"Return only a JSON object: {\"ok\": true}. No prose."}],"max_tokens":800,"temperature":0}'
```
Expected: response `content` is clean JSON (`{"ok": true}`), no `<think>` leakage that breaks parsing.

- [ ] **Step 5: Measure processor + throughput vs CPU baseline**

Note which processor Lemonade reports using during generation (NPU/iGPU/CPU) and the tokens/sec. Compare against the current Ollama/CPU baseline (~qwen2.5-coder:14b on CPU).

- [ ] **Step 6: Record the gate decision**

Write findings to a new memory `lemonade-spike-result.md` and a note in `task.md`.

**PASS CRITERIA (all required):** (a) an accelerator (NPU or iGPU) is actually engaged, (b) a coding model returns clean structured JSON, (c) throughput is not slower than the CPU baseline.

**IF FAIL:** stop here. Record the negative result. Fall back to approach B (Ollama + Vulkan iGPU) or remain on Ollama/CPU. Do not implement Tasks 1–4.

---

## Task 1: Provider-validating gateway factory + Lemonade config entry

**Files:**
- Modify: `src/ai_team/agents/gateway.py` (add factory after `OllamaGateway`)
- Modify: `src/ai_team/mcp/server.py:237-240` (`_build_gateway` delegates to factory)
- Modify: `config/models.yaml` (add `local_lemonade`, non-default)
- Test: `tests/unit/test_gateway_config.py`

**Interfaces:**
- Consumes: `ModelConfig` (fields `provider: str`, `model: str`, `base_url: str`, …), `OllamaGateway(config, *, client=None, audit_log=None, sleep=...)`.
- Produces: `build_structured_gateway(config: ModelConfig, *, audit_log: Path | None = None, client: httpx.Client | None = None) -> OllamaGateway`, raising `ValueError` on an unsupported local provider.

- [ ] **Step 1: Write the failing test**

Add to `tests/unit/test_gateway_config.py`:

```python
import httpx
import pytest

from ai_team.agents.gateway import ModelConfig, OllamaGateway, build_structured_gateway


def _cfg(provider: str) -> ModelConfig:
    return ModelConfig(
        provider=provider,
        model="some-model",
        base_url="http://localhost:13305/v1",
    )


def test_build_gateway_accepts_lemonade_provider() -> None:
    gateway = build_structured_gateway(_cfg("lemonade"))
    assert isinstance(gateway, OllamaGateway)


def test_build_gateway_accepts_openai_compatible_and_ollama() -> None:
    assert isinstance(build_structured_gateway(_cfg("openai_compatible")), OllamaGateway)
    assert isinstance(build_structured_gateway(_cfg("ollama")), OllamaGateway)


def test_build_gateway_rejects_unknown_provider() -> None:
    with pytest.raises(ValueError, match="unsupported local provider"):
        build_structured_gateway(_cfg("bogus"))


def test_lemonade_gateway_posts_to_configured_base_url() -> None:
    seen: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": '{"value": 1}'}}],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
            },
        )

    client = httpx.Client(
        base_url="http://localhost:13305/v1",
        transport=httpx.MockTransport(handler),
    )
    gateway = build_structured_gateway(_cfg("lemonade"), client=client)

    from pydantic import BaseModel

    class Out(BaseModel):
        value: int

    result = gateway.complete_structured(system_prompt="s", user_prompt="u", schema_model=Out)
    assert result.parsed.value == 1
    assert seen["url"] == "http://localhost:13305/v1/chat/completions"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/Scripts/python.exe -m pytest tests/unit/test_gateway_config.py -k "build_gateway or lemonade" -v`
Expected: FAIL with `ImportError: cannot import name 'build_structured_gateway'`.

- [ ] **Step 3: Write minimal implementation**

In `src/ai_team/agents/gateway.py`, after the `OllamaGateway` class add:

```python
_SUPPORTED_LOCAL_PROVIDERS = frozenset({"ollama", "openai_compatible", "lemonade"})


def build_structured_gateway(
    config: ModelConfig,
    *,
    audit_log: Path | None = None,
    client: httpx.Client | None = None,
) -> OllamaGateway:
    """Build the OpenAI-compatible structured gateway for a local model.

    The gateway speaks the OpenAI ``/chat/completions`` API, so it works against
    any OpenAI-compatible local server (Ollama, AMD Lemonade, ...); only
    ``base_url``/``model`` differ. Unknown providers are rejected to catch
    config typos early.
    """
    if config.provider not in _SUPPORTED_LOCAL_PROVIDERS:
        raise ValueError(
            f"unsupported local provider {config.provider!r}; "
            f"expected one of {sorted(_SUPPORTED_LOCAL_PROVIDERS)}"
        )
    return OllamaGateway(config, audit_log=audit_log, client=client)
```

- [ ] **Step 4: Run test to verify it passes**

Run: `.venv/Scripts/python.exe -m pytest tests/unit/test_gateway_config.py -k "build_gateway or lemonade" -v`
Expected: PASS (4 tests).

- [ ] **Step 5: Delegate `_build_gateway` to the factory**

In `src/ai_team/mcp/server.py`, change `_build_gateway` (lines ~237-240) from:

```python
    def _build_gateway(self) -> StructuredGateway:
        config = load_config(self._config_dir)
        model_config = ModelConfig.from_models_yaml(config.models, key="local_default")
        return OllamaGateway(model_config, audit_log=self._reports_dir / "ollama-audit.jsonl")
```
to:
```python
    def _build_gateway(self) -> StructuredGateway:
        config = load_config(self._config_dir)
        model_config = ModelConfig.from_models_yaml(config.models, key="local_default")
        return build_structured_gateway(
            model_config, audit_log=self._reports_dir / "ollama-audit.jsonl"
        )
```
Add `build_structured_gateway` to the existing `from ..agents.gateway import ...` line in `server.py` (keep `OllamaGateway` imported only if still referenced; otherwise drop it from the import).

- [ ] **Step 6: Add the non-default Lemonade config entry**

In `config/models.yaml`, under `models:`, add (leave `local_default` pointing at `qwen2.5-coder:14b` for now):

```yaml
  local_lemonade:
    provider: lemonade
    model: REPLACE_WITH_SPIKE_MODEL_ID     # exact id served by Lemonade (Task 0 Step 3)
    base_url: http://localhost:13305/v1
    timeout_seconds: 300                   # reasoning/first-token headroom
    max_context_tokens: 16000
```

- [ ] **Step 7: Run the full suite**

Run: `.venv/Scripts/python.exe -m pytest -q`
Expected: all pass (previously 219 passed, 3 skipped; now +4).
Also run: `export PATH="$(pwd)/.venv/Scripts:$PATH" && ruff check src/ai_team/agents/gateway.py src/ai_team/mcp/server.py tests/unit/test_gateway_config.py && mypy src/ai_team/agents/gateway.py src/ai_team/mcp/server.py`
Expected: `All checks passed!` and `Success: no issues found`.

- [ ] **Step 8: Commit**

```bash
git add src/ai_team/agents/gateway.py src/ai_team/mcp/server.py config/models.yaml tests/unit/test_gateway_config.py
git commit -m "feat(gateway): provider-validating factory + Lemonade config entry"
```

---

## Task 2: `doctor` Lemonade health check

**Files:**
- Modify: `src/ai_team/health.py` (add `check_lemonade`, extend `run_doctor`)
- Modify: `src/ai_team/settings.py` (add `lemonade_base_url`)
- Modify: `src/ai_team/cli.py:44` (pass `lemonade_base_url`)
- Test: `tests/unit/test_health.py`

**Interfaces:**
- Consumes: `_http_probe(base_url) -> bool`, `CheckResult(name, ok, detail)`, `OllamaProbe = Callable[[str], bool]`.
- Produces: `check_lemonade(base_url: str, *, probe: OllamaProbe = _http_probe) -> CheckResult`; `run_doctor(*, ollama_base_url=..., ollama_probe=..., lemonade_base_url: str = "http://localhost:13305/v1", lemonade_probe: OllamaProbe = _http_probe) -> list[CheckResult]` now returns a 4th `CheckResult` named `"lemonade"`.

- [ ] **Step 1: Write the failing test**

Add to `tests/unit/test_health.py`:

```python
from ai_team.health import check_lemonade, run_doctor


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
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/Scripts/python.exe -m pytest tests/unit/test_health.py -k lemonade -v`
Expected: FAIL with `ImportError: cannot import name 'check_lemonade'`.

- [ ] **Step 3: Write minimal implementation**

In `src/ai_team/health.py`, add after `check_ollama`:

```python
def check_lemonade(base_url: str, *, probe: OllamaProbe = _http_probe) -> CheckResult:
    try:
        reachable = probe(base_url)
    except Exception as exc:  # noqa: BLE001 - report any probe failure as not-ok
        return CheckResult(name="lemonade", ok=False, detail=f"{base_url}: {exc}")
    detail = f"reachable at {base_url}" if reachable else f"no response from {base_url}"
    return CheckResult(name="lemonade", ok=reachable, detail=detail)
```

Replace `run_doctor` with:

```python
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
```

- [ ] **Step 4: Run test to verify it passes**

Run: `.venv/Scripts/python.exe -m pytest tests/unit/test_health.py -k lemonade -v`
Expected: PASS (3 tests).

- [ ] **Step 5: Add the setting and wire the CLI**

In `src/ai_team/settings.py`, next to `ollama_base_url` (line ~19), add:

```python
    lemonade_base_url: str = Field(
        default="http://localhost:13305/v1", validation_alias="LEMONADE_BASE_URL"
    )
```

In `src/ai_team/cli.py`, change the `doctor` body (line ~44) from:

```python
    results = run_doctor(ollama_base_url=settings.ollama_base_url)
```
to:
```python
    results = run_doctor(
        ollama_base_url=settings.ollama_base_url,
        lemonade_base_url=settings.lemonade_base_url,
    )
```

- [ ] **Step 6: Run the full suite + lint/type**

Run: `.venv/Scripts/python.exe -m pytest -q`
Expected: all pass.
Run: `export PATH="$(pwd)/.venv/Scripts:$PATH" && ruff check src/ai_team/health.py src/ai_team/settings.py src/ai_team/cli.py tests/unit/test_health.py && mypy src/ai_team/health.py src/ai_team/settings.py src/ai_team/cli.py`
Expected: clean.

- [ ] **Step 7: Commit**

```bash
git add src/ai_team/health.py src/ai_team/settings.py src/ai_team/cli.py tests/unit/test_health.py
git commit -m "feat(doctor): add Lemonade endpoint health check"
```

---

## Task 3: Committed reproducible local-model benchmark

**Files:**
- Create: `scripts/dev/bench_local_model.py`
- Test: none (a dev/ops script; validated by running it in Task 4). Keep it importable-clean for ruff/mypy.

**Interfaces:**
- Consumes: `McpToolService`, `PersistentOrchestratorStore`, a config dir via `--config-dir`, `delegate_local_implementation(contract_path, worktree_path=...)`.
- Produces: a CLI that sets up a throwaway target repo + linked worktree for a named task (`gcd` or `calc`), runs the local implementer, and prints `{ok, attempts, elapsed_s, tokens, validators}` as one JSON line.

- [ ] **Step 1: Write the benchmark script**

Create `scripts/dev/bench_local_model.py`. It must:
1. Accept `--config-dir <path>` (selects Ollama vs Lemonade config), `--task {gcd,calc}`, `--label <str>`.
2. Build a throwaway git repo + linked worktree under a temp dir (mirror the session's `demo_run_hard.py`: gcd = single-file `mathutils.py`; calc = two-file `calc/tokenizer.py` + `calc/evaluator.py` with the tests from the spec harness).
3. Write a Task Contract (role `implementer`, commands `["ruff check .", "mypy .", "pytest -q"]`, `allowed_files` scoped to the impl files, `max_attempts: 2`, `timeout_seconds: 300`).
4. Call `McpToolService(config_dir=..., roles_dir=config_dir/"roles", reports_dir=..., store=...).delegate_local_implementation(contract, worktree_path=linked)`.
5. Print one JSON line: `{"label","ok","attempts","elapsed_s","total_tokens","validators":{name:status}}` (read tokens from the reports `ollama-audit.jsonl`).

Reuse the exact target-repo/contract content from the session scratchpad `demo_run_hard.py` (do not re-derive the calc tests — copy them verbatim so results are comparable).

- [ ] **Step 2: Verify it runs against the current (Ollama) config**

Run: `export PATH="$(pwd)/.venv/Scripts:$PATH" && .venv/Scripts/python.exe scripts/dev/bench_local_model.py --config-dir config --task gcd --label ollama-gcd`
Expected: a single JSON line with `"ok": true` and 7 validators (`worktree_boundary … unit_tests`) all `passed` (baseline sanity — gcd already passes 3/3 on 14b).

- [ ] **Step 3: Lint/type the script**

Run: `export PATH="$(pwd)/.venv/Scripts:$PATH" && ruff check scripts/dev/bench_local_model.py && mypy scripts/dev/bench_local_model.py`
Expected: clean.

- [ ] **Step 4: Commit**

```bash
git add scripts/dev/bench_local_model.py
git commit -m "chore(dev): reproducible local-model benchmark (gcd/calc)"
```

---

## Task 4: E2E comparison + adoption decision (exploratory gate)

**This task is measurement + a config decision, not TDD.** Only run it if Task 0 passed and Tasks 1–3 are committed.

**Files:**
- Modify (conditionally): `config/models.yaml` (flip `local_default` to `local_lemonade` only if the gate is met)
- Modify: `task.md`, memory (record results)

- [ ] **Step 1: Run both configs on both tasks**

Create a Lemonade config dir (copy `config/` and set `local_default` = the `local_lemonade` values), then:

```bash
export PATH="$(pwd)/.venv/Scripts:$PATH"
for t in gcd calc; do
  .venv/Scripts/python.exe scripts/dev/bench_local_model.py --config-dir config          --task $t --label ollama-$t
  .venv/Scripts/python.exe scripts/dev/bench_local_model.py --config-dir <lemonade-cfg>  --task $t --label lemonade-$t
done
```
Record `ok`, `elapsed_s`, `total_tokens`, and the processor Lemonade reports (from Step 2 of Task 0) for each.

- [ ] **Step 2: Evaluate the adoption gate**

**Adopt Lemonade as `local_default` only if ALL hold:** (a) an accelerator (NPU/iGPU) is engaged, (b) local success rate on gcd+calc is **>=** the Ollama/CPU baseline, (c) it returns clean structured JSON. Speed is not a gate (lowest priority) but record it.

- [ ] **Step 3: Apply the decision**

- If gate met: set `config/models.yaml` `local_default` to the Lemonade `provider`/`model`/`base_url`/`timeout_seconds` (keep the Ollama values as a commented fallback block). Commit: `feat(config): adopt Lemonade NPU+iGPU as local_default`.
- If gate not met: leave `local_default` on `qwen2.5-coder:14b`; keep `local_lemonade` as an available entry. Commit nothing to config.

- [ ] **Step 4: Record outcome**

Update `task.md` with the benchmark table and decision. Write/refresh memory `lemonade-spike-result.md` (see [[ornith-9b-eval]], [[local-model-diff-format-bottleneck]]) with the numbers and the adopt/hold decision.

---

## Self-Review

- **Spec coverage:** §2 approach → Tasks 0–4; §3 gateway generalization → Task 1; §4 spike → Task 0; §5 integration (factory, config, doctor) → Tasks 1–2; §6 model/quant → Task 0 Step 3 + Task 4; §7 error handling → unchanged gateway (Task 1 reuses it); §8 testing → Tasks 1–3; §9 rollout gate → Task 4; §10 out-of-scope respected (no failover, no per-role routing, no best-of-N).
- **Placeholder scan:** the only intentional placeholder is `REPLACE_WITH_SPIKE_MODEL_ID` in `config/models.yaml`, resolved by Task 0 Step 3 (the model id cannot be known until the spike). `<lemonade-cfg>` is a path produced in Task 4 Step 1. No other TBDs.
- **Type consistency:** `build_structured_gateway(config, *, audit_log, client) -> OllamaGateway` used identically in Task 1 Steps 3/5; `check_lemonade(base_url, *, probe) -> CheckResult` and `run_doctor(... lemonade_base_url, lemonade_probe ...)` consistent across Task 2 Steps 1/3/5; `CheckResult(name="lemonade")` matches the test assertions.
