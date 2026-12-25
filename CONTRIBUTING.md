# Contributing to greenbluff

We welcome bug reports, false-positive reports, new language mutators, and documentation improvements!

## Engineering Standards

Every pull request must satisfy:
1. **Zero silent failures** — surface explicit statuses (`VERIFIED`, `PARTIAL`, `INCONCLUSIVE`, `UNVERIFIED`), never silent `PASS`.
2. **Strict typing & formatting** — `uv run ruff check`, `uv run ruff format --check`, and `uv run mypy src` must pass with 0 errors.
3. **Regression tests for every bug fix** — every fix must include a test that fails before the fix and passes after.
4. **0% false positives on the benchmark corpus** — `uv run python benchmarks/run_benchmark.py` must maintain 100% precision and recall.

## Local Setup

```bash
uv sync --python 3.12 --extra dev
uv run pytest -v
uv run ruff check src tests benchmarks examples
uv run mypy src
uv run python benchmarks/run_benchmark.py
```
