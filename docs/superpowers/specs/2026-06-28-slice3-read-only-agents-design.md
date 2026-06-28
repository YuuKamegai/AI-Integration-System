# Slice 3 — Read-only Agents — Design

**Date:** 2026-06-28
**Status:** Approved (design)
**Plan reference:** `ai_coding_team_implementation_plan.md` §11
**Tracker:** `task.md` → Slice 3

## 1. Goal & scope

Introduce the first local-LLM agents that **never modify files**, to safely prove
practical value before any implementation slice. MVP is three read-only functions:

- `repository_scout` — repo structure summary, related-file candidates, symbol
  candidates, first-pass dependency analysis.
- `summarize_test_failure` (log-analyst) — test-log summary, error classification,
  root-cause candidates, next investigation steps.
- `review_diff` (reviewer) — first-pass diff review: contract-violation candidates,
  unnecessary changes, security concerns.

Scope per user decision (option 2): full agent layer + role prompts + structured
schemas + eval-data recording + `task run-readonly` CLI wiring. Code and mock-based
tests land now; real-model end-to-end verification happens at the post-Slice-3
checkpoint after `ollama pull qwen2.5-coder:7b`.

### Non-negotiable principles applied (CLAUDE.md §2)

- Never trust an LLM self-report → every agent output is post-verified for
  hallucinated file paths; a result is flagged `trustworthy=False` rather than
  accepted blindly.
- File lists come from git/filesystem, **not** from the LLM.
- Agents are strictly read-only: no file writes outside `.ai-team/reports/` eval logs.
- Secrets never enter LLM context or logs (`.env*` excluded from collection).

## 2. Architecture (approach A — common ABC + fixed pipeline)

```
ReadOnlyAgent.run(ctx):
  gather(ctx)            # deterministic input collection -> (user_prompt_body, known_files)
  -> cap input           # truncate to max_input_chars
  -> load role .md       # system prompt, version-controlled
  -> gateway.complete_structured(system, user, schema)
  -> verify(result)      # file-existence check -> hallucinated_files
  -> record eval         # append run to .ai-team/reports/eval/<role>/<hash>.jsonl
  -> ReadOnlyOutcome[T]
```

Subclasses define only: `schema`, `gather()`, and `file_fields(result)` (which output
fields hold paths to verify). The base class owns post-verification and eval
recording so they cannot be skipped.

### Module layout

```
src/ai_team/agents/
  base.py        # ReadOnlyAgent(ABC), ReadOnlyOutcome[T], StructuredGateway Protocol
  schemas.py     # RepoScoutResult, TestFailureSummary, DiffReviewResult, ErrorCategory
  read_only.py   # RepositoryScout, LogAnalyst, Reviewer + build_agent() factory
  file_lister.py # deterministic file enumeration (fs walk; optional git ls-files)
  roles.py       # role-prompt .md loader
  eval.py        # eval recording + read_eval_runs()
config/roles/{repository-scout,log-analyst,reviewer}.md  # filled-in prompts
config/agents.yaml                                       # read-only agent settings (new)
src/ai_team/cli.py                                       # `task run-readonly`
```

## 3. Core types (base.py)

```python
class StructuredGateway(Protocol):
    def complete_structured(self, *, system_prompt: str, user_prompt: str,
                            schema_model: type[T]) -> GatewayResponse[T]: ...

@dataclass(frozen=True)
class ReadOnlyOutcome(Generic[T]):
    result: T
    hallucinated_files: list[str]   # paths not in known set / not on disk
    trustworthy: bool               # True iff hallucinated_files == []
    input_hash: str
    model: str
    attempts: int
    response_time_ms: float
    usage: TokenUsage
```

`OllamaGateway` already satisfies `StructuredGateway`, so tests inject a `FakeGateway`.

## 4. Schemas (schemas.py — all `extra="forbid"`, `confidence` 0.0–1.0)

- **RepoScoutResult**: `summary, candidate_files[], symbols[], dependencies[],
  unresolved_questions[], confidence`
- **TestFailureSummary**: `summary, failing_tests[], error_category, root_cause_candidates[],
  next_investigation[], confidence` where `error_category` is `ErrorCategory` enum:
  `assertion | import | syntax | timeout | fixture | dependency | runtime | unknown`.
- **DiffReviewResult**: `summary, contract_violations[], unnecessary_changes[],
  security_concerns[], referenced_files[], confidence`

## 5. Per-agent deterministic collection + verification

