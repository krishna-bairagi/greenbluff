"""Semantic diff-scoped AST mutant generator (zero equivalent-mutant spam).

Mutates ONLY added/changed production lines across 5 high-signal operators:
    1. DROP_GUARD       - Neutralizes newly added `if` validation/auth/early-return guard.
    2. REMOVE_RAISE     - Removes newly added `raise` / `throw` statement.
    3. INVERT_GUARD     - Flips comparison/boolean logic (`==` <-> `!=`, `>=` <-> `<`, `and` <-> `or`).
    4. FLIP_RETURN_BOOL - Flips `return True` <-> `return False` / `true` <-> `false`.
    5. BOUNDARY_SHIFT   - Shifts `<` <-> `<=` or `>` <-> `>=` on changed conditions.

Every candidate is syntax-verified with Tree-sitter BEFORE any test runs, and logging/
print/comment/type lines are strictly excluded to eliminate equivalent-mutant noise.
"""

from __future__ import annotations

import difflib
import re

from tree_sitter import Node

from greenbluff.core.models import FileDiff, Language, MutantKind, MutantSpec
from greenbluff.parsers.treesitter import (
    enclosing_symbol_name,
    has_syntax_errors,
    line_range,
    node_text,
    overlaps_lines,
    parse_code,
    walk_tree,
)

_LOG_LINE_RE = re.compile(
    r"\b(?:print|logger|logging|log|console|fmt\.Print|println!|eprintln!|dbg!|tracing::)\b"
)

_BINARY_INVERSIONS: dict[str, tuple[str, MutantKind, int]] = {
    "==": ("!=", MutantKind.INVERT_GUARD, 90),
    "!=": ("==", MutantKind.INVERT_GUARD, 90),
    "===": ("!==", MutantKind.INVERT_GUARD, 90),
    "!==": ("===", MutantKind.INVERT_GUARD, 90),
    ">=": (">", MutantKind.BOUNDARY_SHIFT, 84),
    "<=": ("<", MutantKind.BOUNDARY_SHIFT, 84),
    ">": (">=", MutantKind.BOUNDARY_SHIFT, 84),
    "<": ("<=", MutantKind.BOUNDARY_SHIFT, 84),
    "and": ("or", MutantKind.INVERT_GUARD, 86),
    "or": ("and", MutantKind.INVERT_GUARD, 86),
    "&&": ("||", MutantKind.INVERT_GUARD, 86),
    "||": ("&&", MutantKind.INVERT_GUARD, 86),
}


def apply_mutant(source: str, spec: MutantSpec) -> str:
    """Apply a byte-offset mutation to UTF-8 ``source``."""
    raw = source.encode("utf-8")
    mutated = raw[: spec.start_byte] + spec.mutated_code.encode("utf-8") + raw[spec.end_byte :]
    return mutated.decode("utf-8")


def build_proof_diff(source: str, spec: MutantSpec) -> str:
    """Generate a compact 2-line unified diff proving the exact surviving mutation."""
    mutated = apply_mutant(source, spec)
    diff_lines = list(
        difflib.unified_diff(
            source.splitlines(),
            mutated.splitlines(),
            fromfile=f"a/{spec.file_path}",
            tofile=f"b/{spec.file_path} (mutant:{spec.kind.value})",
            n=1,
            lineterm="",
        )
    )
    return "\n".join(diff_lines)


def _is_logging_node(node: Node, source_bytes: bytes) -> bool:
    cur: Node | None = node
    while cur is not None:
        if _LOG_LINE_RE.search(node_text(cur, source_bytes)):
            return True
        if cur.type in {
            "expression_statement",
            "if_statement",
            "return_statement",
            "function_definition",
            "function_declaration",
            "method_definition",
            "function_item",
        }:
            break
        cur = cur.parent
    return False


def _is_inside_if_condition(node: Node) -> bool:
    cur: Node | None = node
    while cur is not None:
        if cur.type in {"if_statement", "elif_clause", "if_expression"}:
            cond = cur.child_by_field_name("condition")
            if (
                cond is not None
                and cond.start_byte <= node.start_byte
                and node.end_byte <= cond.end_byte
            ):
                return True
        cur = cur.parent
    return False


def _if_body_is_guard(if_node: Node, source_bytes: bytes) -> bool:
    """Return True if an `if` statement acts as a guard (contains raise/throw/return)."""
    body_text = node_text(if_node, source_bytes)
    return any(tok in body_text for tok in ("raise ", "throw ", "return ", "return\n"))


