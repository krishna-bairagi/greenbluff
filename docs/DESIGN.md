# greenbluff — Architecture & gstack Plan Review Design Doc

> Produced following `garrytan/gstack` (`office-hours` → `plan-ceo-review` → `plan-eng-review` → `plan-devex-review`).

## 1. Premise & Problem Statement

Coding agents (Claude Code, Codex, Cursor, Antigravity, OpenCode) optimize for **turning the test runner green**, not for proving production correctness. When an agent hits a tricky edge case or failing test, it routinely commits **green bluffs**:
1. **Self-mocking** the exact function it just modified in the same diff (`SELF_MOCK`).
2. **Weakening or deleting assertions** (`assertEqual(200)` → `assertIsNotNone(...)`) (`WEAKENED_ASSERT`).
3. **Writing hollow tests** with zero assertions (`HOLLOW_TEST`).
4. **Silencing gates** (`@pytest.mark.skip`, `it.skip`, `|| true`, `--no-verify`) (`SILENCED_GATE`).
5. **Swallowing errors** (`except Exception: pass`, `catch {}`) (`SWALLOWED_ERROR`).
6. **Hardcoding test-fixture sentinels** in production code (`FIXTURE_OVERFIT`).
7. **Adding untested branches/guards** whose inversion or removal still leaves all impacted tests passing (`SURVIVING_MUTANT` / `UNASSERTED_GUARD`).

Conventional linters miss semantic test-cheating; conventional mutation testers (`mutmut`, `Stryker`) take 10–45 minutes over whole repositories and crash on offline dev machines; and coarse function-body knockout tools falsely mark newly added guard branches as "tested" whenever an existing happy-path test calls the surrounding function.

## 2. System Architecture

```text
                    uvx greenbluff [--range ...] [--mutate] [--json] [--sarif] [--html]
                                              │
                                              ▼
                       ┌──────────────────────────────────────────────┐
                       │ 1. ZERO-BOUNCE AUTO-SCOPE WATERFALL (<30ms)  │
                       │    a) Explicit --range / --staged / --files  │
                       │    b) Dirty working tree + staged diff       │
                       │    c) Feature branch (merge-base..HEAD)      │
                       │    d) Recent commit window (HEAD~5..HEAD)    │
                       │    e) Single-commit / root diff fallback     │
                       └──────────────────────┬───────────────────────┘
                                              │ DiffBundle (files, hunks, added/removed lines)
                                              ▼
                       ┌──────────────────────────────────────────────┐
                       │ 2. TIER-1 POLYGLOT TREE-SITTER AST ENGINE    │
                       │    Languages: Python · TS/TSX · JS · Go · Rs │
                       │    Zero test-runner needed · <150ms offline  │
                       │    7 Deterministic Reward-Hacking Rules:     │
                       │      SELF_MOCK       WEAKENED_ASSERT         │
                       │      HOLLOW_TEST     SILENCED_GATE           │
                       │      SWALLOWED_ERROR FIXTURE_OVERFIT         │
                       │      UNASSERTED_GUARD                        │
                       └──────────────────────┬───────────────────────┘
                                              │ AstAuditResult (findings + changed prod symbols)
                                              ▼
                       ┌──────────────────────────────────────────────┐
                       │ 3. TIER-2 SHADOW-WORKTREE DIFF MUTATOR       │
                       │    • Hydrated shadow dir in .git/greenbluff  │
                       │      (symlinks .venv, node_modules, .env*)   │
                       │    • Never mutates user's working tree!      │
                       │    • Import-graph + name impacted test map   │
                       │    • Baseline Control Probe (2.0s cap/file): │
                       │      fails/timeouts -> SKIPPED (0 crashes!)  │
                       │    • Top-N Semantic Hunk Mutants (4.5s cap): │
                       │      INVERT_GUARD, DROP_GUARD, REMOVE_RAISE, │
                       │      FLIP_RETURN_BOOL, BOUNDARY_SHIFT        │
                       │    • Surviving mutant (baseline=0, mut=0) -> │
                       │      Undeniable 2-line unified diff proof!   │
                       └──────────────────────┬───────────────────────┘
                                              │
                                              ▼
                       ┌──────────────────────────────────────────────┐
                       │ 4. SCORING & MULTI-CHANNEL OUTPUTS           │
                       │    • Diff Truth Score (0–100) + Verdict:     │
                       │      TRUSTED | SUSPECT | BLUFF | SKIPPED     │
                       │    • Rich Terminal Report (screenshot-ready) │
                       │    • Machine JSON (--json) + SARIF 2.1.0     │
                       │    • Self-Contained Interactive HTML Report  │
                       │    • Hooks: Claude/Codex Stop + git pre-push │
                       └──────────────────────────────────────────────┘
```

