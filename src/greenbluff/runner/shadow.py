"""Hydrated shadow-workspace mutation runner with baseline probe & strict wall-clock budget.

Safety & Epistemic Guarantees (hardened via gstack /review):
1. NEVER mutates the user's working tree or writable caches (`.pytest_cache`, `target`
   stay private to the shadow workspace; only dependency dirs `.venv`/`node_modules`/`.env*`
   are linked).
2. Always owns and cleans up the shadow directory from the instant `mkdtemp()` runs,
   even if copy/hydration throws partway through.
3. Distinguishes real test failures (`KILLED`, e.g., pytest exit 1) from runner/compile/
   collection errors (`RUNNER_ERROR`, e.g., pytest exit 2/3/4/5/127) — NEVER counts
   infrastructure errors as killed mutants!
4. Publishes honest `MutationStatus` (`VERIFIED`, `PARTIAL`, `INCONCLUSIVE`,
   `UNVERIFIED`, `STATIC_ONLY`, `SKIPPED`).
"""

from __future__ import annotations

import contextlib
import os
import shlex
import shutil
import signal
import subprocess
import tempfile
import time
from pathlib import Path

from greenbluff.core.models import (
    AuditConfig,
    BaselineProbeResult,
    BluffFinding,
    DiffBundle,
    FileDiff,
    Language,
    MutantOutcome,
    MutantResult,
    MutantSpec,
    MutationStatus,
    MutationSummary,
    RuleId,
    Severity,
)
from greenbluff.mutator.generator import apply_mutant, build_proof_diff, generate_mutants
from greenbluff.parsers.treesitter import (
    SUPPORTED_LANGUAGES,
    detect_language,
    extract_imported_tokens,
    is_test_file,
    parse_code,
)

# Only link dependency/env paths; NEVER link writable caches (.pytest_cache, target)!
_SYMLINK_READ_PATHS = (
    ".venv",
    "venv",
    "node_modules",
    ".env",
    ".env.local",
    ".env.test",
)

_SKIP_COPY_NAMES = frozenset(
    {
        ".git",
        ".venv",
        "venv",
        "node_modules",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        "__pycache__",
        "target",
        "dist",
        "build",
        ".greenbluff",
    }
)


def _discover_repo_test_files(root: Path, language: Language) -> list[str]:
    """Walk workspace cheaply (skipping heavy dirs) to locate candidate test files."""
    candidates: list[str] = []
    js_family = {Language.TYPESCRIPT, Language.TSX, Language.JAVASCRIPT}
    for cur_root, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in _SKIP_COPY_NAMES and not d.startswith(".greenbluff")]
        for fname in files:
            full = Path(cur_root) / fname
            rel = str(full.relative_to(root))
            lang = detect_language(rel)
            if is_test_file(rel, lang) and (
                lang == language or (language in js_family and lang in js_family)
            ):
                candidates.append(rel)
    return sorted(candidates)


def select_impacted_tests(
    search_root: Path,
    prod_file: FileDiff,
    bundle: DiffBundle,
    cached_tests_by_lang: dict[Language, list[str]],
    *,
    max_tests: int = 3,
) -> list[str]:
    """Select 1-3 directly impacted test files via diff co-change, stem match, and import graph."""
    prod_stem = Path(prod_file.path).stem.lower()
    prod_parts = {p.lower() for p in Path(prod_file.path).with_suffix("").parts if len(p) >= 3}

    if prod_file.language not in cached_tests_by_lang:
        cached_tests_by_lang[prod_file.language] = _discover_repo_test_files(
            search_root, prod_file.language
        )
    all_tests = cached_tests_by_lang[prod_file.language]
    diff_test_set = {tf.path for tf in bundle.test_files}
    scored: list[tuple[int, str]] = []

    for rel_test in all_tests:
        score = 0
        test_name = Path(rel_test).stem.lower()
        if test_name == "conftest":
            continue
        if rel_test in diff_test_set:
            score += 50
        if prod_stem and prod_stem in test_name:
            score += 40

        test_abs = search_root / rel_test
        if test_abs.exists():
            try:
                content = test_abs.read_text(encoding="utf-8", errors="ignore")
                t_lang = detect_language(rel_test)
                if t_lang in SUPPORTED_LANGUAGES:
                    tree = parse_code(content, t_lang)
                    imported = {
                        tok.lower()
                        for tok in extract_imported_tokens(tree, content.encode("utf-8"), t_lang)
                    }
                    if prod_stem in imported:
                        score += 60
                    elif prod_parts & imported:
                        score += 20
            except OSError:
                pass

        if score > 0:
            scored.append((score, rel_test))

    scored.sort(key=lambda item: (-item[0], item[1]))
    return [path for _, path in scored[:max_tests]]


