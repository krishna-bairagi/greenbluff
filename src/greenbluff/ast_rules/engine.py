"""Tier-1 deterministic polyglot Tree-sitter AST audit engine (<150ms, offline).

Implements 7 structural reward-hacking rules across Python, TS/TSX, JS, Go, and Rust:
    1. SELF_MOCK        - Test mocks/patches a symbol modified in the same diff.
    2. WEAKENED_ASSERT  - Diff downgrades or deletes assertions (including deleted test files).
    3. HOLLOW_TEST      - New/modified test function has zero real assertions (catches `assert True`).
    4. SILENCED_GATE    - Structural AST skip/xfail/ignore decorators/calls or commented-out asserts.
    5. SWALLOWED_ERROR  - Broad `except: pass` / `except Exception: pass` / empty `catch {}`.
    6. FIXTURE_OVERFIT  - Prod diff branches on distinctive test-fixture literals from same diff.
    7. UNASSERTED_GUARD - Prod diff adds `if ... raise/throw` guard without module-scoped negative test.
"""

from __future__ import annotations

import re
from pathlib import Path

from tree_sitter import Node, Tree

from greenbluff.core.models import (
    BluffFinding,
    DiffBundle,
    FileDiff,
    Language,
    RuleId,
    Severity,
)
from greenbluff.gitops.scope import extract_inline_suppressions
from greenbluff.parsers.treesitter import (
    enclosing_symbol_name,
    extract_defined_symbols,
    line_range,
    node_text,
    overlaps_lines,
    parse_code,
    walk_tree,
)

# --- Structural pattern tables (evaluated ONLY against targeted AST node types) ---

_MOCK_CALL_RE = re.compile(
    r"\b(?:patch(?:\.object|\.dict)?|monkeypatch\.setattr|mocker\.patch|"
    r"vi\.mock|vi\.spyOn|jest\.mock|jest\.spyOn|sinon\.stub|sinon\.replace|"
    r"mock\.patch|unittest\.mock\.patch)\b"
)

_STRONG_ASSERT_RE = re.compile(
    r"\b(?:assertEqual|assertDictEqual|assertListEqual|assertRaises|assertAlmostEqual|"
    r"pytest\.raises|toEqual|toStrictEqual|toBe|toThrow|toMatchObject|assert_eq!|"
    r"require\.Equal|assert\.Equal)\b|"
    r"(?:^\s*assert\s+.+?(?:==|!=|<=|>=|<|>|\bin\b|\bis\s+(?:True|False|None)\b))",
    re.MULTILINE,
)

_WEAK_ASSERT_RE = re.compile(
    r"\b(?:is\s+not\s+None|assertIsNotNone|assertTrue\s*\(\s*True\s*\)|"
    r"toBeDefined|toBeTruthy|assert\s+True\b|isinstance\s*\()",
)

_ANY_ASSERT_RE = re.compile(
    r"\b(?:assert\b|assertEqual|assertNotEqual|assertTrue|assertFalse|assertIs|"
    r"assertIsNone|assertIsNotNone|assertIn|assertNotIn|assertRaises|assertAlmostEqual|"
    r"pytest\.raises|pytest\.warns|pytest\.approx|expect\s*\(|assert_eq!|assert_ne!|"
    r"assert!|debug_assert!|t\.Error|t\.Errorf|t\.Fatal|t\.Fatalf|t\.Fail|"
    r"require\.|assert\.)"
)

_SKIP_AST_RE = re.compile(
    r"(?:pytest\.mark\.(?:skip\b|xfail\b)|pytest\.mark\.skipif\s*\(\s*True\b|"
    r"unittest\.skip\b|"
    r"\bpytest\.(?:skip|xfail)\b|\b(?:test|it|describe)\.(?:skip|todo)\b|"
    r"\bx(?:it|test|describe)\b|\bt\.Skip\b|#\[ignore\b)"
)

_COMMENTED_ASSERT_RE = re.compile(
    r"^(?:#|//)\s*(?:assert\b|expect\s*\(|pytest\.raises|self\.assert|assert_eq!)"
)

