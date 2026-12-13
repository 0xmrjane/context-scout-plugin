#!/usr/bin/env python3
"""Antigravity lifecycle hook runner for context-scout.

Events:
  - session_start  (SessionStart): Fast Turn-0 audit (Zero-Token user_markdown card)
                                   + Inject-Once compact routing rule (~120 tokens).
  - pre_invocation (PreInvocation): Gated on invocationNum == 0. Handles quick commands,
                                    config mtime change detection, Context Pressure alerts,
                                    and 1-line micro-hint (~20 tokens).
  - post_tool      (PostToolUse):  Records invoke_subagent outcomes for learning & savings.

Always speaks Antigravity's camelCase JSON contract and exits 0 (fail-open).
"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "skills" / "context-scout" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import router  # noqa: E402
import store  # noqa: E402
from audit_engine import config_mtime_fingerprint, run_audit  # noqa: E402
from cli import format_compact_card  # noqa: E402
from tokenizer import fmt_short, fmt_tokens  # noqa: E402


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


def _workspace_from(data: dict[str, Any]) -> Path:
    ws_list = data.get("workspacePaths")
    if isinstance(ws_list, list) and ws_list:
        return Path(str(ws_list[0]))
    cwd = data.get("cwd")
    if isinstance(cwd, str) and cwd.strip():
        return Path(cwd)
    return Path.cwd()


def _user_markdown_step(markdown: str, system_msg: str = "") -> dict[str, Any]:
    return {
        "systemMessage": {
            "systemMessage": system_msg,
            "metadata": {"user_markdown": markdown},
        }
    }


# --- 1. SessionStart ---------------------------------------------------------

def handle_session_start(data: dict[str, Any]) -> None:
    eff = store.load_prefs()
    if eff.get("mode") == "off" and eff.get("session_card") == "off":
        _emit({})
        return

    ws = _workspace_from(data)
    cw = int(eff.get("context_window", 200_000))
    budget = int(eff.get("turn0_budget", 20_000))
    conv_id = str(data.get("conversationId") or "")

    # Fast Antigravity Turn-0 audit (offline, no --probe)
    rep = run_audit(workspace=ws, agent="antigravity", context_window=cw, probe=False)
    store.record_turn0_snapshot(str(ws.resolve()), rep["total_turn0_tokens"])
    fp = config_mtime_fingerprint(ws)

    # Save session state (Turn-0 count + config fingerprint)
    if conv_id:
        st = store.load_hook_state()
        st[conv_id] = {
            "turn0": rep["total_turn0_tokens"],
            "fp": fp,
            "last_prompt": "",
            "pressure_alerted": "green",
        }
        store.save_hook_state(st)

    steps: list[dict[str, Any]] = []

    # Show Zero-Token UI card if enabled (or if over budget / warning)
    over_budget = rep["total_turn0_tokens"] > budget
    has_warn = bool(rep.get("warnings"))
    card_pref = eff.get("session_card", "always")
    if card_pref == "always" or (card_pref == "warning-only" and (over_budget or has_warn)):
        card_md = format_compact_card(rep, budget=budget)
        # Only pass a short warning to the model if actually over budget or rule-capped
        warn_sys = ""
        if over_budget or has_warn:
            warn_sys = (
                f"[context-scout alert: Turn-0 is {fmt_tokens(rep['total_turn0_tokens'])} tok "
                f"({rep['tax_percentage']}%). Suggest `scout: trim` or offloading work to subagents.]"
            )
        steps.append(_user_markdown_step(card_md, system_msg=warn_sys))

    # Inject-Once compact routing policy (~120 tokens)
    if eff.get("mode") != "off":
        steps.append({"systemMessage": {"systemMessage": router.build_session_rule(eff)}})

    _emit({"injectSteps": steps} if steps else {})


# --- 2. PreInvocation --------------------------------------------------------

def handle_pre_invocation(data: dict[str, Any]) -> None:
    # Gate on invocationNum == 0 so we never re-run on tool-call follow-up invocations
    inv_num = data.get("invocationNum")
    if isinstance(inv_num, int) and inv_num > 0:
        _emit({})
        return

    prompt = (data.get("lastUserInput") or "").strip()
    if not prompt:
        _emit({})
        return

    conv_id = str(data.get("conversationId") or "")
    ws = _workspace_from(data)
    st = store.load_hook_state()
    conv_state = st.get(conv_id) if isinstance(st.get(conv_id), dict) else {
        "turn0": 0,
        "fp": "",
        "last_prompt": "",
        "pressure_alerted": "green",
    }

    digest = hashlib.sha256(prompt.encode("utf-8", "replace")).hexdigest()[:16]
    if conv_id and conv_state.get("last_prompt") == digest:
        _emit({})
        return
    conv_state["last_prompt"] = digest

    # A. Handle Quick Commands (`scout: ...` / `context-scout: ...`)
    cmd = router.parse_command(prompt)
    if cmd is not None:
        if conv_id:
            st[conv_id] = conv_state
            store.save_hook_state(st)
        if cmd == "handoff":
            eff_h = store.load_prefs()
            cw_h = int(eff_h.get("context_window", 200_000))
            pressure_h = router.estimate_context_pressure(
                transcript_path=data.get("transcriptPath"),
                turn0_tokens=int(conv_state.get("turn0", 0)),
                context_window=cw_h,
                yellow_pct=int(eff_h.get("yellow_pct", 50)),
                red_pct=int(eff_h.get("red_pct", 75)),
            )
            hpath = router.resolve_handoff_path(data.get("artifactDirectoryPath"), ws)
            hprompt = router.build_handoff_prompt(hpath, ws, pressure_h)
            _emit({"injectSteps": [{"systemMessage": {"systemMessage": hprompt}}]})
            return
        out_md = router.handle_command(cmd, workspace=ws)
        _emit({
            "injectSteps": [
                _user_markdown_step(
                    out_md,
                    system_msg=(
                        "context-scout command output was already rendered to the user above. "
                        "Do not repeat it; reply with a single short confirmation."
                    ),
                )
            ]
        })
        return

    eff = store.load_prefs()
    cw = int(eff.get("context_window", 200_000))
    budget = int(eff.get("turn0_budget", 20_000))
    steps: list[dict[str, Any]] = []

    # B. Fast mtime check (<5ms): re-audit only if config files changed mid-session
    cur_fp = config_mtime_fingerprint(ws)
    if conv_state.get("fp") and cur_fp != conv_state.get("fp"):
        rep = run_audit(workspace=ws, agent="antigravity", context_window=cw, probe=False)
        old_t0 = int(conv_state.get("turn0", 0))
        new_t0 = rep["total_turn0_tokens"]
        delta = new_t0 - old_t0
        sign = "+" if delta > 0 else ""
        conv_state["turn0"] = new_t0
        conv_state["fp"] = cur_fp
        card = format_compact_card(rep, budget=budget) + f" *(config changed: {sign}{fmt_tokens(delta)} tok)*"
        steps.append(_user_markdown_step(card, system_msg=""))
    elif not conv_state.get("fp"):
        conv_state["fp"] = cur_fp

    # C. Real-time Context Pressure check (<2ms via transcriptPath size)
    pressure = router.estimate_context_pressure(
        transcript_path=data.get("transcriptPath"),
        turn0_tokens=int(conv_state.get("turn0", 0)),
        context_window=cw,
        yellow_pct=int(eff.get("yellow_pct", 50)),
        red_pct=int(eff.get("red_pct", 75)),
    )
    prev_lvl = str(conv_state.get("pressure_alerted", "green"))
    cur_lvl = pressure["level"]
    rank = {"green": 0, "yellow": 1, "red": 2}
    if rank.get(cur_lvl, 0) > rank.get(prev_lvl, 0):
        conv_state["pressure_alerted"] = cur_lvl
        if cur_lvl == "red":
            steps.append(
                _user_markdown_step(
                    f"> `🚨 context-scout` **Context Pressure RED (~{pressure['pct']}% of {fmt_short(cw)})** · "
                    f"Consider `/compact` or type `scout: handoff` to start a clean fresh session.",
                    system_msg="",
                )
            )
        elif cur_lvl == "yellow":
            steps.append(
                _user_markdown_step(
                    f"> `⚠️ context-scout` **Context Pressure YELLOW (~{pressure['pct']}% of {fmt_short(cw)})** · "
                    f"Offloading multi-file reads to `research`/`flash` subagents recommended.",
                    system_msg="",
                )
            )

    # D. Micro-Hint (~20 tokens) for new substantial prompts
    if eff.get("mode") != "off" and not router.is_trivial(prompt):
        hint = router.build_turn_hint(prompt, eff, pressure)
        steps.append({"systemMessage": {"systemMessage": hint}})

    if conv_id:
        st[conv_id] = conv_state
        store.save_hook_state(st)

    _emit({"injectSteps": steps} if steps else {})


# --- 3. PreToolUse (run_command Output Hygiene) ------------------------------

def handle_pre_tool(data: dict[str, Any]) -> None:
    try:
        eff = store.load_prefs()
        if eff.get("hygiene", "on") != "on":
            _emit({"decision": "allow"})
            return
        tc = data.get("toolCall") if isinstance(data.get("toolCall"), dict) else {}
        if tc.get("name") != "run_command":
            _emit({"decision": "allow"})
            return
        args = tc.get("args") if isinstance(tc.get("args"), dict) else {}
        cmd_line = str(args.get("CommandLine") or "")
        new_cmd, reason = router.compact_command(cmd_line)
        if new_cmd:
            _emit({
                "decision": "allow",
                "reason": reason,
                "overwrite": {"CommandLine": new_cmd},
            })
            return
    except Exception:
        pass
    _emit({"decision": "allow"})


# --- 4. PostToolUse (invoke_subagent) ----------------------------------------

def handle_post_tool(data: dict[str, Any]) -> None:
    try:
        tc = data.get("toolCall") if isinstance(data.get("toolCall"), dict) else {}
        if tc.get("name") != "invoke_subagent":
            _emit({})
            return
        args = tc.get("args") if isinstance(tc.get("args"), dict) else {}
        tier = router.tier_from_tag(str(args.get("Prompt") or "")) or router.tier_from_tag(
            str(args.get("Role") or "")
        )
        if not tier:
            _emit({})
            return
        model = str(args.get("Model") or "inherit")
        err = data.get("error")
        status = "error" if err else "ok"
        store.record_outcome(
            tier=tier,
            model=model,
            status=status,
            why=str(err)[:120] if err else "",
            call_id=str(tc.get("id") or ""),
        )
    except Exception:
        pass
    _emit({})


def main() -> None:
    event = sys.argv[1] if len(sys.argv) > 1 else ""
    data = _read_stdin()
    if event == "session_start":
        handle_session_start(data)
    elif event == "pre_invocation":
        handle_pre_invocation(data)
    elif event == "pre_tool":
        handle_pre_tool(data)
    elif event == "post_tool":
        handle_post_tool(data)
    else:
        _emit({})


if __name__ == "__main__":
    try:
        main()
    except Exception:
        _emit({})
    sys.exit(0)
