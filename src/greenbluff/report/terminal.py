"""Screenshot-ready Rich terminal reporter for greenbluff."""

from __future__ import annotations

from rich.console import Console
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from greenbluff.core.models import AuditReport, MutationStatus, Severity, Verdict

_VERDICT_STYLE: dict[Verdict, tuple[str, str]] = {
    Verdict.TRUSTED: ("bold green", "TRUSTED"),
    Verdict.SUSPECT: ("bold yellow", "SUSPECT"),
    Verdict.BLUFF: ("bold red", "BLUFF DETECTED"),
    Verdict.SKIPPED: ("bold cyan", "SKIPPED"),
}

_SEV_STYLE: dict[Severity, str] = {
    Severity.HIGH: "bold red",
    Severity.MEDIUM: "bold yellow",
    Severity.LOW: "cyan",
}


def render_terminal_report(report: AuditReport, console: Console | None = None) -> None:
    """Print a crisp, screenshot-worthy audit report to the terminal."""
    out = console or Console()
    style, label = _VERDICT_STYLE[report.verdict]

    bar_width = 20
    filled = max(0, min(bar_width, round(report.truth_score / 100 * bar_width)))
    meter = f"[{'█' * filled}{'░' * (bar_width - filled)}]"

    header = Text()
    header.append("GREENBLUFF  ", style="bold white")
    header.append(f" {label} ", style=f"{style} reverse")
    header.append(f"   Truth Score: {report.truth_score}/100  ", style=style)
    header.append(meter, style=style)
    header.append(
        f"\nScope: {report.scope_label}  ·  "
        f"{report.files_audited} files ({report.prod_files_audited} prod, {report.test_files_audited} test)  ·  "
        f"Mutation: {report.mutation.status.value}  ·  {report.duration_ms:.0f} ms",
        style="dim",
    )
    out.print(Panel(header, border_style=style.split()[-1], padding=(0, 1)))

    if report.findings:
        table = Table(show_header=True, header_style="bold", box=None, pad_edge=False)
        table.add_column("Sev", width=6)
        table.add_column("Rule", width=18)
        table.add_column("Location", width=28)
        table.add_column("Finding")

        for f in report.findings:
            loc = f"{f.file_path}:{f.line}"
            table.add_row(
                Text(f.severity.value, style=_SEV_STYLE[f.severity]),
                Text(f.rule_id.value, style="bold"),
                Text(loc, style="cyan"),
                f.message,
            )
        out.print(table)
        out.print()

        proofs = [f for f in report.findings if f.proof_diff]
        for idx, pf in enumerate(proofs, start=1):
            out.print(
                Panel(
                    pf.proof_diff,
                    title=f"Surviving Mutant Proof #{idx} — {pf.file_path}:{pf.line} (Tests STILL Passed!)",
                    border_style="red",
                    padding=(0, 1),
                )
            )
    else:
        m = report.mutation
        if m.status == MutationStatus.VERIFIED:
            out.print(
                f"[bold green]✓ Zero reward-hacking smells and all {m.killed} semantic diff mutants killed.[/bold green]\n"
            )
        elif m.status == MutationStatus.INCONCLUSIVE:
            out.print(
                "[bold yellow]! Zero static AST smells, but live diff mutation was INCONCLUSIVE "
                "(baseline tests failed or timed out).[/bold yellow]\n"
            )
        elif m.status == MutationStatus.UNVERIFIED:
            out.print(
                "[bold cyan]• Zero static AST smells; live diff mutation UNVERIFIED "
                "(no impacted tests or runner available locally).[/bold cyan]\n"
            )
        elif m.status == MutationStatus.STATIC_ONLY:
            out.print(
                "[bold green]✓ Zero static AST reward-hacking smells detected (static-only mode).[/bold green]\n"
            )
        else:
            out.print("[bold green]✓ Zero reward-hacking smells detected.[/bold green]\n")

    m = report.mutation
    if m.enabled:
        mut_line = (
            f"Tier-2 Diff Mutation [{m.status.value}]: {m.attempted} run · "
            f"[green]{m.killed} killed[/green] · "
            f"[red]{m.survived} survived[/red]"
        )
        if m.timeouts:
            mut_line += f" · [yellow]{m.timeouts} timeout[/yellow]"
        if m.runner_errors:
            mut_line += f" · [yellow]{m.runner_errors} runner-error[/yellow]"
        if m.skipped_offline:
            mut_line += f" · [dim]{m.skipped_offline} skipped (env offline)[/dim]"
        if m.skipped_budget:
            mut_line += f" · [dim]{m.skipped_budget} skipped (budget)[/dim]"
        if m.attempted == 0 and m.note:
            mut_line += f"  ({m.note})"
        else:
            mut_line += f"  ({m.total_duration_ms:.0f} ms)"
        out.print(mut_line)
    else:
        out.print("[dim]Tier-2 Diff Mutation: STATIC_ONLY (--no-mutate)[/dim]")

    if report.skipped_files:
        preview = ", ".join(report.skipped_files[:5])
        extra = f" (+{len(report.skipped_files) - 5} more)" if len(report.skipped_files) > 5 else ""
        out.print(f"[dim]Non-code files skipped: {preview}{extra}[/dim]")
