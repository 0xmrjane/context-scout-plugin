#!/usr/bin/env python3
"""Persistent state, preferences, outcome learning, and savings ledger for context-scout.

Stores everything under PLUGIN_DATA (or ~/.gemini/antigravity/plugin_data/context-scout)
so it never pollutes ~/.claude or workspace directories.
"""
from __future__ import annotations

import json
import os
import tempfile
import time
from pathlib import Path
from typing import Any

TIERS = ("T1", "T2", "T3", "T4")
MODES = ("auto", "ask", "inform", "off")
ACTIONS = ("switch", "ask", "stay")

DEFAULT_PREFS: dict[str, Any] = {
    "mode": "auto",               # auto | ask | inform | off
    "receipts": "mismatch-only",  # always | mismatch-only
    "session_card": "always",     # always | warning-only | off
    "hygiene": "on",              # on | off (safe PreToolUse command output compaction)
    "context_window": 200_000,
    "turn0_budget": 20_000,       # warn when Turn-0 exceeds this
    "yellow_pct": 50,             # start recommending context offloading
    "red_pct": 75,                # recommend /compact or scout: handoff
    "tier_defaults": {},          # e.g. {"T1": "switch", "T3": "stay"}
}


def data_dir() -> Path:
    env = os.environ.get("PLUGIN_DATA") or os.environ.get("CONTEXT_SCOUT_DATA")
    if env:
        p = Path(env).expanduser()
    else:
        p = Path.home() / ".gemini" / "antigravity" / "plugin_data" / "context-scout"
    p.mkdir(parents=True, exist_ok=True)
    return p


def _read_json(path: Path, default: Any) -> Any:
    try:
        if path.is_file():
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, type(default)):
                return data
    except Exception:
        pass
    return default


def _write_json(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".cs_")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


# --- Preferences -------------------------------------------------------------

def prefs_path() -> Path:
    return data_dir() / "prefs.json"


def load_prefs() -> dict[str, Any]:
    raw = _read_json(prefs_path(), {})
    eff = dict(DEFAULT_PREFS)
    eff["tier_defaults"] = dict(DEFAULT_PREFS["tier_defaults"])
    for k, v in raw.items():
        if k == "tier_defaults" and isinstance(v, dict):
            eff["tier_defaults"] = {
                t.upper(): a for t, a in v.items()
                if t.upper() in TIERS and a in ACTIONS
            }
        elif k in eff:
            eff[k] = v
    return eff


def save_prefs(p: dict[str, Any]) -> dict[str, Any]:
    _write_json(prefs_path(), p)
    return p


def update_pref(**kwargs: Any) -> dict[str, Any]:
    p = load_prefs()
    p.update(kwargs)
    return save_prefs(p)


def set_tier_default(tier: str, action: str) -> dict[str, Any]:
    t = tier.upper()
    if t not in TIERS:
        raise ValueError(f"Unknown tier: {tier}")
    p = load_prefs()
    td = dict(p.get("tier_defaults") or {})
    if action == "clear":
        td.pop(t, None)
    elif action in ACTIONS:
        td[t] = action
    else:
        raise ValueError(f"Unknown action: {action}")
    p["tier_defaults"] = td
    return save_prefs(p)


def action_for(tier: str, eff: dict[str, Any] | None = None) -> str:
    eff = eff or load_prefs()
    t = tier.upper()
    td = eff.get("tier_defaults") or {}
    if t in td and td[t] in ACTIONS:
        return td[t]
    mode = eff.get("mode", "auto")
    if mode == "auto":
        return "switch"
    if mode == "ask":
        return "ask"
    return "stay"


def reset_prefs() -> dict[str, Any]:
    p = dict(DEFAULT_PREFS)
    p["tier_defaults"] = {}
    return save_prefs(p)


# --- Outcomes (Weak Result Learning) -----------------------------------------

def outcomes_path() -> Path:
    return data_dir() / "outcomes.json"


def load_outcomes() -> list[dict[str, Any]]:
    return _read_json(outcomes_path(), [])


