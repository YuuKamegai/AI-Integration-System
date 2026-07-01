# Design: Search/Replace edit format for the local implementer

**Date:** 2026-07-01
**Status:** Approved (design)
**Area:** `src/ai_team/implementation/` — local implementer output format
**Related:** task.md Slice 7; memory `local-model-diff-format-bottleneck`,
`e2e-token-offload-validated`.

## Problem

The local implementer's output format has been through two generations:

1. **Unified diff** — small local models miscount `@@` hunk headers and drop `-`
   lines, so patches were rejected as "corrupt" (see memory
   `e2e-token-offload-validated`). Partially mitigated with `git apply --recount`.
2. **Full-file replacement** (current, commit `8b0e5a8`) — the model returns each
   changed file's complete new content and the orchestrator derives the real diff
   with `git diff`. This removed line-number arithmetic, but introduced a new class
   of problems, all rooted in *"the model must reproduce the entire file"*:
   - **Large-file breakage / truncation contradiction.** `_file_context` truncates
     each file to `_MAX_FILE_CONTEXT_CHARS = 4000` (~100 lines), yet the role prompt
     demands the *complete* new file back. For any file larger than the cap the model
     never sees the tail, so full-file output is fundamentally unsafe there.
   - **Unrelated-line drift.** Re-emitting every line lets a small model silently
     alter, reorder, or drop untouched lines; only the diff-size limit guards this.
   - **Token cost.** Rewriting a 300-line file to change 3 lines wastes the
     token-offload benefit that is the whole point of local delegation.

## Goal

Adopt a **Search/Replace block** (anchor-based) output format that structurally
eliminates all three problems while avoiding the line-number fragility that killed
the unified-diff format. This is the format Aider/Cline converged on for exactly the
small-model reliability reasons this project faces.

Non-negotiable project principle preserved: **never trust the model.** Any edit that
does not locate a **unique** target is a hard, deterministic failure fed back into
the existing bounded retry loop — never a guess, never a silent partial apply.

## Approach (chosen)

Model emits, per edit, a `{path, search, replace}` block. The orchestrator locates
`search` in the file deterministically and replaces it with `replace`. No line
numbers, and the model only quotes the small region it edits (so it need not see or
reproduce the whole file).

Alternatives considered and rejected:
- **Harden full-file** (raise context cap + drift guard): smaller change but does not
  fix token cost, and the drift guard is heuristic. Rejected.
- **Hybrid** (full-file for new/small files, search/replace for edits): most
  complexity and asks the small model to choose a format — an extra failure mode.
  Rejected (YAGNI).

## Detailed design

### 1. Output schema (`implementation/diff.py`)

Replace `FileEdit{path, content}` with a flat list of edit blocks:

```
ImplementerPatch:
  summary: str
  edits: list[SearchReplaceEdit]     # renamed from `files`
  confidence: float  (0.0–1.0)

SearchReplaceEdit:
  path: str        # relative, safety-validated (reuse _validate_relative_path)
  search: str      # verbatim snippet to locate; EMPTY  == create a new file
  replace: str     # replacement text; EMPTY == pure deletion
```

Full-file output is fully retired — there is no hybrid path. Creating a new file is
the `search == ""` case where `replace` is the whole content.

### 2. Applier + tiered match (`implementation/apply.py`, new module)

For each edit, matched against the file's **current on-disk buffer** (multiple edits
to the same file apply in list order, each against the running buffer):

1. Normalize CRLF→LF on both the file text and `search` **for matching only**.
2. **Tier 1 — exact.** Count non-overlapping occurrences of `search`:
   - exactly 1 → apply;
   - more than 1 → **hard fail** (ambiguous);
   - 0 → fall through to Tier 2.
3. **Tier 2 — whitespace-normalized.** Compare per line with leading/trailing
   whitespace stripped; find the unique block of consecutive file lines whose
   stripped form equals the stripped `search`:
   - exactly 1 → apply, replacing the **original** (un-stripped) lines;
   - 0 or more than 1 → **hard fail**.
4. `search == ""` (new file): the target must **not** already exist → create it with
   `replace`; if it already exists → **hard fail** (ambiguous whole-file overwrite).
5. `search == replace` → **reject** as a no-op.
6. When writing back an **existing** file, **preserve its original newline style**
   (detect the dominant EOL) so we do not emit spurious CRLF-only diffs. A **new**
   file (empty `search`) is written with the `replace` content as-is (LF); git's
   `autocrlf` handles checkout normalization.

Every failure returns a precise reason (e.g. `"path src/app.py, block 2: no unique
match"`) that flows into the existing `prior_failure` retry feedback in
`LocalImplementer.implement`.

### 3. Policy validation (pre-apply, stays in `diff.py`)

`validate_edit_targets` adapts to the new model:
- same path-safety checks (`_validate_relative_path`);
- **duplicate paths are now allowed** (multiple blocks may target one file);
- changed-file-count, forbidden-file, and allowed-scope checks operate on the set of
  **distinct** paths.

Diff-size (`max_diff_lines`) and deleted-test guards remain **post-apply** in the
validation pipeline. We still derive the real diff with `git diff` after writing, so
those guards keep working unchanged.

### 4. Context handling (`local.py`)

Because the model now only needs to *quote small regions* verbatim (not reproduce
whole files), drop the per-file `_MAX_FILE_CONTEXT_CHARS = 4000` cap **for allowed
files** so they are shown in full — while keeping the overall `max_input_chars`
budget. This closes the truncation-vs-full-file contradiction. If the allowed files
still exceed the global budget, existing `cap_text` truncation applies at the outer
layer (unchanged behavior).

### 5. Role prompt (`config/roles/implementer.md`)

Rewrite the "Full-file format" section into "Search/Replace format" with:
- a worked example (an edit block and a new-file block);
- rules: quote enough surrounding lines that `search` is unique; empty `search` =
  new file; one block per contiguous change; do not renumber or re-diff anything.

### 6. Tests (TDD — write failing tests first)

- `tests/unit/test_apply.py` (new): exact match; whitespace-tier match; ambiguous
  (>1) fail; no-match fail; new-file create; new-file-exists fail; pure deletion;
  multi-block-same-file ordering; CRLF vs LF input; original-newline-style
  preservation; no-op reject.
- `tests/unit/test_diff.py` (adapt): target validation for the new model (duplicate
  paths allowed, scope/forbidden/count on distinct paths).
- `tests/unit/test_local_implementer.py` / MCP path (adapt): an edit applies →
  validates → succeeds; a bad `search` bounces into the retry loop and, when
  unresolved, ends in a clean non-success result with the reason recorded.

## Out of scope (YAGNI)

- Fuzzy/similarity matching beyond the whitespace tier.
- Hybrid full-file support.
- Line-number or byte-offset anchors.

## Acceptance criteria

- Implementer emits `{path, search, replace}` blocks; full-file `content` output is
  gone from the schema and role prompt.
- Applier is deterministic: unique match applies; zero or multiple matches hard-fail
  with a precise reason; new-file and deletion cases handled; original newline style
  preserved.
- A large file (> old 4000-char cap) can be edited correctly because only the edited
  region is quoted and the whole allowed file is shown as context.
- All existing guards (path safety, forbidden/allowed scope, changed-file count,
  diff size, deleted-test detection, worktree boundary) remain enforced.
- Failures feed the existing bounded retry loop; no silent or partial applies.
- `pytest`, `ruff`, and `mypy --strict` are clean.
