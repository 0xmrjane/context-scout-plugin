#!/usr/bin/env python3
"""MCP server token estimator, Antigravity schema cache reader, and opt-in stdio prober."""
from __future__ import annotations

import concurrent.futures
import json
import os
import re
import subprocess
import time
from pathlib import Path
from typing import Any

from tokenizer import count_tokens

DEFAULT_PROBE_TIMEOUT_MS = 6000
REGISTRY_PATH = Path(__file__).resolve().parent.parent / "references" / "mcp-registry.json"

_REGISTRY_CACHE: dict[str, Any] | None = None


def load_registry() -> dict[str, Any]:
    global _REGISTRY_CACHE
    if _REGISTRY_CACHE is None:
        try:
            _REGISTRY_CACHE = json.loads(REGISTRY_PATH.read_text(encoding="utf-8"))
        except Exception:
            _REGISTRY_CACHE = {
                "default_heuristic": {
                    "stdio_tools": 8,
                    "stdio_tokens": 3200,
                    "remote_tools": 10,
                    "remote_tokens": 4200,
                },
                "servers": [],
            }
    return _REGISTRY_CACHE


def lookup_registry(
    name: str,
    command: str = "",
    args: list[str] | None = None,
    url: str = "",
    transport: str = "stdio",
) -> tuple[int, int, str]:
    """Return (tools_count, tokens, method) from mcp-registry.json or heuristic."""
    reg = load_registry()
    haystack = " ".join([name, command, *(args or []), url])
    for entry in reg.get("servers", []):
        pat = entry.get("pattern")
        if pat and re.search(pat, haystack, re.I):
            return int(entry.get("tools", 0)), int(entry.get("tokens", 0)), "benchmark"
    heur = reg.get("default_heuristic", {})
    if transport == "remote":
        return int(heur.get("remote_tools", 10)), int(heur.get("remote_tokens", 4200)), "heuristic"
    return int(heur.get("stdio_tools", 8)), int(heur.get("stdio_tokens", 3200)), "heuristic"


def read_antigravity_mcp_cache(cache_root: Path | None = None) -> dict[str, dict[str, Any]]:
    """Inspect ~/.gemini/antigravity/mcp/<serverName>/ cached tool schemas.

    Returns a dict keyed by folder name (e.g. 'figma_figma', 'gemini-api_gemini-api-docs'):
      {
        "tools_count": int,
        "full_schema_tokens": int,
        "lazy_name_tokens": int,       # Turn-0 cost if tools are lazy-loaded
        "instruction_tokens": int,
        "tool_names": list[str],
        "cache_dir": str,
      }
    """
    root = cache_root or (Path.home() / ".gemini" / "antigravity" / "mcp")
    result: dict[str, dict[str, Any]] = {}
    if not root.is_dir():
        return result
    try:
        entries = sorted(root.iterdir(), key=lambda p: p.name.lower())
    except OSError:
        return result

    for d in entries:
        if not d.is_dir():
            continue
        tools_count = 0
        full_schema_tokens = 0
        lazy_name_tokens = 0
        instruction_tokens = 0
        tool_names: list[str] = []
        try:
            for f in d.iterdir():
                if not f.is_file():
                    continue
                if f.name.lower() == "instructions.md":
                    try:
                        instruction_tokens += count_tokens(f.read_text(encoding="utf-8", errors="replace"))
                    except OSError:
                        pass
                elif f.suffix.lower() == ".json":
                    tools_count += 1
                    tname = f.stem
                    tool_names.append(tname)
                    lazy_name_tokens += count_tokens(tname) + 1
                    try:
                        full_schema_tokens += count_tokens(f.read_text(encoding="utf-8", errors="replace"))
                    except OSError:
                        pass
        except OSError:
            continue

        result[d.name] = {
            "tools_count": tools_count,
            "full_schema_tokens": full_schema_tokens,
            "lazy_name_tokens": lazy_name_tokens + count_tokens(d.name) + 4,
            "instruction_tokens": instruction_tokens,
            "tool_names": sorted(tool_names),
            "cache_dir": str(d),
        }
    return result


def match_antigravity_cache(
    server_name: str,
    plugin_name: str | None,
    cache: dict[str, dict[str, Any]],
) -> tuple[str | None, dict[str, Any] | None]:
    """Match a configured MCP server to its ~/.gemini/antigravity/mcp/ cache entry."""
    candidates = []
    if plugin_name:
        candidates.append(f"{plugin_name}_{server_name}")
        candidates.append(f"{plugin_name}_{plugin_name}")
    candidates.append(server_name)
    low_map = {k.lower(): (k, v) for k, v in cache.items()}
    for c in candidates:
        if c.lower() in low_map:
            return low_map[c.lower()]
    # Substring fallback on server_name
    sname_low = server_name.lower()
    for k, v in cache.items():
        if sname_low in k.lower():
            return k, v
    return None, None