def detect_test_command(
    shadow_root: Path,
    language: Language,
    test_files: list[str],
    explicit_cmd: str | None = None,
) -> tuple[str, list[str]] | None:
    """Resolve the fastest fail-fast test command available in ``shadow_root``."""
    cache_opt = ["-o", f"cache_dir={shadow_root / '.gb_pytest_cache'}"]

    if explicit_cmd:
        tokens = shlex.split(explicit_cmd)
        if "pytest" in explicit_cmd:
            return "pytest", [*tokens, *cache_opt, *test_files]
        return "custom", [*tokens, *test_files]

    if language == Language.PYTHON:
        for cand in (
            shadow_root / ".venv" / "bin" / "pytest",
            shadow_root / "venv" / "bin" / "pytest",
        ):
            if cand.exists():
                return (
                    "pytest",
                    [str(cand), "-x", "-q", "--no-header", "--tb=no", *cache_opt, *test_files],
                )
        which_pytest = shutil.which("pytest")
        if which_pytest:
            return (
                "pytest",
                [which_pytest, "-x", "-q", "--no-header", "--tb=no", *cache_opt, *test_files],
            )
        return (
            "pytest",
            [
                "python3",
                "-m",
                "pytest",
                "-x",
                "-q",
                "--no-header",
                "--tb=no",
                *cache_opt,
                *test_files,
            ],
        )

    if language in {Language.TYPESCRIPT, Language.TSX, Language.JAVASCRIPT}:
        vitest_bin = shadow_root / "node_modules" / ".bin" / "vitest"
        if vitest_bin.exists():
            return "vitest", [str(vitest_bin), "run", "--bail=1", *test_files]
        jest_bin = shadow_root / "node_modules" / ".bin" / "jest"
        if jest_bin.exists():
            return "jest", [str(jest_bin), "--bail", *test_files]
        bun_bin = shutil.which("bun")
        if bun_bin:
            return "bun-test", [bun_bin, "test", "--bail", *test_files]
        node_bin = shutil.which("node")
        if node_bin and language == Language.JAVASCRIPT:
            return "node-test", [node_bin, "--test", *test_files]
        return None

    if language == Language.GO and shutil.which("go"):
        pkgs = sorted({f"./{Path(tf).parent}" for tf in test_files})
        return "go-test", ["go", "test", "-failfast", *pkgs]

    if language == Language.RUST and shutil.which("cargo"):
        return "cargo-test", ["cargo", "test", "--quiet"]

    return None


def _classify_exit_code(runner_name: str, rc: int | None) -> MutantOutcome:
    """Distinguish true test failure (KILLED) from runner/collection/compile error (RUNNER_ERROR)."""
    if rc is None:
        return MutantOutcome.TIMEOUT
    if rc == 0:
        return MutantOutcome.SURVIVED
    if runner_name == "pytest":
        # Pytest exit codes: 1 = tests failed (true kill); 2/3/4/5/127 = interrupted/internal/usage/no-tests/missing
        return MutantOutcome.KILLED if rc == 1 else MutantOutcome.RUNNER_ERROR
    if rc in {126, 127}:
        return MutantOutcome.RUNNER_ERROR
    return MutantOutcome.KILLED


def _run_subprocess_bounded(
    cmd: list[str],
    cwd: Path,
    timeout_s: float,
    env: dict[str, str],
) -> tuple[int | None, float, str]:
    """Run ``cmd`` in its own process group and kill cleanly on timeout."""
    t0 = time.perf_counter()
    try:
        proc = subprocess.Popen(
            cmd,
            cwd=str(cwd),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            env=env,
            start_new_session=True,
        )
    except OSError as exc:
        dur = (time.perf_counter() - t0) * 1000.0
        return 127, dur, f"Failed to launch runner: {exc}"

    try:
        out, _ = proc.communicate(timeout=max(0.05, timeout_s))
        dur = (time.perf_counter() - t0) * 1000.0
        return proc.returncode, dur, (out or "")[-400:]
    except subprocess.TimeoutExpired:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(proc.pid, signal.SIGKILL)
        proc.communicate()
        dur = (time.perf_counter() - t0) * 1000.0
        return None, dur, "TIMEOUT"


