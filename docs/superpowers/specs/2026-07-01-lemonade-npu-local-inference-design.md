# Design: Lemonade-backed local inference (Ryzen AI NPU + iGPU)

- **Date:** 2026-07-01
- **Status:** Approved (brainstorming); pending implementation plan
- **Author:** AI coding team session
- **Related:** `ai_coding_team_implementation_plan.md` (Slice 1 Gateway, Slice 12
  Metrics), memory `ornith-9b-eval`, `local-model-diff-format-bottleneck`

## 1. Problem & goal

The system's purpose is to drive **local LLMs as subagents** so cloud tokens are
spent only on high-value reasoning and escalation. Today local inference runs on
**Ollama at 100% CPU** — the machine's accelerators are idle.

Hardware (verified this session):
- CPU: **AMD Ryzen AI 7 350** (Zen 5), Krackan Point APU
- iGPU: **Radeon 860M** (RDNA 3.5, ~gfx1150), VRAM shared with system RAM
- NPU: **XDNA2** ("NPU Compute Accelerator Device")
- RAM: 32 GB LPDDR5 (shared)
- `ollama ps` confirms current inference is `100% CPU`; Ollama's ROCm path does
  not support this integrated GPU.

**Goal:** use the NPU + iGPU for local inference to raise the local success rate,
which directly reduces cloud-token spend.

**Priority order (given):** token-consumption reduction **>** coding accuracy
**>** coding speed.

Key consequence of that ordering: **local compute is free ($0) and slow speed is
acceptable**, so we may trade speed for accuracy. Local failures that escalate to
cloud are the real cost; maximizing per-attempt local correctness is the top
lever.

## 2. Approach (chosen: A — Lemonade + verification spike)

Use **AMD Lemonade Server**, an open-source, OpenAI-compatible local inference
server co-developed by AMD that, on Ryzen AI 300-series parts, splits work across
the NPU (prompt processing / TTFT) and iGPU (token generation). Because it speaks
the OpenAI `/v1/chat/completions` API on `localhost:13305`, the orchestrator's
existing gateway connects with only a `base_url`/`model` change.

Rejected alternatives:
- **B — Vulkan iGPU only (stay on Ollama):** lower effort/risk but no NPU, and
  memory-bandwidth-limited (~1.5–2× over CPU). Kept as the fallback if the spike
  fails.
- **C — Per-role runtime split (Lemonade for implementer, Ollama for read-only):**
  effective but two runtimes to maintain; deferred (YAGNI) until a single-runtime
  result is measured.

### Chip-specific risk

This exact part (gfx1150 iGPU + XDNA2 NPU, Krackan) is **not on Lemonade's
documented support table** (which lists gfx1151 Strix Halo, RDNA4, RDNA3).
Therefore adoption is **gated behind a verification spike** — we prove the
hardware is actually engaged before integrating.

## 3. Component boundaries

No new orchestrator module. The model is already isolated behind
`OllamaGateway` (a `StructuredGateway`) configured by `ModelConfig`
(provider, model, base_url, timeout, max_context). Lemonade is treated as just
another OpenAI-compatible endpoint.

- **Gateway generalization:** add `provider: openai_compatible` (alias
  `lemonade`) reusing the existing OpenAI-compatible client; keep `ollama`
  working unchanged. Selection is by `base_url` + `model` from config.
- **Lemonade Server:** external process exposing `localhost:13305/v1`, started
  outside the orchestrator (like Ollama today).
- **Config:** `config/models.yaml` gains a Lemonade entry; `local_default` (or
  the implementer route) points at it. The Ollama entry is **retained as a
  documented fallback** (never deleted). Model names remain config-only.

## 4. Verification spike (gate before integration)

1. Install Lemonade on Windows 11.
2. Confirm hardware detection reports **NPU and/or iGPU** (not CPU-only).
3. Serve a coding model in the best backend available for this chip:
   - NPU path: `flm` (FastFlowLM) or `ryzenai-llm` / `onnx`
   - iGPU path: `llamacpp` GGUF + Vulkan
4. Send a structured-JSON prompt to `/v1/chat/completions`; confirm **clean JSON**
   (same smoke test used for Ornith).
5. Record **which processor is actually used** and **tokens/sec** vs the CPU
   baseline.

**Pass criteria (all required to proceed):**
- an accelerator (NPU or iGPU) is actually engaged, **and**
- a coding model returns clean structured JSON, **and**
- throughput is not slower than the current CPU baseline.

**On failure:** fall back to approach B (Vulkan iGPU) or stay on Ollama/CPU, and
record the negative result in memory + `task.md`.

## 5. Integration (only if spike passes)

1. Generalize `ModelConfig`/gateway for `provider: openai_compatible` (alias
   `lemonade`); `ollama` remains valid.
2. Add a Lemonade model entry to `config/models.yaml`; point `local_default`
   (or implementer route) at it; keep Ollama entry as fallback.
3. `ai-team doctor` gains a Lemonade health check (`GET /v1/models`); clear error
   if unreachable. **No automatic runtime failover** (YAGNI) — the active
   endpoint is chosen in config.

## 6. Model & quantization strategy (serves accuracy, priority #2)

Because speed is the lowest priority, prefer **higher-precision quantization
(Q6_K / Q8_0)** of the best coder model this hardware can run, to maximize
per-attempt correctness and cut escalations. Final model + quant chosen by
measurement (Section 8). Model names stay in config only.

## 7. Error handling

- The gateway's existing failure classification
  (connection/timeout/model_not_found/invalid_json/schema_violation/…) and the
  "never treat self-reported 'done' as success" principle are unchanged. A downed
  Lemonade endpoint surfaces as a connection failure into the existing
  retry/escalation path.
- Reasoning-model `<think>` leakage: the gateway's JSON-repair (code-fence +
  brace-span extraction) is the safety net; verified per model during the spike.

## 8. Testing

- **Unit:** gateway generalization tested with `httpx.MockTransport`
  (provider/base_url routing, no live model); `doctor` Lemonade check tested with
  a mock. Existing 219 tests remain green.
- **E2E (acceptance evidence):** reuse the existing `gcd` and `hard-calc`
  harnesses pointed at the Lemonade config; compare **local success rate,
  tokens/sec, and processor used** against Ollama/CPU.

## 9. Rollout / decision gates

`spike` → (pass) `integrate behind config` → `E2E comparison` → **adopt as
`local_default` only if local success rate ≥ current baseline AND an accelerator
is engaged.** Record Slice 12 metrics (local success rate, cloud tokens). The
Ollama config is retained as fallback throughout.

## 10. Out of scope (YAGNI)

- Automatic runtime failover between Lemonade and Ollama.
- Per-role multi-runtime routing (approach C).
- NPU kernel/model conversion work beyond what Lemonade ships.
- Best-of-N sampling and other algorithmic accuracy levers (separate track).