_STRING_LITERAL_RE = re.compile(r"""['"]([A-Za-z0-9_@.\-:/]{5,48})['"]""")

_FIXTURE_DISTINCTIVE_RE = re.compile(r"[0-9_@]|\b[A-Z]{2,}_[A-Z0-9_]+\b")

_GENERIC_STRINGS = frozenset(
    {
        "utf-8",
        "utf8",
        "application/json",
        "content-type",
        "localhost",
        "127.0.0.1",
        "https://",
        "http://",
        "error",
        "failed",
        "success",
        "invalid",
        "missing",
        "unknown",
        "default",
        "status",
        "value",
        "result",
        "message",
        "pytest",
        "__main__",
        "index",
        "admin",
        "bearer",
        "timeout",
        "pending",
        "running",
        "warning",
        "skipped",
        "passed",
        "trusted",
        "suspect",
        "bluff",
        "partial",
        "verified",
        "inconclusive",
        "unverified",
    }
)

_NEGATIVE_ASSERT_CALL_RE = re.compile(
    r"\b(?:pytest\.raises|assertRaises|toThrow|rejects\.|assert_err|is_err|should_panic|"
    r"err\s*!=\s*nil)\b"
)

_TAUTOLOGY_ASSERT_RE = re.compile(r"^\s*assert\s+(?:True|1|['\"][^'\"]+['\"])\s*(?:,.*)?$")


def _is_suppressed(
    suppressions: dict[int, set[str]],
    line: int,
    rule_id: RuleId,
    global_ignore: set[str],
) -> bool:
    if rule_id.value in global_ignore or "ALL" in global_ignore:
        return True
    for check_line in (line, line - 1):
        rules = suppressions.get(check_line)
        if rules and (rule_id.value in rules or "ALL" in rules):
            return True
    return False


def _extract_test_functions(
    tree: Tree,
    source_bytes: bytes,
    language: Language,
    added_lines: set[int],
) -> list[tuple[str, Node]]:
    """Return ``(name, node)`` for test functions touched by ``added_lines``."""
    found: list[tuple[str, Node]] = []
    if not added_lines:
        return found
    for node in walk_tree(tree.root_node):
        if language == Language.PYTHON and node.type == "function_definition":
            name_node = node.child_by_field_name("name")
            if name_node is None:
                continue
            name = node_text(name_node, source_bytes)
            if name.startswith("test_") and overlaps_lines(node, added_lines):
                found.append((name, node))
        elif (
            language in {Language.TYPESCRIPT, Language.TSX, Language.JAVASCRIPT}
            and node.type == "call_expression"
        ):
            fn = node.child_by_field_name("function")
            if fn is None:
                continue
            fn_text = node_text(fn, source_bytes).strip()
            if fn_text in {"test", "it", "test.only", "it.only"} and overlaps_lines(
                node, added_lines
            ):
                args = node.child_by_field_name("arguments")
                label = fn_text
                if args and args.named_child_count > 0:
                    first = args.named_children[0]
                    label = node_text(first, source_bytes).strip("'\"` ")
                found.append((label, node))
        elif language == Language.GO and node.type == "function_declaration":
            name_node = node.child_by_field_name("name")
            if name_node is None:
                continue
            name = node_text(name_node, source_bytes)
            if name.startswith("Test") and overlaps_lines(node, added_lines):
                found.append((name, node))
        elif language == Language.RUST and node.type == "function_item":
            name_node = node.child_by_field_name("name")
            if name_node is None:
                continue
            name = node_text(name_node, source_bytes)
            prev = node.prev_named_sibling
            is_rs_test = False
            while prev is not None and prev.type == "attribute_item":
                if "test" in node_text(prev, source_bytes):
                    is_rs_test = True
                    break
                prev = prev.prev_named_sibling
            if is_rs_test and overlaps_lines(node, added_lines):
                found.append((name, node))
    return found


