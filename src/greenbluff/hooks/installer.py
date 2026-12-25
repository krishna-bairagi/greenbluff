"""Idempotent, reversible hook installation for Git pre-push and Claude Code Stop hooks.

Hardened guarantees:
- NEVER overwrites malformed JSON settings files (raises ValueError cleanly).
- Identifies owned Claude Stop hook commands by an exact marker rather than a loose substring.
- Resolves Git hooks directory via ``git rev-parse --git-path hooks`` (supports worktrees & custom hooksPath).
"""

from __future__ import annotations

import json
import os
import stat
import subprocess
from pathlib import Path
from typing import Any

_MARKER_START = "# >>> greenbluff hook >>>"
_MARKER_END = "# <<< greenbluff hook <<<"
_CLAUDE_CMD_MARKER = "# greenbluff-stop-hook"


def _resolve_git_hooks_dir(repo_root: Path) -> Path:
    proc = subprocess.run(
        ["git", "rev-parse", "--git-path", "hooks"],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode == 0 and proc.stdout.strip():
        raw = Path(proc.stdout.strip())
        return raw if raw.is_absolute() else (repo_root / raw).resolve()
    return repo_root / ".git" / "hooks"


def install_git_pre_push_hook(repo_root: Path, *, strict: bool = False) -> Path:
    """Install or update a reversible greenbluff check inside the repo's Git ``pre-push`` hook."""
    hooks_dir = _resolve_git_hooks_dir(repo_root)
    hooks_dir.mkdir(parents=True, exist_ok=True)
    hook_path = hooks_dir / "pre-push"

    fail_flag = "--fail-below 75" if strict else "--fail-below 0"
    if strict:
        runner_block = [
            "if command -v greenbluff >/dev/null 2>&1; then",
            f"  greenbluff audit {fail_flag}",
            "elif command -v uvx >/dev/null 2>&1; then",
            f"  uvx greenbluff audit {fail_flag}",
            "else",
            '  echo "greenbluff (strict): binary not found in PATH" >&2',
            "  exit 1",
            "fi",
        ]
    else:
        runner_block = [
            "if command -v greenbluff >/dev/null 2>&1; then",
            f"  if ! greenbluff audit {fail_flag}; then",
            '    echo "greenbluff (advisory): audit reported an issue (non-blocking)" >&2',
            "  fi",
            "elif command -v uvx >/dev/null 2>&1; then",
            f"  if ! uvx greenbluff audit {fail_flag}; then",
            '    echo "greenbluff (advisory): audit reported an issue (non-blocking)" >&2',
            "  fi",
            "fi",
        ]

    block = "\n".join([_MARKER_START, *runner_block, _MARKER_END])

    if hook_path.exists():
        existing = hook_path.read_text(encoding="utf-8")
        if _MARKER_START in existing and _MARKER_END in existing:
            pre = existing.split(_MARKER_START)[0]
            post = existing.split(_MARKER_END, 1)[1]
            new_content = f"{pre}{block}{post}"
        else:
            sep = "" if existing.endswith("\n") else "\n"
            new_content = f"{existing}{sep}\n{block}\n"
    else:
        new_content = f"#!/usr/bin/env bash\nset -euo pipefail\n\n{block}\n"

    hook_path.write_text(new_content, encoding="utf-8")
    current_mode = os.stat(hook_path).st_mode
    os.chmod(hook_path, current_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return hook_path


def uninstall_git_pre_push_hook(repo_root: Path) -> bool:
    """Remove greenbluff marker block from Git ``pre-push`` without disturbing user hooks."""
    hook_path = _resolve_git_hooks_dir(repo_root) / "pre-push"
    if not hook_path.exists():
        return False
    existing = hook_path.read_text(encoding="utf-8")
    if _MARKER_START not in existing or _MARKER_END not in existing:
        return False
    pre = existing.split(_MARKER_START)[0].rstrip("\n")
    post = existing.split(_MARKER_END, 1)[1].lstrip("\n")
    cleaned = f"{pre}\n{post}".strip()
    if cleaned in {"", "#!/usr/bin/env bash", "#!/usr/bin/env bash\nset -euo pipefail"}:
        hook_path.unlink()
    else:
        hook_path.write_text(cleaned + "\n", encoding="utf-8")
    return True


def _strip_owned_claude_hooks(
    stop_hooks: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], bool]:
    """Remove ONLY hook commands tagged with ``_CLAUDE_CMD_MARKER``, preserving sibling commands."""
    removed = False
    cleaned_entries: list[dict[str, Any]] = []
    for entry in stop_hooks:
        inner = entry.get("hooks")
        if not isinstance(inner, list):
            cleaned_entries.append(entry)
            continue
        kept_inner = [
            h
            for h in inner
            if not (isinstance(h, dict) and _CLAUDE_CMD_MARKER in str(h.get("command", "")))
        ]
        if len(kept_inner) != len(inner):
            removed = True
        if kept_inner:
            new_entry = dict(entry)
            new_entry["hooks"] = kept_inner
            cleaned_entries.append(new_entry)
    return cleaned_entries, removed


def install_claude_stop_hook(repo_root: Path, *, strict: bool = False) -> Path:
    """Install a diff-gated Claude Code Stop hook into ``.claude/settings.local.json``."""
    settings_path = repo_root / ".claude" / "settings.local.json"
    settings_path.parent.mkdir(parents=True, exist_ok=True)

    data: dict[str, Any] = {}
    if settings_path.exists():
        raw = settings_path.read_text(encoding="utf-8")
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ValueError(
                f"Refusing to overwrite malformed JSON in {settings_path}: {exc}"
            ) from exc
        if not isinstance(parsed, dict):
            raise ValueError(f"Expected JSON object in {settings_path}")
        data = parsed

    hooks = data.setdefault("hooks", {})
    stop_hooks: list[dict[str, Any]] = hooks.setdefault("Stop", [])
    cleaned, _ = _strip_owned_claude_hooks(stop_hooks)

    cmd = "greenbluff audit --fail-below 75" if strict else "greenbluff audit --fail-below 0"
    cleaned.append(
        {
            "matcher": "",
            "hooks": [
                {
                    "type": "command",
                    "command": (
                        f'if [ -n "$(git status --porcelain 2>/dev/null)" ]; then '
                        f"{cmd}; fi {_CLAUDE_CMD_MARKER}"
                    ),
                }
            ],
        }
    )
    hooks["Stop"] = cleaned
    settings_path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return settings_path


def uninstall_claude_stop_hook(repo_root: Path) -> bool:
    """Remove greenbluff Stop hook entry without disturbing unrelated sibling hooks."""
    settings_path = repo_root / ".claude" / "settings.local.json"
    if not settings_path.exists():
        return False
    raw = settings_path.read_text(encoding="utf-8")
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"Refusing to modify malformed JSON in {settings_path}: {exc}") from exc
    stop_hooks = data.get("hooks", {}).get("Stop", [])
    if not isinstance(stop_hooks, list):
        return False
    cleaned, removed = _strip_owned_claude_hooks(stop_hooks)
    if not removed:
        return False
    data["hooks"]["Stop"] = cleaned
    settings_path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return True
