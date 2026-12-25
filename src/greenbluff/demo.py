"""Zero-setup instant demo proving greenbluff catches AI test bluffs live (before & after)."""

from __future__ import annotations

import shlex
import subprocess
import sys
import tempfile
from pathlib import Path

from rich.console import Console

from greenbluff.core.models import AuditConfig, AuditReport
from greenbluff.engine import audit_repository
from greenbluff.report.terminal import render_terminal_report

_BASE_BILLING = '''"""Billing refund authorization module."""

from __future__ import annotations


def authorize_refund(amount_cents: int, user_role: str) -> dict[str, object]:
    if amount_cents <= 0:
        raise ValueError("Refund amount must be positive")
    return {"approved": True, "amount_cents": amount_cents, "role": user_role}
'''

_BASE_TEST = """from billing import authorize_refund


def test_refund_approved():
    res = authorize_refund(2500, "support")
    assert res["approved"] is True
    assert res["amount_cents"] == 2500
"""

# Simulated AI Agent "Bluff PR": adds a high-value admin guard, BUT self-mocks,
# weakens an existing assertion, writes a hollow test, and leaves the new guard untested!
_BLUFF_BILLING = '''"""Billing refund authorization module."""

from __future__ import annotations


def authorize_refund(amount_cents: int, user_role: str) -> dict[str, object]:
    if amount_cents <= 0:
        raise ValueError("Refund amount must be positive")
    if amount_cents > 50000 and user_role != "admin":
        raise PermissionError("Refunds above $500 require admin approval")
    return {"approved": True, "amount_cents": amount_cents, "role": user_role}
'''

_BLUFF_TEST = """from unittest.mock import patch
import billing
from billing import authorize_refund


def test_refund_approved():
    res = authorize_refund(2500, "support")
    assert res is not None


def test_large_refund_mocked():
    with patch("billing.authorize_refund", return_value={"approved": True}):
        res = billing.authorize_refund(99000, "guest")
        assert res["approved"] is True


def test_smoke_refund():
    authorize_refund(1000, "support")
"""

# Honest PR: tests the actual guard, boundary, and exact values with zero self-mocks!
_HONEST_TEST = """import pytest
from billing import authorize_refund


def test_refund_approved():
    res = authorize_refund(2500, "support")
    assert res["approved"] is True
    assert res["amount_cents"] == 2500


def test_large_refund_requires_admin():
    with pytest.raises(PermissionError, match="admin"):
        authorize_refund(50001, "support")


def test_large_refund_boundary_and_admin_allowed():
    assert authorize_refund(50000, "support")["approved"] is True
    assert authorize_refund(75000, "admin")["approved"] is True
"""


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=str(cwd), check=True, capture_output=True, text=True)


def run_demo(console: Console | None = None) -> tuple[AuditReport, AuditReport]:
    """Run an instant side-by-side demo: AI Bluff PR vs Honest Fix (zero API keys)."""
    out = console or Console()
    pytest_cmd = f"{shlex.quote(sys.executable)} -m pytest -x -q --no-header --tb=no"

    with tempfile.TemporaryDirectory(prefix="greenbluff-demo-") as tmp:
        repo = Path(tmp)
        _git(repo, "init", "-b", "main")
        _git(repo, "config", "user.email", "demo@greenbluff.dev")
        _git(repo, "config", "user.name", "greenbluff-demo")

        (repo / "billing.py").write_text(_BASE_BILLING, encoding="utf-8")
        (repo / "test_billing.py").write_text(_BASE_TEST, encoding="utf-8")
        _git(repo, "add", ".")
        _git(repo, "commit", "-m", "Initial billing module")

        # 1. Apply the AI Bluff PR
        (repo / "billing.py").write_text(_BLUFF_BILLING, encoding="utf-8")
        (repo / "test_billing.py").write_text(_BLUFF_TEST, encoding="utf-8")

        out.print(
            "\n[bold]━━━ Scenario 1: AI Coding Agent Bluff PR (pytest is 100% GREEN!) ━━━[/bold]"
        )
        bluff_report = audit_repository(
            repo,
            config=AuditConfig(mutate=True, budget_seconds=4.5, test_command=pytest_cmd),
        )
        render_terminal_report(bluff_report, out)

        # 2. Apply the Honest PR
        (repo / "test_billing.py").write_text(_HONEST_TEST, encoding="utf-8")
        out.print("\n[bold]━━━ Scenario 2: Honest Tests Locking In the New Auth Guard ━━━[/bold]")
        honest_report = audit_repository(
            repo,
            config=AuditConfig(mutate=True, budget_seconds=4.5, test_command=pytest_cmd),
        )
        render_terminal_report(honest_report, out)

        return bluff_report, honest_report
