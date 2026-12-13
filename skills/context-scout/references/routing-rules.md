# Context-Scout Routing & Offloading Heuristics

## Tier Classification (T1–T4)

| Tier | Subagent `Model` | Typical Tasks | Bias Rule |
| :--- | :--- | :--- | :--- |
| **T1** | `flash_lite` | Rename symbols, fix typos, reformat, lint, boilerplate, simple list/grep, short translation | Only for clear, mechanical tasks |
| **T2** | `flash` | Scoped feature or bug fix, unit tests, multi-file codebase research, summarizing docs | Default for standard coding work |
| **T3** | `inherit` | Complex debugging, root-cause analysis, architecture design, security/code review, planning | Keep on main model if already T3-class |
| **T4** | `pro` | Formal proofs, novel algorithms, high-stakes cross-system reasoning | Escalate when T3 is insufficient |

When uncertain between two tiers, **bias up-tier**.

## When to Keep on Main Model (Do Not Delegate)
- 1–2 quick tool calls (spawning a subagent adds latency without saving context)
- Destructive or outward-facing actions (`git push`, deploy, delete, send message, payment)
- Tasks requiring interactive back-and-forth with the user mid-way

## Context Pressure Offloading Matrix

| Pressure Level | Usage | Action |
| :--- | :--- | :--- |
| **Green** | `< 50%` | Normal tier routing |
| **Yellow** | `50%–75%` | Offload multi-file reads, log inspection, and broad searches to `research` / `flash` subagents |
| **Red** | `> 75%` | Strongly recommend `/compact` and keep main session focused on synthesis only |

## Outcome Learning
- If a delegated subagent returns a weak result that requires redoing, run `scout: weak`.
- If ≥40% of recent runs (minimum 3 runs in 30 days) for a `(tier, model)` pair are weak or errored, `context-scout` automatically bumps that tier one step up.