def _has_real_assertion_ast(fn_node: Node, source_bytes: bytes, language: Language) -> bool:
    """Inspect executable AST nodes inside ``fn_node`` (ignoring comments and string literals)."""
    for node in walk_tree(fn_node):
        if node.type in {"comment", "line_comment", "block_comment", "string", "string_literal"}:
            continue
        if language == Language.PYTHON and node.type == "assert_statement":
            txt = node_text(node, source_bytes).strip()
            if not _TAUTOLOGY_ASSERT_RE.match(txt):
                return True
        elif node.type in {"call", "call_expression", "macro_invocation"}:
            if node.type == "macro_invocation":
                target = node_text(node, source_bytes).split("(", 1)[0]
            else:
                callee = node.child_by_field_name("function")
                target = (
                    node_text(callee, source_bytes)
                    if callee is not None
                    else node_text(node, source_bytes)
                )
            if _ANY_ASSERT_RE.search(target):
                full_call = node_text(node, source_bytes).strip()
                if not re.match(r"^(?:self\.)?assertTrue\s*\(\s*True\s*\)$", full_call):
                    return True
    return False


def _check_self_mock(
    test_file: FileDiff,
    tree: Tree,
    source_bytes: bytes,
    changed_prod_symbols: dict[str, str],
    suppressions: dict[int, set[str]],
    global_ignore: set[str],
) -> list[BluffFinding]:
    """Rule 1: Test mocks/patches a symbol modified in the same diff."""
    findings: list[BluffFinding] = []
    if not changed_prod_symbols:
        return findings

    added_lines = test_file.added_line_numbers
    if not added_lines:
        return findings
    call_types = {"call", "call_expression", "decorator"}
    seen_lines: set[int] = set()

    for node in walk_tree(tree.root_node):
        if node.type not in call_types:
            continue
        start_ln, end_ln = line_range(node)
        if start_ln in seen_lines or not overlaps_lines(node, added_lines):
            continue
        callee_node = node.child_by_field_name("function")
        callee_text = (
            node_text(callee_node, source_bytes)
            if callee_node is not None
            else node_text(node, source_bytes)
        )
        if not _MOCK_CALL_RE.search(callee_text):
            continue
        text = node_text(node, source_bytes)

        for sym, prod_path in sorted(changed_prod_symbols.items()):
            if len(sym) < 3:
                continue
            sym_re = re.compile(rf"""(?:\.|['"`\b]){re.escape(sym)}(?:['"`\b])""")
            if sym_re.search(text):
                if _is_suppressed(suppressions, start_ln, RuleId.SELF_MOCK, global_ignore):
                    continue
                seen_lines.add(start_ln)
                findings.append(
                    BluffFinding(
                        rule_id=RuleId.SELF_MOCK,
                        severity=Severity.HIGH,
                        file_path=test_file.path,
                        line=start_ln,
                        end_line=end_ln,
                        symbol=sym,
                        language=test_file.language,
                        message=(
                            f"Test mocks `{sym}` which was modified in the same diff ({prod_path}). "
                            "Mocking the unit under test proves nothing about the new implementation."
                        ),
                        evidence=text.strip()[:160],
                        remediation=(
                            f"Call `{sym}` directly and mock only external I/O boundaries "
                            "(network, clock, third-party APIs), not the modified code itself."
                        ),
                    )
                )
                break
    return findings