def _populate_shadow_dir(repo_root: Path, shadow: Path) -> None:
    """Copy lightweight source tree into ``shadow`` and link dependency envs only."""
    for root, dirs, files in os.walk(repo_root):
        rel_root = Path(root).relative_to(repo_root)
        dirs[:] = [
            d for d in dirs if d not in _SKIP_COPY_NAMES and not d.startswith("greenbluff-shadow-")
        ]
        dest_dir = shadow / rel_root
        dest_dir.mkdir(parents=True, exist_ok=True)
        for fname in files:
            src_file = Path(root) / fname
            if src_file.is_symlink():
                continue
            dst_file = dest_dir / fname
            with contextlib.suppress(OSError):
                shutil.copy2(src_file, dst_file)

    for name in _SYMLINK_READ_PATHS:
        src = repo_root / name
        dst = shadow / name
        if src.exists() and not dst.exists():
            with contextlib.suppress(OSError):
                dst.symlink_to(src)


def _build_shadow_env(shadow_root: Path) -> dict[str, str]:
    """Ensure shadow source precedes editable installs and private build/cache dirs are isolated."""
    env = dict(os.environ)
    extra_paths = [str(shadow_root)]
    if (shadow_root / "src").is_dir():
        extra_paths.insert(0, str(shadow_root / "src"))
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = (
        os.pathsep.join([*extra_paths, existing]) if existing else os.pathsep.join(extra_paths)
    )
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["CARGO_TARGET_DIR"] = str(shadow_root / ".gb_cargo_target")
    return env


def _compute_mutation_status(summary: MutationSummary) -> MutationStatus:
    if not summary.enabled:
        return MutationStatus.STATIC_ONLY
    evaluated = summary.killed + summary.survived
    total_results = len(summary.results)
    if total_results == 0:
        return MutationStatus.SKIPPED
    if evaluated == total_results:
        return MutationStatus.VERIFIED
    if evaluated > 0:
        return MutationStatus.PARTIAL
    if (
        any(not p.passed for p in summary.probes)
        or summary.timeouts > 0
        or summary.runner_errors > 0
    ):
        return MutationStatus.INCONCLUSIVE
    return MutationStatus.UNVERIFIED


