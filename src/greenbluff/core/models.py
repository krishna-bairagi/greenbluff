"""Strictly typed data models for greenbluff AST auditing and diff-scoped mutation."""

from __future__ import annotations

from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field


class Language(StrEnum):
    """Supported polyglot Tree-sitter languages."""

    PYTHON = "python"
    TYPESCRIPT = "typescript"
    TSX = "tsx"
    JAVASCRIPT = "javascript"
    GO = "go"
    RUST = "rust"
    UNKNOWN = "unknown"


class RuleId(StrEnum):
    """Deterministic reward-hacking and test-bluff rule identifiers."""

    SELF_MOCK = "SELF_MOCK"
    WEAKENED_ASSERT = "WEAKENED_ASSERT"
    HOLLOW_TEST = "HOLLOW_TEST"
    SILENCED_GATE = "SILENCED_GATE"
    SWALLOWED_ERROR = "SWALLOWED_ERROR"
    FIXTURE_OVERFIT = "FIXTURE_OVERFIT"
    UNASSERTED_GUARD = "UNASSERTED_GUARD"
    SURVIVING_MUTANT = "SURVIVING_MUTANT"


class Severity(StrEnum):
    """Finding severity level."""

    HIGH = "HIGH"
    MEDIUM = "MEDIUM"
    LOW = "LOW"


class Verdict(StrEnum):
    """Overall diff verification trustworthiness verdict."""

    TRUSTED = "TRUSTED"
    SUSPECT = "SUSPECT"
    BLUFF = "BLUFF"
    SKIPPED = "SKIPPED"


class ScopeKind(StrEnum):
    """How the audited diff scope was resolved via the zero-bounce waterfall."""

    EXPLICIT_RANGE = "explicit_range"
    STAGED = "staged"
    WORKING_TREE = "working_tree"
    FEATURE_BRANCH = "feature_branch"
    RECENT_COMMITS = "recent_commits"
    INITIAL_COMMIT = "initial_commit"
    EXPLICIT_FILES = "explicit_files"


class MutantKind(StrEnum):
    """Semantic diff-scoped mutation operators (zero equivalent-mutant spam)."""

    INVERT_GUARD = "INVERT_GUARD"
    DROP_GUARD = "DROP_GUARD"
    REMOVE_RAISE = "REMOVE_RAISE"
    FLIP_RETURN_BOOL = "FLIP_RETURN_BOOL"
    BOUNDARY_SHIFT = "BOUNDARY_SHIFT"


class MutantOutcome(StrEnum):
    """Result of executing an impacted test suite against a single diff mutant."""

    KILLED = "KILLED"
    SURVIVED = "SURVIVED"
    TIMEOUT = "TIMEOUT"
    RUNNER_ERROR = "RUNNER_ERROR"
    SKIPPED_ENV_OFFLINE = "SKIPPED_ENV_OFFLINE"
    SKIPPED_BUDGET = "SKIPPED_BUDGET"
    INVALID_SYNTAX = "INVALID_SYNTAX"


class MutationStatus(StrEnum):
    """Honest completeness status of Tier-2 shadow mutation verification."""

    VERIFIED = "VERIFIED"  # All selected mutants ran to conclusive kill/survive verdicts
    PARTIAL = "PARTIAL"  # Some mutants evaluated, others skipped/timed out/errored
    INCONCLUSIVE = "INCONCLUSIVE"  # Baseline failed, timed out, or all mutants errored
    UNVERIFIED = "UNVERIFIED"  # No impacted tests or no local runner found
    STATIC_ONLY = "STATIC_ONLY"  # Mutation disabled via config/--no-mutate
    SKIPPED = "SKIPPED"  # No mutable semantic hunks in diff


class DiffHunk(BaseModel):
    """A single unified diff hunk with 1-indexed line coordinates."""

    old_start: int
    old_count: int
    new_start: int
    new_count: int
    added_lines: list[int] = Field(default_factory=list)
    removed_lines: list[int] = Field(default_factory=list)
    added_text: list[str] = Field(default_factory=list)
    removed_text: list[str] = Field(default_factory=list)


