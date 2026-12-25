"""SARIF 2.1.0 exporter for native GitHub Code Scanning & PR merge gates."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from greenbluff import __version__
from greenbluff.core.models import AuditReport, RuleId, Severity

_SARIF_LEVEL: dict[Severity, str] = {
    Severity.HIGH: "error",
    Severity.MEDIUM: "warning",
    Severity.LOW: "note",
}

_RULE_DESCRIPTIONS: dict[RuleId, str] = {
    RuleId.SELF_MOCK: "Test mocks or patches a production symbol modified in the same diff.",
    RuleId.WEAKENED_ASSERT: "Diff weakens or deletes assertions inside modified test hunks.",
    RuleId.HOLLOW_TEST: "New or modified test executes without any assertion or exception check.",
    RuleId.SILENCED_GATE: "Diff adds test skips, xfail/ignore markers, or CI bypasses.",
    RuleId.SWALLOWED_ERROR: "Diff introduces silent exception swallowing (`except: pass` / empty `catch {}`).",
    RuleId.FIXTURE_OVERFIT: "Production code branches on literal test-fixture sentinel values.",
    RuleId.UNASSERTED_GUARD: "New defensive error guard added without negative test coverage in diff.",
    RuleId.SURVIVING_MUTANT: "Semantic diff mutant survived impacted test execution (tests stayed green).",
}


def build_sarif(report: AuditReport) -> dict[str, Any]:
    """Convert an ``AuditReport`` into a valid SARIF 2.1.0 dictionary."""
    rules = [
        {
            "id": rid.value,
            "name": rid.value,
            "shortDescription": {"text": desc},
            "helpUri": "https://github.com/krishna-bairagi/greenbluff#rules",
        }
        for rid, desc in _RULE_DESCRIPTIONS.items()
    ]

    results: list[dict[str, Any]] = []
    for f in report.findings:
        msg = f.message
        if f.proof_diff:
            msg += f"\n\nSurviving mutant diff:\n{f.proof_diff}"
        results.append(
            {
                "ruleId": f.rule_id.value,
                "level": _SARIF_LEVEL[f.severity],
                "message": {"text": msg},
                "locations": [
                    {
                        "physicalLocation": {
                            "artifactLocation": {"uri": f.file_path},
                            "region": {
                                "startLine": max(1, f.line),
                                "endLine": max(1, f.end_line or f.line),
                            },
                        }
                    }
                ],
                "properties": {
                    "tier": f.tier,
                    "symbol": f.symbol,
                    "remediation": f.remediation,
                },
            }
        )

    return {
        "$schema": "https://json.schemastore.org/sarif-2.1.0.json",
        "version": "2.1.0",
        "runs": [
            {
                "tool": {
                    "driver": {
                        "name": "greenbluff",
                        "version": __version__,
                        "informationUri": "https://github.com/krishna-bairagi/greenbluff",
                        "rules": rules,
                    }
                },
                "invocations": [
                    {
                        "executionSuccessful": True,
                        "properties": {
                            "truth_score": report.truth_score,
                            "verdict": report.verdict.value,
                            "scope": report.scope_label,
                        },
                    }
                ],
                "results": results,
            }
        ],
    }


def write_sarif(report: AuditReport, output_path: str | Path) -> Path:
    """Write SARIF 2.1.0 JSON report to ``output_path``."""
    target = Path(output_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(build_sarif(report), indent=2) + "\n", encoding="utf-8")
    return target