| Agent | gather (deterministic) | known set | verified field(s) |
|---|---|---|---|
| RepositoryScout | fs walk of `repo_root` (optional `git ls-files`) → path list + objective. LLM never generates the file list. | enumerated real paths | `candidate_files` |
| LogAnalyst | truncate log to head+tail under cap (truncation made explicit). Full log never echoed back; only `summary` returned. | paths regex-extracted from log | `failing_tests` |
| Reviewer | parse changed-file set from unified-diff `+++/---` headers; cap diff under limit. | diff changed-file set | `referenced_files` |

`verify`: for each declared file field, any path absent from the known set (and, when
`repo_root` is supplied, absent on disk) is collected into `hallucinated_files`;
`trustworthy = not hallucinated_files`. Satisfies acceptance criteria "candidates
exist" and "detect nonexistent files in output".

Large inputs are chunked via a shared `chunk_text(text, chunk_chars)` helper; oversized
files are skipped/truncated by `max_file_bytes` / `max_input_chars`.

## 6. Eval data / result-variance recording (eval.py)

- Path: `.ai-team/reports/eval/<role>/<input_hash>.jsonl`, one JSON line appended per run:
  `{ts, input_hash, model, confidence, result, hallucinated_files, response_time_ms, usage}`.
- `input_hash = sha256(role + system_prompt + user_prompt_body)`.
- Same input run twice → two lines under the same hash → result variance computable.
- `read_eval_runs(reports_dir, role, input_hash) -> list[dict]` reads them back.

## 7. Config (config/agents.yaml — optional; code defaults if absent)

```yaml
read_only:
  max_input_chars: 24000
  max_file_bytes: 200000
  chunk_chars: 8000
  file_lister: auto            # auto | git | fs
  exclude_dirs: [.git, .worktrees, node_modules, __pycache__, .venv, dist, build]
  exclude_extensions: [.png, .jpg, .jpeg, .gif, .pdf, .zip, .gz, .exe, .bin, .so, .dll]
```

`AppConfig` gains an optional `agents: dict = {}` field; `load_config` loads
`agents.yaml` when present. `.env*` and excluded extensions/dirs are never collected.

## 8. Role prompts

The three placeholder `.md` files are filled with concrete Objective / Inputs /
Output (schema fields described) / Constraints (do not invent paths; only reference
supplied files; never request secrets/`.env`; return summaries not full logs).
`roles.load_role_prompt(role, roles_dir)` reads `config/roles/<role>.md`.

## 9. CLI

`ai-team task run-readonly <contract.yaml> [--log FILE] [--diff FILE]`:
resolves `contract.role` → agent via `build_agent(role, config, gateway)`, builds the
gateway from `models.yaml` routing, runs, prints `summary` / `hallucinated_files` /
`trustworthy`, and records eval. `build_agent()` is the unit-tested seam; the CLI stays
thin and accepts an injectable gateway for tests (`CliRunner` + `FakeGateway`).

## 10. Testing (TDD; no real model — FakeGateway + fs fixtures)

1. Scout: candidate_files all exist for a fixture tree; `hallucinated_files == []`.
2. Scout hallucination: gateway returns a non-existent candidate → detected,
   `trustworthy is False`.
3. Read-only guarantee: fixture-tree digest unchanged after every agent run.
4. LogAnalyst: returns only a summary (full log text not echoed); `failing_tests` verified.
5. Reviewer: `referenced_files ⊆ diff changed set`; an injected non-diff file is flagged.
6. Eval: same input run twice → two records under one `input_hash`.
7. Input cap: oversized input truncated to `max_input_chars` before the gateway call.
8. Role prompts: each `.md` loads non-empty and contains no `TODO`/placeholder marker.
9. `file_lister`: excludes hidden/binary/excluded dirs; deterministic ordering.

## 11. Acceptance criteria (from plan §11)

- Agents do not write files. ✓ (read-only test #3)
- Candidate files exist. ✓ (#1, verify)
- Nonexistent files in output are detectable. ✓ (#2, `hallucinated_files`)
- Return summaries, not full logs. ✓ (#4, schema + truncation)
- Record result variance for the same input. ✓ (#6, eval jsonl)

## 12. Out of scope (YAGNI)

- documentation-writer agent (not in MVP three).
- Worktree/command-runner/validation pipeline (Slices 4–6).
- Variance *analysis/summarisation* beyond recording raw runs.
- Real-model E2E (deferred to post-Slice-3 checkpoint after model pull).
