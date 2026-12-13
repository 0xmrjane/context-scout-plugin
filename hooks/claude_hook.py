#!/usr/bin/env python3
"""Claude Code lifecycle hook adapter for context-scout (v1.2.0).

Events:
  - session_start (SessionStart): Fast Turn-0 audit (agent="claude") + Inject-Once compact rule.
  - user_prompt   (UserPromptSubmit): Quick commands (zero-token block/reason), Context Pressure,
                                      handoff, and 1-line micro-hint (~20 tokens).
  - pre_tool      (PreToolUse on Bash): Safe command output hygiene (git log / pytest).
  - post_tool     (PostToolUse on Agent|Task): Record routed subagent outcomes.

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
from tokenizer import fmt_short, fmt_tokens  # noqa: E402

CLAUDE_TIER_PICKS: dict[str, str] = {
    "T1": "haiku",
    "T2": "sonnet",
    "T3": "opus",
    "T4": "opus",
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


def _claude_session_rule(eff: dict[str, Any], turn0_summary: str) -> str:
    fit = ", ".join(f"{t}→{CLAUDE_TIER_PICKS[t]}" for t in store.TIERS)
    actions = " ".join(f"{t}={store.action_for(t, eff)}" for t in store.TIERS)
    return (
        f"<context-scout host=\"claude\" mode=\"{eff['mode']}\" fit=\"{fit}\" act=\"{actions}\">\n"
        f"{turn0_summary}\n"
        f"NEW substantial tasks only (skip follow-ups/quick Qs).\n"
        f"On `switch`: call Agent tool with `model=<fit>` and description prefixed `ContextScout: <Tier> · ` "
        f"(keep 1-2 step/destructive/interactive tasks here).\n"
        f"Hygiene: offload multi-file reads/logs to subagents on `yellow`/`red`, and bound noisy shell outputs.\n"
        f"</context-scout>"
    )


def handle_session_start(data: dict[str, Any]) -> None:
    eff = store.load_prefs()
    if eff.get("mode") == "off" and eff.get("session_card") == "off":
        return
    ws = _workspace_from(data)
    cw = int(eff.get("context_window", 200_000))
    budget = int(eff.get("turn0_budget", 20_000))
    rep = run_audit(workspace=ws, agent="claude", context_window=cw, probe=False)
    store.record_turn0_snapshot(str(ws.resolve()), rep["total_turn0_tokens"])

    card = format_compact_card(rep, budget=budget)
    rule = _claude_session_rule(eff, card)
    _emit_context("SessionStart", rule)


def handle_user_prompt(data: dict[str, Any]) -> None:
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
            _emit_context("UserPromptSubmit", router.build_handoff_prompt(hpath, ws, pressure))
            return
        # Zero-token direct reply via Claude Code block+reason
        if cmd in ("burn", "audit"):
            out = router.handle_command("audit all", workspace=ws)
        else:
            out = router.handle_command(cmd, workspace=ws)
        _emit({"decision": "block", "reason": out})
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
    act = store.action_for(tier, eff)
    offload = " OFFLOAD-RECOMMENDED" if pressure["level"] in ("yellow", "red") else ""
    hint = (
        f"[context-scout: hint={tier}({CLAUDE_TIER_PICKS[tier]},{basis}) act={act} "
        f"| ctx={pressure['pct']}%({pressure['level']}){offload}]"
    )
    _emit_context("UserPromptSubmit", hint)


def handle_pre_tool(data: dict[str, Any]) -> None:
    try:
        eff = store.load_prefs()
        if eff.get("hygiene", "on") != "on":
            return
        if data.get("tool_name") != "Bash":
            return
        ti = data.get("tool_input") if isinstance(data.get("tool_input"), dict) else {}
        cmd_line = str(ti.get("command") or "")
        new_cmd, reason = router.compact_command(cmd_line)
        if new_cmd:
            updated = dict(ti)
            updated["command"] = new_cmd
            _emit({
                "hookSpecificOutput": {
                    "hookEventName": "PreToolUse",
                    "permissionDecision": "allow",
                    "permissionDecisionReason": reason,
                    "updatedInput": updated,
                }
            })
    except Exception:
        pass


def handle_post_tool(data: dict[str, Any]) -> None:
    try:
        if data.get("tool_name") not in ("Agent", "Task"):
            return
        ti = data.get("tool_input") if isinstance(data.get("tool_input"), dict) else {}
        tier = router.tier_from_tag(str(ti.get("description") or ""))
        if not tier:
            return
        model = str(ti.get("model") or "sonnet")
        err = data.get("error")
        store.record_outcome(
            tier=tier,
            model=model,
            status="error" if err else "ok",
            why=str(err)[:120] if err else "",
        )
    except Exception:
        pass


def main() -> None:
    event = sys.argv[1] if len(sys.argv) > 1 else ""
    data = _read_stdin()
    if event == "session_start":
        handle_session_start(data)
    elif event == "user_prompt":
        handle_user_prompt(data)
    elif event == "pre_tool":
        handle_pre_tool(data)
    elif event == "post_tool":
        handle_post_tool(data)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        pass
    sys.exit(0)
