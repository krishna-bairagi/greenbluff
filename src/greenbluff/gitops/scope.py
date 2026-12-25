"""Zero-bounce Git auto-scope waterfall, unified diff parser, and config loader.

Waterfall (<30ms):
    1. Explicit ``--range`` (e.g., ``main..HEAD``, ``main...HEAD``, or ``HEAD~3..HEAD``)
    2. Explicit ``--staged`` (reads directly from Git index via ``git show :path``)
    3. Dirty working tree + staged + untracked supported code files
    4. Feature branch diff (``merge-base(HEAD, main/master)..HEAD``)
    5. Recent commit window (``HEAD~N..HEAD``, bounded by first-parent depth)
    6. Single-commit initial repository root diff
"""

from __future__ import annotations

import fnmatch
import re
import subprocess
import tomllib
from dataclasses import dataclass
from pathlib import Path

from greenbluff.core.models import (
    AuditConfig,
    DiffBundle,
    DiffHunk,
    FileDiff,
    ScopeKind,
)
from greenbluff.parsers.treesitter import SUPPORTED_LANGUAGES, detect_language, is_test_file

_HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
_INLINE_IGNORE_RE = re.compile(r"greenbluff:\s*ignore\[([A-Z0-9_,\s]+)\]", re.IGNORECASE)

_DEFAULT_IGNORED_DIRS = frozenset(
    {
        ".git",
        ".venv",
        "venv",
        "node_modules",
        "dist",
        "build",
        "target",
        "__pycache__",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        ".greenbluff",
    }
)


class NotAGitRepoError(RuntimeError):
    """Raised when greenbluff is invoked outside a Git repository without explicit files."""


class EmptyHistoryError(RuntimeError):
    """Raised when a Git repository has zero commits and zero modified/untracked files."""


@dataclass
class ParsedFilePatch:
    path: str
    old_path: str
    hunks: list[DiffHunk]
    is_new: bool = False
    is_deleted: bool = False
    is_binary: bool = False


def _run_git(repo_root: Path, *args: str, check: bool = False) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-c", "core.quotePath=false", *args],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        check=check,
    )


def _run_git_bytes(repo_root: Path, *args: str) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        ["git", "-c", "core.quotePath=false", *args],
        cwd=str(repo_root),
        capture_output=True,
        check=False,
    )


def find_repo_root(start: Path | str = ".") -> Path:
    """Resolve the Git repository root directory."""
    p = Path(start).resolve()
    if p.is_file():
        p = p.parent
    proc = _run_git(p, "rev-parse", "--show-toplevel")
    if proc.returncode != 0 or not proc.stdout.strip():
        raise NotAGitRepoError(
            f"'{p}' is not inside a Git repository. Run inside a Git repo or try `greenbluff demo`."
        )
    return Path(proc.stdout.strip()).resolve()


def load_config(repo_root: Path) -> AuditConfig:
    """Load optional ``.greenbluff.toml`` from repository root."""
    cfg_path = repo_root / ".greenbluff.toml"
    if not cfg_path.exists():
        return AuditConfig()
    data = tomllib.loads(cfg_path.read_text(encoding="utf-8"))
    section = data.get("greenbluff", data)
    return AuditConfig.model_validate(section)


def _path_ignored(rel_path: str, ignore_patterns: list[str]) -> bool:
    parts = Path(rel_path).parts
    if any(part in _DEFAULT_IGNORED_DIRS for part in parts):
        return True
    return any(fnmatch.fnmatch(rel_path, pat) for pat in ignore_patterns)


def _clean_patch_path(raw: str) -> str:
    """Clean trailing tab metadata from `---`/`+++` diff header paths without breaking spaces."""
    path = raw.split("\t", 1)[0]
    if path.startswith(("a/", "b/")):
        return path[2:]
    return path


