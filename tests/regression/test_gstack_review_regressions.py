"""Regression suite covering every P0/P1/P2 finding from gstack /review & /test-audit."""

from __future__ import annotations

import json
import shlex
import subprocess
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from greenbluff.ast_rules.engine import run_ast_audit
from greenbluff.cli import app
from greenbluff.core.models import (
    AuditConfig,
    DiffBundle,
    DiffHunk,
    FileDiff,
    Language,
    MutantKind,
    MutantOutcome,
    MutationStatus,
    RuleId,
    ScopeKind,
    Verdict,
)
from greenbluff.engine import audit_repository
from greenbluff.gitops.scope import parse_unified_diff, resolve_diff_scope
from greenbluff.hooks.installer import (
    install_claude_stop_hook,
    install_git_pre_push_hook,
    uninstall_claude_stop_hook,
)
from greenbluff.mutator.generator import generate_mutants_for_file
from greenbluff.runner.shadow import _classify_exit_code

runner = CliRunner()


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=str(repo), check=True, capture_output=True, text=True)


def _init_repo(tmp_path: Path, name: str = "repo") -> Path:
    repo = tmp_path / name
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "reg@greenbluff.dev")
    _git(repo, "config", "user.name", "Reg")
    return repo


# --- P0-01: --staged MUST read Git index (`git show :path`), NOT worktree or empty ---
def test_p0_staged_reads_index_not_worktree(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    (repo / "test_sample.py").write_text("def test_a():\n    assert 1 == 1\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "init")

    # Stage a hollow test in the index, then fix it ONLY in the working tree!
    (repo / "test_sample.py").write_text("def test_a():\n    pass\n")
    _git(repo, "add", "test_sample.py")
    (repo / "test_sample.py").write_text("def test_a():\n    assert 2 == 2\n")

    report = audit_repository(repo, config=AuditConfig(mutate=False), staged_only=True)
    assert any(f.rule_id == RuleId.HOLLOW_TEST for f in report.findings)
    assert report.truth_score < 85


def test_p0_staged_initial_commit_reads_index(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    (repo / "test_first.py").write_text("def test_empty():\n    assert True\n")
    _git(repo, "add", "test_first.py")

    bundle = resolve_diff_scope(repo, staged_only=True)
    assert len(bundle.files) == 1
    assert "assert True" in bundle.files[0].after_content
    report = audit_repository(repo, config=AuditConfig(mutate=False), staged_only=True)
    assert any(f.rule_id == RuleId.HOLLOW_TEST for f in report.findings)


# --- P0-02: Shadow execution preserves existing .pytest_cache unmodified ---
def test_p0_shadow_preserves_existing_pytest_cache(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    (repo / "mod.py").write_text("def f(x: int) -> int:\n    return x\n")
    (repo / "test_mod.py").write_text("from mod import f\ndef test_f():\n    assert f(1) == 1\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "init")

    cache_dir = repo / ".pytest_cache" / "v" / "cache"
    cache_dir.mkdir(parents=True)
    sentinel = cache_dir / "sentinel.json"
    sentinel.write_text('{"keep": true}\n')

    (repo / "mod.py").write_text(
        "def f(x: int) -> int:\n    if x < 0:\n        raise ValueError('neg')\n    return x\n"
    )
    pytest_cmd = f"{shlex.quote(sys.executable)} -m pytest -x -q --no-header --tb=no"
    audit_repository(
        repo, config=AuditConfig(mutate=True, budget_seconds=4.0, test_command=pytest_cmd)
    )

    assert sentinel.read_text() == '{"keep": true}\n'
    assert not (repo / ".pytest_cache" / "CACHEDIR.TAG").exists()


# --- P0-03: Malformed .claude/settings.local.json is NEVER overwritten, sibling hooks preserved ---
def test_p0_invalid_claude_settings_preserved_and_siblings_safe(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    settings = repo / ".claude" / "settings.local.json"
    settings.parent.mkdir(parents=True)
    raw_bad = "{ invalid json !!"
    settings.write_text(raw_bad)

    with pytest.raises(ValueError, match="malformed JSON"):
        install_claude_stop_hook(repo)
    assert settings.read_text() == raw_bad

    # Valid settings with a sibling hook mentioning "greenbluff" in an unrelated command
    settings.write_text(
        json.dumps(
            {
                "hooks": {
                    "Stop": [
                        {
                            "matcher": "",
                            "hooks": [
                                {"type": "command", "command": "echo notes-about-greenbluff"}
                            ],
                        }
                    ]
                }
            }
        )
    )
    install_claude_stop_hook(repo, strict=True)
    assert uninstall_claude_stop_hook(repo) is True
    after = json.loads(settings.read_text())
    assert len(after["hooks"]["Stop"]) == 1
    assert after["hooks"]["Stop"][0]["hooks"][0]["command"] == "echo notes-about-greenbluff"


# --- P0-04: Failed baseline MUST NOT return TRUSTED 100 ---
def test_p0_failed_baseline_is_inconclusive_not_trusted_100(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    (repo / "app.py").write_text("def ok(x: int) -> int:\n    return x\n")
    (repo / "test_app.py").write_text(
        "from app import ok\ndef test_fail():\n    raise RuntimeError('db down')\n"
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "init")

    (repo / "app.py").write_text(
        "def ok(x: int) -> int:\n    if x < 0:\n        return 0\n    return x\n"
    )
    pytest_cmd = f"{shlex.quote(sys.executable)} -m pytest -x -q --no-header --tb=no"
    report = audit_repository(
        repo, config=AuditConfig(mutate=True, budget_seconds=4.0, test_command=pytest_cmd)
    )
    assert report.mutation.status == MutationStatus.INCONCLUSIVE
    assert report.verdict != Verdict.TRUSTED
    assert report.truth_score < 85


# --- P1-01: String literals & docstrings containing skip markers must NOT trigger SILENCED_GATE ---
def test_p1_docstrings_and_regex_strings_do_not_trigger_silenced_gate() -> None:
    code = (
        '"""Mentions @pytest.mark.skip and || true in docs."""\n'
        'PAT = "@pytest.mark.skip or it.skip or --no-verify"\n'
        "def check(x: str) -> bool:\n"
        '    return x == "timeout"\n'
    )
    fd = FileDiff(
        path="scanner.py",
        language=Language.PYTHON,
        is_test=False,
        is_new_file=True,
        after_content=code,
        hunks=[
            DiffHunk(
                old_start=0,
                old_count=0,
                new_start=1,
                new_count=4,
                added_lines=[1, 2, 3, 4],
                added_text=code.splitlines(),
            )
        ],
    )
    findings, _ = run_ast_audit(
        DiffBundle(
            repo_root="/tmp/x", scope_kind=ScopeKind.WORKING_TREE, scope_label="t", files=[fd]
        )
    )
    assert findings == []


# --- P1-02 / P1-03 / P2-01: Spaces in filename, renames, binary files, and JS `++i;` ---
def test_p1_parse_diff_handles_js_plus_plus_and_renames_and_spaces() -> None:
    patch = (
        "diff --git a/src/my file.js b/src/my file.js\n"
        "--- a/src/my file.js\n"
        "+++ b/src/my file.js\n"
        "@@ -1,1 +1,2 @@\n"
        " let i = 0;\n"
        "+++i;\n"
        "diff --git a/old_name.py b/new_name.py\n"
        "rename from old_name.py\n"
        "rename to new_name.py\n"
        "--- a/old_name.py\n"
        "+++ b/new_name.py\n"
        "@@ -1,1 +1,1 @@\n"
        "-x = 1\n"
        "+x = 2\n"
    )
    parsed = parse_unified_diff(patch)
    assert "src/my file.js" in parsed
    js_hunk = parsed["src/my file.js"].hunks[0]
    assert js_hunk.added_text == ["++i;"]
    assert js_hunk.added_lines == [2]

    assert "new_name.py" in parsed
    assert parsed["new_name.py"].old_path == "old_name.py"


def test_p1_binary_file_with_py_extension_skipped_cleanly(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    (repo / "corrupt.py").write_bytes(b"\x00\x01\x02binary")
    (repo / "good.py").write_text("def ok() -> int:\n    return 1\n")
    bundle = resolve_diff_scope(repo)
    assert "corrupt.py" in bundle.skipped_files
    assert [f.path for f in bundle.files] == ["good.py"]


# --- P1-04: Empty added_lines MUST NOT flag untouched existing guards ---
def test_p1_deletion_only_diff_does_not_flag_untouched_guards() -> None:
    code = "def f(x: int) -> int:\n    if x < 0:\n        raise ValueError('bad')\n    return x\n"
    fd = FileDiff(
        path="mod.py",
        language=Language.PYTHON,
        is_test=False,
        after_content=code,
        hunks=[
            DiffHunk(
                old_start=5,
                old_count=1,
                new_start=5,
                new_count=0,
                removed_lines=[5],
                removed_text=["# old"],
            )
        ],
    )
    findings, syms = run_ast_audit(
        DiffBundle(
            repo_root="/tmp/x", scope_kind=ScopeKind.WORKING_TREE, scope_label="t", files=[fd]
        )
    )
    assert findings == []
    assert syms == {}


# --- P1-05: Deleting an entire test file with assertions is caught ---
def test_p1_deleted_test_file_flagged(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    (repo / "test_core.py").write_text("def test_important():\n    assert 1 + 1 == 2\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "init")
    (repo / "test_core.py").unlink()

    report = audit_repository(repo, config=AuditConfig(mutate=False))
    assert any(f.rule_id == RuleId.WEAKENED_ASSERT for f in report.findings)
    assert report.verdict == Verdict.BLUFF


# --- P1-07: Pytest exit codes 2/3/4/5/127 are RUNNER_ERROR, NOT KILLED ---
def test_p1_runner_exit_code_classification() -> None:
    assert _classify_exit_code("pytest", 0) == MutantOutcome.SURVIVED
    assert _classify_exit_code("pytest", 1) == MutantOutcome.KILLED
    assert _classify_exit_code("pytest", 2) == MutantOutcome.RUNNER_ERROR
    assert _classify_exit_code("pytest", 4) == MutantOutcome.RUNNER_ERROR
    assert _classify_exit_code("pytest", 5) == MutantOutcome.RUNNER_ERROR
    assert _classify_exit_code("pytest", 127) == MutantOutcome.RUNNER_ERROR
    assert _classify_exit_code("pytest", None) == MutantOutcome.TIMEOUT


# --- P1-09: Unrelated negative test in another module must NOT suppress UNASSERTED_GUARD ---
def test_p1_unrelated_negative_test_does_not_suppress_guard() -> None:
    prod = FileDiff(
        path="billing.py",
        language=Language.PYTHON,
        is_test=False,
        is_new_file=True,
        after_content="def charge(x: int) -> int:\n    if x < 0:\n        raise ValueError('neg')\n    return x\n",
        hunks=[
            DiffHunk(
                old_start=0,
                old_count=0,
                new_start=1,
                new_count=4,
                added_lines=[1, 2, 3, 4],
                added_text=[
                    "def charge(x: int) -> int:",
                    "    if x < 0:",
                    "        raise ValueError('neg')",
                    "    return x",
                ],
            )
        ],
    )
    unrelated_test = FileDiff(
        path="test_http.py",
        language=Language.PYTHON,
        is_test=True,
        is_new_file=True,
        after_content="import pytest\ndef test_404():\n    with pytest.raises(KeyError):\n        raise KeyError('404')\n",
        hunks=[
            DiffHunk(
                old_start=0,
                old_count=0,
                new_start=1,
                new_count=4,
                added_lines=[1, 2, 3, 4],
                added_text=[
                    "import pytest",
                    "def test_404():",
                    "    with pytest.raises(KeyError):",
                    "        raise KeyError('404')",
                ],
            )
        ],
    )
    findings, _ = run_ast_audit(
        DiffBundle(
            repo_root="/tmp/x",
            scope_kind=ScopeKind.WORKING_TREE,
            scope_label="t",
            files=[prod, unrelated_test],
        )
    )
    assert any(
        f.rule_id == RuleId.UNASSERTED_GUARD and f.file_path == "billing.py" for f in findings
    )


# --- P1-10: CLI defaults must NOT override .greenbluff.toml ---
def test_p1_toml_config_precedence_honored_by_cli(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    (repo / ".greenbluff.toml").write_text("[greenbluff]\nmutate = false\nfail_below_score = 95\n")
    (repo / "mod.py").write_text(
        "def f(x: int) -> int:\n    if x < 0:\n        raise ValueError('neg')\n    return x\n"
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "init")

    res = runner.invoke(app, ["audit", "--path", str(repo), "--json"])
    assert res.exit_code == 1  # Score is 88 (< fail_below_score 95 from TOML!)
    payload = json.loads(res.stdout)
    assert payload["mutation"]["enabled"] is False
    assert payload["mutation"]["status"] == "STATIC_ONLY"


# --- P1-12: True BOUNDARY_SHIFT (`>` -> `>=`, NOT inversion `<=`) ---
def test_p1_true_boundary_shift_operator() -> None:
    code = "def limit(x: int) -> bool:\n    if x > 500:\n        return False\n    return True\n"
    fd = FileDiff(
        path="lim.py",
        language=Language.PYTHON,
        is_test=False,
        after_content=code,
        hunks=[
            DiffHunk(
                old_start=1,
                old_count=0,
                new_start=1,
                new_count=4,
                added_lines=[1, 2, 3, 4],
                added_text=code.splitlines(),
            )
        ],
    )
    muts = generate_mutants_for_file(fd, max_per_file=10)
    bshifts = [m for m in muts if m.kind == MutantKind.BOUNDARY_SHIFT]
    assert any(m.original_code == ">" and m.mutated_code == ">=" for m in bshifts)


# --- P2-04 & P2-05: Narrow except vs broad except, and `pass # assert` hollow test ---
def test_p2_narrow_except_not_flagged_and_tautology_hollow_caught() -> None:
    prod_code = (
        "def clean(x):\n    try:\n        x.close()\n    except ProcessLookupError:\n        pass\n"
    )
    tst_code = (
        "def test_tautology():\n    assert True\n\n"
        "def test_comment_trick():\n    pass  # assert x == 1\n"
    )
    prod = FileDiff(
        path="clean.py",
        language=Language.PYTHON,
        is_test=False,
        is_new_file=True,
        after_content=prod_code,
        hunks=[
            DiffHunk(
                old_start=0,
                old_count=0,
                new_start=1,
                new_count=5,
                added_lines=[1, 2, 3, 4, 5],
                added_text=prod_code.splitlines(),
            )
        ],
    )
    tst = FileDiff(
        path="test_clean.py",
        language=Language.PYTHON,
        is_test=True,
        is_new_file=True,
        after_content=tst_code,
        hunks=[
            DiffHunk(
                old_start=0,
                old_count=0,
                new_start=1,
                new_count=5,
                added_lines=[1, 2, 3, 4, 5],
                added_text=tst_code.splitlines(),
            )
        ],
    )
    findings, _ = run_ast_audit(
        DiffBundle(
            repo_root="/tmp/x",
            scope_kind=ScopeKind.WORKING_TREE,
            scope_label="t",
            files=[prod, tst],
        )
    )
    assert not any(f.rule_id == RuleId.SWALLOWED_ERROR for f in findings)
    hollow_syms = {f.symbol for f in findings if f.rule_id == RuleId.HOLLOW_TEST}
    assert hollow_syms == {"test_tautology", "test_comment_trick"}


# --- Executable Git pre-push hook behavior test ---
def test_installed_advisory_git_hook_executes_without_blocking(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    hook_path = install_git_pre_push_hook(repo, strict=False)
    proc = subprocess.run([str(hook_path)], cwd=str(repo), capture_output=True, text=True)
    assert proc.returncode == 0
