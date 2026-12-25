"""Zero-dependency, self-contained dark-mode interactive HTML Truth Report generator."""

from __future__ import annotations

import html
import json
from pathlib import Path

from greenbluff.core.models import AuditReport


def render_html_report(report: AuditReport) -> str:
    """Render an interactive, single-file HTML report (zero external CDN requests)."""
    data_json = json.dumps(report.model_dump(mode="json")).replace("</", "<\\/")
    verdict = report.verdict.value
    color = {
        "TRUSTED": "#22c55e",
        "SUSPECT": "#eab308",
        "BLUFF": "#ef4444",
        "SKIPPED": "#38bdf8",
    }.get(verdict, "#94a3b8")

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>greenbluff Report — {html.escape(report.scope_label)} ({report.truth_score}/100)</title>
<style>
  :root {{ --bg:#0b1020; --card:#131b31; --border:#243154; --text:#e2e8f0; --muted:#94a3b8; --accent:{color}; }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,monospace; background:var(--bg); color:var(--text); padding:24px; line-height:1.5; }}
  .wrap {{ max-width:1080px; margin:0 auto; }}
  .hero {{ display:flex; align-items:center; justify-content:space-between; gap:24px; background:var(--card); border:1px solid var(--border); border-left:5px solid var(--accent); border-radius:12px; padding:22px 26px; margin-bottom:20px; }}
  .title {{ font-size:22px; font-weight:700; margin:0 0 6px; }}
  .badge {{ display:inline-block; padding:4px 10px; border-radius:999px; font-size:12px; font-weight:700; background:var(--accent); color:#07101f; vertical-align:middle; margin-left:8px; }}
  .meta {{ color:var(--muted); font-size:13px; }}
  .score {{ font-size:44px; font-weight:800; color:var(--accent); text-align:right; }}
  .score small {{ display:block; font-size:12px; color:var(--muted); font-weight:500; }}
  .stats {{ display:grid; grid-template-columns:repeat(4,1fr); gap:12px; margin-bottom:20px; }}
  .stat {{ background:var(--card); border:1px solid var(--border); border-radius:10px; padding:14px 16px; }}
  .stat .num {{ font-size:24px; font-weight:700; }}
  .stat .lbl {{ font-size:12px; color:var(--muted); }}
  .filters {{ display:flex; gap:8px; flex-wrap:wrap; margin-bottom:14px; }}
  .btn {{ background:var(--card); color:var(--text); border:1px solid var(--border); border-radius:8px; padding:6px 12px; cursor:pointer; font-size:12px; font-family:inherit; }}
  .btn.active {{ border-color:var(--accent); color:var(--accent); }}
  .finding {{ background:var(--card); border:1px solid var(--border); border-radius:10px; padding:16px; margin-bottom:12px; }}
  .finding-head {{ display:flex; gap:10px; align-items:center; flex-wrap:wrap; margin-bottom:8px; }}
  .sev-HIGH {{ background:#ef444422; color:#f87171; border:1px solid #ef444466; padding:2px 8px; border-radius:6px; font-size:11px; font-weight:700; }}
  .sev-MEDIUM {{ background:#eab30822; color:#facc15; border:1px solid #eab30866; padding:2px 8px; border-radius:6px; font-size:11px; font-weight:700; }}
  .sev-LOW {{ background:#38bdf822; color:#7dd3fc; border:1px solid #38bdf866; padding:2px 8px; border-radius:6px; font-size:11px; font-weight:700; }}
  .rule {{ font-weight:700; font-size:13px; }}
  .loc {{ color:#38bdf8; font-size:13px; }}
  pre {{ background:#070b16; border:1px solid var(--border); border-radius:8px; padding:12px; overflow:auto; font-size:12px; margin:10px 0 0; }}
  .rem {{ color:#86efac; font-size:12px; margin-top:8px; }}
</style>
</head>
<body>
<div class="wrap">
  <div class="hero">
    <div>
      <div class="title">greenbluff <span class="badge">{html.escape(verdict)}</span></div>
      <div class="meta">Scope: {html.escape(report.scope_label)} · {report.files_audited} files audited · {report.duration_ms:.0f} ms</div>
    </div>
    <div class="score">{report.truth_score}<small>TRUTH SCORE / 100</small></div>
  </div>
  <div class="stats">
    <div class="stat"><div class="num">{len(report.findings)}</div><div class="lbl">Total Findings</div></div>
    <div class="stat"><div class="num" style="color:#22c55e">{report.mutation.killed}</div><div class="lbl">Mutants Killed</div></div>
    <div class="stat"><div class="num" style="color:#ef4444">{report.mutation.survived}</div><div class="lbl">Mutants Survived</div></div>
    <div class="stat"><div class="num">{report.mutation.skipped_offline + report.mutation.skipped_budget}</div><div class="lbl">Mutants Skipped</div></div>
  </div>
  <div class="filters" id="filters"></div>
  <div id="findings"></div>
</div>
<script>
const REPORT = {data_json};
let activeRule = "ALL";
function esc(s) {{ return String(s || "").replace(/[&<>"]/g, c => ({{"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}}[c])); }}
function render() {{
  const rules = ["ALL", ...new Set(REPORT.findings.map(f => f.rule_id))];
  document.getElementById("filters").innerHTML = rules.map(r =>
    `<button class="btn ${{r===activeRule?'active':''}}" onclick="setRule('${{r}}')">${{r}}</button>`
  ).join("");
  const list = activeRule === "ALL" ? REPORT.findings : REPORT.findings.filter(f => f.rule_id === activeRule);
  if (!list.length) {{
    document.getElementById("findings").innerHTML = `<div class="finding">No findings for filter ${{esc(activeRule)}}.</div>`;
    return;
  }}
  document.getElementById("findings").innerHTML = list.map(f => `
    <div class="finding">
      <div class="finding-head">
        <span class="sev-${{esc(f.severity)}}">${{esc(f.severity)}}</span>
        <span class="rule">${{esc(f.rule_id)}}</span>
        <span class="loc">${{esc(f.file_path)}}:${{f.line}}</span>
        <span class="meta">Tier ${{f.tier}}</span>
      </div>
      <div>${{esc(f.message)}}</div>
      ${{f.proof_diff ? `<pre>${{esc(f.proof_diff)}}</pre>` : (f.evidence ? `<pre>${{esc(f.evidence)}}</pre>` : "")}}
      ${{f.remediation ? `<div class="rem">Fix: ${{esc(f.remediation)}}</div>` : ""}}
    </div>
  `).join("");
}}
window.setRule = r => {{ activeRule = r; render(); }};
render();
</script>
</body>
</html>
"""


def write_html_report(report: AuditReport, output_path: str | Path) -> Path:
    """Write standalone HTML Truth Report to ``output_path``."""
    target = Path(output_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(render_html_report(report), encoding="utf-8")
    return target