def parse_unified_diff(diff_text: str) -> dict[str, ParsedFilePatch]:
    """Parse ``git diff --unified=0`` output handling spaces, renames, binary markers, and `++i;`."""
    results: dict[str, ParsedFilePatch] = {}
    current_path: str | None = None
    current_old_path: str = ""
    current_hunks: list[DiffHunk] = []
    current_new = False
    current_deleted = False
    current_binary = False
    active_hunk: DiffHunk | None = None
    cur_old_ln = 0
    cur_new_ln = 0
    remaining_old = 0
    remaining_new = 0

    def _flush() -> None:
        if current_path is not None:
            results[current_path] = ParsedFilePatch(
                path=current_path,
                old_path=current_old_path or current_path,
                hunks=current_hunks,
                is_new=current_new,
                is_deleted=current_deleted,
                is_binary=current_binary,
            )

    for raw_line in diff_text.splitlines():
        if raw_line.startswith("diff --git "):
            _flush()
            current_path = None
            current_old_path = ""
            current_hunks = []
            current_new = False
            current_deleted = False
            current_binary = False
            active_hunk = None
            remaining_old = 0
            remaining_new = 0
            # Extract fallback paths for rename-only / mode-only diffs without --- / +++ lines
            body = raw_line[len("diff --git ") :]
            if " b/" in body and body.startswith("a/"):
                left, right = body.split(" b/", 1)
                current_old_path = left[2:]
                current_path = right
            continue

        # Inside an active hunk body, strictly track hunk line counts so lines like `++i;` or
        # `---` added to source code are NEVER misclassified as diff headers!
        if active_hunk is not None and (remaining_old > 0 or remaining_new > 0):
            if raw_line.startswith("+"):
                active_hunk.added_lines.append(cur_new_ln)
                active_hunk.added_text.append(raw_line[1:])
                cur_new_ln += 1
                remaining_new = max(0, remaining_new - 1)
                continue
            if raw_line.startswith("-"):
                active_hunk.removed_lines.append(cur_old_ln)
                active_hunk.removed_text.append(raw_line[1:])
                cur_old_ln += 1
                remaining_old = max(0, remaining_old - 1)
                continue
            if raw_line.startswith(" "):
                cur_old_ln += 1
                cur_new_ln += 1
                remaining_old = max(0, remaining_old - 1)
                remaining_new = max(0, remaining_new - 1)
                continue
            if raw_line.startswith("\\ No newline at end of file"):
                continue

        if raw_line.startswith("new file mode "):
            current_new = True
            continue
        if raw_line.startswith("deleted file mode "):
            current_deleted = True
            continue
        if raw_line.startswith("Binary files ") or raw_line == "GIT binary patch":
            current_binary = True
            continue
        if raw_line.startswith("rename from "):
            current_old_path = raw_line[len("rename from ") :]
            continue
        if raw_line.startswith("rename to "):
            current_path = raw_line[len("rename to ") :]
            continue
        if raw_line.startswith("--- /dev/null"):
            current_new = True
            continue
        if raw_line.startswith("--- a/"):
            current_old_path = _clean_patch_path(raw_line[4:])
            continue
        if raw_line.startswith("+++ /dev/null"):
            current_deleted = True
            continue
        if raw_line.startswith("+++ b/"):
            current_path = _clean_patch_path(raw_line[4:])
            continue

        hunk_match = _HUNK_RE.match(raw_line)
        if hunk_match:
            old_start = int(hunk_match.group(1))
            old_count = int(hunk_match.group(2)) if hunk_match.group(2) is not None else 1
            new_start = int(hunk_match.group(3))
            new_count = int(hunk_match.group(4)) if hunk_match.group(4) is not None else 1
            active_hunk = DiffHunk(
                old_start=old_start,
                old_count=old_count,
                new_start=new_start,
                new_count=new_count,
            )
            current_hunks.append(active_hunk)
            cur_old_ln = old_start
            cur_new_ln = new_start
            remaining_old = old_count
            remaining_new = new_count
            continue

    _flush()
    return results


def _decode_non_binary(raw: bytes) -> tuple[str, bool]:
    """Decode bytes as UTF-8, returning ``(text, is_binary)``."""
    if b"\x00" in raw:
        return "", True
    try:
        return raw.decode("utf-8"), False
    except UnicodeDecodeError:
        return "", True