def _read_jsonrpc_message(stream, deadline: float) -> dict[str, Any] | None:
    """Read one JSON-RPC message (either newline-delimited JSON or Content-Length framed)."""
    while time.monotonic() < deadline:
        line = stream.readline()
        if not line:
            return None
        s = line.decode("utf-8", errors="replace").strip()
        if not s:
            continue
        if s.startswith("{"):
            try:
                return json.loads(s)
            except json.JSONDecodeError:
                continue
        if s.lower().startswith("content-length:"):
            try:
                length = int(s.split(":", 1)[1].strip())
            except ValueError:
                continue
            # Consume remaining headers until blank line
            while True:
                hdr = stream.readline()
                if not hdr or hdr.strip() == b"":
                    break
            body = stream.read(length)
            if not body:
                return None
            try:
                return json.loads(body.decode("utf-8", errors="replace"))
            except json.JSONDecodeError:
                continue
    return None


def probe_stdio_server(
    command: str,
    args: list[str] | None = None,
    env: dict[str, str] | None = None,
    timeout_ms: int = DEFAULT_PROBE_TIMEOUT_MS,
) -> dict[str, Any]:
    """Spawn a local stdio MCP server and measure live initialize + tools/list tokens.

    Opt-in only! Caller should confirm trust before probing untrusted repo configs.
    """
    if not command:
        return {"status": "error", "error": "empty command"}

    proc_env = dict(os.environ)
    if env:
        for k, v in env.items():
            if isinstance(k, str) and isinstance(v, str):
                proc_env[k] = v

    cmd = [command, *(args or [])]
    timeout_s = max(1.0, timeout_ms / 1000.0)
    deadline = time.monotonic() + timeout_s

    proc = None
    try:
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=proc_env,
        )
        assert proc.stdin is not None and proc.stdout is not None

        init_req = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "context-scout", "version": "1.0.0"},
            },
        }
        proc.stdin.write((json.dumps(init_req) + "\n").encode("utf-8"))
        proc.stdin.flush()

        init_resp = None
        while time.monotonic() < deadline:
            msg = _read_jsonrpc_message(proc.stdout, deadline)
            if msg is None:
                break
            if msg.get("id") == 1:
                init_resp = msg
                break

        if init_resp is None:
            return {"status": "timeout", "error": "initialize timed out"}

        instructions = ""
        res_obj = init_resp.get("result")
        if isinstance(res_obj, dict) and isinstance(res_obj.get("instructions"), str):
            instructions = res_obj["instructions"]

        notif = {"jsonrpc": "2.0", "method": "notifications/initialized"}
        list_req = {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}
        proc.stdin.write((json.dumps(notif) + "\n" + json.dumps(list_req) + "\n").encode("utf-8"))
        proc.stdin.flush()

        tools_resp = None
        while time.monotonic() < deadline:
            msg = _read_jsonrpc_message(proc.stdout, deadline)
            if msg is None:
                break
            if msg.get("id") == 2:
                tools_resp = msg
                break

        if tools_resp is None:
            return {"status": "timeout", "error": "tools/list timed out"}

        tools = []
        tres = tools_resp.get("result")
        if isinstance(tres, dict) and isinstance(tres.get("tools"), list):
            tools = tres["tools"]

        tool_tokens = count_tokens(json.dumps(tools, ensure_ascii=False)) if tools else 0
        instruction_tokens = count_tokens(instructions) if instructions else 0
        return {
            "status": "ok",
            "tools_count": len(tools),
            "tool_tokens": tool_tokens,
            "instruction_tokens": instruction_tokens,
            "tokens": tool_tokens + instruction_tokens,
        }
    except FileNotFoundError:
        return {"status": "error", "error": f"command not found: {command}"}
    except Exception as exc:
        return {"status": "error", "error": str(exc)[:140]}
    finally:
        if proc is not None:
            try:
                proc.terminate()
                proc.wait(timeout=1.0)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass


def probe_servers_parallel(
    servers: list[dict[str, Any]],
    timeout_ms: int = DEFAULT_PROBE_TIMEOUT_MS,
    max_workers: int = 4,
) -> dict[int, dict[str, Any]]:
    """Probe multiple stdio servers in parallel, keyed by list index."""
    targets = [
        (idx, s)
        for idx, s in enumerate(servers)
        if s.get("transport") == "stdio" and s.get("command")
    ]
    if not targets:
        return {}
    out: dict[int, dict[str, Any]] = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(max_workers, len(targets))) as ex:
        fut_map = {
            ex.submit(
                probe_stdio_server,
                s["command"],
                s.get("args") or [],
                s.get("env") or {},
                timeout_ms,
            ): idx
            for idx, s in targets
        }
        for fut in concurrent.futures.as_completed(fut_map):
            idx = fut_map[fut]
            try:
                out[idx] = fut.result()
            except Exception as exc:
                out[idx] = {"status": "error", "error": str(exc)[:140]}
    return out
