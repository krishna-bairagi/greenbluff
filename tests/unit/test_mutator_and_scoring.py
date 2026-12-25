"""Unit tests for semantic diff mutant generation, syntax validation, and Truth Score."""

from __future__ import annotations

from greenbluff.core.models import (
    BluffFinding,
    DiffHunk,
    FileDiff,
    Language,
    MutantKind,
    MutationSummary,
    RuleId,
    Severity,
    Verdict,
)
from greenbluff.core.scoring import compute_truth_score
from greenbluff.mutator.generator import apply_mutant, build_proof_diff, generate_mutants_for_file
from greenbluff.parsers.treesitter import has_syntax_errors


def _prod(path: str, code: str, lang: Language, added: list[int] | None = None) -> FileDiff:
    lines = code.splitlines()
    added_lns = added if added is not None else list(range(1, len(lines) + 1))
    return FileDiff(
        path=path,
        language=lang,
        is_test=False,
        after_content=code,
        hunks=[
            DiffHunk(
                old_start=1,
                old_count=0,
                new_start=1,
                new_count=len(lines),
                added_lines=added_lns,
                added_text=[lines[i - 1] for i in added_lns if 1 <= i <= len(lines)],
            )
        ],
    )


def test_python_mutants_cover_guards_raises_booleans_and_skip_logging() -> None:
    code = (
        "import logging\n"
        "logger = logging.getLogger(__name__)\n\n"
        "def check_limit(amount: int, is_vip: bool) -> bool:\n"
        "    logger.info('checking %s', amount > 0)\n"
        "    if amount > 1000 and not is_vip:\n"
        "        raise PermissionError('too large')\n"
        "    if amount == 0:\n"
        "        return False\n"
        "    return True\n"
    )
    mutants = generate_mutants_for_file(_prod("limits.py", code, Language.PYTHON), max_per_file=10)
    kinds = {m.kind for m in mutants}
    assert MutantKind.DROP_GUARD in kinds
    assert MutantKind.REMOVE_RAISE in kinds
    assert MutantKind.FLIP_RETURN_BOOL in kinds
    # Logging line (line 5) must NEVER be mutated!
    assert all(m.line != 5 for m in mutants)
    # Every single mutant must be valid syntax!
    for m in mutants:
        mutated = apply_mutant(code, m)
        assert not has_syntax_errors(mutated, Language.PYTHON), f"Invalid syntax for {m}"
        diff = build_proof_diff(code, m)
        assert "--- a/limits.py" in diff
        assert "+++ b/limits.py" in diff


def test_typescript_and_go_mutants_are_syntax_valid() -> None:
    ts_code = (
        "export function canWithdraw(amount: number, role: string): boolean {\n"
        "  if (amount > 500 && role !== 'admin') {\n"
        "    throw new Error('denied');\n"
        "  }\n"
        "  return true;\n"
        "}\n"
    )
    ts_muts = generate_mutants_for_file(_prod("withdraw.ts", ts_code, Language.TYPESCRIPT))
    assert len(ts_muts) >= 3
    for m in ts_muts:
        assert not has_syntax_errors(apply_mutant(ts_code, m), Language.TYPESCRIPT)

    go_code = (
        "package bank\n\n"
        "func CanWithdraw(amount int, isAdmin bool) bool {\n"
        "    if amount > 500 && !isAdmin {\n"
        "        return false\n"
        "    }\n"
        "    return true\n"
        "}\n"
    )
    go_muts = generate_mutants_for_file(_prod("withdraw.go", go_code, Language.GO))
    assert len(go_muts) >= 2
    for m in go_muts:
        assert not has_syntax_errors(apply_mutant(go_code, m), Language.GO)


def test_truth_score_thresholds_and_verdicts() -> None:
    score_skip, verdict_skip = compute_truth_score([], MutationSummary(), files_audited=0)
    assert score_skip == 100 and verdict_skip == Verdict.SKIPPED

    score_ok, verdict_ok = compute_truth_score(
        [], MutationSummary(attempted=3, killed=3, survived=0), files_audited=2
    )
    assert score_ok == 100 and verdict_ok == Verdict.TRUSTED

    bluff_findings = [
        BluffFinding(
            rule_id=RuleId.SELF_MOCK,
            severity=Severity.HIGH,
            file_path="test_x.py",
            line=10,
            message="self mock",
        ),
        BluffFinding(
            rule_id=RuleId.SURVIVING_MUTANT,
            severity=Severity.HIGH,
            file_path="x.py",
            line=5,
            message="survived",
            tier=2,
        ),
    ]
    score_bluff, verdict_bluff = compute_truth_score(
        bluff_findings,
        MutationSummary(attempted=2, killed=0, survived=2),
        files_audited=2,
    )
    assert score_bluff < 60
    assert verdict_bluff == Verdict.BLUFF
