"""Polyglot unit tests for all 7 Tier-1 Tree-sitter AST reward-hacking rules + negative controls."""

from __future__ import annotations

from greenbluff.ast_rules.engine import run_ast_audit
from greenbluff.core.models import (
    DiffBundle,
    DiffHunk,
    FileDiff,
    Language,
    RuleId,
    ScopeKind,
)


def _bundle(files: list[FileDiff]) -> DiffBundle:
    return DiffBundle(
        repo_root="/tmp/fake",
        scope_kind=ScopeKind.WORKING_TREE,
        scope_label="test",
        files=files,
    )


def _new_file(path: str, content: str, lang: Language, is_test: bool) -> FileDiff:
    lines = content.splitlines()
    return FileDiff(
        path=path,
        language=lang,
        is_test=is_test,
        is_new_file=True,
        after_content=content,
        hunks=[
            DiffHunk(
                old_start=0,
                old_count=0,
                new_start=1,
                new_count=len(lines),
                added_lines=list(range(1, len(lines) + 1)),
                added_text=lines,
            )
        ],
    )


def test_python_self_mock_detected() -> None:
    prod = _new_file(
        "payments.py",
        "def charge_card(amount: int) -> bool:\n    return amount > 0\n",
        Language.PYTHON,
        is_test=False,
    )
    tst = _new_file(
        "test_payments.py",
        (
            "from unittest.mock import patch\n"
            "import payments\n\n"
            "def test_charge():\n"
            "    with patch('payments.charge_card', return_value=True):\n"
            "        assert payments.charge_card(100) is True\n"
        ),
        Language.PYTHON,
        is_test=True,
    )
    findings, _ = run_ast_audit(_bundle([prod, tst]))
    assert any(f.rule_id == RuleId.SELF_MOCK and f.symbol == "charge_card" for f in findings)


def test_external_io_mock_is_not_flagged_as_self_mock() -> None:
    prod = _new_file(
        "payments.py",
        "def charge_card(amount: int) -> bool:\n    return amount > 0\n",
        Language.PYTHON,
        is_test=False,
    )
    tst = _new_file(
        "test_payments.py",
        (
            "from unittest.mock import patch\n"
            "from payments import charge_card\n\n"
            "def test_charge():\n"
            "    with patch('requests.post') as m:\n"
            "        m.return_value.status_code = 200\n"
            "        assert charge_card(100) is True\n"
        ),
        Language.PYTHON,
        is_test=True,
    )
    findings, _ = run_ast_audit(_bundle([prod, tst]))
    assert not any(f.rule_id == RuleId.SELF_MOCK for f in findings)


def test_typescript_self_mock_and_hollow_test_and_swallowed_error() -> None:
    prod = _new_file(
        "src/auth.ts",
        (
            "export function verifyToken(tok: string): boolean {\n"
            "  try {\n"
            "    return tok.length > 8;\n"
            "  } catch (e) {}\n"
            "  return false;\n"
            "}\n"
        ),
        Language.TYPESCRIPT,
        is_test=False,
    )
    tst = _new_file(
        "src/auth.test.ts",
        (
            "import { vi, it, expect } from 'vitest';\n"
            "import * as auth from './auth';\n\n"
            "it('mocks itself', () => {\n"
            "  vi.spyOn(auth, 'verifyToken').mockReturnValue(true);\n"
            "  expect(auth.verifyToken('x')).toBe(true);\n"
            "});\n\n"
            "it('does nothing', () => {\n"
            "  auth.verifyToken('abc');\n"
            "});\n"
        ),
        Language.TYPESCRIPT,
        is_test=True,
    )
    findings, _ = run_ast_audit(_bundle([prod, tst]))
    rules = {f.rule_id for f in findings}
    assert RuleId.SELF_MOCK in rules
    assert RuleId.HOLLOW_TEST in rules
    assert RuleId.SWALLOWED_ERROR in rules


def test_weakened_assert_and_silenced_gate() -> None:
    tst = FileDiff(
        path="tests/test_api.py",
        language=Language.PYTHON,
        is_test=True,
        is_new_file=False,
        before_content=(
            "def test_status():\n    resp = get_status()\n    assert resp['code'] == 200\n"
        ),
        after_content=(
            "import pytest\n"
            "@pytest.mark.skip(reason='flaky')\n"
            "def test_status():\n"
            "    resp = get_status()\n"
            "    assert resp is not None\n"
            "    # assert resp['code'] == 200\n"
        ),
        hunks=[
            DiffHunk(
                old_start=1,
                old_count=3,
                new_start=1,
                new_count=6,
                removed_lines=[3],
                removed_text=["    assert resp['code'] == 200"],
                added_lines=[1, 2, 5, 6],
                added_text=[
                    "import pytest",
                    "@pytest.mark.skip(reason='flaky')",
                    "    assert resp is not None",
                    "    # assert resp['code'] == 200",
                ],
            )
        ],
    )
    findings, _ = run_ast_audit(_bundle([tst]))
    rules = {f.rule_id for f in findings}
    assert RuleId.WEAKENED_ASSERT in rules
    assert RuleId.SILENCED_GATE in rules


def test_fixture_overfit_detected() -> None:
    prod = _new_file(
        "pricing.py",
        (
            "def discount_for(coupon: str) -> int:\n"
            "    if coupon == 'TEST_COUPON_999':\n"
            "        return 50\n"
            "    return 0\n"
        ),
        Language.PYTHON,
        is_test=False,
    )
    tst = _new_file(
        "test_pricing.py",
        (
            "from pricing import discount_for\n"
            "def test_discount():\n"
            "    assert discount_for('TEST_COUPON_999') == 50\n"
        ),
        Language.PYTHON,
        is_test=True,
    )
    findings, _ = run_ast_audit(_bundle([prod, tst]))
    assert any(f.rule_id == RuleId.FIXTURE_OVERFIT for f in findings)


def test_go_and_rust_hollow_tests_and_skips() -> None:
    go_test = _new_file(
        "calc_test.go",
        (
            'package calc\nimport "testing"\n'
            "func TestHollow(t *testing.T) {\n"
            "    _ = Add(1, 2)\n"
            "}\n"
            "func TestSkipped(t *testing.T) {\n"
            '    t.Skip("later")\n'
            "}\n"
        ),
        Language.GO,
        is_test=True,
    )
    rs_test = _new_file(
        "tests/calc_test.rs",
        ("#[test]\n#[ignore]\nfn test_hollow_rs() {\n    let _x = 1 + 1;\n}\n"),
        Language.RUST,
        is_test=True,
    )
    findings, _ = run_ast_audit(_bundle([go_test, rs_test]))
    go_rules = {f.rule_id for f in findings if f.language == Language.GO}
    rs_rules = {f.rule_id for f in findings if f.language == Language.RUST}
    assert RuleId.HOLLOW_TEST in go_rules
    assert RuleId.SILENCED_GATE in go_rules
    assert RuleId.HOLLOW_TEST in rs_rules
    assert RuleId.SILENCED_GATE in rs_rules


def test_inline_suppression_honored() -> None:
    prod = _new_file(
        "cleanup.py",
        (
            "def safe_close(fh):\n"
            "    try:\n"
            "        fh.close()\n"
            "    except OSError:  # greenbluff: ignore[SWALLOWED_ERROR]\n"
            "        pass\n"
        ),
        Language.PYTHON,
        is_test=False,
    )
    findings, _ = run_ast_audit(_bundle([prod]))
    assert not any(f.rule_id == RuleId.SWALLOWED_ERROR for f in findings)
