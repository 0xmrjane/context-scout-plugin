#!/usr/bin/env python3
"""CLI entrypoint for context-scout Turn-0 auditing and trim recommendations."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from audit_engine import run_audit
from mcp_probe import DEFAULT_PROBE_TIMEOUT_MS
from tokenizer import fmt_short, fmt_tokens, parse_size


def _progress_bar(pct: float, width: int = 32) -> str:
    filled = min(width, max(0, int(round((pct / 100.0) * width))))
    return "█" * filled + "░" * (width - filled)


def format_report_text(report: dict, show_trim: bool = False, top_n: int = 8) -> str:
    cw = report["context_window"]
    tot = report["total_turn0_tokens"]
    rem = report["remaining_tokens"]
    pct = report["tax_percentage"]
    bd = report["breakdown"]

    lines: list[str] = []
    lines.append(
        f"context-scout · Turn-0 Audit ({fmt_short(cw)} window · {report['agent_scope']})   [{report['severity']}]"
    )
    lines.append("─" * 72)

    # Rules
    lines.append(f"Rules & Instructions ({fmt_tokens(bd['rules_tokens'])} tok)")
    rules = report.get("rules", [])
    if rules:
        for r in rules[:top_n]:
            flag = "  [>24KB CAP!]" if r.get("over_24kb") else ""
            lines.append(f"  {r['path']:<46} {fmt_tokens(r['turn0_tokens']):>8} tok{flag}")
        if len(rules) > top_n:
            lines.append(f"  ... +{len(rules) - top_n} more rule files")
    else:
        lines.append("  (none)")

    cond = report.get("conditional_rules", [])
    if cond:
        lines.append(f"  ({len(cond)} conditional/deferred rule file(s) not loaded at Turn-0)")

    # Skills
    skills = report.get("skills", [])
    if skills:
        lines.append("")
        lines.append(f"Skills Turn-0 Metadata ({len(skills)} skills · {fmt_tokens(bd['skills_tokens'])} tok)")
        for s in skills[:min(top_n, 6)]:
            tag = f" [{s['plugin']}]" if s.get("plugin") else ""
            lines.append(f"  {(s['name'] + tag):<46} {fmt_tokens(s['turn0_tokens']):>8} tok")
        if len(skills) > 6:
            lines.append(f"  ... +{len(skills) - 6} more skills")

    # MCP Servers
    mcps = report.get("mcp_servers", [])
    lines.append("")
    lines.append(f"MCP Servers ({len(mcps)} servers · {fmt_tokens(bd['mcp_tokens'])} tok)")
    if mcps:
        for m in mcps[:top_n]:
            prefix = "" if m.get("method") in ("antigravity-cache", "live-probe") else "~"
            mode = f" [{m.get('loading_mode', '')}]" if m.get("loading_mode") else ""
            label = f"{m['name']} ({m['tools_count']} tools){mode}"
            extra = ""
            if m.get("loading_mode") == "lazy" and m.get("full_schema_tokens", 0) > m["tokens"]:
                extra = f" (full {fmt_short(m['full_schema_tokens'])})"
            lines.append(f"  {label:<46} {prefix}{fmt_tokens(m['tokens']):>7} tok{extra}")
        if len(mcps) > top_n:
            lines.append(f"  ... +{len(mcps) - top_n} more MCP servers")
    else:
        lines.append("  (none)")

    # Warnings
    warns = report.get("warnings", [])
    if warns:
        lines.append("")
        lines.append("Warnings:")
        for w in warns:
            lines.append(f"  ! {w['message']}")

    lines.append("─" * 72)
    lines.append(
        f"TURN-0 TAX: {fmt_tokens(tot)} tokens ({pct:.2f}%)   Remaining: {fmt_tokens(rem)}   [{report['tokenizer']}]"
    )
    lines.append(f"  {_progress_bar(pct)}  {pct:.2f}% burned")
    lines.append(
        f"  Rules {fmt_tokens(bd['rules_tokens'])} · Skills {fmt_tokens(bd['skills_tokens'])} · MCP {fmt_tokens(bd['mcp_tokens'])}"
    )

    recs = report.get("trim_recommendations", [])
    if show_trim and recs:
        lines.append("")
        lines.append("Top Trim Actions (to genuinely reclaim Turn-0 tokens):")
        for idx, rec in enumerate(recs[:6], 1):
            lines.append(f"  {idx}. [-{fmt_tokens(rec['reclaim_tokens'])} tok] {rec['action']}")
    elif recs:
        top = recs[0]
        lines.append(f"Tip: {top['action']}")

    return "\n".join(lines)


def format_compact_card(report: dict, budget: int | None = None) -> str:
    """Single-line Markdown card for Zero-Token SessionStart UI injection."""
    tot = report["total_turn0_tokens"]
    pct = report["tax_percentage"]
    cw = report["context_window"]
    bd = report["breakdown"]
    status = report["severity"]
    over = bool(budget and tot > budget)
    icon = "🚨" if (over or status == "HIGH") else ("⚠️" if status == "MEDIUM" else "🔥")
    badge = f"OVER BUDGET ({fmt_short(budget)})" if over and budget else status
    line1 = (
        f"> `{icon} context-scout` **Turn-0: {fmt_tokens(tot)} tok ({pct:.1f}% of {fmt_short(cw)})** · "
        f"Rules {fmt_short(bd['rules_tokens'])} · Skills {fmt_short(bd['skills_tokens'])} · "
        f"MCP {fmt_short(bd['mcp_tokens'])} · **{badge}**"
    )
    warns = report.get("warnings", [])
    if warns:
        return line1 + f"\n> ⚠️ {warns[0]['message']} (type `scout: trim` for fixes)"
    if over:
        recs = report.get("trim_recommendations", [])
        tip = recs[0]["action"] if recs else "Type `scout: trim` to see what to cut."
        return line1 + f"\n> Tip: {tip}"
    return line1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="context-scout",
        description="Audit Turn-0 context burn for Antigravity and other AI coding agents.",
    )
    parser.add_argument("dir", nargs="?", default=".", help="Workspace directory to audit (default: cwd)")
    parser.add_argument(
        "-a", "--agent",
        default="antigravity",
        help="Target agent: antigravity | all | claude | codex | cursor | windsurf | copilot | gemini-cli | cline",
    )
    parser.add_argument("-p", "--probe", action="store_true", help="Live-probe stdio MCP servers (opt-in)")
    parser.add_argument("-t", "--timeout", type=int, default=DEFAULT_PROBE_TIMEOUT_MS, help="Probe timeout (ms)")
    parser.add_argument("-c", "--context", default="200k", help="Context window size (e.g. 128k, 200k, 1m)")
    parser.add_argument("-b", "--budget", default=None, help="Exit 1 if Turn-0 tokens exceed budget (e.g. 20k)")
    parser.add_argument("--no-global", action="store_true", help="Scan project-local configs only")
    parser.add_argument("--trim", action="store_true", help="Include ranked trim recommendations")
    parser.add_argument("-j", "--json", action="store_true", help="Output machine-readable JSON")
    parser.add_argument("--top", type=int, default=8, help="Max rows per section in text output")
    args = parser.parse_args(argv)

    try:
        cw = parse_size(args.context, 200_000)
        budget = parse_size(args.budget) if args.budget else None
    except ValueError as exc:
        sys.stderr.write(f"Error: {exc}\n")
        return 2

    report = run_audit(
        workspace=Path(args.dir),
        agent=args.agent,
        include_global=not args.no_global,
        context_window=cw,
        probe=args.probe,
        probe_timeout_ms=args.timeout,
    )

    if args.json:
        sys.stdout.write(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    else:
        sys.stdout.write(format_report_text(report, show_trim=args.trim, top_n=args.top) + "\n")

    if budget is not None and report["total_turn0_tokens"] > budget:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