def record_outcome(
    tier: str,
    model: str,
    status: str,
    why: str = "",
    call_id: str = "",
    estimated_saved_tokens: int = 0,
) -> dict[str, Any]:
    rows = load_outcomes()
    rec = {
        "ts": int(time.time()),
        "tier": tier.upper(),
        "model": model,
        "status": status,  # ok | weak | error
        "why": why[:160] if why else "",
        "id": call_id,
        "saved_tokens": max(0, int(estimated_saved_tokens)),
    }
    rows.append(rec)
    rows = rows[-200:]  # keep bounded
    _write_json(outcomes_path(), rows)
    return rec


def mark_last_weak() -> dict[str, Any] | None:
    rows = load_outcomes()
    for rec in reversed(rows):
        if rec.get("status") != "weak":
            rec["status"] = "weak"
            _write_json(outcomes_path(), rows)
            return rec
    return None


def forget_outcomes() -> None:
    _write_json(outcomes_path(), [])


def avoided_pairs(window_days: int = 30, min_runs: int = 3, weak_ratio: float = 0.4) -> list[dict[str, Any]]:
    """Return (tier, model) pairs whose weak+error rate >= weak_ratio over recent runs."""
    cutoff = int(time.time()) - window_days * 86400
    buckets: dict[tuple[str, str], list[str]] = {}
    for r in load_outcomes():
        if int(r.get("ts", 0)) < cutoff:
            continue
        t = str(r.get("tier") or "").upper()
        m = str(r.get("model") or "")
        st = str(r.get("status") or "")
        if t in ("T1", "T2", "T3") and m and st in ("ok", "weak", "error"):
            buckets.setdefault((t, m), []).append(st)
    out = []
    for (t, m), statuses in buckets.items():
        n = len(statuses)
        bad = sum(1 for s in statuses if s in ("weak", "error"))
        if n >= min_runs and (bad / n) >= weak_ratio:
            out.append({"tier": t, "model": m, "weak": bad, "n": n})
    return out


# --- Baseline & Savings Ledger -----------------------------------------------

def ledger_path() -> Path:
    return data_dir() / "ledger.json"


def record_turn0_snapshot(workspace_key: str, total_tokens: int) -> dict[str, Any]:
    """Track first-seen baseline and latest Turn-0 token count per workspace."""
    led = _read_json(ledger_path(), {"workspaces": {}})
    ws = led.setdefault("workspaces", {})
    entry = ws.get(workspace_key)
    now = int(time.time())
    if not isinstance(entry, dict):
        entry = {
            "baseline_tokens": total_tokens,
            "baseline_ts": now,
            "best_tokens": total_tokens,
            "last_tokens": total_tokens,
            "last_ts": now,
        }
    else:
        entry["last_tokens"] = total_tokens
        entry["last_ts"] = now
        entry["best_tokens"] = min(int(entry.get("best_tokens", total_tokens)), total_tokens)
    ws[workspace_key] = entry
    _write_json(ledger_path(), led)
    return entry


def savings_summary() -> dict[str, Any]:
    rows = load_outcomes()
    routed_ok = [r for r in rows if r.get("status") == "ok"]
    weak = [r for r in rows if r.get("status") == "weak"]
    errors = [r for r in rows if r.get("status") == "error"]
    by_tier: dict[str, int] = {}
    for r in routed_ok:
        t = str(r.get("tier") or "?")
        by_tier[t] = by_tier.get(t, 0) + 1
    led = _read_json(ledger_path(), {"workspaces": {}})
    ws_deltas = []
    for k, v in (led.get("workspaces") or {}).items():
        base = int(v.get("baseline_tokens", 0))
        last = int(v.get("last_tokens", 0))
        ws_deltas.append({"workspace": k, "baseline": base, "current": last, "saved": base - last})
    return {
        "total_routed": len(rows),
        "ok": len(routed_ok),
        "weak": len(weak),
        "errors": len(errors),
        "by_tier": by_tier,
        "turn0_deltas": ws_deltas,
    }


# --- Per-Conversation Hook State (Debouncing + mtime Cache) ------------------

def state_path() -> Path:
    return data_dir() / "hook_state.json"


def load_hook_state() -> dict[str, Any]:
    return _read_json(state_path(), {})


def save_hook_state(st: dict[str, Any]) -> None:
    # Keep last 64 conversations
    if len(st) > 64:
        for k in list(st.keys())[:-64]:
            st.pop(k, None)
    _write_json(state_path(), st)
