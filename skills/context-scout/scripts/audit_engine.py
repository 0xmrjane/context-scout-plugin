#!/usr/bin/env python3
"""Turn-0 Context Auditor & Actionable Trim Engine for context-scout.

Scans:
  - Antigravity Native: Global/Workspace rules (with 24KB cap & 20k budget checks),
    Skills Turn-0 progressive disclosure footprint (name + description),
    and MCP configs + ~/.gemini/antigravity/mcp/ live schema cache (Eager vs Lazy).
  - Cross-Agent (ctx-burn compatible): Claude Code, Codex (TOML), Claude Desktop,
    Cursor (.mdc frontmatter-aware), Windsurf, VS Code Copilot, Gemini CLI, Cline.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import tomllib
from pathlib import Path
from typing import Any

from mcp_probe import (
    DEFAULT_PROBE_TIMEOUT_MS,
    lookup_registry,
    match_antigravity_cache,
    probe_servers_parallel,
    read_antigravity_mcp_cache,
)
from tokenizer import count_tokens, tokenizer_mode

AGY_RULE_FILE_BYTE_CAP = 24_000
AGY_AGGREGATE_RULES_BUDGET = 20_000

_FRONTMATTER_RE = re.compile(r"\A---\s*\r?\n(.*?)\r?\n---\s*(?:\r?\n|$)", re.S)


# --- Helpers -----------------------------------------------------------------

def _short_path(path: Path, workspace: Path | None = None) -> str:
    try:
        if workspace:
            rel = path.resolve().relative_to(workspace.resolve())
            return rel.as_posix()
    except Exception:
        pass
    try:
        home = Path.home().resolve()
        rel = path.resolve().relative_to(home)
        return "~/" + rel.as_posix()
    except Exception:
        return str(path)


def _read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8", errors="replace"))
    except Exception:
        return None


def parse_frontmatter(text: str) -> dict[str, str]:
    """Lightweight YAML frontmatter parser (stdlib-only) supporting folded/literal scalars."""
    m = _FRONTMATTER_RE.match(text)
    if not m:
        return {}
    block = m.group(1)
    result: dict[str, str] = {}
    lines = block.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i]
        km = re.match(r"^([A-Za-z0-9_-]+)\s*:\s*(.*)$", line)
        if not km:
            i += 1
            continue
        key = km.group(1).strip().lower()
        val = km.group(2).strip()
        if val in (">", ">-", "|", "|-"):
            buf: list[str] = []
            i += 1
            while i < len(lines) and (lines[i].startswith("  ") or lines[i].startswith("\t") or not lines[i].strip()):
                buf.append(lines[i].strip())
                i += 1
            result[key] = " ".join(x for x in buf if x).strip()
            continue
        if (val.startswith('"') and val.endswith('"')) or (val.startswith("'") and val.endswith("'")):
            val = val[1:-1]
        result[key] = val
        i += 1
    return result


def _find_repo_root(start: Path) -> Path:
    cur = start.resolve()
    for p in [cur, *cur.parents]:
        if (p / ".git").exists():
            return p
    return cur


def _ancestor_dirs(cwd: Path) -> list[Path]:
    """Return directories from repo root down to cwd (inclusive)."""
    cur = cwd.resolve()
    root = _find_repo_root(cur)
    dirs: list[Path] = []
    p = cur
    while True:
        dirs.append(p)
        if p == root or p.parent == p:
            break
        p = p.parent
    dirs.reverse()
    return dirs


def _enabled_antigravity_plugins(gemini_config_dir: Path) -> dict[str, dict[str, Any]]:
    """Return map of plugin_dir_name -> {path, enabled, builtin, manifest}."""
    cfg = _read_json(gemini_config_dir / "config.json") or {}
    cfg_plugins = cfg.get("plugins") if isinstance(cfg, dict) else {}
    if not isinstance(cfg_plugins, dict):
        cfg_plugins = {}

    plugins: dict[str, dict[str, Any]] = {}
    pdir = gemini_config_dir / "plugins"
    if pdir.is_dir():
        for entry in sorted(pdir.iterdir(), key=lambda x: x.name.lower()):
            if not entry.is_dir():
                continue
            manifest = _read_json(entry / "plugin.json") or {}
            if not isinstance(manifest, dict):
                manifest = {}
            c_entry = cfg_plugins.get(entry.name)
            if isinstance(c_entry, dict) and "enabled" in c_entry:
                enabled = bool(c_entry["enabled"])
            else:
                enabled = not bool(manifest.get("disabled", False))
            plugins[entry.name] = {
                "path": entry,
                "enabled": enabled,
                "builtin": False,
                "manifest": manifest,
            }
    return plugins


def _parse_mcp_servers_dict(
    raw_servers: dict[str, Any],
    agent: str,
    source_label: str,
    scope: str,
    plugin_name: str | None = None,
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    if not isinstance(raw_servers, dict):
        return out
    for name, cfg in raw_servers.items():
        if not isinstance(cfg, dict):
            continue
        if cfg.get("disabled") is True or cfg.get("enabled") is False:
            continue
        command = str(cfg.get("command") or "")
        args = [str(a) for a in (cfg.get("args") or []) if a is not None]
        url = str(cfg.get("url") or cfg.get("serverUrl") or cfg.get("httpUrl") or "")
        env = cfg.get("env") if isinstance(cfg.get("env"), dict) else {}
        transport = "remote" if (url and not command) else "stdio"
        out.append({
            "name": str(name),
            "agent": agent,
            "plugin": plugin_name,
            "source": source_label,
            "scope": scope,
            "transport": transport,
            "command": command,
            "args": args,
            "url": url,
            "env": env,
        })
    return out


# --- Antigravity Native Scanner ----------------------------------------------

def _scan_antigravity(
    workspace: Path,
    include_global: bool,
    home: Path,
) -> dict[str, Any]:
    rules: list[dict[str, Any]] = []
    conditional_rules: list[dict[str, Any]] = []
    skills: list[dict[str, Any]] = []
    mcp_configs: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    seen_files: set[str] = set()
    seen_skills: set[str] = set()

    def add_rule_file(path: Path, scope: str, source_tag: str) -> None:
        try:
            key = str(path.resolve()).lower()
        except OSError:
            key = str(path).lower()
        if key in seen_files or not path.is_file():
            return
        text = _read_text(path)
        if text is None:
            return
        seen_files.add(key)
        fm = parse_frontmatter(text)
        trigger = (fm.get("trigger") or "always_on").lower()
        bsize = len(text.encode("utf-8"))
        tok = count_tokens(text)
        rec = {
            "agent": "antigravity",
            "path": _short_path(path, workspace),
            "abs_path": str(path),
            "scope": scope,
            "source": source_tag,
            "trigger": trigger,
            "bytes": bsize,
            "tokens": tok,
            "over_24kb": bsize > AGY_RULE_FILE_BYTE_CAP,
        }
        if trigger in ("model_decision", "glob", "manual"):
            # Only description is loaded at Turn-0 for model_decision rules
            desc = fm.get("description") or fm.get("summary") or ""
            rec["turn0_tokens"] = count_tokens(f"{path.name}: {desc}") if (trigger == "model_decision" and desc) else 0
            conditional_rules.append(rec)
        else:
            rec["turn0_tokens"] = tok
            rules.append(rec)
            if rec["over_24kb"]:
                warnings.append({
                    "code": "RULE_OVER_24KB",
                    "severity": "high",
                    "path": rec["path"],
                    "message": f"{rec['path']} is {bsize:,} bytes (exceeds Antigravity 24,000-byte per-file cap and will be truncated).",
                })

    def add_skill_file(path: Path, scope: str, plugin_name: str | None = None) -> None:
        if not path.is_file():
            return
        text = _read_text(path)
        if text is None:
            return
        fm = parse_frontmatter(text)
        sname = fm.get("name") or path.parent.name
        if sname.lower() in seen_skills:
            return
        seen_skills.add(sname.lower())
        desc = fm.get("description") or ""
        # Antigravity injects "- <name> (<path>): <description>" in <skills>
        injected = f"- {sname} ({path}): {desc}"
        skills.append({
            "name": sname,
            "plugin": plugin_name,
            "scope": scope,
            "path": _short_path(path, workspace),
            "turn0_tokens": count_tokens(injected),
            "full_tokens": count_tokens(text),
            "desc_chars": len(desc),
        })

    # 1. Workspace hierarchical discovery (repo root -> cwd)
    for d in _ancestor_dirs(workspace):
        for fname in ("GEMINI.md", "AGENTS.md"):
            add_rule_file(d / fname, "project", "workspace-root")
        for ag_dir_name in (".agents", ".agent", "_agents", "_agent"):
            ag_dir = d / ag_dir_name
            if not ag_dir.is_dir():
                continue
            rdir = ag_dir / "rules"
            if rdir.is_dir():
                for rf in sorted(rdir.rglob("*.md")):
                    add_rule_file(rf, "project", f"{ag_dir_name}/rules")
            sdir = ag_dir / "skills"
            if sdir.is_dir():
                for sf in sorted(sdir.glob("*/SKILL.md")):
                    add_skill_file(sf, "project")
            mcfg = _read_json(ag_dir / "mcp_config.json")
            if isinstance(mcfg, dict):
                mcp_configs.extend(
                    _parse_mcp_servers_dict(
                        mcfg.get("mcpServers") or {},
                        "antigravity",
                        _short_path(ag_dir / "mcp_config.json", workspace),
                        "project",
                    )
                )

    # 2. Global Antigravity (~/.gemini/config/)
    gemini_cfg = home / ".gemini" / "config"
    if include_global and gemini_cfg.is_dir():
        for fname in ("GEMINI.md", "AGENTS.md"):
            add_rule_file(gemini_cfg / fname, "global", "global-config")
        rdir = gemini_cfg / "rules"
        if rdir.is_dir():
            for rf in sorted(rdir.rglob("*.md")):
                add_rule_file(rf, "global", "global-rules")
        sdir = gemini_cfg / "skills"
        if sdir.is_dir():
            for sf in sorted(sdir.glob("*/SKILL.md")):
                add_skill_file(sf, "global")
        mcfg = _read_json(gemini_cfg / "mcp_config.json")
        if isinstance(mcfg, dict):
            mcp_configs.extend(
                _parse_mcp_servers_dict(
                    mcfg.get("mcpServers") or {},
                    "antigravity",
                    _short_path(gemini_cfg / "mcp_config.json", workspace),
                    "global",
                )
            )

        # Enabled Plugins
        for pname, pinfo in _enabled_antigravity_plugins(gemini_cfg).items():
            if not pinfo["enabled"]:
                continue
            ppath: Path = pinfo["path"]
            prules = ppath / "rules"
            if prules.is_dir():
                for rf in sorted(prules.rglob("*.md")):
                    add_rule_file(rf, "global", f"plugin:{pname}")
            pskills = ppath / "skills"
            if pskills.is_dir():
                for sf in sorted(pskills.glob("*/SKILL.md")):
                    add_skill_file(sf, "global", plugin_name=pname)
            pmcp = _read_json(ppath / "mcp_config.json")
            if isinstance(pmcp, dict):
                mcp_configs.extend(
                    _parse_mcp_servers_dict(
                        pmcp.get("mcpServers") or {},
                        "antigravity",
                        _short_path(ppath / "mcp_config.json", workspace),
                        "global",
                        plugin_name=pname,
                    )
                )

        # Built-in skills (present in ~/.gemini/antigravity/builtin/skills)
        builtin_skills = home / ".gemini" / "antigravity" / "builtin" / "skills"
        if builtin_skills.is_dir():
            for sf in sorted(builtin_skills.glob("*/SKILL.md")):
                add_skill_file(sf, "builtin", plugin_name="builtin")

    # 3. Check Antigravity Aggregate Rules Budget (20,000 tokens)
    agg_rule_tokens = sum(r["turn0_tokens"] for r in rules)
    if agg_rule_tokens > AGY_AGGREGATE_RULES_BUDGET:
        warnings.append({
            "code": "RULES_OVER_20K_BUDGET",
            "severity": "high",
            "path": "aggregate-rules",
            "message": (
                f"Always-on + global rules total {agg_rule_tokens:,} tokens "
                f"(exceeds Antigravity 20,000-token rules budget; overflow rules will be demoted to pointers)."
            ),
        })

    # 4. Also pick up cached MCP servers from ~/.gemini/antigravity/mcp/ not in mcp_config.json
    #    (e.g., marketplace plugins like figma / gemini-api whose MCP servers are managed by Antigravity)
    agy_cache = read_antigravity_mcp_cache(home / ".gemini" / "antigravity" / "mcp") if include_global else {}
    matched_cache_keys: set[str] = set()
    mcp_results: list[dict[str, Any]] = []

    for srv in mcp_configs:
        ckey, cdata = match_antigravity_cache(srv["name"], srv.get("plugin"), agy_cache)
        if ckey and cdata:
            matched_cache_keys.add(ckey)
            # In Antigravity, servers with <= 3 tools are typically Eager; larger ones are Lazy
            # (Lazy tools only inject names at Turn-0; instructions.md is loaded when read)
            is_eager = cdata["tools_count"] <= 3
            turn0_tok = cdata["full_schema_tokens"] if is_eager else cdata["lazy_name_tokens"]
            mcp_results.append({
                **srv,
                "tools_count": cdata["tools_count"],
                "tokens": turn0_tok,
                "full_schema_tokens": cdata["full_schema_tokens"],
                "instruction_tokens": cdata["instruction_tokens"],
                "loading_mode": "eager" if is_eager else "lazy",
                "method": "antigravity-cache",
            })
        else:
            tcount, tok, method = lookup_registry(
                srv["name"], srv["command"], srv["args"], srv["url"], srv["transport"]
            )
            mcp_results.append({
                **srv,
                "tools_count": tcount,
                "tokens": tok,
                "full_schema_tokens": tok,
                "instruction_tokens": 0,
                "loading_mode": "estimated",
                "method": method,
            })

    # Include remaining cached servers from enabled plugins (e.g., figma_figma, gemini-api_gemini-api-docs)
    if include_global:
        enabled_plugins = {k.lower() for k, v in _enabled_antigravity_plugins(gemini_cfg).items() if v["enabled"]}
        for ckey, cdata in agy_cache.items():
            if ckey in matched_cache_keys:
                continue
            prefix = ckey.split("_", 1)[0].lower()
            if enabled_plugins and prefix not in enabled_plugins:
                continue
            is_eager = cdata["tools_count"] <= 3
            turn0_tok = cdata["full_schema_tokens"] if is_eager else cdata["lazy_name_tokens"]
            mcp_results.append({
                "name": ckey,
                "agent": "antigravity",
                "plugin": prefix,
                "source": f"~/.gemini/antigravity/mcp/{ckey}",
                "scope": "global",
                "transport": "remote",
                "command": "",
                "args": [],
                "url": "",
                "env": {},
                "tools_count": cdata["tools_count"],
                "tokens": turn0_tok,
                "full_schema_tokens": cdata["full_schema_tokens"],
                "instruction_tokens": cdata["instruction_tokens"],
                "loading_mode": "eager" if is_eager else "lazy",
                "method": "antigravity-cache",
            })

    return {
        "rules": rules,
        "conditional_rules": conditional_rules,
        "skills": skills,
        "mcp_servers": mcp_results,
        "warnings": warnings,
    }


# --- Cross-Agent Scanner (ctx-burn compatible) -------------------------------

def _scan_other_agents(
    workspace: Path,
    include_global: bool,
    home: Path,
    agent_filter: str,
) -> dict[str, Any]:
    rules: list[dict[str, Any]] = []
    conditional_rules: list[dict[str, Any]] = []
    mcp_servers: list[dict[str, Any]] = []
    seen_rules: set[str] = set()

    def want(agent: str) -> bool:
        return agent_filter == "all" or agent_filter == agent

    def add_rule(path: Path, agent: str, scope: str, conditional: bool = False) -> None:
        if not path.is_file():
            return
        try:
            key = f"{agent}:{str(path.resolve()).lower()}"
        except OSError:
            key = f"{agent}:{str(path).lower()}"
        if key in seen_rules:
            return
        text = _read_text(path)
        if text is None:
            return
        seen_rules.add(key)
        tok = count_tokens(text)
        rec = {
            "agent": agent,
            "path": _short_path(path, workspace),
            "abs_path": str(path),
            "scope": scope,
            "source": agent,
            "trigger": "conditional" if conditional else "always_on",
            "bytes": len(text.encode("utf-8")),
            "tokens": tok,
            "turn0_tokens": 0 if conditional else tok,
            "over_24kb": False,
        }
        if conditional:
            conditional_rules.append(rec)
        else:
            rules.append(rec)

    def add_mcp_json(path: Path, agent: str, scope: str, key_name: str = "mcpServers") -> None:
        data = _read_json(path)
        if not isinstance(data, dict):
            return
        servers_dict = data.get(key_name) or data.get("servers") or {}
        if isinstance(servers_dict, dict):
            mcp_servers.extend(
                _parse_mcp_servers_dict(servers_dict, agent, _short_path(path, workspace), scope)
            )

    # Claude Code
    if want("claude"):
        for rel in ("CLAUDE.md", "CLAUDE.local.md", ".claude/CLAUDE.md"):
            add_rule(workspace / rel, "claude", "project")
        crules = workspace / ".claude" / "rules"
        if crules.is_dir():
            for f in sorted(crules.rglob("*.md")):
                add_rule(f, "claude", "project")
        add_mcp_json(workspace / ".mcp.json", "claude", "project")
        if include_global:
            add_rule(home / ".claude" / "CLAUDE.md", "claude", "global")
            add_mcp_json(home / ".claude.json", "claude", "global")

    # Codex
    if want("codex"):
        codex_home = Path(os.environ.get("CODEX_HOME") or (home / ".codex"))
        if include_global:
            for fname in ("AGENTS.md", "AGENTS.override.md"):
                add_rule(codex_home / fname, "codex", "global")
        for toml_path, scope in [
            (workspace / ".codex" / "config.toml", "project"),
            *([(codex_home / "config.toml", "global")] if include_global else []),
        ]:
            if toml_path.is_file():
                try:
                    tdata = tomllib.loads(toml_path.read_text(encoding="utf-8", errors="replace"))
                    ms = tdata.get("mcp_servers") or tdata.get("mcpServers") or {}
                    if isinstance(ms, dict):
                        mcp_servers.extend(
                            _parse_mcp_servers_dict(ms, "codex", _short_path(toml_path, workspace), scope)
                        )
                except Exception:
                    pass

    # Cursor (.mdc frontmatter-aware)
    if want("cursor"):
        add_rule(workspace / ".cursorrules", "cursor", "project")
        cdir = workspace / ".cursor" / "rules"
        if cdir.is_dir():
            for f in sorted(cdir.rglob("*.mdc")):
                text = _read_text(f) or ""
                fm = parse_frontmatter(text)
                always = fm.get("alwaysapply", "").lower() == "true"
                has_globs = bool(fm.get("globs"))
                add_rule(f, "cursor", "project", conditional=(has_globs and not always))
        add_mcp_json(workspace / ".cursor" / "mcp.json", "cursor", "project")
        if include_global:
            add_mcp_json(home / ".cursor" / "mcp.json", "cursor", "global")

    # Windsurf
    if want("windsurf"):
        add_rule(workspace / ".windsurfrules", "windsurf", "project")
        if include_global:
            add_mcp_json(home / ".codeium" / "windsurf" / "mcp_config.json", "windsurf", "global")

    # VS Code Copilot
    if want("copilot"):
        add_rule(workspace / ".github" / "copilot-instructions.md", "copilot", "project")
        idir = workspace / ".github" / "instructions"
        if idir.is_dir():
            for f in sorted(idir.rglob("*.instructions.md")):
                text = _read_text(f) or ""
                fm = parse_frontmatter(text)
                add_rule(f, "copilot", "project", conditional=bool(fm.get("applyto")))
        add_mcp_json(workspace / ".vscode" / "mcp.json", "copilot", "project", key_name="servers")

    # Gemini CLI
    if want("gemini-cli"):
        add_mcp_json(workspace / ".gemini" / "settings.json", "gemini-cli", "project")
        if include_global:
            add_rule(home / ".gemini" / "GEMINI.md", "gemini-cli", "global")
            add_mcp_json(home / ".gemini" / "settings.json", "gemini-cli", "global")

    # Cline
    if want("cline"):
        cp = workspace / ".clinerules"
        if cp.is_file():
            add_rule(cp, "cline", "project")
        elif cp.is_dir():
            for f in sorted(cp.rglob("*.md")):
                add_rule(f, "cline", "project")

    # Claude Desktop
    if want("claude-desktop") and include_global:
        appdata = os.environ.get("APPDATA")
        cd_paths = []
        if appdata:
            cd_paths.append(Path(appdata) / "Claude" / "claude_desktop_config.json")
        cd_paths.append(home / "Library" / "Application Support" / "Claude" / "claude_desktop_config.json")
        for p in cd_paths:
            if p.is_file():
                add_mcp_json(p, "claude-desktop", "global")

    # Annotate MCP estimates
    enriched_mcp: list[dict[str, Any]] = []
    for srv in mcp_servers:
        tcount, tok, method = lookup_registry(
            srv["name"], srv["command"], srv["args"], srv["url"], srv["transport"]
        )
        enriched_mcp.append({
            **srv,
            "tools_count": tcount,
            "tokens": tok,
            "full_schema_tokens": tok,
            "instruction_tokens": 0,
            "loading_mode": "eager",
            "method": method,
        })

    return {
        "rules": rules,
        "conditional_rules": conditional_rules,
        "skills": [],
        "mcp_servers": enriched_mcp,
        "warnings": [],
    }


# --- Unified Audit & Trim Advisor --------------------------------------------

def run_audit(
    workspace: str | Path | None = None,
    agent: str = "antigravity",
    include_global: bool = True,
    context_window: int = 200_000,
    probe: bool = False,
    probe_timeout_ms: int = DEFAULT_PROBE_TIMEOUT_MS,
    home: Path | None = None,
) -> dict[str, Any]:
    ws = Path(workspace).expanduser().resolve() if workspace else Path.cwd().resolve()
    hm = (home or Path.home()).expanduser().resolve()
    agent_norm = (agent or "antigravity").strip().lower()

    rules: list[dict[str, Any]] = []
    conditional_rules: list[dict[str, Any]] = []
    skills: list[dict[str, Any]] = []
    mcp_servers: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []

    if agent_norm in ("antigravity", "all"):
        agy = _scan_antigravity(ws, include_global, hm)
        rules.extend(agy["rules"])
        conditional_rules.extend(agy["conditional_rules"])
        skills.extend(agy["skills"])
        mcp_servers.extend(agy["mcp_servers"])
        warnings.extend(agy["warnings"])

    if agent_norm != "antigravity":
        other = _scan_other_agents(ws, include_global, hm, agent_norm)
        rules.extend(other["rules"])
        conditional_rules.extend(other["conditional_rules"])
        mcp_servers.extend(other["mcp_servers"])
        warnings.extend(other["warnings"])

    # Opt-in live stdio probing
    if probe and mcp_servers:
        probed = probe_servers_parallel(mcp_servers, timeout_ms=probe_timeout_ms)
        for idx, res in probed.items():
            s = mcp_servers[idx]
            s["probe_status"] = res.get("status")
            if res.get("status") == "ok":
                s["tools_count"] = res["tools_count"]
                s["tool_tokens"] = res["tool_tokens"]
                s["instruction_tokens"] = res["instruction_tokens"]
                s["full_schema_tokens"] = res["tokens"]
                # Preserve lazy-aware turn0 for Antigravity if >3 tools
                if s.get("agent") == "antigravity" and s.get("loading_mode") == "lazy":
                    s["tokens"] = max(s["tokens"], res["tools_count"] * 5)
                else:
                    s["tokens"] = res["tokens"]
                s["method"] = "live-probe"

    # Sort descending by Turn-0 cost
    rules.sort(key=lambda r: r["turn0_tokens"], reverse=True)
    skills.sort(key=lambda s: s["turn0_tokens"], reverse=True)
    mcp_servers.sort(key=lambda m: m["tokens"], reverse=True)

    rules_tokens = sum(r["turn0_tokens"] for r in rules) + sum(r.get("turn0_tokens", 0) for r in conditional_rules)
    skills_tokens = sum(s["turn0_tokens"] for s in skills)
    mcp_tokens = sum(m["tokens"] for m in mcp_servers)
    total_tokens = rules_tokens + skills_tokens + mcp_tokens
    pct = (total_tokens / max(1, context_window)) * 100.0
    remaining = max(0, context_window - total_tokens)

    severity = "OK"
    if pct >= 15.0 or any(w["severity"] == "high" for w in warnings):
        severity = "HIGH"
    elif pct >= 7.5:
        severity = "MEDIUM"

    report = {
        "workspace": str(ws),
        "agent_scope": agent_norm,
        "tokenizer": tokenizer_mode(),
        "context_window": context_window,
        "total_turn0_tokens": total_tokens,
        "remaining_tokens": remaining,
        "tax_percentage": round(pct, 2),
        "severity": severity,
        "breakdown": {
            "rules_tokens": rules_tokens,
            "skills_tokens": skills_tokens,
            "mcp_tokens": mcp_tokens,
        },
        "rules": rules,
        "conditional_rules": conditional_rules,
        "skills": skills,
        "mcp_servers": mcp_servers,
        "warnings": warnings,
    }
    report["trim_recommendations"] = build_trim_recommendations(report)
    return report


def build_trim_recommendations(report: dict[str, Any]) -> list[dict[str, Any]]:
    """Produce ranked, actionable recommendations that genuinely reclaim Turn-0 tokens."""
    recs: list[dict[str, Any]] = []

    # 1. Over-24KB rule files
    for r in report.get("rules", []):
        if r.get("over_24kb"):
            recs.append({
                "priority": 1,
                "category": "rule-cap",
                "reclaim_tokens": max(0, r["turn0_tokens"] - 4500),
                "target": r["path"],
                "action": f"Split or trim `{r['path']}` ({r['bytes']:,} bytes > 24KB cap) into a skill or `model_decision` rule to prevent silent truncation.",
            })

    # 2. Heavy rules (> 1,500 tokens)
    for r in report.get("rules", []):
        if r["turn0_tokens"] >= 1500 and not r.get("over_24kb"):
            recs.append({
                "priority": 2,
                "category": "rule",
                "reclaim_tokens": int(r["turn0_tokens"] * 0.7),
                "target": r["path"],
                "action": f"Move reference details out of `{r['path']}` ({r['turn0_tokens']:,} tok) into an on-demand Skill or `trigger: model_decision` rule.",
            })

    # 3. Heavy MCP servers (>= 1,000 Turn-0 tokens)
    for m in report.get("mcp_servers", []):
        if m["tokens"] >= 1000:
            recs.append({
                "priority": 2,
                "category": "mcp",
                "reclaim_tokens": m["tokens"],
                "target": f"{m['name']} ({m['source']})",
                "action": f"Disable unused MCP `{m['name']}` (~{m['tokens']:,} Turn-0 tok, {m['tools_count']} tools) or scope it to specific projects.",
            })

    # 4. Plugin skill packs with large combined Turn-0 footprint (>= 400 tokens)
    by_plugin: dict[str, list[dict[str, Any]]] = {}
    for s in report.get("skills", []):
        p = s.get("plugin")
        if p and p != "builtin":
            by_plugin.setdefault(p, []).append(s)
    for pname, slist in by_plugin.items():
        ptok = sum(x["turn0_tokens"] for x in slist)
        if ptok >= 400:
            recs.append({
                "priority": 3,
                "category": "plugin-skills",
                "reclaim_tokens": ptok,
                "target": f"plugin:{pname} ({len(slist)} skills)",
                "action": f"Plugin `{pname}` adds {ptok:,} Turn-0 tokens across {len(slist)} skill descriptions — disable it in Plugins Manager when not needed.",
            })

    # 5. Individual verbose skill descriptions (> 120 Turn-0 tokens)
    for s in report.get("skills", []):
        if s.get("plugin") != "builtin" and s["turn0_tokens"] >= 120:
            recs.append({
                "priority": 4,
                "category": "skill-desc",
                "reclaim_tokens": s["turn0_tokens"] - 45,
                "target": s["name"],
                "action": f"Shorten `description` in skill `{s['name']}` ({s['turn0_tokens']} tok → target ~40 tok).",
            })

    recs.sort(key=lambda x: (x["priority"], -x["reclaim_tokens"]))
    return recs[:10]


def config_mtime_fingerprint(workspace: str | Path | None = None, home: Path | None = None) -> str:
    """Fast (<5ms) mtime fingerprint of key Antigravity config files for hook change detection."""
    ws = Path(workspace).expanduser() if workspace else Path.cwd()
    hm = (home or Path.home()).expanduser()
    paths = [
        hm / ".gemini" / "config" / "config.json",
        hm / ".gemini" / "config" / "GEMINI.md",
        hm / ".gemini" / "config" / "mcp_config.json",
        ws / "GEMINI.md",
        ws / "AGENTS.md",
        ws / ".agents" / "mcp_config.json",
    ]
    parts: list[str] = []
    for p in paths:
        try:
            st = p.stat()
            parts.append(f"{p.name}:{int(st.st_mtime)}:{st.st_size}")
        except OSError:
            parts.append(f"{p.name}:0")
    return hashlib.sha1("|".join(parts).encode("utf-8")).hexdigest()[:12]