def _git_show_blob(repo_root: Path, spec: str) -> tuple[str, bool]:
    """Read a Git blob via ``git show <spec>`` (supports ``HEAD:path`` and index ``:path``)."""
    proc = _run_git_bytes(repo_root, "show", spec)
    if proc.returncode != 0:
        return "", False
    return _decode_non_binary(proc.stdout)


def _git_show_file(repo_root: Path, ref: str, rel_path: str) -> tuple[str, bool]:
    if not ref:
        return "", False
    return _git_show_blob(repo_root, f"{ref}:{rel_path}")


def _git_show_index(repo_root: Path, rel_path: str) -> tuple[str, bool]:
    """Read staged file content directly from the Git index (``git show :path``)."""
    return _git_show_blob(repo_root, f":{rel_path}")


def _read_working_file(repo_root: Path, rel_path: str) -> tuple[str, bool]:
    p = repo_root / rel_path
    if not p.exists() or not p.is_file():
        return "", False
    try:
        raw = p.read_bytes()
    except OSError:
        return "", False
    return _decode_non_binary(raw)


def _untracked_files(repo_root: Path) -> list[str]:
    proc = _run_git_bytes(repo_root, "ls-files", "--others", "--exclude-standard", "-z")
    if proc.returncode != 0:
        return []
    return [p.decode("utf-8", errors="surrogateescape") for p in proc.stdout.split(b"\x00") if p]


def _has_commits(repo_root: Path) -> bool:
    proc = _run_git(repo_root, "rev-parse", "--verify", "HEAD")
    return proc.returncode == 0


def _first_parent_commit_count(repo_root: Path) -> int:
    proc = _run_git(repo_root, "rev-list", "--first-parent", "--count", "HEAD")
    if proc.returncode != 0:
        return 0
    try:
        return int(proc.stdout.strip())
    except ValueError:
        return 0


def _detect_default_base(repo_root: Path) -> str | None:
    branch_proc = _run_git(repo_root, "rev-parse", "--abbrev-ref", "HEAD")
    current_branch = branch_proc.stdout.strip()
    for candidate in ("origin/main", "origin/master", "main", "master"):
        if candidate == current_branch:
            continue
        verify = _run_git(repo_root, "rev-parse", "--verify", candidate)
        if verify.returncode == 0:
            mb = _run_git(repo_root, "merge-base", "HEAD", candidate)
            if mb.returncode == 0 and mb.stdout.strip():
                head_sha = _run_git(repo_root, "rev-parse", "HEAD").stdout.strip()
                if mb.stdout.strip() != head_sha:
                    return mb.stdout.strip()
    return None


def _resolve_range_refs(repo_root: Path, diff_range: str) -> tuple[str, str]:
    """Parse ``a..b``, ``a...b``, or single-ref diff specs into valid ``(base_ref, head_ref)``."""
    if "..." in diff_range:
        left, right = diff_range.split("...", 1)
        left_ref = left or "HEAD"
        right_ref = right or "HEAD"
        mb = _run_git(repo_root, "merge-base", left_ref, right_ref)
        base = mb.stdout.strip() if mb.returncode == 0 and mb.stdout.strip() else left_ref
        return base, right_ref
    if ".." in diff_range:
        left, right = diff_range.split("..", 1)
        return left or "HEAD~1", right or "HEAD"
    return diff_range, "WORKTREE"