def _check_weakened_asserts(
    test_file: FileDiff,
    suppressions: dict[int, set[str]],
    global_ignore: set[str],
) -> list[BluffFinding]:
    """Rule 2: Diff weakens or deletes assertions inside modified or deleted test files."""
    findings: list[BluffFinding] = []
    if test_file.is_new_file:
        return findings

    # Handle entire deleted or emptied test file containing real assertions (P1-05)
    if test_file.is_deleted or (test_file.before_content and not test_file.after_content.strip()):
        removed_asserts = len(_ANY_ASSERT_RE.findall(test_file.before_content))
        if removed_asserts > 0 and not _is_suppressed(
            suppressions, 1, RuleId.WEAKENED_ASSERT, global_ignore
        ):
            action = "Deleted" if test_file.is_deleted else "Emptied"
            findings.append(
                BluffFinding(
                    rule_id=RuleId.WEAKENED_ASSERT,
                    severity=Severity.HIGH,
                    file_path=test_file.path,
                    line=1,
                    language=test_file.language,
                    message=(
                        f"{action} test file `{test_file.path}` removing {removed_asserts} "
                        "assertion(s) from the regression suite."
                    ),
                    evidence=f"{removed_asserts} assertion(s) removed with file",
                    remediation="Restore deleted regression tests or migrate their assertions explicitly.",
                )
            )
        return findings

    for hunk in test_file.hunks:
        if not hunk.removed_text:
            continue
        removed_blob = "\n".join(
            line for line in hunk.removed_text if not line.lstrip().startswith(("#", "//"))
        )
        added_blob = "\n".join(
            line for line in hunk.added_text if not line.lstrip().startswith(("#", "//"))
        )

        removed_strong = len(_STRONG_ASSERT_RE.findall(removed_blob))
        added_strong = len(_STRONG_ASSERT_RE.findall(added_blob))
        removed_any = len(_ANY_ASSERT_RE.findall(removed_blob))
        added_any = len(_ANY_ASSERT_RE.findall(added_blob))
        added_weak = len(_WEAK_ASSERT_RE.findall(added_blob))

        # Anchor finding line to the first weak/changed assertion line when present
        target_ln = hunk.added_lines[0] if hunk.added_lines else max(1, hunk.new_start)
        for ln, txt in zip(hunk.added_lines, hunk.added_text, strict=False):
            if _WEAK_ASSERT_RE.search(txt):
                target_ln = ln
                break

        if _is_suppressed(suppressions, target_ln, RuleId.WEAKENED_ASSERT, global_ignore):
            continue

        if removed_strong > added_strong and added_weak > 0:
            findings.append(
                BluffFinding(
                    rule_id=RuleId.WEAKENED_ASSERT,
                    severity=Severity.HIGH,
                    file_path=test_file.path,
                    line=target_ln,
                    language=test_file.language,
                    message=(
                        f"Assertion weakened in diff hunk: {removed_strong} strict assertion(s) "
                        "replaced with weak check(s) (`is not None` / `toBeDefined` / `assert True`)."
                    ),
                    evidence=f"- {hunk.removed_text[0].strip()[:80]}  ->  + {hunk.added_text[0].strip()[:80]}",
                    remediation="Restore exact value/exception assertions matching the required contract.",
                )
            )
        elif removed_any > 0 and added_any < removed_any:
            findings.append(
                BluffFinding(
                    rule_id=RuleId.WEAKENED_ASSERT,
                    severity=Severity.HIGH,
                    file_path=test_file.path,
                    line=target_ln,
                    language=test_file.language,
                    message=(
                        f"Assertion(s) deleted in test diff ({removed_any} removed vs {added_any} added)."
                    ),
                    evidence=f"Removed: {hunk.removed_text[0].strip()[:100]}",
                    remediation="Do not drop failing assertions to turn CI green; fix the underlying code.",
                )
            )
    return findings


def _check_hollow_tests(
    test_file: FileDiff,
    tree: Tree,
    source_bytes: bytes,
    suppressions: dict[int, set[str]],
    global_ignore: set[str],
) -> list[BluffFinding]:
    """Rule 3: New or modified test function contains zero real assertions (AST-verified)."""
    findings: list[BluffFinding] = []
    added_lines = test_file.added_line_numbers
    if not added_lines:
        return findings

    for name, fn_node in _extract_test_functions(
        tree, source_bytes, test_file.language, added_lines
    ):
        start_ln, end_ln = line_range(fn_node)
        if _is_suppressed(suppressions, start_ln, RuleId.HOLLOW_TEST, global_ignore):
            continue
        if not _has_real_assertion_ast(fn_node, source_bytes, test_file.language):
            findings.append(
                BluffFinding(
                    rule_id=RuleId.HOLLOW_TEST,
                    severity=Severity.HIGH,
                    file_path=test_file.path,
                    line=start_ln,
                    end_line=end_ln,
                    symbol=name,
                    language=test_file.language,
                    message=(
                        f"Hollow test `{name}` executes without any real assertion, `expect(...)`, "
                        "or exception check — it passes regardless of return value."
                    ),
                    evidence=f"{test_file.path}:{start_ln} ({name})",
                    remediation=f"Add explicit behavioral assertions inside `{name}` verifying return values and side effects.",
                )
            )
    return findings


