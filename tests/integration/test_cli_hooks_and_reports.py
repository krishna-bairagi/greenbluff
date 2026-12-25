"""Integration tests for CLI exit codes, SARIF 2.1.0, HTML reports, demo, and hooks."""

from __future__ import annotations

import json
import shlex
import subprocess
import sys
from pathlib import Path

from typer.testing import CliRunner

from greenbluff.cli import app
from greenbluff.demo import run_demo
from greenbluff.hooks.installer import (
    install_claude_stop_hook,
    install_git_pre_push_hook,
    uninstall_claude_stop_hook,
    uninstall_git_pre_push_hook,
)

runner = CliRunner()


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=str(repo), check=True, capture_output=True, text=True)


def test_demo_proves_bluff_then_honest_pass() -> None:
    bluff, honest = run_demo()
    assert bluff.verdict.value == "BLUFF"
    assert bluff.truth_score < 40
    assert bluff.mutation.survived >= 1
    assert honest.verdict.value == "TRUSTED"
    assert honest.truth_score == 100
    assert honest.mutation.killed >= 1
    assert honest.mutation.survived == 0


def test_cli_json_sarif_html_and_exit_codes(tmp_path: Path) -> None:
    repo = tmp_path / "app"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "ci@greenbluff.dev")
    _git(repo, "config", "user.name", "CI")

    (repo / "auth.py").write_text("def allow(role: str) -> bool:\n    return role == 'admin'\n")
    (repo / "test_auth.py").write_text(
        "from auth import allow\ndef test_admin():\n    assert allow('admin') is True\n"
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "init")

    # Bluff edit: hollow test + skip
    (repo / "test_auth.py").write_text(
        "import pytest\nfrom auth import allow\n"
        "@pytest.mark.skip(reason='later')\n"
        "def test_admin():\n    allow('admin')\n"
    )

    sarif_file = tmp_path / "out.sarif"
    html_file = tmp_path / "out.html"
    pytest_cmd = f"{shlex.quote(sys.executable)} -m pytest -x -q --no-header --tb=no"

    res = runner.invoke(
        app,
        [
            "audit",
            "--path",
            str(repo),
            "--fail-below",
            "75",
            "--json",
            "--sarif",
            str(sarif_file),
            "--html",
            str(html_file),
            "--test-cmd",
            pytest_cmd,
        ],
    )
    assert res.exit_code == 1
    payload = json.loads(res.stdout)
    assert payload["verdict"] == "BLUFF"

    sarif_data = json.loads(sarif_file.read_text(encoding="utf-8"))
    assert sarif_data["version"] == "2.1.0"
    assert len(sarif_data["runs"][0]["results"]) >= 2

    html_text = html_file.read_text(encoding="utf-8")
    assert "greenbluff" in html_text
    assert "<script src=" not in html_text  # Strictly self-contained, zero external CDNs!
    assert "<link rel=" not in html_text


def test_hook_install_is_idempotent_and_preserves_user_hooks(tmp_path: Path) -> None:
    repo = tmp_path / "hooks_repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")

    # Pre-existing user git pre-push hook
    user_hook = repo / ".git" / "hooks" / "pre-push"
    user_hook.parent.mkdir(parents=True, exist_ok=True)
    user_hook.write_text("#!/usr/bin/env bash\necho 'user custom check'\n")

    install_git_pre_push_hook(repo, strict=True)
    install_git_pre_push_hook(repo, strict=True)  # Idempotent second install
    content = user_hook.read_text()
    assert content.count("# >>> greenbluff hook >>>") == 1
    assert "echo 'user custom check'" in content

    assert uninstall_git_pre_push_hook(repo) is True
    assert "echo 'user custom check'" in user_hook.read_text()
    assert "greenbluff" not in user_hook.read_text()

    # Claude Code Stop hook install + idempotency + uninstall
    settings = install_claude_stop_hook(repo, strict=False)
    install_claude_stop_hook(repo, strict=True)
    data = json.loads(settings.read_text())
    assert len(data["hooks"]["Stop"]) == 1
    assert "--fail-below 75" in json.dumps(data["hooks"]["Stop"][0])
    assert uninstall_claude_stop_hook(repo) is True
    data_after = json.loads(settings.read_text())
    assert data_after["hooks"]["Stop"] == []