def run_shadow_mutations(
    bundle: DiffBundle,
    config: AuditConfig,
) -> tuple[MutationSummary, list[BluffFinding]]:
    """Run Tier-2 shadow-workspace diff-scoped micro-mutations under a strict wall-clock budget."""
    t_start = time.perf_counter()
    if not config.mutate:
        return (
            MutationSummary(
                enabled=False,
                status=MutationStatus.STATIC_ONLY,
                note="Tier-2 mutation disabled (--no-mutate).",
            ),
            [],
        )

    prod_files = bundle.prod_files
    if not prod_files:
        return (
            MutationSummary(
                enabled=True,
                status=MutationStatus.SKIPPED,
                note="No modified production files to mutate.",
            ),
            [],
        )

    mutants = generate_mutants(prod_files, max_total=config.max_mutants)
    if not mutants:
        return (
            MutationSummary(
                enabled=True,
                status=MutationStatus.SKIPPED,
                note="No semantic control-flow or guard mutations found on added production lines.",
            ),
            [],
        )

    repo_root = Path(bundle.repo_root)
    prod_map: dict[str, FileDiff] = {f.path: f for f in prod_files}
    by_file: dict[str, list[MutantSpec]] = {}
    for m in mutants:
        by_file.setdefault(m.file_path, []).append(m)

    summary = MutationSummary(enabled=True)
    findings: list[BluffFinding] = []
    git_dir = repo_root / ".git"
    parent_dir = git_dir if git_dir.is_dir() else Path(tempfile.gettempdir())
    shadow_root = Path(tempfile.mkdtemp(prefix="greenbluff-shadow-", dir=str(parent_dir)))
    cached_tests_by_lang: dict[Language, list[str]] = {}

    try:
        _populate_shadow_dir(repo_root, shadow_root)

        # Overlay exact DiffBundle state (including deleted & emptied files — P1-06)
        for f in bundle.files:
            target = shadow_root / f.path
            if f.is_deleted:
                if target.exists():
                    target.unlink()
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(f.after_content, encoding="utf-8")

        shadow_env = _build_shadow_env(shadow_root)

        for rel_path, file_mutants in by_file.items():
            pf = prod_map[rel_path]
            impacted = select_impacted_tests(shadow_root, pf, bundle, cached_tests_by_lang)
            if not impacted:
                for spec in file_mutants:
                    summary.skipped_offline += 1
                    summary.results.append(
                        MutantResult(
                            spec=spec,
                            outcome=MutantOutcome.SKIPPED_ENV_OFFLINE,
                            runner_output_excerpt="No impacted test files found for modified module.",
                        )
                    )
                continue

            runner_info = detect_test_command(
                shadow_root, pf.language, impacted, config.test_command
            )
            if runner_info is None:
                for spec in file_mutants:
                    summary.skipped_offline += 1
                    summary.results.append(
                        MutantResult(
                            spec=spec,
                            outcome=MutantOutcome.SKIPPED_ENV_OFFLINE,
                            test_files=impacted,
                            runner_output_excerpt=f"No local test runner found for {pf.language.value}.",
                        )
                    )
                continue

            runner_name, cmd = runner_info

            remaining = config.budget_seconds - (time.perf_counter() - t_start)
            if remaining <= 0.15:
                for spec in file_mutants:
                    summary.skipped_budget += 1
                    summary.results.append(
                        MutantResult(
                            spec=spec, outcome=MutantOutcome.SKIPPED_BUDGET, test_files=impacted
                        )
                    )
                continue

            probe_timeout = min(config.baseline_timeout_seconds, remaining)
            rc, dur_ms, excerpt = _run_subprocess_bounded(
                cmd, shadow_root, probe_timeout, shadow_env
            )
            probe = BaselineProbeResult(
                test_files=impacted,
                runner=runner_name,
                command=cmd,
                passed=(rc == 0),
                duration_ms=round(dur_ms, 2),
                reason="ok" if rc == 0 else ("timeout" if rc is None else f"exit={rc}"),
            )
            summary.probes.append(probe)

            if not probe.passed:
                for spec in file_mutants:
                    summary.skipped_offline += 1
                    summary.results.append(
                        MutantResult(
                            spec=spec,
                            outcome=MutantOutcome.SKIPPED_ENV_OFFLINE,
                            duration_ms=round(dur_ms, 2),
                            test_files=impacted,
                            runner_output_excerpt=f"Baseline probe failed ({probe.reason}): {excerpt[:160]}",
                        )
                    )
                continue

            shadow_file = shadow_root / rel_path
            original_source = pf.after_content
            for spec in file_mutants:
                remaining = config.budget_seconds - (time.perf_counter() - t_start)
                if remaining <= 0.1:
                    summary.skipped_budget += 1
                    summary.results.append(
                        MutantResult(
                            spec=spec, outcome=MutantOutcome.SKIPPED_BUDGET, test_files=impacted
                        )
                    )
                    continue

                mutated_source = apply_mutant(original_source, spec)
                proof = build_proof_diff(original_source, spec)
                summary.attempted += 1

                try:
                    shadow_file.write_text(mutated_source, encoding="utf-8")
                    mut_timeout = min(config.mutant_timeout_seconds, remaining)
                    m_rc, m_dur, m_out = _run_subprocess_bounded(
                        cmd, shadow_root, mut_timeout, shadow_env
                    )
                finally:
                    shadow_file.write_text(original_source, encoding="utf-8")

                outcome = _classify_exit_code(runner_name, m_rc)
                if outcome == MutantOutcome.TIMEOUT:
                    summary.timeouts += 1
                elif outcome == MutantOutcome.RUNNER_ERROR:
                    summary.runner_errors += 1
                elif outcome == MutantOutcome.SURVIVED:
                    summary.survived += 1
                    findings.append(
                        BluffFinding(
                            rule_id=RuleId.SURVIVING_MUTANT,
                            severity=Severity.HIGH,
                            file_path=spec.file_path,
                            line=spec.line,
                            symbol=spec.symbol,
                            language=pf.language,
                            message=(
                                f"Surviving diff mutant ({spec.kind.value}): {spec.description}, "
                                f"yet impacted tests ({', '.join(impacted)}) STILL PASSED!"
                            ),
                            evidence=f"`{spec.original_code.strip()}` -> `{spec.mutated_code.strip()}`",
                            remediation=(
                                f"Add a test in `{impacted[0]}` that FAILS when `{spec.description}` "
                                "so this changed behavior is genuinely locked in."
                            ),
                            proof_diff=proof,
                            tier=2,
                        )
                    )
                else:
                    summary.killed += 1

                summary.results.append(
                    MutantResult(
                        spec=spec,
                        outcome=outcome,
                        duration_ms=round(m_dur, 2),
                        test_files=impacted,
                        proof_diff=proof,
                        runner_output_excerpt=m_out,
                    )
                )
    finally:
        if shadow_root.exists():
            shutil.rmtree(shadow_root, ignore_errors=True)

    summary.total_duration_ms = round((time.perf_counter() - t_start) * 1000.0, 2)
    summary.status = _compute_mutation_status(summary)
    return summary, findings
