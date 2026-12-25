"""Main greenbluff audit orchestrator."""

from __future__ import annotations

import time
from pathlib import Path

from greenbluff.ast_rules.engine import run_ast_audit
from greenbluff.core.models import AuditConfig, AuditReport
from greenbluff.core.scoring import compute_truth_score
from greenbluff.gitops.scope import find_repo_root, load_config, resolve_diff_scope
from greenbluff.runner.shadow import run_shadow_mutations


def audit_repository(
    repo_path: str | Path = ".",
    *,
    config: AuditConfig | None = None,
    diff_range: str | None = None,
    staged_only: bool = False,
) -> AuditReport:
    """Run the complete Tier-1 AST + Tier-2 Shadow Mutation audit on a Git repository."""
    t0 = time.perf_counter()
    root = find_repo_root(repo_path)
    cfg = config if config is not None else load_config(root)

    bundle = resolve_diff_scope(
        root,
        diff_range=diff_range,
        staged_only=staged_only,
        recent_commits=cfg.recent_commits,
        ignore_patterns=cfg.ignore_paths,
    )

    ast_findings, changed_symbols = run_ast_audit(bundle, ignore_rules=cfg.ignore_rules)
    mutation_summary, mutant_findings = run_shadow_mutations(bundle, cfg)

    all_findings = [*ast_findings, *mutant_findings]
    score, verdict = compute_truth_score(
        all_findings,
        mutation_summary,
        files_audited=len(bundle.files),
    )

    total_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    return AuditReport(
        repo_root=str(root),
        scope_kind=bundle.scope_kind,
        scope_label=bundle.scope_label,
        truth_score=score,
        verdict=verdict,
        files_audited=len(bundle.files),
        prod_files_audited=len(bundle.prod_files),
        test_files_audited=len(bundle.test_files),
        skipped_files=bundle.skipped_files,
        findings=all_findings,
        mutation=mutation_summary,
        duration_ms=total_ms,
        metadata={
            "base_ref": bundle.base_ref,
            "head_ref": bundle.head_ref,
            "changed_prod_symbols": sorted(changed_symbols.keys()),
        },
    )