class FileDiff(BaseModel):
    """A changed file within the audited diff scope."""

    path: str
    old_path: str = ""
    language: Language
    is_test: bool = False
    is_new_file: bool = False
    is_deleted: bool = False
    before_content: str = ""
    after_content: str = ""
    hunks: list[DiffHunk] = Field(default_factory=list)

    @property
    def added_line_numbers(self) -> set[int]:
        lines: set[int] = set()
        for h in self.hunks:
            lines.update(h.added_lines)
        return lines

    @property
    def removed_line_numbers(self) -> set[int]:
        lines: set[int] = set()
        for h in self.hunks:
            lines.update(h.removed_lines)
        return lines


class DiffBundle(BaseModel):
    """Resolved diff scope ready for Tier-1 AST and Tier-2 mutation engines."""

    repo_root: str
    scope_kind: ScopeKind
    scope_label: str
    base_ref: str = ""
    head_ref: str = "WORKTREE"
    files: list[FileDiff] = Field(default_factory=list)
    skipped_files: list[str] = Field(default_factory=list)

    @property
    def prod_files(self) -> list[FileDiff]:
        return [f for f in self.files if not f.is_test and not f.is_deleted]

    @property
    def test_files(self) -> list[FileDiff]:
        return [f for f in self.files if f.is_test and not f.is_deleted]

    @property
    def deleted_test_files(self) -> list[FileDiff]:
        return [f for f in self.files if f.is_test and f.is_deleted]


class BluffFinding(BaseModel):
    """A single deterministic reward-hacking or surviving-mutant finding."""

    rule_id: RuleId
    severity: Severity
    file_path: str
    line: int
    end_line: int | None = None
    symbol: str = ""
    language: Language = Language.UNKNOWN
    message: str
    evidence: str = ""
    remediation: str = ""
    proof_diff: str = ""
    tier: int = 1  # 1 = AST static engine, 2 = live shadow mutation proof


class MutantSpec(BaseModel):
    """A concrete candidate byte-range mutation generated on an added/changed line."""

    mutant_id: str
    kind: MutantKind
    file_path: str
    line: int
    start_byte: int
    end_byte: int
    original_code: str
    mutated_code: str
    symbol: str = ""
    description: str = ""
    priority: int = 10


class BaselineProbeResult(BaseModel):
    """Outcome of running impacted test files unmodified before any mutation."""

    test_files: list[str] = Field(default_factory=list)
    runner: str = ""
    command: list[str] = Field(default_factory=list)
    passed: bool = False
    duration_ms: float = 0.0
    reason: str = ""


class MutantResult(BaseModel):
    """Execution outcome of a single mutant against its impacted test runner."""

    spec: MutantSpec
    outcome: MutantOutcome
    duration_ms: float = 0.0
    test_files: list[str] = Field(default_factory=list)
    proof_diff: str = ""
    runner_output_excerpt: str = ""


class MutationSummary(BaseModel):
    """Aggregated Tier-2 shadow-worktree mutation execution metrics."""

    enabled: bool = True
    status: MutationStatus = MutationStatus.SKIPPED
    attempted: int = 0
    killed: int = 0
    survived: int = 0
    timeouts: int = 0
    runner_errors: int = 0
    skipped_offline: int = 0
    skipped_budget: int = 0
    invalid_syntax: int = 0
    total_duration_ms: float = 0.0
    probes: list[BaselineProbeResult] = Field(default_factory=list)
    results: list[MutantResult] = Field(default_factory=list)
    note: str = ""


class AuditConfig(BaseModel):
    """Runtime configuration loaded from CLI flags and optional .greenbluff.toml."""

    mutate: bool = True
    budget_seconds: float = 4.5
    baseline_timeout_seconds: float = 2.0
    mutant_timeout_seconds: float = 2.0
    max_mutants: int = 6
    recent_commits: int = 5
    fail_below_score: int = 75
    ignore_paths: list[str] = Field(default_factory=list)
    ignore_rules: list[str] = Field(default_factory=list)
    test_command: str | None = None


class AuditReport(BaseModel):
    """Complete deterministic output of a greenbluff run."""

    schema_version: str = "greenbluff/v1"
    repo_root: str
    scope_kind: ScopeKind
    scope_label: str
    truth_score: int
    verdict: Verdict
    files_audited: int
    prod_files_audited: int
    test_files_audited: int
    skipped_files: list[str] = Field(default_factory=list)
    findings: list[BluffFinding] = Field(default_factory=list)
    mutation: MutationSummary = Field(default_factory=MutationSummary)
    duration_ms: float = 0.0
    metadata: dict[str, Any] = Field(default_factory=dict)
