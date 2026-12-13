#!/usr/bin/env python3
"""Gemini CLI lifecycle hook adapter for context-scout (v1.2.0).

Events:
  - session_start (SessionStart): Fast Turn-0 audit (agent="gemini-cli") + Inject-Once compact rule.
  - before_agent  (BeforeAgent):  Quick commands, handoff, Context Pressure, and 1-line micro-hint.

Always exits 0 (fail-open) and emits strict JSON to stdout.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "skills" / "context-scout" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import router  # noqa: E402
import store  # noqa: E402
from audit_engine import run_audit  # noqa: E402
from cli import format_compact_card  # noqa: E402

GEMINI_TIER_PICKS: dict[str, str] = {
    "T1": "gemini-2.5-flash-lite",
    "T2": "gemini-2.5-flash",
    "T3": "gemini-2.5-pro",
    "T4": "gemini-2.5-pro",
}


def _read_stdin() -> dict[str, Any]:
    try:
        raw = sys.stdin.read()
        if not raw.strip():
            return {}
        data = json.loads(raw)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _emit(obj: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=False))
    sys.stdout.flush()


def _emit_context(event_name: str, text: str) -> None:
    _emit({
        "hookSpecificOutput": {
            "hookEventName": event_name,
            "additionalContext": text,
        }
    })


def _workspace_from(data: dict[str, Any]) -> Path:
    cwd = data.get("cwd")
    if isinstance(cwd, str) and cwd.strip():
        return Path(cwd)
    return Path.cwd()


def handle_session_start(data: dict[str, Any]) -> None:
    eff = store.load_prefs()
    if eff.get("mode") == "off" and eff.get("session_card") == "off":
        return
    ws = _workspace_from(data)
    cw = int(eff.get("context_window", 200_000))
    budget = int(eff.get("turn0_budget", 20_000))
    rep = run_audit(workspace=ws, agent="gemini-cli", context_window=cw, probe=False)
    store.record_turn0_snapshot(str(ws.resolve()), rep["total_turn0_tokens"])

    card = format_compact_card(rep, budget=budget)
    fit = ", ".join(f"{t}→{GEMINI_TIER_PICKS[t]}" for t in store.TIERS)
    rule = (
        f"<context-scout host=\"gemini-cli\" mode=\"{eff['mode']}\" fit=\"{fit}\">\n"
        f"{card}\n"
        f"NEW substantial tasks only. Bound noisy shell outputs (`-n 30`, `-q`) and keep main context lean.\n"
        f"</context-scout>"
    )
    _emit_context("SessionStart", rule)


def handle_before_agent(data: dict[str, Any]) -> None:
    prompt = str(data.get("prompt") or "").strip()
    if not prompt:
        return
    ws = _workspace_from(data)
    eff = store.load_prefs()
    cw = int(eff.get("context_window", 200_000))

    cmd = router.parse_command(prompt)
    if cmd is not None:
        if cmd == "handoff":
            pressure = router.estimate_context_pressure(
                transcript_path=data.get("transcript_path"),
                turn0_tokens=0,
                context_window=cw,
                yellow_pct=int(eff.get("yellow_pct", 50)),
                red_pct=int(eff.get("red_pct", 75)),
            )
            hpath = router.resolve_handoff_path(None, ws)
            _emit_context("BeforeAgent", router.build_handoff_prompt(hpath, ws, pressure))
            return
        out = router.handle_command(cmd, workspace=ws)
        _emit_context("BeforeAgent", "Relay this context-scout output verbatim and do nothing else:\n\n" + out)
        return

    if eff.get("mode") == "off" or router.is_trivial(prompt):
        return

    pressure = router.estimate_context_pressure(
        transcript_path=data.get("transcript_path"),
        turn0_tokens=0,
        context_window=cw,
        yellow_pct=int(eff.get("yellow_pct", 50)),
        red_pct=int(eff.get("red_pct", 75)),
    )
    tier, basis = router.guess_tier(prompt)
    hint = (
        f"[context-scout: hint={tier}({GEMINI_TIER_PICKS[tier]},{basis}) "
        f"| ctx={pressure['pct']}%({pressure['level']})]"
    )
    _emit_context("BeforeAgent", hint)


def main() -> None:
    event = sys.argv[1] if len(sys.argv) > 1 else ""
    data = _read_stdin()
    if event == "session_start":
        handle_session_start(data)
    elif event == "before_agent":
        handle_before_agent(data)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        pass
    sys.exit(0)
