---
name: context-scout
description: >-
  Audits Turn-0 context burn (rules, skills, MCPs) with trim plans and routes tasks
  to right-sized subagents (`flash_lite`, `flash`, `inherit`, `pro`) based on task
  tier and context pressure. Use for token/context audits, reducing context bloat,
  or choosing the right model tier before delegating subtasks.
---

# Context-Scout

Unified Turn-0 context auditor and 2D model/context-pressure router for Antigravity.
Detailed tier heuristics live in [references/routing-rules.md](./references/routing-rules.md).

## 1. Turn-0 Audit & Trim Workflow

Run the offline CLI script from the skill directory:

```powershell
# Antigravity + current workspace (fast, uses ~/.gemini/antigravity/mcp/ schema cache)
python -E -X utf8 scripts/cli.py . --trim

# All agents on machine (Antigravity, Claude Code, Codex, Cursor, Windsurf, Copilot, Gemini CLI, Cline)
python -E -X utf8 scripts/cli.py . --agent all --trim

# Machine-readable JSON for analysis
python -E -X utf8 scripts/cli.py . --agent all --json

# Enforce a CI/project budget gate
python -E -X utf8 scripts/cli.py . --no-global --budget 20k
```

> **Safety Guardrail (`--probe`):** Only pass `--probe` (which spawns local stdio MCP servers to measure live `initialize` + `tools/list`) on trusted repositories or after confirming with the user.

When presenting audit results:
1. Highlight any Antigravity limit violations first (`>24 KB` rule cap or `>20,000` aggregate rules budget).
2. Present the top ranked **Trim Recommendations** with exact token savings.
3. Offer to apply concrete trims (e.g., shortening verbose rules/skill descriptions, switching rules to `trigger: model_decision`, or disabling unused plugins/MCPs).

## 2. 2D Routing (Task Tier × Context Pressure)

- **T1 Mechanical** → `flash_lite` (renames, formatting, lint, boilerplate, short translation)
- **T2 Standard** → `flash` (scoped feature/fix, unit tests, codebase exploration, doc summary)
- **T3 Hard Reasoning** → `inherit` (debugging, root-cause analysis, architecture, security/code review)
- **T4 Frontier** → `pro` (formal proofs, novel algorithms, deepest cross-system reasoning)

**Context Offloading Rule:** When context pressure is `yellow` (≥50%) or `red` (≥75%), or when a task requires reading many files or long logs, delegate exploration to a `research` or `flash` subagent so raw output stays out of the main context window.

When delegating via `invoke_subagent`, prefix `Prompt` or `Role` with `ContextScout: <Tier> · ` so the `PostToolUse` hook records outcomes automatically.

## 3. Chat Quick Commands

Handled directly by the `PreInvocation` hook (zero model tokens):
- `scout: burn` | `scout: audit all` | `scout: trim` | `scout: probe`
- `scout: budget 20k` | `scout: context 200k`
- `scout: hygiene on | off` | `scout: handoff`
- `scout: auto | ask | inform | off` | `scout: T1 switch|stay|ask|clear`
- `scout: status | savings | weak | outcomes | forget | quiet | loud | reset | help`
