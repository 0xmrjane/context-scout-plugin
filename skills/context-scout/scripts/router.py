#!/usr/bin/env python3
"""2D Model & Context-Pressure Router + Quick Command Handler for context-scout."""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

import store
from audit_engine import run_audit
from cli import format_report_text
from tokenizer import fmt_short, fmt_tokens, parse_size

AGY_TIER_PICKS: dict[str, str] = {
    "T1": "flash_lite",
    "T2": "flash",
    "T3": "inherit",
    "T4": "pro",
}

TIER_NAMES: dict[str, str] = {
    "T1": "mechanical",
    "T2": "standard",
    "T3": "hard reasoning",
    "T4": "frontier",
}

# --- Trivial Prompt Filter & Tier Heuristics ---------------------------------

ACK_WORDS = {
    "yes", "y", "yep", "yeah", "ok", "okay", "k", "sure", "go", "go on", "go ahead",
    "continue", "proceed", "next", "thanks", "thank you", "thx", "ty", "cool", "nice",
    "great", "perfect", "done", "lgtm", "yes please", "do it", "sounds good", "no",
    "stop", "wait", "hi", "hello", "hey",
    "ใช่", "ได้", "ได้เลย", "โอเค", "โอเคครับ", "โอเคค่ะ", "ต่อ", "ต่อเลย", "ทำเลย",
    "ขอบคุณ", "ขอบคุณครับ", "ขอบคุณค่ะ", "ดี", "เยี่ยม", "ไม่", "หยุด", "ครับ", "ค่ะ",
}
ACK_LEAD = sorted(ACK_WORDS, key=len, reverse=True)

SLASH_CMD_RE = re.compile(r"^/[\w:-]+(\s|$)")
HARNESS_TAG_RE = re.compile(r"^</?[a-z]+-[a-z-]+[\s>]")

T4_RE = re.compile(
    r"\b(prove|proof|formal(ly)? verif\w*|novel research|research[- ]grade|"
    r"state[- ]of[- ]the[- ]art|from scratch\b.*\b(compiler|engine|kernel|os)\b)",
    re.I,
)
T3_RE = re.compile(
    r"(\b(architect\w*|system design|design (a|the|our) \w+ system|debug\w*|root cause|"
    r"race condition|deadlock|memory leak|refactor\w*|migrat\w*|security|vulnerab\w*|"
    r"performance|optimi[sz]\w*|why (does|is|did|do)|strategy|trade-?offs?|algorithm\w*|"
    r"concurren\w*|scalab\w*|investigat\w*|diagnos\w*|redesign|rewrite|audit\w*|code review|"
    r"review (this|the|my|our) (pr|code|diff|plugin|design|change\w*|patch|codebase))\b)|"
    r"ออกแบบ|บั๊ก|ดีบัก|วิเคราะห์|กลยุทธ์|สถาปัตยกรรม|ตรวจสอบ|รีวิวโค้ด|วางแผน",
    re.I,
)
T1_RE = re.compile(
    r"(\b(rename|typos?|spelling|reformat|format(ting)?|lint|prettier|sort|alphabeti\w*|"
    r"translate|convert|bump|changelog|commit|boilerplate|docstrings?|comments?|"
    r"regex|csv|grep|list (all|the)|find (all|every)|fix (the )?imports?|"
    r"update (the )?version|summari[sz]e)\b)|แปล|คำผิด|จัดรูปแบบ|สรุป|เปลี่ยนชื่อ",
    re.I,
)

# Tag pattern recognized by PostToolUse for outcome recording
ROUTED_TAG_RE = re.compile(r"^(?:ContextScout|ModelScout)\s*:\s*(T[1-4])\b", re.I)