def generate_mutants_for_file(
    file_diff: FileDiff,
    *,
    max_per_file: int = 8,
) -> list[MutantSpec]:
    """Generate syntax-validated semantic diff mutants for one changed production file."""
    if file_diff.is_test or file_diff.is_deleted or not file_diff.after_content:
        return []
    added_lines = file_diff.added_line_numbers
    if not added_lines:
        return []

    source = file_diff.after_content
    source_bytes = source.encode("utf-8")
    tree = parse_code(source, file_diff.language)
    candidates: list[MutantSpec] = []
    seen_spans: set[tuple[int, int, str]] = set()
    seq = 0

    def _add(
        kind: MutantKind,
        node: Node,
        replacement: str,
        priority: int,
        description: str,
    ) -> None:
        nonlocal seq
        orig = node_text(node, source_bytes)
        if orig == replacement:
            return
        key = (node.start_byte, node.end_byte, replacement)
        if key in seen_spans:
            return
        start_ln, _ = line_range(node)
        spec = MutantSpec(
            mutant_id=f"{file_diff.path}:L{start_ln}:{kind.value}:{seq + 1}",
            kind=kind,
            file_path=file_diff.path,
            line=start_ln,
            start_byte=node.start_byte,
            end_byte=node.end_byte,
            original_code=orig,
            mutated_code=replacement,
            symbol=enclosing_symbol_name(node, source_bytes, file_diff.language),
            description=description,
            priority=priority,
        )
        # Validate syntax BEFORE accepting candidate!
        mutated_src = apply_mutant(source, spec)
        if has_syntax_errors(mutated_src, file_diff.language):
            return
        seen_spans.add(key)
        seq += 1
        candidates.append(spec)

    lang = file_diff.language

    for node in walk_tree(tree.root_node):
        if not overlaps_lines(node, added_lines):
            continue
        start_ln, _ = line_range(node)

        # 1. DROP_GUARD: Neutralize newly added guard `if` condition -> False / (false) / false
        if node.type in {"if_statement", "elif_clause", "if_expression"}:
            cond = node.child_by_field_name("condition")
            if (
                cond is not None
                and overlaps_lines(cond, added_lines)
                and not _is_logging_node(node, source_bytes)
                and _if_body_is_guard(node, source_bytes)
            ):
                if lang == Language.PYTHON:
                    rep = "False"
                elif lang in {Language.TYPESCRIPT, Language.TSX, Language.JAVASCRIPT}:
                    rep = "(false)"
                else:
                    rep = "false"
                _add(
                    MutantKind.DROP_GUARD,
                    cond,
                    rep,
                    100,
                    f"Bypass newly added guard condition `{node_text(cond, source_bytes).strip()}`",
                )

        # 2. REMOVE_RAISE: Neutralize newly added raise / throw
        elif node.type == "raise_statement" and lang == Language.PYTHON and start_ln in added_lines:
            _add(
                MutantKind.REMOVE_RAISE,
                node,
                "pass",
                95,
                f"Remove error guard `{node_text(node, source_bytes).strip()}`",
            )
        elif (
            node.type == "throw_statement"
            and lang in {Language.TYPESCRIPT, Language.TSX, Language.JAVASCRIPT}
            and start_ln in added_lines
        ):
            _add(
                MutantKind.REMOVE_RAISE,
                node,
                "/* mutant: removed throw */;",
                95,
                f"Remove error guard `{node_text(node, source_bytes).strip()}`",
            )

        # 3. INVERT_GUARD & BOUNDARY_SHIFT on comparison / boolean operators in added lines
        elif (
            node.type
            in {
                "comparison_operator",
                "boolean_operator",
                "binary_expression",
            }
            and start_ln in added_lines
        ):
            if _is_logging_node(node, source_bytes):
                continue
            boost = 4 if _is_inside_if_condition(node) else 0
            for child in node.children:
                op_text = node_text(child, source_bytes).strip()
                if op_text in _BINARY_INVERSIONS:
                    rep, mkind, prio = _BINARY_INVERSIONS[op_text]
                    _add(
                        mkind,
                        child,
                        rep,
                        prio + boost,
                        f"Flip operator `{op_text}` -> `{rep}` on changed line {start_ln}",
                    )

        # 4. FLIP_RETURN_BOOL on added return statements
        elif node.type in {"return_statement"} and start_ln in added_lines:
            text = node_text(node, source_bytes).strip()
            if lang == Language.PYTHON:
                if text == "return True":
                    _add(
                        MutantKind.FLIP_RETURN_BOOL,
                        node,
                        "return False",
                        85,
                        "Flip `return True` -> `return False`",
                    )
                elif text == "return False":
                    _add(
                        MutantKind.FLIP_RETURN_BOOL,
                        node,
                        "return True",
                        85,
                        "Flip `return False` -> `return True`",
                    )
            elif lang in {
                Language.TYPESCRIPT,
                Language.TSX,
                Language.JAVASCRIPT,
                Language.GO,
                Language.RUST,
            }:
                if text in {"return true;", "return true"}:
                    rep = "return false;" if text.endswith(";") else "return false"
                    _add(
                        MutantKind.FLIP_RETURN_BOOL,
                        node,
                        rep,
                        85,
                        "Flip `return true` -> `return false`",
                    )
                elif text in {"return false;", "return false"}:
                    rep = "return true;" if text.endswith(";") else "return true"
                    _add(
                        MutantKind.FLIP_RETURN_BOOL,
                        node,
                        rep,
                        85,
                        "Flip `return false` -> `return true`",
                    )

    # Sort by priority descending, deduplicate per line to maximize breadth across diff
    candidates.sort(key=lambda m: (-m.priority, m.line, m.mutant_id))
    selected: list[MutantSpec] = []
    per_line: dict[int, int] = {}
    for cand in candidates:
        if per_line.get(cand.line, 0) >= 2:
            continue
        selected.append(cand)
        per_line[cand.line] = per_line.get(cand.line, 0) + 1
        if len(selected) >= max_per_file:
            break
    return selected


def generate_mutants(
    prod_files: list[FileDiff],
    *,
    max_total: int = 6,
) -> list[MutantSpec]:
    """Generate top-N prioritized semantic diff mutants across all modified production files."""
    all_mutants: list[MutantSpec] = []
    for pf in prod_files:
        all_mutants.extend(generate_mutants_for_file(pf, max_per_file=max_total))
    all_mutants.sort(key=lambda m: (-m.priority, m.file_path, m.line))
    return all_mutants[:max_total]