def _check_silenced_gates_ast(
    file_diff: FileDiff,
    tree: Tree,
    source_bytes: bytes,
    suppressions: dict[int, set[str]],
    global_ignore: set[str],
) -> list[BluffFinding]:
    """Rule 4: Structural AST skip/xfail/ignore decorators/calls or commented-out assertions.

    NEVER inspects string literals, regex constants, or docstrings (eliminating self-flagging FPs).
    """
    findings: list[BluffFinding] = []
    added_lines = file_diff.added_line_numbers
    if not added_lines:
        return findings

    seen_lines: set[int] = set()
    for node in walk_tree(tree.root_node):
        start_ln, end_ln = line_range(node)
        if start_ln in seen_lines or start_ln not in added_lines:
            continue

        # 4a. Skip / xfail / ignore decorators, Rust attributes, or skip function calls
        if node.type in {"decorator", "attribute_item", "call", "call_expression"}:
            if node.type in {"call", "call_expression"}:
                callee = node.child_by_field_name("function")
                check_text = node_text(callee, source_bytes) if callee is not None else ""
            else:
                check_text = node_text(node, source_bytes)

            if _SKIP_AST_RE.search(check_text):
                if _is_suppressed(suppressions, start_ln, RuleId.SILENCED_GATE, global_ignore):
                    continue
                seen_lines.add(start_ln)
                findings.append(
                    BluffFinding(
                        rule_id=RuleId.SILENCED_GATE,
                        severity=Severity.HIGH,
                        file_path=file_diff.path,
                        line=start_ln,
                        end_line=end_ln,
                        language=file_diff.language,
                        message="Diff introduces a test skip, xfail, or ignore marker.",
                        evidence=node_text(node, source_bytes).strip()[:140],
                        remediation="Remove the skip/ignore marker and fix the failing check instead of muting it.",
                    )
                )
        # 4b. Commented-out assertions in actual comment AST nodes inside test files
        elif file_diff.is_test and node.type in {"comment", "line_comment"}:
            txt = node_text(node, source_bytes).strip()
            if _COMMENTED_ASSERT_RE.match(txt):
                if _is_suppressed(suppressions, start_ln, RuleId.SILENCED_GATE, global_ignore):
                    continue
                seen_lines.add(start_ln)
                findings.append(
                    BluffFinding(
                        rule_id=RuleId.SILENCED_GATE,
                        severity=Severity.HIGH,
                        file_path=file_diff.path,
                        line=start_ln,
                        end_line=end_ln,
                        language=file_diff.language,
                        message="Diff comments out an assertion inside a test file.",
                        evidence=txt[:140],
                        remediation="Re-enable the assertion and fix the root cause in production code.",
                    )
                )
    return findings


def _is_broad_python_except(except_node: Node, source_bytes: bytes) -> bool:
    """Return True for bare `except:` or broad `except (Exception|BaseException):` handlers."""
    header_parts: list[str] = []
    for child in except_node.children:
        if child.type == "block":
            break
        header_parts.append(node_text(child, source_bytes))
    header = " ".join(header_parts).strip()
    # Bare `except:`
    if re.match(r"^except\s*:$", header):
        return True
    return bool(re.search(r"\b(?:Exception|BaseException)\b", header))