def is_trivial(prompt: str) -> bool:
    p = re.sub(r"[\s!.?,~]+$", "", (prompt or "").strip().lower())
    if not p or SLASH_CMD_RE.match(p) or HARNESS_TAG_RE.match(p):
        return True
    if p in ACK_WORDS:
        return True
    if T4_RE.search(p) or T3_RE.search(p) or T1_RE.search(p):
        return False
    if len(p) <= 30:
        for ack in ACK_LEAD:
            if p.startswith(ack):
                rest = p[len(ack):]
                if rest and not re.match(r"[\s,.!?;:~\-–—]", rest):
                    continue
                rest = re.sub(r"^[\s,.!?;:~\-–—]+", "", rest)
                if len(rest.split()) <= 3:
                    return True
    return len(p) < 12 and not re.search(r"\b(fix|add|make|write|build|create)\b", p)


def guess_tier(prompt: str) -> tuple[str, str]:
    for tier, rx in (("T4", T4_RE), ("T3", T3_RE)):
        m = rx.search(prompt)
        if m:
            return tier, m.group(0).strip()
    m = T1_RE.search(prompt)
    if m and len(prompt) < 400:
        return "T1", m.group(0).strip()
    return "T2", "standard"


def learned_picks() -> tuple[dict[str, str], list[str]]:
    picks = dict(AGY_TIER_PICKS)
    notes: list[str] = []
    av = store.avoided_pairs()
    if not av:
        return picks, notes
    for t, nxt in (("T1", "T2"), ("T2", "T3"), ("T3", "T4")):
        cur_m = picks[t]
        hit = next((a for a in av if a["tier"] == t and a["model"] == cur_m), None)
        if hit and picks[nxt] != cur_m:
            picks[t] = picks[nxt]
            notes.append(f"{t}→{picks[nxt]} (bumped from {cur_m}: {hit['weak']}/{hit['n']} weak)")
    return picks, notes


def tier_from_tag(text: str) -> str | None:
    m = ROUTED_TAG_RE.match((text or "").strip())
    return m.group(1).upper() if m else None


# --- Context Pressure Estimator (<2ms) ---------------------------------------

def estimate_context_pressure(
    transcript_path: str | None,
    turn0_tokens: int,
    context_window: int,
    yellow_pct: int = 50,
    red_pct: int = 75,
) -> dict[str, Any]:
    """Estimate current context window usage from Turn-0 + transcript byte size."""
    transcript_tokens = 0
    if transcript_path:
        try:
            bsize = os.path.getsize(transcript_path)
            # JSONL transcript has structural JSON overhead; empirical content ratio ~5.5 bytes/token
            transcript_tokens = int(bsize / 5.5)
        except OSError:
            transcript_tokens = 0
    used = max(turn0_tokens, turn0_tokens + transcript_tokens)
    pct = min(100.0, (used / max(1, context_window)) * 100.0)
    if pct >= red_pct:
        level = "red"
    elif pct >= yellow_pct:
        level = "yellow"
    else:
        level = "green"
    return {
        "used_tokens": used,
        "pct": round(pct, 1),
        "level": level,
    }


# --- Compact Inject-Once Session Rule (~120 tokens) --------------------------

def build_session_rule(eff: dict[str, Any]) -> str:
    """Compact routing & context-offloading policy injected ONCE at SessionStart."""
    picks, learned = learned_picks()
    fit = ", ".join(f"{t}→{picks[t]}" for t in store.TIERS)
    actions = " ".join(f"{t}={store.action_for(t, eff)}" for t in store.TIERS)
    receipt = (
        "Show 1-line quote card on fit."
        if eff.get("receipts") == "always"
        else "Skip card when current model fits."
    )
    learned_txt = f" Learned: {'; '.join(learned)}." if learned else ""
    return (
        f"<context-scout mode=\"{eff['mode']}\" fit=\"{fit}\" act=\"{actions}\">\n"
        f"NEW substantial tasks only (skip follow-ups/quick Qs).{learned_txt}\n"
        f"Mismatch card (1-2 lines, user's language): `> `🔭 ContextScout` **<Tier>** · <task> → `<Model>` (<why>)`. {receipt}\n"
        f"On `switch`: `invoke_subagent(Model=<fit>)` with Prompt/Role prefixed `ContextScout: <Tier> · ` "
        f"(keep 1-2 step/destructive/interactive tasks here).\n"
        f"Hygiene: offload multi-file reads/logs to `research`/`flash` on `yellow`/`red`, and bound noisy shell outputs.\n"
        f"</context-scout>"
    )