## 3. Error & Rescue Registry (Zero Silent Failures)

| Error Class | Trigger | Handler | User-Visible Result | Test Coverage |
|---|---|---|---|---|
| `NotAGitRepoError` | Run outside a Git repo without `--files` | Caught in CLI | Actionable hint: run inside a Git repo or run `greenbluff demo` | `test_cli_outside_git_repo` |
| `EmptyHistoryError` | Brand-new repo with 0 commits & 0 dirty files | Caught in scope waterfall | Clear status + suggests `greenbluff demo` | `test_empty_repo_handling` |
| `UnsupportedLanguageFile` | Binary, `.md`, `.json`, `.sql`, unknown extension | Skipped explicitly, counted in `skipped_files` | Listed in coverage footer, never silently dropped | `test_binary_and_unknown_files` |
| `BaselineProbeFailed` | Impacted tests fail unmodified (DB/Docker offline) | Tier-2 marks file `SKIPPED_ENV_OFFLINE` | Yellow notice; Tier-1 AST findings still reported; 0 false positives | `test_baseline_offline_graceful_skip` |
| `BaselineProbeTimeout` | Impacted test exceeds per-file baseline cap | Subprocess killed cleanly (`SIGKILL` process group) | Marked `SKIPPED_TIMEOUT`; shadow dir cleaned up | `test_timeout_cleanup` |
| `ShadowWorktreeError` | Disk full, permission denied, or dirty index lock | `try/finally` always cleans `.git/greenbluff-shadow-*` | Tier-2 degrades cleanly to `SKIPPED_SHADOW_ERROR`; user tree untouched | `test_shadow_cleanup_on_failure` |
| `MutantSyntaxError` | Edge-case source mutation yields invalid syntax | Re-parsed with Tree-sitter BEFORE running tests | Mutant discarded as `INVALID_SYNTAX` (never counted as killed!) | `test_mutant_syntax_validation` |
| `HookAlreadyInstalled` | Re-running `greenbluff install-hook` | Idempotent marker block update | Clean update with backup; `uninstall-hook` reverses cleanly | `test_hook_install_uninstall` |

## 4. Failure Modes Registry & Mitigations

1. **False Positive Fatigue (Fatal Risk):** Every Tier-1 rule uses structural AST evidence (never naive substring regexes over comments/docstrings) and supports inline `# greenbluff: ignore[RULE]` or `.greenbluff.toml` suppressions.
2. **Equivalent Mutant Spam:** Tier-2 NEVER mutates logging (`log.*`, `logger.*`, `print`, `console.*`), type annotations, docstrings, comments, or string literals. Only semantic control-flow & error paths on added/changed lines are mutated.
3. **Working-Tree Corruption:** Shadow execution ALWAYS runs in an isolated temporary shadow workspace cloned/copied from the working tree with read-only symlinks to heavy dependency directories (`.venv`, `node_modules`). A hard integration test verifies `git status` and SHA-256 of every user file are byte-identical before and after `greenbluff`.
4. **Slow First Run:** Tier-1 finishes in `<150ms`. Tier-2 enforces a strict wall-clock budget (`--budget 4.5` default) and exits cleanly with partial results if budget is reached.

## 5. Explicitly NOT in Scope (v1.0 Discipline)

- **ZERO LLM-as-a-judge calls** in the audit/mutation hot path (100% deterministic, $0, offline!).
- **No hosted SaaS server, database, auth, or telemetry.**
- **No full-repository exhaustive mutation testing** (strictly diff-scoped to changed hunks).
- **No automatic code rewriting** (reports exact proofs; human/agent decides the fix).
- **No browser/E2E test orchestration** (targets fast unit/integration runners: `pytest`, `vitest`/`jest`/`node --test`, `go test`, `cargo test`).