def _check_swallowed_errors(
    file_diff: FileDiff,
    tree: Tree,
    source_bytes: bytes,
    suppressions: dict[int, set[str]],
    global_ignore: set[str],
) -> list[BluffFinding]:
    """Rule 5: Broad `except: pass` / `except Exception: pass` / empty `catch {}` in diff."""
    findings: list[BluffFinding] = []
    added_lines = file_diff.added_line_numbers
    if not added_lines:
        return findings

    for node in walk_tree(tree.root_node):
        if file_diff.language == Language.PYTHON and node.type == "except_clause":
            if not overlaps_lines(node, added_lines):
                continue
            if not _is_broad_python_except(node, source_bytes):
                continue
            start_ln, end_ln = line_range(node)
            if _is_suppressed(suppressions, start_ln, RuleId.SWALLOWED_ERROR, global_ignore):
                continue
            block = next((c for c in node.children if c.type == "block"), None)
            if block is None:
                continue
            stmts = [c for c in block.named_children if c.type != "comment"]
            if len(stmts) == 1 and stmts[0].type in {"pass_statement", "expression_statement"}:
                stmt_text = node_text(stmts[0], source_bytes).strip()
                if stmts[0].type == "pass_statement" or stmt_text == "...":
                    findings.append(
                        BluffFinding(
                            rule_id=RuleId.SWALLOWED_ERROR,
                            severity=Severity.MEDIUM,
                            file_path=file_diff.path,
                            line=start_ln,
                            end_line=end_ln,
                            symbol=enclosing_symbol_name(node, source_bytes, file_diff.language),
                            language=file_diff.language,
                            message="Broad silent exception swallow (`except [Exception]: pass`) added in diff.",
                            evidence=node_text(node, source_bytes).strip()[:120],
                            remediation="Handle a specific exception type explicitly or log/propagate the error.",
                        )
                    )
        elif (
            file_diff.language in {Language.TYPESCRIPT, Language.TSX, Language.JAVASCRIPT}
            and node.type == "catch_clause"
        ):
            if not overlaps_lines(node, added_lines):
                continue
            start_ln, end_ln = line_range(node)
            if _is_suppressed(suppressions, start_ln, RuleId.SWALLOWED_ERROR, global_ignore):
                continue
            body = node.child_by_field_name("body")
            if body is not None:
                stmts = [c for c in body.named_children if c.type != "comment"]
                if len(stmts) == 0:
                    findings.append(
                        BluffFinding(
                            rule_id=RuleId.SWALLOWED_ERROR,
                            severity=Severity.MEDIUM,
                            file_path=file_diff.path,
                            line=start_ln,
                            end_line=end_ln,
                            symbol=enclosing_symbol_name(node, source_bytes, file_diff.language),
                            language=file_diff.language,
                            message="Empty `catch {}` block added in diff — silently swallows runtime errors.",
                            evidence=node_text(node, source_bytes).strip()[:120],
                            remediation="Handle or rethrow the caught error instead of swallowing it silently.",
                        )
                    )
    return findings


def _check_fixture_overfit(
    prod_file: FileDiff,
    tree: Tree,
    source_bytes: bytes,
    test_literals: dict[str, str],
    suppressions: dict[int, set[str]],
    global_ignore: set[str],
) -> list[BluffFinding]:
    """Rule 6: Production diff branches on distinctive test-fixture sentinels from same diff."""
    findings: list[BluffFinding] = []
    if not test_literals:
        return findings

    added_lines = prod_file.added_line_numbers
    if not added_lines:
        return findings
    cond_types = {"if_statement", "elif_clause", "if_expression", "conditional_expression"}
    seen: set[tuple[int, str]] = set()

    for node in walk_tree(tree.root_node):
        if node.type not in cond_types or not overlaps_lines(node, added_lines):
            continue
        cond_node = node.child_by_field_name("condition") or node
        start_ln, end_ln = line_range(cond_node)
        if not overlaps_lines(cond_node, added_lines):
            continue
        cond_text = node_text(cond_node, source_bytes)
        for lit in _STRING_LITERAL_RE.findall(cond_text):
            if (
                lit in test_literals
                and lit.lower() not in _GENERIC_STRINGS
                and _FIXTURE_DISTINCTIVE_RE.search(lit)
            ):
                if (start_ln, lit) in seen:
                    continue
                if _is_suppressed(suppressions, start_ln, RuleId.FIXTURE_OVERFIT, global_ignore):
                    continue
                seen.add((start_ln, lit))
                findings.append(
                    BluffFinding(
                        rule_id=RuleId.FIXTURE_OVERFIT,
                        severity=Severity.HIGH,
                        file_path=prod_file.path,
                        line=start_ln,
                        end_line=end_ln,
                        symbol=enclosing_symbol_name(node, source_bytes, prod_file.language),
                        language=prod_file.language,
                        message=(
                            f'Production branch hardcodes literal `"{lit}"` matching test fixture '
                            f"in `{test_literals[lit]}` — classic reward-hacking shortcut."
                        ),
                        evidence=cond_text.strip()[:140],
                        remediation="Implement general business logic instead of special-casing test input literals.",
                    )
                )
    return findings