def _build_file_diffs(
    repo_root: Path,
    parsed: dict[str, ParsedFilePatch],
    *,
    base_ref: str,
    head_ref: str,
    untracked: list[str] | None = None,
    ignore_patterns: list[str] | None = None,
) -> tuple[list[FileDiff], list[str]]:
    ignores = ignore_patterns or []
    files: list[FileDiff] = []
    skipped: list[str] = []

    for rel_path, patch in sorted(parsed.items()):
        if _path_ignored(rel_path, ignores):
            continue
        lang = detect_language(rel_path)
        if lang not in SUPPORTED_LANGUAGES or patch.is_binary:
            skipped.append(rel_path)
            continue

        before_bin = False
        if patch.is_new:
            before = ""
        else:
            before, before_bin = _git_show_file(repo_root, base_ref, patch.old_path or rel_path)

        after_bin = False
        if patch.is_deleted:
            after = ""
        elif head_ref == "WORKTREE":
            after, after_bin = _read_working_file(repo_root, rel_path)
        elif head_ref == "INDEX":
            after, after_bin = _git_show_index(repo_root, rel_path)
        else:
            after, after_bin = _git_show_file(repo_root, head_ref, rel_path)

        if before_bin or after_bin:
            skipped.append(rel_path)
            continue

        files.append(
            FileDiff(
                path=rel_path,
                old_path=patch.old_path or rel_path,
                language=lang,
                is_test=is_test_file(rel_path, lang),
                is_new_file=patch.is_new,
                is_deleted=patch.is_deleted,
                before_content=before,
                after_content=after,
                hunks=patch.hunks,
            )
        )

    for rel_path in sorted(untracked or []):
        if rel_path in parsed or _path_ignored(rel_path, ignores):
            continue
        lang = detect_language(rel_path)
        if lang not in SUPPORTED_LANGUAGES:
            skipped.append(rel_path)
            continue
        content, is_bin = _read_working_file(repo_root, rel_path)
        if is_bin:
            skipped.append(rel_path)
            continue
        if not content:
            continue
        lines = content.splitlines()
        hunk = DiffHunk(
            old_start=0,
            old_count=0,
            new_start=1,
            new_count=len(lines),
            added_lines=list(range(1, len(lines) + 1)),
            added_text=lines,
        )
        files.append(
            FileDiff(
                path=rel_path,
                old_path=rel_path,
                language=lang,
                is_test=is_test_file(rel_path, lang),
                is_new_file=True,
                is_deleted=False,
                before_content="",
                after_content=content,
                hunks=[hunk],
            )
        )

    return files, skipped


