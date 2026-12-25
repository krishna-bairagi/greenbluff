"""Typer CLI entrypoint for greenbluff (binary names: `greenbluff` and `gb`).

Config precedence (P1-10): Explicit CLI flag > `.greenbluff.toml` > application default.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console

from greenbluff import __version__
from greenbluff.core.models import Verdict
from greenbluff.demo import run_demo
from greenbluff.engine import audit_repository
from greenbluff.gitops.scope import EmptyHistoryError, NotAGitRepoError, find_repo_root, load_config
from greenbluff.hooks.installer import (
    install_claude_stop_hook,
    install_git_pre_push_hook,
    uninstall_claude_stop_hook,
    uninstall_git_pre_push_hook,
)
from greenbluff.report.html_report import write_html_report
from greenbluff.report.sarif import write_sarif
from greenbluff.report.terminal import render_terminal_report

app = typer.Typer(
    name="greenbluff",
    help="Your coding agent got CI green. Was it bluffing? Catch fake AI tests & surviving diff mutants.",
    no_args_is_help=False,
    add_completion=False,
)
console = Console()


def _execute_audit(
    path: str,
    diff_range: str | None,
    staged: bool,
    mutate: bool | None,
    budget: float | None,
    max_mutants: int | None,
    recent_commits: int | None,
    fail_below: int | None,
    default_fail_below: int,
    as_json: bool,
    sarif_path: str | None,
    html_path: str | None,
    test_cmd: str | None,
) -> None:
    try:
        root = find_repo_root(path)
        file_cfg = load_config(root)
        updates: dict[str, object] = {}
        if mutate is not None:
            updates["mutate"] = mutate
        if budget is not None:
            updates["budget_seconds"] = budget
        if max_mutants is not None:
            updates["max_mutants"] = max_mutants
        if recent_commits is not None:
            updates["recent_commits"] = recent_commits
        if test_cmd is not None:
            updates["test_command"] = test_cmd

        # Precedence: CLI --fail-below > .greenbluff.toml (if configured & audit mode) > command default
        if fail_below is not None:
            effective_fail_below = fail_below
        elif default_fail_below > 0:
            effective_fail_below = file_cfg.fail_below_score
        else:
            effective_fail_below = 0
        updates["fail_below_score"] = effective_fail_below

        cfg = file_cfg.model_copy(update=updates)
        report = audit_repository(
            root,
            config=cfg,
            diff_range=diff_range,
            staged_only=staged,
        )
    except (NotAGitRepoError, EmptyHistoryError) as exc:
        console.print(f"[bold yellow]greenbluff:[/bold yellow] {exc}")
        raise typer.Exit(code=2) from exc
    except Exception as exc:
        console.print(f"[bold red]greenbluff error:[/bold red] {exc}")
        raise typer.Exit(code=2) from exc

    if sarif_path:
        out_sarif = write_sarif(report, sarif_path)
        if not as_json:
            console.print(f"[dim]SARIF written to {out_sarif}[/dim]")

    if html_path:
        out_html = write_html_report(report, html_path)
        if not as_json:
            console.print(f"[dim]HTML report written to {out_html}[/dim]")

    if as_json:
        typer.echo(json.dumps(report.model_dump(mode="json"), indent=2))
    else:
        render_terminal_report(report, console)

    if (
        effective_fail_below > 0
        and report.verdict != Verdict.SKIPPED
        and report.truth_score < effective_fail_below
    ):
        raise typer.Exit(code=1)


@app.callback(invoke_without_command=True)
def default_cmd(
    ctx: typer.Context,
    path: Annotated[str, typer.Option("--path", "-p", help="Path inside target Git repo.")] = ".",
    diff_range: Annotated[
        str | None, typer.Option("--range", "-r", help="Explicit git diff range (e.g. main..HEAD).")
    ] = None,
    staged: Annotated[bool, typer.Option("--staged", help="Audit staged changes only.")] = False,
    mutate: Annotated[
        bool | None,
        typer.Option("--mutate/--no-mutate", help="Enable/disable Tier-2 shadow mutations."),
    ] = None,
    budget: Annotated[
        float | None, typer.Option("--budget", help="Max wall-clock seconds for Tier-2 mutations.")
    ] = None,
    max_mutants: Annotated[
        int | None, typer.Option("--max-mutants", help="Max semantic mutants to evaluate.")
    ] = None,
    recent_commits: Annotated[
        int | None, typer.Option("--last", help="Commit fallback window if working tree is clean.")
    ] = None,
    fail_below: Annotated[
        int | None,
        typer.Option(
            "--fail-below", help="Exit code 1 if Truth Score is below threshold (0 disables)."
        ),
    ] = None,
    as_json: Annotated[bool, typer.Option("--json", help="Emit machine-readable JSON.")] = False,
    sarif: Annotated[
        str | None, typer.Option("--sarif", help="Write SARIF 2.1.0 report to path.")
    ] = None,
    html: Annotated[
        str | None, typer.Option("--html", help="Write interactive HTML Truth Report to path.")
    ] = None,
    test_cmd: Annotated[
        str | None,
        typer.Option("--test-cmd", help="Override test command for Tier-2 shadow mutation."),
    ] = None,
) -> None:
    """Audit the current Git repo automatically (zero-bounce auto-scope waterfall)."""
    if ctx.invoked_subcommand is not None:
        return
    _execute_audit(
        path=path,
        diff_range=diff_range,
        staged=staged,
        mutate=mutate,
        budget=budget,
        max_mutants=max_mutants,
        recent_commits=recent_commits,
        fail_below=fail_below,
        default_fail_below=0,
        as_json=as_json,
        sarif_path=sarif,
        html_path=html,
        test_cmd=test_cmd,
    )


@app.command("audit")
def audit_cmd(
    path: Annotated[str, typer.Option("--path", "-p", help="Path inside target Git repo.")] = ".",
    diff_range: Annotated[
        str | None, typer.Option("--range", "-r", help="Explicit git diff range.")
    ] = None,
    staged: Annotated[bool, typer.Option("--staged", help="Audit staged changes only.")] = False,
    mutate: Annotated[
        bool | None,
        typer.Option("--mutate/--no-mutate", help="Enable/disable Tier-2 shadow mutations."),
    ] = None,
    budget: Annotated[
        float | None, typer.Option("--budget", help="Max wall-clock seconds for Tier-2 mutations.")
    ] = None,
    max_mutants: Annotated[
        int | None, typer.Option("--max-mutants", help="Max semantic mutants to evaluate.")
    ] = None,
    recent_commits: Annotated[
        int | None, typer.Option("--last", help="Commit fallback window if working tree is clean.")
    ] = None,
    fail_below: Annotated[
        int | None,
        typer.Option("--fail-below", help="Exit code 1 if Truth Score is below threshold."),
    ] = None,
    as_json: Annotated[bool, typer.Option("--json", help="Emit machine-readable JSON.")] = False,
    sarif: Annotated[
        str | None, typer.Option("--sarif", help="Write SARIF 2.1.0 report to path.")
    ] = None,
    html: Annotated[
        str | None, typer.Option("--html", help="Write interactive HTML Truth Report to path.")
    ] = None,
    test_cmd: Annotated[
        str | None,
        typer.Option("--test-cmd", help="Override test command for Tier-2 shadow mutation."),
    ] = None,
) -> None:
    """Audit a Git diff and fail CI if Truth Score falls below threshold (default 75)."""
    _execute_audit(
        path=path,
        diff_range=diff_range,
        staged=staged,
        mutate=mutate,
        budget=budget,
        max_mutants=max_mutants,
        recent_commits=recent_commits,
        fail_below=fail_below,
        default_fail_below=75,
        as_json=as_json,
        sarif_path=sarif,
        html_path=html,
        test_cmd=test_cmd,
    )


@app.command("demo")
def demo_cmd() -> None:
    """Run an instant zero-config before/after demo catching a real AI test bluff live."""
    run_demo(console)


@app.command("install-hook")
def install_hook_cmd(
    target: Annotated[
        str, typer.Option("--target", "-t", help="Hook target: git, claude, or all.")
    ] = "all",
    strict: Annotated[
        bool, typer.Option("--strict", help="Block push/stop when Truth Score < 75.")
    ] = False,
    path: Annotated[str, typer.Option("--path", "-p", help="Path inside target Git repo.")] = ".",
) -> None:
    """Install reversible Git pre-push and/or Claude Code Stop hooks."""
    root = find_repo_root(path)
    installed: list[Path] = []
    try:
        if target in {"git", "all"}:
            installed.append(install_git_pre_push_hook(root, strict=strict))
        if target in {"claude", "all"}:
            installed.append(install_claude_stop_hook(root, strict=strict))
    except ValueError as exc:
        console.print(f"[bold red]greenbluff hook error:[/bold red] {exc}")
        raise typer.Exit(code=2) from exc

    if not installed:
        console.print(f"[red]Unknown target '{target}'. Use git, claude, or all.[/red]")
        raise typer.Exit(code=2)
    mode = "strict (blocking <75)" if strict else "advisory (non-blocking)"
    for p in installed:
        console.print(f"[green]✓ Installed {mode} greenbluff hook:[/green] {p}")


@app.command("uninstall-hook")
def uninstall_hook_cmd(
    target: Annotated[
        str, typer.Option("--target", "-t", help="Hook target: git, claude, or all.")
    ] = "all",
    path: Annotated[str, typer.Option("--path", "-p", help="Path inside target Git repo.")] = ".",
) -> None:
    """Cleanly remove greenbluff hooks without touching existing user hooks."""
    root = find_repo_root(path)
    removed = 0
    try:
        if target in {"git", "all"} and uninstall_git_pre_push_hook(root):
            console.print("[green]✓ Removed greenbluff Git pre-push hook.[/green]")
            removed += 1
        if target in {"claude", "all"} and uninstall_claude_stop_hook(root):
            console.print("[green]✓ Removed greenbluff Claude Code Stop hook.[/green]")
            removed += 1
    except ValueError as exc:
        console.print(f"[bold red]greenbluff hook error:[/bold red] {exc}")
        raise typer.Exit(code=2) from exc
    if removed == 0:
        console.print("[dim]No greenbluff hooks found to remove.[/dim]")


@app.command("version")
def version_cmd() -> None:
    """Print greenbluff version."""
    typer.echo(f"greenbluff {__version__}")


def main() -> None:
    app()


if __name__ == "__main__":
    main()