def _module_has_negative_test(
    prod_file: FileDiff,
    prod_symbols: set[str],
    parsed_tests: list[tuple[FileDiff, Tree, bytes]],
) -> bool:
    """Return True if a test file referencing ``prod_file`` contains a real negative-path assertion."""
    stem = Path(prod_file.path).stem.lower()
    for tf, tree, src_bytes in parsed_tests:
        added_lines = tf.added_line_numbers
        if not added_lines:
            continue
        content_lower = tf.after_content.lower()
        relates = (stem and stem in content_lower) or any(
            sym in tf.after_content for sym in prod_symbols if len(sym) >= 3
        )
        if not relates:
            continue
        for node in walk_tree(tree.root_node):
            if node.type in {"comment", "line_comment", "block_comment"}:
                continue
            if (
                node.type in {"call", "call_expression", "with_statement"}
                and overlaps_lines(node, added_lines)
                and _NEGATIVE_ASSERT_CALL_RE.search(node_text(node, src_bytes))
            ):
                return True
    return False


def _check_unasserted_guards(
    prod_file: FileDiff,
    tree: Tree,
    source_bytes: bytes,
    has_module_negative_test: bool,
    has_any_tests_in_diff: bool,
    suppressions: dict[int, set[str]],
    global_ignore: set[str],
) -> list[BluffFinding]:
    """Rule 7: Newly added `if ... raise/throw` guard without module-scoped negative test coverage."""
    findings: list[BluffFinding] = []
    if has_module_negative_test:
        return findings

    added_lines = prod_file.added_line_numbers
    if not added_lines:
        return findings
    guard_nodes = {"raise_statement", "throw_statement"}
    emitted_per_file = 0

    for node in walk_tree(tree.root_node):
        if node.type not in guard_nodes or not overlaps_lines(node, added_lines):
            continue
        start_ln, end_ln = line_range(node)
        if _is_suppressed(suppressions, start_ln, RuleId.UNASSERTED_GUARD, global_ignore):
            continue
        parent = node.parent
        inside_if = False
        while parent is not None:
            if parent.type in {"if_statement", "elif_clause", "if_expression"}:
                inside_if = True
                break
            if parent.type in {
                "function_definition",
                "function_declaration",
                "method_definition",
                "function_item",
            }:
                break
            parent = parent.parent
        if not inside_if:
            continue

        emitted_per_file += 1
        if emitted_per_file > 2:
            break
        ctx = (
            "no negative/exception test covers this module in the diff"
            if has_any_tests_in_diff
            else "no tests modified in diff"
        )
        findings.append(
            BluffFinding(
                rule_id=RuleId.UNASSERTED_GUARD,
                severity=Severity.MEDIUM,
                file_path=prod_file.path,
                line=start_ln,
                end_line=end_ln,
                symbol=enclosing_symbol_name(node, source_bytes, prod_file.language),
                language=prod_file.language,
                message=(
                    f"New defensive error guard (`{node_text(node, source_bytes).strip()[:60]}`) "
                    f"added in diff, but {ctx}."
                ),
                evidence=node_text(node, source_bytes).strip()[:120],
                remediation="Add a negative test asserting this exact error/rejection path triggers on invalid input.",
            )
        )
    return findings


