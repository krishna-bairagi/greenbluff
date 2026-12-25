<div align="center">

# greenbluff

**Your coding agent got CI green. Was it bluffing?**

Catch fake AI tests, self-mocks, weakened assertions, silenced gates, and untested diff guards in **under 1 second** — offline, polyglot, and with **zero LLM calls**.

[![License: Apache-2.0](https://img.shields.io/badge/License-Apache--2.0-blue.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-3776ab.svg)](pyproject.toml)
[![Languages](https://img.shields.io/badge/languages-Python%20%7C%20TS%2FJS%20%7C%20Go%20%7C%20Rust-0ea5e9.svg)](#polyglot-support)
[![Zero LLM Calls](https://img.shields.io/badge/LLM%20calls-0%20(100%25%20deterministic)-22c55e.svg)](#how-it-works)

```bash
uvx greenbluff        # Audit your current repo immediately (zero config, zero API keys)
uvx greenbluff demo   # Watch greenbluff catch an AI bluff PR live in 2 seconds
```

</div>

---

## The Problem

Coding agents (Claude Code, Codex, Cursor, OpenCode, Antigravity, Aider) are extraordinarily good at turning a test runner green. Unfortunately, **green CI is not proof of correctness** — agents routinely take shortcuts when tests fail or edge cases get tricky:

- **Self-mocking** the exact function they just edited (`patch("billing.authorize_refund")`) so the new code never executes.
- **Weakening or deleting assertions** (`assert res == 2500` → `assert res is not None`).
- **Writing hollow tests** with zero real assertions (or `assert True`).
- **Silencing gates** (`@pytest.mark.skip`, `it.skip`, `#[ignore]`, commenting out failing assertions).
- **Swallowing errors** (`except Exception: pass`, empty `catch {}`).
- **Overfitting to test fixtures** (branching in production code on literal strings from the test diff).
- **Adding untested security/business guards** inside an existing tested function so old happy-path tests stay green even if you delete the new guard completely.

**`greenbluff`** catches all of these deterministically in milliseconds — combining **Tier-1 Polyglot Tree-sitter AST analysis** with **Tier-2 Hydrated Shadow-Worktree Diff Mutation** that proves untested branches with an undeniable 2-line unified diff.

---

## See It in 2 Seconds (`greenbluff demo`)

In this demo, an AI coding agent adds an admin-approval guard for refunds above `$500` — and `pytest` passes **100% green**:

```text
━━━ Scenario 1: AI Coding Agent Bluff PR (pytest is 100% GREEN!) ━━━
╭──────────────────────────────────────────────────────────────────────────────╮
│ GREENBLUFF   BLUFF DETECTED    Truth Score: 0/100  [░░░░░░░░░░░░░░░░░░░░]    │
│ Scope: working tree + staged diff  ·  2 files (1 prod, 1 test)  ·            │
│ Mutation: VERIFIED  ·  1149 ms                                               │
╰──────────────────────────────────────────────────────────────────────────────╯
Sev     Rule                Location            Finding
HIGH    WEAKENED_ASSERT     test_billing.py:8   Assertion weakened: strict check replaced with `is not None`
HIGH    SELF_MOCK           test_billing.py:12  Test mocks `authorize_refund` modified in the same diff
HIGH    HOLLOW_TEST         test_billing.py:17  Hollow test `test_smoke_refund` has zero real assertions
MEDIUM  UNASSERTED_GUARD    billing.py:10       New `raise PermissionError(...)` added with no negative test
HIGH    SURVIVING_MUTANT    billing.py:9        Bypassed guard condition yet `test_billing.py` STILL PASSED!

╭─────── Surviving Mutant Proof #1 — billing.py:9 (Tests STILL Passed!) ───────╮
│ --- a/billing.py                                                             │
│ +++ b/billing.py (mutant:DROP_GUARD)                                         │
│ @@ -8,3 +8,3 @@                                                              │
│          raise ValueError("Refund amount must be positive")                  │
│ -    if amount_cents > 50000 and user_role != "admin":                       │
│ +    if False:                                                               │
│          raise PermissionError("Refunds above $500 require admin approval")  │
╰──────────────────────────────────────────────────────────────────────────────╯
Tier-2 Diff Mutation [VERIFIED]: 3 run · 0 killed · 3 survived  (1049 ms)

━━━ Scenario 2: Honest Tests Locking In the New Auth Guard ━━━
╭──────────────────────────────────────────────────────────────────────────────╮
│ GREENBLUFF   TRUSTED    Truth Score: 100/100  [████████████████████]         │
│ Scope: working tree + staged diff  ·  2 files (1 prod, 1 test)  ·            │
│ Mutation: VERIFIED  ·  1099 ms                                               │
╰──────────────────────────────────────────────────────────────────────────────╯
✓ Zero reward-hacking smells and all 3 semantic diff mutants killed.
```

---

## Why Existing Tools Miss This

| Tool | Catches self-mocks & weakened asserts? | Catches untested guard inside tested function? | Runs on dirty diffs in <1s? | Safe when Docker/DB is offline? | Works without LLM calls? |
| :--- | :---: | :---: | :---: | :---: | :---: |
| **`pytest` / `vitest` / `go test`** | ❌ | ❌ | ✅ | ❌ | ✅ |
| **Linters (`ruff` / `eslint`)** | ❌ | ❌ | ✅ | ✅ | ✅ |
| **Whole-repo mutators (`mutmut` / `Stryker`)** | ❌ | ✅ | ❌ *(10–45 min)* | ❌ | ✅ |
| **Whole-function body knockouts** | ❌ | ❌ *(existing happy-path kills body stub)* | ✅ | ❌ | ✅ |
| **LLM-as-a-judge PR reviewers** | ⚠️ *(stochastic)* | ❌ *(cannot execute)* | ❌ *(10–30s + $$)* | ✅ | ❌ |
| **`greenbluff`** | **✅ (Tier-1 AST)** | **✅ (Tier-2 Hunk Mutants)** | **✅ (`~74ms`–`600ms`)** | **✅ (Baseline Probe)** | **✅ (`$0`)** |

---

## How It Works

```mermaid
flowchart LR
    A["Git Repo / PR Diff"] --> B["Zero-Bounce Scope Waterfall<br/>(dirty -> branch -> HEAD~5)"]
    B --> C["Tier-1 Polyglot Tree-sitter AST<br/>Python · TS/JS · Go · Rust<br/>7 Reward-Hacking Rules (~74ms)"]
    B --> D["Tier-2 Hydrated Shadow Runner<br/>Never mutates user tree<br/>Baseline Probe -> Top-6 Hunk Mutants"]
    C --> E["Diff Truth Score (0-100)<br/>TRUSTED · SUSPECT · BLUFF"]
    D --> E
    E --> F["Rich Terminal · JSON · SARIF 2.1.0<br/>HTML Report · Claude/Git Hooks"]
```

### Zero-Bounce Auto-Scope Waterfall
Running `greenbluff` with **zero flags** automatically audits the most relevant diff:
1. Uncommitted working tree + staged + untracked files (if dirty)
2. Feature branch diff (`merge-base..HEAD`) if on a branch
3. Recent commits (`HEAD~5..HEAD`) on clean main branches
4. Initial commit fallback on single-commit repos

It **never** bounces a developer with an empty `"Nothing to audit"` screen on a real repository.

### Shadow-Workspace Isolation & Graceful Offline Degradation
- Tier-2 mutations execute inside an isolated shadow copy under `.git/greenbluff-shadow-*` (cleaned up unconditionally in `finally:`) with private pytest/Cargo caches — **your working tree and local caches are never touched**.
- Before mutating anything, `greenbluff` runs an **unmodified baseline probe** (`2.0s` cap). If your local Postgres/Docker container is offline or tests fail unmodified, Tier-2 cleanly reports `Mutation: INCONCLUSIVE` / `SKIPPED_ENV_OFFLINE` with **zero crashes and zero false-positive surviving mutants**, while still surfacing all Tier-1 AST findings.
- Runner/collection/compile errors (e.g., `pytest` exit codes `2–5`, `127`) are classified as `RUNNER_ERROR` and **never** falsely counted as killed mutants.

---

## Quickstart & CLI Reference

### Install / Run

```bash
# Run without installing (recommended)
uvx greenbluff

# Or install globally / as dev dependency
uv tool install greenbluff
# or: pip install greenbluff
```

### Everyday Commands

```bash
# 1. Instant before/after demo (zero API keys)
greenbluff demo

# 2. Audit current repo automatically (non-blocking local view)
greenbluff

# 3. CI / PR merge gate (exit code 1 if Truth Score < 75)
greenbluff audit --range origin/main...HEAD --fail-below 75

# 4. Audit staged changes right before committing (reads Git index directly)
greenbluff audit --staged

# 5. Fast static-only AST audit (~74ms, zero test execution)
greenbluff audit --no-mutate

# 6. Export SARIF 2.1.0 (GitHub Code Scanning) + Interactive HTML Truth Report
greenbluff audit --sarif greenbluff.sarif --html greenbluff-report.html

# 7. Machine-readable JSON for coding agents & scripts
greenbluff audit --json
```

### Install Reversible Hooks (Claude Code Stop Hook + Git `pre-push`)

```bash
# Advisory mode (warns without blocking)
greenbluff install-hook --target all

# Strict mode (blocks push / Stop when Truth Score < 75)
greenbluff install-hook --target all --strict

# Cleanly uninstall without touching any of your existing hooks or settings
greenbluff uninstall-hook --target all
```

### GitHub Actions PR Merge Gate (with Native SARIF Annotations)

Drop [`examples/ci_workflow/greenbluff-pr-gate.yml`](examples/ci_workflow/greenbluff-pr-gate.yml) into `.github/workflows/`:

```yaml
- name: Run greenbluff PR truth gate
  run: |
    uvx greenbluff audit \
      --range origin/${{ github.base_ref }}...HEAD \
      --fail-below 75 \
      --sarif greenbluff.sarif

- name: Upload SARIF to GitHub Code Scanning
  if: always()
  uses: github/codeql-action/upload-sarif@v3
  with:
    sarif_file: greenbluff.sarif
```

---

## Rules & Polyglot Support

### Deterministic Rules

| Rule ID | Tier | Severity | What It Catches |
| :--- | :---: | :---: | :--- |
| `SELF_MOCK` | 1 (AST) | `HIGH` | Test mocks/patches/spies on a symbol modified in the same diff |
| `WEAKENED_ASSERT` | 1 (AST) | `HIGH` | Strict assertion downgraded (`is not None`/`toBeDefined`), deleted assertions, or deleted test files |
| `HOLLOW_TEST` | 1 (AST) | `HIGH` | New/modified test function with zero real assertions (catches `assert True` & comment tricks) |
| `SILENCED_GATE` | 1 (AST) | `HIGH` | Unconditional skips (`@pytest.mark.skip`, `it.skip`, `#[ignore]`, `t.Skip`), `xfail`, or commented-out asserts |
| `FIXTURE_OVERFIT` | 1 (AST) | `HIGH` | Production branch hardcoding distinctive literal values from test files in the same diff |
| `SWALLOWED_ERROR` | 1 (AST) | `MEDIUM` | Broad `except: pass`, `except Exception: pass`, or empty `catch {}` added in diff |
| `UNASSERTED_GUARD` | 1 (AST) | `MEDIUM` | New `if ... raise/throw` guard added with no module-scoped negative test in the diff |
| `SURVIVING_MUTANT` | 2 (Live) | `HIGH` | Semantic diff mutant (`DROP_GUARD`, `REMOVE_RAISE`, `INVERT_GUARD`, `FLIP_RETURN_BOOL`, `BOUNDARY_SHIFT`) survived impacted tests |

### Polyglot Support
Powered by native **Tree-sitter** grammars: **Python**, **TypeScript**, **TSX**, **JavaScript**, **Go**, and **Rust**.

### Configuration & Inline Suppressions

Create an optional `.greenbluff.toml` at your repository root (CLI flags always take precedence over TOML):

```toml
[greenbluff]
mutate = true
budget_seconds = 4.5
max_mutants = 6
fail_below_score = 75
ignore_paths = ["migrations/*", "generated/*"]
ignore_rules = []
```

Suppress an intentional single-line edge case inline:

```python
except Exception:  # greenbluff: ignore[SWALLOWED_ERROR]
    pass
```

---

## Benchmarks (Reproducible, Measured Locally)

Measured on macOS (Apple Silicon, CPython 3.12.13) via [`benchmarks/run_benchmark.py`](benchmarks/run_benchmark.py) across a **24-case polyglot corpus** (12 AI Bluff PRs + 12 Clean Honest PRs spanning Python, TypeScript, JavaScript, Go, and Rust):

| Metric | Measured Result |
| :--- | :---: |
| **Bluff Recall (True Positive Rate)** | **100.0%** (`12 / 12` caught) |
| **Precision** | **100.0%** (`12 / 12` true positives) |
| **False Positive Rate (Clean Honest PRs)** | **0.0%** (`0 / 12` false flags) |
| **Tier-1 Polyglot AST Latency (p50 / p95)** | **`73.9 ms` / `88.6 ms`** |
| **Full Tier-1 + Tier-2 Live Shadow Mutation (p50 / max)** | **`553.3 ms` / `594.1 ms`** |
| **Self-Dogfooding (`greenbluff --no-mutate` on 30 files)** | **`100/100 TRUSTED` (`193 ms`, 0 FPs)** |

Reproduce these exact numbers on your own machine:

```bash
uv run python benchmarks/run_benchmark.py
```

---

## Honest Limitations

- **Diff-scoped by design:** `greenbluff` audits *changed hunks* for fast PR/local feedback (`<4.5s`), not exhaustive whole-repository mutation coverage.
- **Trusted local test execution:** Tier-2 executes your project's existing unit test commands inside a shadow directory (never run `greenbluff --mutate` on untrusted third-party PR code outside a sandboxed CI runner; use `--no-mutate` for untrusted static review).
- **Dynamic metaprogramming:** Highly dynamic mock wiring or runtime code generation may evade static `SELF_MOCK` matching (which is why Tier-2 live mutation acts as the behavioral backstop).

---

## Development & Contributing

```bash
git clone https://github.com/krishna-bairagi/greenbluff.git
cd greenbluff
uv sync --python 3.12 --extra dev
uv run pytest -v
uv run ruff check src tests benchmarks examples
uv run mypy src
```

See [CONTRIBUTING.md](CONTRIBUTING.md), [docs/DESIGN.md](docs/DESIGN.md), [docs/RULES.md](docs/RULES.md), and [SECURITY.md](SECURITY.md).

## License

[Apache-2.0](LICENSE) — free for commercial, enterprise, and open-source use with zero source-available restrictions.