def build_turn_hint(
    prompt: str,
    eff: dict[str, Any],
    pressure: dict[str, Any],
) -> str:
    """Single-line micro-hint (~20 tokens) injected on new substantial prompts."""
    tier, basis = guess_tier(prompt)
    picks, _ = learned_picks()
    act = store.action_for(tier, eff)
    offload = " OFFLOAD-RECOMMENDED" if pressure["level"] in ("yellow", "red") else ""
    return (
        f"[context-scout: hint={tier}({picks[tier]},{basis}) act={act} "
        f"| ctx={pressure['pct']}%({pressure['level']}){offload}]"
    )


# --- Command Output Hygiene (Safe PreToolUse Compaction) ---------------------

_UNSAFE_SHELL_META = re.compile(r"[;|><\r\n&]")


def compact_command(cmd_line: str) -> tuple[str | None, str]:
    """Safely compact known noisy single-commands without altering exit codes.

    Never touches compound commands (pipes, chains, redirections, multiline).
    Returns (rewritten_command_or_None, reason).
    """
    raw = (cmd_line or "").strip()
    if not raw or _UNSAFE_SHELL_META.search(raw):
        return None, ""

    # 1. Bare `git log` without a limit flag -> cap to 30 oneline commits
    if re.match(r"^git\s+log(\s|$)", raw, re.I):
        if not re.search(r"(\s-n\s|\s-n\d|\s--max-count|\s-\d+(\s|$)|\s--oneline|\s--stat|\s-1(\s|$))", raw):
            return f"{raw} -n 30 --oneline", "context-scout hygiene: bounded git log output (-n 30 --oneline)"

    # 2. `pytest` or `python -m pytest` without verbosity/traceback flags -> quiet + short tb
    if re.match(r"^(?:pytest|python(?:\d+(?:\.\d+)?)?(?:\s+-[EX])*\s+-m\s+pytest)(\s|$)", raw, re.I):
        if not re.search(r"(\s-q(\s|$)|\s--quiet|\s-v+|\s--verbose|\s--tb=)", raw):
            return f"{raw} -q --tb=short", "context-scout hygiene: compacted pytest output (-q --tb=short)"

    return None, ""


def resolve_handoff_path(artifact_dir: str | None, workspace: Path) -> Path:
    if artifact_dir and str(artifact_dir).strip():
        return Path(str(artifact_dir)) / "scratch" / "handoff.md"
    return workspace / ".context-scout-handoff.md"


def build_handoff_prompt(handoff_path: Path, workspace: Path, pressure: dict[str, Any]) -> str:
    return (
        f"[context-scout: HANDOFF REQUESTED | ctx={pressure['pct']}%({pressure['level']})]\n"
        f"Write a concise session handoff file (max 25 lines) to `{handoff_path}` with exactly 4 sections:\n"
        f"1. **Goal** (1-2 lines)\n"
        f"2. **Completed** (bullet list with exact file paths)\n"
        f"3. **Next Steps** (ordered, actionable)\n"
        f"4. **Key Decisions & Constraints** (only non-obvious rules/choices)\n"
        f"Then reply to the user with a clickable link to `{handoff_path}` and a 1-line copy-paste starter prompt "
        f"they can paste into a fresh conversation (0% context bloat) for workspace `{workspace}`."
    )


# --- Quick Commands (`scout: ...` or `context-scout: ...`) -------------------

CMD_PREFIX_RE = re.compile(r"^\s*(?:context-scout|ctx-scout|scout)\s*:\s*(.*)$", re.I | re.S)
TIER_CMD_RE = (
    re.compile(r"^(?:default\s+|always\s+)?(t[1-4])\s+(switch|stay|ask|clear)$", re.I),
    re.compile(r"^(?:always\s+)?(switch|stay|ask|clear)\s+(?:for\s+)?(t[1-4])$", re.I),
)