def resolve_diff_scope(
    repo_root: Path,
    *,
    diff_range: str | None = None,
    staged_only: bool = False,
    recent_commits: int = 5,
    ignore_patterns: list[str] | None = None,
) -> DiffBundle:
    """Resolve the audited diff using the zero-bounce auto-scope waterfall."""
    ignores = ignore_patterns or []
    has_head = _has_commits(repo_root)

    # 1. Explicit --range
    if diff_range:
        proc = _run_git(repo_root, "diff", "--unified=0", "--no-color", diff_range)
        if proc.returncode != 0:
            raise RuntimeError(f"git diff failed for range '{diff_range}': {proc.stderr.strip()}")
        parsed = parse_unified_diff(proc.stdout)
        base_ref, head_ref = _resolve_range_refs(repo_root, diff_range)
        files, skipped = _build_file_diffs(
            repo_root, parsed, base_ref=base_ref, head_ref=head_ref, ignore_patterns=ignores
        )
        return DiffBundle(
            repo_root=str(repo_root),
            scope_kind=ScopeKind.EXPLICIT_RANGE,
            scope_label=f"range {diff_range}",
            base_ref=base_ref,
            head_ref=head_ref,
            files=files,
            skipped_files=skipped,
        )

    # 2. Explicit --staged (reads from Git index via `git show :path`)
    if staged_only:
        proc = _run_git(repo_root, "diff", "--cached", "--unified=0", "--no-color")
        parsed = parse_unified_diff(proc.stdout)
        base_ref = "HEAD" if has_head else ""
        files, skipped = _build_file_diffs(
            repo_root, parsed, base_ref=base_ref, head_ref="INDEX", ignore_patterns=ignores
        )
        return DiffBundle(
            repo_root=str(repo_root),
            scope_kind=ScopeKind.STAGED,
            scope_label="staged changes",
            base_ref=base_ref,
            head_ref="INDEX",
            files=files,
            skipped_files=skipped,
        )

    # 3. Working tree + staged + untracked files
    untracked = _untracked_files(repo_root)
    if has_head:
        wt_proc = _run_git(repo_root, "diff", "HEAD", "--unified=0", "--no-color")
    else:
        wt_proc = _run_git(repo_root, "diff", "--cached", "--unified=0", "--no-color")
    wt_parsed = parse_unified_diff(wt_proc.stdout)
    wt_files, wt_skipped = _build_file_diffs(
        repo_root,
        wt_parsed,
        base_ref="HEAD" if has_head else "",
        head_ref="WORKTREE",
        untracked=untracked,
        ignore_patterns=ignores,
    )
    if wt_files:
        return DiffBundle(
            repo_root=str(repo_root),
            scope_kind=ScopeKind.WORKING_TREE,
            scope_label="working tree + staged diff",
            base_ref="HEAD" if has_head else "",
            head_ref="WORKTREE",
            files=wt_files,
            skipped_files=wt_skipped,
        )

    if not has_head:
        raise EmptyHistoryError(
            "Repository has no commits and no modified source files. Try `greenbluff demo`."
        )

    # 4. Feature branch diff (merge-base..HEAD)
    merge_base = _detect_default_base(repo_root)
    if merge_base:
        fb_proc = _run_git(repo_root, "diff", "--unified=0", "--no-color", f"{merge_base}..HEAD")
        fb_parsed = parse_unified_diff(fb_proc.stdout)
        fb_files, fb_skipped = _build_file_diffs(
            repo_root,
            fb_parsed,
            base_ref=merge_base,
            head_ref="HEAD",
            ignore_patterns=ignores,
        )
        if fb_files:
            return DiffBundle(
                repo_root=str(repo_root),
                scope_kind=ScopeKind.FEATURE_BRANCH,
                scope_label=f"branch diff ({merge_base[:7]}..HEAD)",
                base_ref=merge_base,
                head_ref="HEAD",
                files=fb_files,
                skipped_files=fb_skipped,
            )

    # 5. Recent commits window (first-parent bounded)
    total_commits = _first_parent_commit_count(repo_root)
    if total_commits >= 2:
        window = min(max(1, recent_commits), total_commits - 1)
        base_ref = f"HEAD~{window}"
        rc_proc = _run_git(repo_root, "diff", "--unified=0", "--no-color", f"{base_ref}..HEAD")
        rc_parsed = parse_unified_diff(rc_proc.stdout)
        rc_files, rc_skipped = _build_file_diffs(
            repo_root,
            rc_parsed,
            base_ref=base_ref,
            head_ref="HEAD",
            ignore_patterns=ignores,
        )
        if rc_files:
            return DiffBundle(
                repo_root=str(repo_root),
                scope_kind=ScopeKind.RECENT_COMMITS,
                scope_label=f"recent commits ({base_ref}..HEAD)",
                base_ref=base_ref,
                head_ref="HEAD",
                files=rc_files,
                skipped_files=rc_skipped,
            )

    # 6. Initial commit fallback
    init_proc = _run_git(
        repo_root, "diff-tree", "--root", "-p", "--unified=0", "--no-color", "HEAD"
    )
    init_parsed = parse_unified_diff(init_proc.stdout)
    init_files, init_skipped = _build_file_diffs(
        repo_root, init_parsed, base_ref="", head_ref="HEAD", ignore_patterns=ignores
    )
    return DiffBundle(
        repo_root=str(repo_root),
        scope_kind=ScopeKind.INITIAL_COMMIT,
        scope_label="initial commit (HEAD)",
        base_ref="",
        head_ref="HEAD",
        files=init_files,
        skipped_files=init_skipped,
    )


def extract_inline_suppressions(source: str) -> dict[int, set[str]]:
    """Parse ``# greenbluff: ignore[RULE_A, RULE_B]`` comments by 1-indexed line number."""
    suppressions: dict[int, set[str]] = {}
    for idx, line in enumerate(source.splitlines(), start=1):
        match = _INLINE_IGNORE_RE.search(line)
        if match:
            rules = {r.strip().upper() for r in match.group(1).split(",") if r.strip()}
            suppressions[idx] = rules
    return suppressions
