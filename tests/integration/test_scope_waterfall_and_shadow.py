"""Integration tests for zero-bounce scope waterfall, shadow safety, offline resilience & JS/TS."""

from __future__ import annotations

import hashlib
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from greenbluff.core.models import AuditConfig, MutantOutcome, RuleId, ScopeKind, Verdict
from greenbluff.engine import audit_repository
from greenbluff.gitops.scope import EmptyHistoryError, NotAGitRepoError, resolve_diff_scope


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=str(repo), check=True, capture_output=True, text=True)


def _init_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "test@greenbluff.dev")
    _git(repo, "config", "user.name", "Test")
    return repo


def _snapshot_hashes(repo: Path) -> dict[str, str]:
    hashes: dict[str, str] = {}
    for p in sorted(repo.rglob("*")):
        if p.is_file() and ".git" not in p.parts:
            hashes[str(p.relative_to(repo))] = hashlib.sha256(p.read_bytes()).hexdigest()
    return hashes


def test_scope_waterfall_never_bounces_on_clean_repo(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    (repo / "math_ops.py").write_text("def add(a: int, b: int) -> int:\n    return a + b\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "initial")

    # Single-commit clean repo falls back to INITIAL_COMMIT
    b1 = resolve_diff_scope(repo)
    assert b1.scope_kind == ScopeKind.INITIAL_COMMIT
    assert len(b1.files) == 1

    # Second commit clean repo falls back to RECENT_COMMITS
    (repo / "math_ops.py").write_text(
        "def add(a: int, b: int) -> int:\n    if a < 0:\n        raise ValueError('neg')\n    return a + b\n"
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "add guard")
    b2 = resolve_diff_scope(repo)
    assert b2.scope_kind == ScopeKind.RECENT_COMMITS
    assert b2.files[0].path == "math_ops.py"

    # Feature branch falls back to FEATURE_BRANCH
    _git(repo, "checkout", "-b", "feat/div")
    (repo / "div_ops.py").write_text("def div(a: int, b: int) -> float:\n    return a / b\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "add div")
    b3 = resolve_diff_scope(repo)
    assert b3.scope_kind == ScopeKind.FEATURE_BRANCH
    assert b3.files[0].path == "div_ops.py"


def test_errors_on_empty_or_non_git_dir(tmp_path: Path) -> None:
    with pytest.raises(NotAGitRepoError):
        audit_repository(tmp_path)

    empty_repo = _init_repo(tmp_path)
    with pytest.raises(EmptyHistoryError):
        resolve_diff_scope(empty_repo)


def test_shadow_runner_never_modifies_working_tree_and_cleans_up(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    (repo / "calc.py").write_text("def price(x: int) -> int:\n    return x\n")
    (repo / "test_calc.py").write_text(
        "from calc import price\ndef test_price():\n    assert price(10) == 10\n"
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "init")

    # Dirty change adding an untested guard
    (repo / "calc.py").write_text(
        "def price(x: int) -> int:\n    if x < 0:\n        raise ValueError('bad')\n    return x\n"
    )
    before_hashes = _snapshot_hashes(repo)
    pytest_cmd = f"{shlex.quote(sys.executable)} -m pytest -x -q --no-header --tb=no"
    report = audit_repository(
        repo,
        config=AuditConfig(mutate=True, budget_seconds=4.5, test_command=pytest_cmd),
    )
    after_hashes = _snapshot_hashes(repo)

    # Hard Invariant: user files are 100% byte-identical and zero shadow dirs remain!
    assert before_hashes == after_hashes
    leftovers = list((repo / ".git").glob("greenbluff-shadow-*"))
    assert leftovers == []
    assert report.mutation.survived >= 1
    assert any(f.rule_id == RuleId.SURVIVING_MUTANT for f in report.findings)
    assert report.verdict == Verdict.BLUFF


def test_baseline_offline_degrades_gracefully_with_zero_false_positives(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    (repo / "service.py").write_text("def run(x: int) -> int:\n    return x\n")
    (repo / "test_service.py").write_text(
        "from service import run\n"
        "def test_needs_db():\n"
        "    raise ConnectionError('Postgres container offline')\n"
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "init")

    (repo / "service.py").write_text(
        "def run(x: int) -> int:\n    if x == 0:\n        raise ValueError('zero')\n    return x\n"
    )
    pytest_cmd = f"{shlex.quote(sys.executable)} -m pytest -x -q --no-header --tb=no"
    report = audit_repository(
        repo,
        config=AuditConfig(mutate=True, budget_seconds=4.0, test_command=pytest_cmd),
    )
    assert report.mutation.survived == 0
    assert report.mutation.skipped_offline >= 1
    assert all(r.outcome == MutantOutcome.SKIPPED_ENV_OFFLINE for r in report.mutation.results)
    assert list((repo / ".git").glob("greenbluff-shadow-*")) == []


def test_timeout_kills_hanging_test_cleanly(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    (repo / "slow.py").write_text("def val(x: int) -> int:\n    return x\n")
    (repo / "test_slow.py").write_text(
        "import time\nfrom slow import val\n"
        "def test_hangs():\n"
        "    time.sleep(5)\n"
        "    assert val(1) == 1\n"
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "init")

    (repo / "slow.py").write_text(
        "def val(x: int) -> int:\n    if x < 0:\n        raise ValueError('neg')\n    return x\n"
    )
    pytest_cmd = f"{shlex.quote(sys.executable)} -m pytest -x -q --no-header --tb=no"
    report = audit_repository(
        repo,
        config=AuditConfig(
            mutate=True,
            baseline_timeout_seconds=0.5,
            budget_seconds=2.0,
            test_command=pytest_cmd,
        ),
    )
    assert report.mutation.probes[0].passed is False
    assert report.mutation.probes[0].reason == "timeout"
    assert report.mutation.survived == 0
    assert list((repo / ".git").glob("greenbluff-shadow-*")) == []


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_javascript_live_shadow_mutation_with_node_test(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    (repo / "discount.mjs").write_text(
        "export function applyDiscount(price, isVip) {\n  return price;\n}\n"
    )
    (repo / "discount.test.mjs").write_text(
        "import test from 'node:test';\n"
        "import assert from 'node:assert/strict';\n"
        "import { applyDiscount } from './discount.mjs';\n"
        "test('normal price', () => { assert.equal(applyDiscount(100, false), 100); });\n"
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "init js")

    # Add untested VIP guard
    (repo / "discount.mjs").write_text(
        "export function applyDiscount(price, isVip) {\n"
        "  if (price > 500 && !isVip) {\n"
        "    throw new Error('VIP required');\n"
        "  }\n"
        "  return price;\n"
        "}\n"
    )
    report = audit_repository(
        repo,
        config=AuditConfig(mutate=True, budget_seconds=4.5, test_command="node --test"),
    )
    assert report.mutation.survived >= 1
    assert report.verdict == Verdict.BLUFF