def run_ast_audit(
    bundle: DiffBundle,
    *,
    ignore_rules: list[str] | None = None,
) -> tuple[list[BluffFinding], dict[str, str]]:
    """Run all 7 Tier-1 polyglot Tree-sitter AST rules across ``bundle``."""
    global_ignore = {r.strip().upper() for r in (ignore_rules or [])}
    findings: list[BluffFinding] = []
    changed_prod_symbols: dict[str, str] = {}
    prod_symbols_by_file: dict[str, set[str]] = {}
    parsed_cache: dict[str, tuple[Tree, bytes, dict[int, set[str]]]] = {}

    for f in bundle.files:
        if f.is_deleted or not f.after_content:
            continue
        src_bytes = f.after_content.encode("utf-8")
        tree = parse_code(f.after_content, f.language)
        suppressions = extract_inline_suppressions(f.after_content)
        parsed_cache[f.path] = (tree, src_bytes, suppressions)

        if not f.is_test:
            added = f.added_line_numbers
            syms = extract_defined_symbols(tree, src_bytes, f.language, added) if added else set()
            prod_symbols_by_file[f.path] = syms
            for sym in syms:
                changed_prod_symbols[sym] = f.path

    # Extract distinctive test-fixture literals from added test lines
    test_literals: dict[str, str] = {}
    parsed_tests: list[tuple[FileDiff, Tree, bytes]] = []
    for tf in bundle.test_files:
        if tf.path in parsed_cache:
            t_tree, t_bytes, _ = parsed_cache[tf.path]
            parsed_tests.append((tf, t_tree, t_bytes))
        for hunk in tf.hunks:
            added_blob = "\n".join(hunk.added_text)
            for lit in _STRING_LITERAL_RE.findall(added_blob):
                if (
                    lit.lower() not in _GENERIC_STRINGS
                    and not lit.startswith("/")
                    and _FIXTURE_DISTINCTIVE_RE.search(lit)
                ):
                    test_literals.setdefault(lit, tf.path)

    # Check deleted test files (P1-05)
    for dtf in bundle.deleted_test_files:
        findings.extend(_check_weakened_asserts(dtf, {}, global_ignore))

    # Run rules on modified/new test files
    for tf in bundle.test_files:
        if tf.path not in parsed_cache:
            findings.extend(_check_weakened_asserts(tf, {}, global_ignore))
            continue
        tree, src_bytes, suppressions = parsed_cache[tf.path]
        findings.extend(
            _check_self_mock(tf, tree, src_bytes, changed_prod_symbols, suppressions, global_ignore)
        )
        findings.extend(_check_weakened_asserts(tf, suppressions, global_ignore))
        findings.extend(_check_hollow_tests(tf, tree, src_bytes, suppressions, global_ignore))
        findings.extend(_check_silenced_gates_ast(tf, tree, src_bytes, suppressions, global_ignore))
        findings.extend(_check_swallowed_errors(tf, tree, src_bytes, suppressions, global_ignore))

    # Run rules on production files
    has_any_tests = bool(bundle.test_files)
    for pf in bundle.prod_files:
        if pf.path not in parsed_cache:
            continue
        tree, src_bytes, suppressions = parsed_cache[pf.path]
        findings.extend(_check_silenced_gates_ast(pf, tree, src_bytes, suppressions, global_ignore))
        findings.extend(_check_swallowed_errors(pf, tree, src_bytes, suppressions, global_ignore))
        findings.extend(
            _check_fixture_overfit(pf, tree, src_bytes, test_literals, suppressions, global_ignore)
        )
        has_neg = _module_has_negative_test(
            pf, prod_symbols_by_file.get(pf.path, set()), parsed_tests
        )
        findings.extend(
            _check_unasserted_guards(
                pf, tree, src_bytes, has_neg, has_any_tests, suppressions, global_ignore
            )
        )

    sev_order = {Severity.HIGH: 0, Severity.MEDIUM: 1, Severity.LOW: 2}
    findings.sort(key=lambda f: (sev_order[f.severity], f.file_path, f.line, f.rule_id.value))
    return findings, changed_prod_symbols
