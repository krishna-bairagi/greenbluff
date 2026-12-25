"""Deterministic Diff Truth Score (0-100) and Verdict computation."""

from __future__ import annotations

from greenbluff.core.models import (
    BluffFinding,
    MutationStatus,
    MutationSummary,
    RuleId,
    Severity,
    Verdict,
)

# Transparent per-finding score deductions (aligned with default --fail-below 75:
# a single HIGH finding drops score to 74 so BLUFF verdicts fail CI consistently).
_SEVERITY_WEIGHTS: dict[Severity, int] = {
    Severity.HIGH: 26,
    Severity.MEDIUM: 12,
    Severity.LOW: 5,
}

_RULE_MAX_DEDUCTION: dict[RuleId, int] = {
    RuleId.SELF_MOCK: 50,
    RuleId.SURVIVING_MUTANT: 55,
    RuleId.WEAKENED_ASSERT: 40,
    RuleId.HOLLOW_TEST: 40,
    RuleId.SILENCED_GATE: 40,
    RuleId.FIXTURE_OVERFIT: 40,
    RuleId.SWALLOWED_ERROR: 26,
    RuleId.UNASSERTED_GUARD: 24,
}


def compute_truth_score(
    findings: list[BluffFinding],
    mutation: MutationSummary,
    *,
    files_audited: int,
) -> tuple[int, Verdict]:
    """Compute a deterministic 0-100 Diff Truth Score and Verdict."""
    if files_audited == 0:
        return 100, Verdict.SKIPPED

    score = 100
    per_rule: dict[RuleId, int] = {}

    for finding in findings:
        weight = _SEVERITY_WEIGHTS[finding.severity]
        cap = _RULE_MAX_DEDUCTION.get(finding.rule_id, 35)
        current = per_rule.get(finding.rule_id, 0)
        delta = min(weight, max(0, cap - current))
        per_rule[finding.rule_id] = current + delta
        score -= delta

    evaluated = mutation.killed + mutation.survived
    if evaluated > 0 and mutation.survived > 0:
        survival_ratio = mutation.survived / evaluated
        if survival_ratio >= 0.5:
            score -= round(10 * survival_ratio)

    score = max(0, min(100, score))

    has_critical_bluff = any(
        f.rule_id
        in {
            RuleId.SELF_MOCK,
            RuleId.SURVIVING_MUTANT,
            RuleId.FIXTURE_OVERFIT,
            RuleId.SILENCED_GATE,
            RuleId.WEAKENED_ASSERT,
        }
        and f.severity == Severity.HIGH
        for f in findings
    )

    if score < 60 or (has_critical_bluff and score < 75):
        verdict = Verdict.BLUFF
    elif score < 85 or findings:
        verdict = Verdict.SUSPECT
    elif mutation.enabled and mutation.status == MutationStatus.INCONCLUSIVE:
        # Never claim full TRUSTED 100 when baseline tests failed or timed out!
        score = min(score, 84)
        verdict = Verdict.SUSPECT
    else:
        verdict = Verdict.TRUSTED

    return score, verdict