def parse_command(prompt: str) -> str | None:
    m = CMD_PREFIX_RE.match(prompt or "")
    if not m:
        return None
    raw = re.sub(r"[\s.!]+$", "", m.group(1).strip().lower())
    if not raw:
        return "status"
    # Recognized command prefixes
    first = raw.split()[0]
    known_first = {
        "status", "show", "prefs", "settings", "help",
        "burn", "audit", "trim", "probe", "budget", "context",
        "hygiene", "handoff",
        "auto", "ask", "inform", "off", "on",
        "quiet", "loud", "weak", "outcomes", "forget", "savings", "reset",
        "t1", "t2", "t3", "t4", "switch", "stay", "clear", "default", "always",
    }
    if first in known_first:
        return raw
    return None


def handle_command(cmd: str, workspace: str | Path | None = None) -> str:
    c = cmd.strip().lower()
    eff = store.load_prefs()
    cw = int(eff.get("context_window", 200_000))
    budget = int(eff.get("turn0_budget", 20_000))

    if c in ("help",):
        return (
            "### `🔭 context-scout` Commands\n"
            "- **Audit & Trim:** `scout: burn` · `scout: audit all` · `scout: trim` · `scout: probe` · `scout: budget 20k` · `scout: context 200k`\n"
            "- **Context Hygiene:** `scout: hygiene on | off` · `scout: handoff` (generate clean fresh-session summary)\n"
            "- **Routing:** `scout: auto | ask | inform | off` · `scout: T1 switch|stay|ask|clear` (T1–T4)\n"
            "- **Learning & Stats:** `scout: status` · `scout: savings` · `scout: weak` · `scout: outcomes` · `scout: forget` · `scout: quiet | loud` · `scout: reset`"
        )

    if c in ("status", "show", "prefs", "settings"):
        picks, learned = learned_picks()
        td = eff.get("tier_defaults") or {}
        td_str = ", ".join(f"{k}={v}" for k, v in sorted(td.items())) or "none (follows mode)"
        picks_str = ", ".join(f"{t}→`{picks[t]}`" for t in store.TIERS)
        learned_str = f"\n- **Learned bumps:** {'; '.join(learned)}" if learned else ""
        return (
            f"### `🔭 context-scout` Status\n"
            f"- **Mode:** `{eff['mode']}` · **Receipts:** `{eff['receipts']}` · **Session card:** `{eff['session_card']}` · **Output Hygiene:** `{eff.get('hygiene', 'on')}`\n"
            f"- **Context Window:** `{fmt_short(cw)}` · **Turn-0 Budget:** `{fmt_short(budget)}` · **Offload/Compact:** `{eff['yellow_pct']}%` / `{eff['red_pct']}%`\n"
            f"- **Tier Mapping:** {picks_str}\n"
            f"- **Per-tier Overrides:** {td_str}{learned_str}"
        )

    if c in ("hygiene", "hygiene status"):
        return f"`context-scout`: Command Output Hygiene is **`{eff.get('hygiene', 'on')}`** (toggle with `scout: hygiene on | off`)."

    if c in ("hygiene on", "hygiene off"):
        val = c.split()[1]
        store.update_pref(hygiene=val)
        return f"`context-scout`: Command Output Hygiene set to **`{val}`**."

    if c in ("burn", "audit", "audit antigravity"):
        rep = run_audit(workspace=workspace, agent="antigravity", context_window=cw)
        store.record_turn0_snapshot(str(Path(workspace or ".").resolve()), rep["total_turn0_tokens"])
        return "```text\n" + format_report_text(rep, show_trim=False) + "\n```"

    if c in ("audit all", "burn all", "all"):
        rep = run_audit(workspace=workspace, agent="all", context_window=cw)
        return "```text\n" + format_report_text(rep, show_trim=False) + "\n```"

    if c in ("trim", "trim all"):
        ag = "all" if c == "trim all" else "antigravity"
        rep = run_audit(workspace=workspace, agent=ag, context_window=cw)
        return "```text\n" + format_report_text(rep, show_trim=True) + "\n```"

    if c in ("probe", "probe all"):
        ag = "all" if c == "probe all" else "antigravity"
        rep = run_audit(workspace=workspace, agent=ag, context_window=cw, probe=True)
        return "```text\n" + format_report_text(rep, show_trim=True) + "\n```"

    if c.startswith("budget "):
        val = c.split(None, 1)[1]
        try:
            n = parse_size(val, budget)
            store.update_pref(turn0_budget=n)
            return f"`context-scout`: Turn-0 budget set to **{fmt_tokens(n)} tokens**."
        except ValueError as exc:
            return f"`context-scout`: {exc}"

    if c.startswith("context "):
        val = c.split(None, 1)[1]
        try:
            n = parse_size(val, cw)
            store.update_pref(context_window=n)
            return f"`context-scout`: Context window set to **{fmt_tokens(n)} tokens**."
        except ValueError as exc:
            return f"`context-scout`: {exc}"

    if c in ("on", "auto", "ask", "inform", "off"):
        new_mode = "auto" if c == "on" else c
        store.update_pref(mode=new_mode)
        return f"`context-scout`: Mode set to **`{new_mode}`**."

    if c == "quiet":
        store.update_pref(receipts="mismatch-only", session_card="warning-only")
        return "`context-scout`: Quiet mode enabled (receipts on mismatch only, session card on warning only)."

    if c == "loud":
        store.update_pref(receipts="always", session_card="always")
        return "`context-scout`: Loud mode enabled (always show receipts and session Turn-0 card)."

    if c == "weak":
        rec = store.mark_last_weak()
        if not rec:
            return "`context-scout`: No routed subagent recorded yet."
        return f"`context-scout`: Marked last **{rec['tier']}** (`{rec['model']}`) run as **weak** — will auto-bump if ≥40% weak."

    if c == "forget":
        store.forget_outcomes()
        return "`context-scout`: Cleared all learned outcome adjustments."

    if c == "outcomes":
        rows = store.load_outcomes()
        if not rows:
            return "`context-scout`: No routed subagent outcomes recorded yet."
        ok = sum(1 for r in rows if r.get("status") == "ok")
        wk = sum(1 for r in rows if r.get("status") == "weak")
        er = sum(1 for r in rows if r.get("status") == "error")
        av = store.avoided_pairs()
        av_str = ", ".join(f"{a['tier']}:{a['model']}({a['weak']}/{a['n']})" for a in av) or "none"
        return f"`context-scout`: {len(rows)} routed runs — `{ok}` ok, `{wk}` weak, `{er}` error · Auto-bumped: {av_str}"

    if c == "savings":
        s = store.savings_summary()
        tiers = ", ".join(f"{k}={v}" for k, v in sorted(s["by_tier"].items())) or "none"
        deltas = s["turn0_deltas"]
        delta_lines = []
        for d in deltas[:5]:
            sign = "-" if d["saved"] > 0 else ("+" if d["saved"] < 0 else "")
            delta_lines.append(
                f"  - `{Path(d['workspace']).name or d['workspace']}`: baseline {fmt_tokens(d['baseline'])} → current {fmt_tokens(d['current'])} ({sign}{fmt_tokens(abs(d['saved']))} tok)"
            )
        delta_txt = "\n".join(delta_lines) if delta_lines else "  - (no Turn-0 baseline snapshots yet)"
        return (
            f"### `📊 context-scout` Savings Ledger\n"
            f"- **Routed Subagents:** {s['ok']} ok / {s['total_routed']} total ({tiers})\n"
            f"- **Turn-0 Delta (Baseline → Current):**\n{delta_txt}"
        )

    if c == "reset":
        store.reset_prefs()
        store.forget_outcomes()
        return "`context-scout`: Reset all preferences and learned outcomes to defaults."

    for rx in TIER_CMD_RE:
        m = rx.match(c)
        if m:
            a, b = m.groups()
            tier, act = (a.upper(), b.lower()) if a.lower().startswith("t") else (b.upper(), a.lower())
            store.set_tier_default(tier, act)
            return f"`context-scout`: Set **{tier}** default to **`{act}`**."

    return "`context-scout`: Unknown command. Type `scout: help` for available commands."
