# Context-Scout (`context-scout-plugin`)

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](./LICENSE)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB.svg?logo=python&logoColor=white)](https://www.python.org/)
[![Multi-Host](https://img.shields.io/badge/Hosts-Antigravity%20%C2%B7%20Claude%20Code%20%C2%B7%20Gemini%20CLI-4285F4.svg)](#compatibility-matrix--ตารางการรองรับ-ai-agents)
[![Offline-First](https://img.shields.io/badge/Offline--First-100%25%20Local-10B981.svg)](#security--privacy--ความปลอดภัยและความเป็นส่วนตัว)
[![Zero-MCP](https://img.shields.io/badge/Zero--MCP-No%20Schema%20Tax-8B5CF6.svg)](#key-highlights--จุดเด่นของระบบ)

---

## Overview / ภาพรวม

**Context-Scout** is an offline-first, zero-MCP multi-host plugin for **Google Antigravity**, **Claude Code**, and **Gemini CLI** — plus a standalone Turn-0 CLI auditor for **Cursor, Codex, Windsurf, VS Code Copilot, and Cline**. It is designed to genuinely reduce **Turn-0 token overhead**, **mid-session context window bloat**, and **model quota consumption** by combining a Turn-0 auditor, 2D model & context-pressure router, safe command output hygiene, and clean session handoffs in one lightweight package.

> **Context-Scout** คือปลั๊กอินแบบ Offline-First และ Zero-MCP ที่รองรับหลายแพลตฟอร์ม ทั้ง **Google Antigravity**, **Claude Code** และ **Gemini CLI** รวมถึงโหมด Standalone CLI สำหรับ **Cursor, Codex, Windsurf, VS Code Copilot และ Cline** ออกแบบมาเพื่อช่วยลดทั้ง **Turn-0 Token Overhead**, **ปัญหา Context Window บวมระหว่างแชต** และ **การใช้โควตาโมเดลเกินความจำเป็น**

---

## Compatibility Matrix / ตารางการรองรับ AI Agents

| AI Agent / Host | Lifecycle Hooks & Auto-Routing | Output Hygiene (`PreToolUse`) | Chat Commands (`scout: ...`) | Turn-0 CLI Audit & CI Gate |
| :--- | :---: | :---: | :---: | :---: |
| **Google Antigravity** | ✅ Full (`hooks.json`) | ✅ `run_command` | ✅ Zero-Token UI | ✅ Native + Cache |
| **Claude Code** | ✅ Full (`.claude-plugin/`) | ✅ `Bash` | ✅ Zero-Token Block | ✅ Native |
| **Gemini CLI** | ✅ `SessionStart` + `BeforeAgent` | ➖ Policy Rule | ✅ Inline | ✅ Native |
| **Codex / Cursor / Windsurf / Copilot / Cline** | ➖ Standalone | ➖ | ➖ | ✅ Full (`cli.py --agent all`) |

---

## Key Highlights / จุดเด่นของระบบ

- **Zero-Token UI Cards & Inject-Once Policy:** Injects a compact routing & hygiene policy (`<200 tokens`) **once** at `SessionStart`, and renders Turn-0 audit cards and quick command outputs via `metadata.user_markdown` (**0 tokens** sent to the model) — cutting plugin overhead by ~85–90%.
- **Antigravity-Native Turn-0 Auditor:** Accurately measures everything loaded before your first prompt:
  - **Rules & Limits:** Scans `GEMINI.md`, `AGENTS.md`, `.agents/rules/*.md`, and plugin rules, flagging files exceeding Antigravity's **24 KB per-file cap** (silent truncation) or **20,000-token aggregate rules budget** (demotion to pointers).
  - **Skills Progressive Disclosure:** Counts only Turn-0 metadata (`name` + `description`) for active skills and identifies overly verbose skill descriptions or heavy plugins.
  - **Antigravity MCP Schema Cache:** Reads cached tool schemas directly from `~/.gemini/antigravity/mcp/` without spawning servers, distinguishing **Eager vs. Lazy** tool loading.
- **Cross-Agent Audit & Opt-In Live Probe:** Supports `--agent all` to audit Claude Code, Codex (`config.toml`), Claude Desktop, Cursor (`.mdc` frontmatter-aware), Windsurf, VS Code Copilot, Gemini CLI, and Cline, plus opt-in `--probe` for live JSON-RPC stdio MCP measurement.
- **2D Routing Matrix (Task Tier × Context Pressure):** Classifies tasks (`T1`–`T4`) for right-sized subagents (`flash_lite`, `flash`, `inherit`, `pro`) while monitoring `transcriptPath` size (`<2ms`) to trigger **Context Offloading** at Yellow (≥50%) and `/compact` or `scout: handoff` at Red (≥75%).
- **Command Output Hygiene (`PreToolUse`):** Safely compacts known noisy single commands (`git log` → `-n 30 --oneline`, `pytest` → `-q --tb=short`) without altering exit codes or touching piped/chained commands.
- **Smart Session Handoff (`scout: handoff`):** Generates a concise 4-section handoff file (≤25 lines) and a copy-paste starter prompt so you can continue in a **fresh 0%-bloat conversation** without losing context.
- **Outcome Learning & Savings Ledger:** Tracks `invoke_subagent` outcomes via `PostToolUse`, auto-bumps a tier if weak/error rates reach ≥40% (min 3 runs in 30 days), and logs Turn-0 token savings against your initial baseline.

> - **Zero-Token UI Cards & Inject-Once:** ฉีดกฎ Routing + Hygiene (`<200 tokens`) เพียง **ครั้งเดียวตอน `SessionStart`** และแสดงการ์ดรายงานผ่าน `metadata.user_markdown` ซึ่ง **กิน 0 tokens ใน context ของโมเดล**
> - **Antigravity-Native Turn-0 Auditor:** สแกน Rules (พร้อมตรวจ **24 KB cap** และ **20k rules budget**), Skills Turn-0 metadata และอ่านขนาด MCP schema จริงจาก `~/.gemini/antigravity/mcp/` แบบแยก **Eager vs Lazy** โดยไม่ต้อง spawn server
> - **Cross-Agent & Opt-In Probe:** รองรับ `--agent all` สำหรับสแกนทุก Agent ยอดนิยมบนเครื่อง พร้อม `--probe` (opt-in) สำหรับยิง JSON-RPC วัด stdio MCP จริง
> - **2D Routing & Context Pressure:** จัดระดับงาน `T1`–`T4` ควบคู่กับการตรวจขนาด `transcriptPath` แบบเรียลไทม์ (`<2ms`) เพื่อแนะนำ **Context Offloading** เมื่อเข้าโซน Yellow (≥50%) และเตือน `/compact` หรือ `scout: handoff` เมื่อเข้าโซน Red (≥75%)
> - **Command Output Hygiene & Smart Handoff:** ย่อ output คำสั่ง shell ที่ปลอดภัยอัตโนมัติ (เปิด/ปิดได้ด้วย `scout: hygiene on | off`) และสร้างไฟล์สรุปส่งต่องานข้ามแชตแบบ 0% bloat ด้วย `scout: handoff`

---

## Architecture / สถาปัตยกรรมระบบ

```mermaid
flowchart TD
    classDef trigger fill:#1e3a5f,stroke:#60a5fa,color:#f8fafc,stroke-width:1.5px
    classDef hook fill:#312e81,stroke:#818cf8,color:#f8fafc,stroke-width:1.5px
    classDef zero fill:#064e3b,stroke:#34d399,color:#ecfdf5,stroke-width:1.5px
    classDef model fill:#3b0764,stroke:#c084fc,color:#faf5ff,stroke-width:1.5px
    classDef guard fill:#78350f,stroke:#fbbf24,color:#fffbeb,stroke-width:1.5px

    U["User Action / New Conversation"]:::trigger

    subgraph S ["1. SessionStart (Runs Once)"]
        direction TB
        SS["hook_runner.py session_start"]:::hook
        A1["Fast Turn-0 Audit<br/>Rules · Skills · MCP Cache"]:::hook
        R1["Inject-Once Policy<br/>(<200 tokens to model)"]:::model
        UI1["Zero-Token UI Card<br/>(metadata.user_markdown = 0 tok)"]:::zero
        SS --> A1
        SS --> R1
        A1 --> UI1
    end

    subgraph P ["2. PreInvocation (invocationNum == 0)"]
        direction TB
        PI["hook_runner.py pre_invocation"]:::hook
        CMD["Quick Commands / scout: handoff<br/>(Zero-Token UI Output)"]:::zero
        CP["Context Pressure Check<br/>(transcriptPath <2ms · Yellow/Red Alerts)"]:::guard
        MH["1-Line Micro-Hint (~20 tok)<br/>Tier + Context Pressure"]:::model
        PI --> CMD
        PI --> CP
        PI --> MH
    end

    subgraph T ["3. Tool Execution Lifecycle"]
        direction TB
        M["Main Model"]:::model
        PT["PreToolUse: run_command<br/>Safe Output Hygiene (git log / pytest)"]:::guard
        SUB["invoke_subagent<br/>(flash_lite / flash / research)"]:::model
        POST["PostToolUse: invoke_subagent<br/>Outcome Learning & Savings Ledger"]:::zero
        M --> PT
        M --> SUB
        SUB --> POST
    end

    U --> SS
    U --> PI
    R1 --> M
    MH --> M
```

---

## Project Structure / โครงสร้างโปรเจกต์

```text
context-scout/
├── plugin.json                            # Google Antigravity Plugin manifest (Zero-MCP)
├── hooks.json                             # Antigravity hooks: SessionStart, PreInvocation, PreToolUse, PostToolUse
├── .claude-plugin/
│   └── plugin.json                        # Claude Code Plugin manifest
├── gemini-extension.json                  # Gemini CLI Extension manifest
├── hooks/
│   ├── hooks.json                         # Claude Code hooks definition
│   ├── hook_runner.py                     # Antigravity hook entrypoint (fail-open, <20ms)
│   ├── claude_hook.py                     # Claude Code hook adapter
│   └── gemini_hook.py                     # Gemini CLI hook adapter
├── skills/
│   └── context-scout/
│       ├── SKILL.md                       # Concise skill definition (low Turn-0 footprint)
│       ├── scripts/
│       │   ├── tokenizer.py               # tiktoken (o200k_base) + Thai/CJK heuristic fallback
│       │   ├── store.py                   # Prefs, outcomes, hook state, baseline savings ledger
│       │   ├── mcp_probe.py               # Antigravity MCP cache reader, registry, opt-in stdio probe
│       │   ├── audit_engine.py            # Antigravity Native + Cross-Agent scanner & Trim Advisor
│       │   ├── router.py                  # 2D router, output hygiene, handoff & quick commands
│       │   └── cli.py                     # Standalone CLI for audits, trims, and CI budget gates
│       ├── references/
│       │   ├── mcp-registry.json          # Offline MCP token benchmark table
│       │   └── routing-rules.md           # T1–T4 tiering and Context Offloading guidelines
│       └── tests/
│           └── test_ctx_scout.py          # Unit tests (Python stdlib unittest)
├── README.md
├── LICENSE
└── .gitignore
```

---

## Prerequisites / ความต้องการของระบบ

- **Google Antigravity** (with Plugin & Lifecycle Hooks support)
- **Python 3.11+** (Python 3.12+ recommended)
- *(Optional)* `tiktoken` for exact `o200k_base` token counts — automatically falls back to a calibrated ASCII/Thai/CJK heuristic when not installed.

---

## Installation & Setup / วิธีติดตั้งและเริ่มต้นใช้งาน

### A. Google Antigravity (Full Native Plugin)

**Windows (PowerShell):**
```powershell
git clone https://github.com/0xmrjane/context-scout-plugin.git "$env:USERPROFILE\.gemini\config\plugins\context-scout"
```

**macOS / Linux:**
```bash
git clone https://github.com/0xmrjane/context-scout-plugin.git ~/.gemini/config/plugins/context-scout
```

Optionally verify `"enabled": true` in `~/.gemini/config/config.json`, then open a new conversation:

```markdown
> `🔥 context-scout` **Turn-0: 4,820 tok (2.4% of 200.0k)** · Rules 317 · Skills 3.7k · MCP 773 · **OK**
```

### B. Claude Code (Full Plugin with Hooks)

```bash
# Install directly via Claude Code CLI (or clone locally and pass --plugin-dir)
git clone https://github.com/0xmrjane/context-scout-plugin.git ~/.claude/plugins/context-scout
claude --plugin-dir ~/.claude/plugins/context-scout
```

- Uses `.claude-plugin/plugin.json` + `hooks/hooks.json` (`SessionStart`, `UserPromptSubmit`, `PreToolUse` on `Bash`, `PostToolUse` on `Agent|Task`).
- Quick commands (`scout: status`, `scout: burn`, `scout: trim`) return directly via `decision: "block"` (**0 model tokens**).

### C. Gemini CLI (Extension with Hooks)

```bash
gemini extensions install https://github.com/0xmrjane/context-scout-plugin
```

- Uses `gemini-extension.json` (`SessionStart` + `BeforeAgent`).

### D. Cursor, Codex, Windsurf, VS Code Copilot & Cline (Standalone CLI)

No host plugin required — clone anywhere and run the offline CLI directly:

```bash
git clone https://github.com/0xmrjane/context-scout-plugin.git ~/tools/context-scout
python3 -E -X utf8 ~/tools/context-scout/skills/context-scout/scripts/cli.py . --agent all --trim
```

---

## Usage / วิธีใช้งาน

### 1. Chat Quick Commands / คำสั่งลัดในแชต (0 Model Tokens)

Supports both `scout:` and `context-scout:` prefixes, handled directly by `PreInvocation`:

| Category / หมวดหมู่ | Command / คำสั่ง | Description / หน้าที่ |
| :--- | :--- | :--- |
| **Audit & Trim** | `scout: burn` \| `scout: audit` | Turn-0 report for Antigravity + current workspace / สรุป Turn-0 ของ Antigravity และโปรเจกต์ปัจจุบัน |
| | `scout: audit all` | Audit all agents on machine (Antigravity, Claude, Cursor, Codex, etc.) / สแกนครบทุก Agent บนเครื่อง |
| | `scout: trim` | Ranked trim actions to reclaim Turn-0 tokens / จัดอันดับสิ่งที่ตัดแล้วได้ token คืนมากที่สุด |
| | `scout: probe` | Live-probe local stdio MCP servers via JSON-RPC (opt-in) / วัด stdio MCP จริงแบบ live |
| | `scout: budget 20k` \| `context 200k` | Set Turn-0 alert budget and context window size / ตั้งเพดานเตือน Turn-0 และขนาด context |
| **Context Hygiene** | `scout: hygiene on` \| `off` | Toggle safe `PreToolUse` command output compaction / เปิด-ปิดการย่อ output คำสั่ง shell อัตโนมัติ |
| | `scout: handoff` | Generate a ≤25-line handoff file + clean starter prompt / สร้างไฟล์สรุปส่งต่องานเพื่อเปิดแชตใหม่แบบ 0% bloat |
| **Model Routing** | `scout: auto` \| `ask` \| `inform` \| `off` | Switch subagent routing mode / เปลี่ยนโหมดการ route ไป subagent |
| | `scout: T1 switch` \| `stay` \| `ask` \| `clear` | Override default action per tier (`T1`–`T4`) / ตั้งค่าเฉพาะระดับงาน |
| **Learning & Stats** | `scout: status` \| `savings` | View settings, tier mapping, and savings ledger / ดูสถานะและสถิติการประหยัด |
| | `scout: weak` \| `outcomes` \| `forget` | Flag weak subagent result for auto-bump learning / แจ้งผลลัพธ์ที่ไม่ดีเพื่อให้ระบบเรียนรู้ |
| | `scout: quiet` \| `loud` \| `reset` \| `help` | Adjust card verbosity or reset defaults / ปรับการแสดงการ์ดหรือรีเซ็ตค่าเริ่มต้น |

### 2. CLI Mode & CI Budget Gate / การใช้งานผ่าน Terminal

```powershell
# Audit Antigravity + current workspace with ranked trim recommendations
python -E -X utf8 ~/.gemini/config/plugins/context-scout/skills/context-scout/scripts/cli.py . --trim

# Audit all supported AI coding agents on the machine
python -E -X utf8 ~/.gemini/config/plugins/context-scout/skills/context-scout/scripts/cli.py . --agent all --trim

# Machine-readable JSON output
python -E -X utf8 ~/.gemini/config/plugins/context-scout/skills/context-scout/scripts/cli.py . --agent all --json

# CI Gate: exit 1 if project-local Turn-0 exceeds 20k tokens
python -E -X utf8 ~/.gemini/config/plugins/context-scout/skills/context-scout/scripts/cli.py . --no-global --budget 20k
```

#### Sample CLI Output / ตัวอย่างผลลัพธ์

```text
context-scout · Turn-0 Audit (200.0k window · antigravity)   [OK]
────────────────────────────────────────────────────────────────────────
Rules & Instructions (317 tok)
  ~/.gemini/config/GEMINI.md                          317 tok

Skills Turn-0 Metadata (32 skills · 3,730 tok)
  mt5-report [mt5-automation]                         257 tok
  mt5-shadow-trade [mt5-automation]                   215 tok
  ...

MCP Servers (2 servers · 773 tok)
  gemini-api-docs (2 tools) [eager]                   583 tok
  mt5-automation_mt5-automation-ui (29 tools) [lazy]  190 tok (full 3.1k)
────────────────────────────────────────────────────────────────────────
TURN-0 TAX: 4,820 tokens (2.41%)   Remaining: 195,180   [tiktoken:o200k_base]
  █░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░  2.41% burned
  Rules 317 · Skills 3,730 · MCP 773
```

---

## 2D Routing & Context Offloading / ตารางการส่งต่องานและลด Context

| Task Tier / Context Pressure | Subagent `Model` | Recommended Behavior / พฤติกรรมที่แนะนำ |
| :--- | :--- | :--- |
| **T1 Mechanical** (typos, rename, lint, short translation) | `flash_lite` | Delegate immediately to save main quota / ส่ง subagent ทันที ประหยัดโควตาหลัก |
| **T2 Standard** (unit tests, scoped fixes, code search) | `flash` | Delegate to reduce cost and isolate raw reads / ส่ง subagent เพื่อลดต้นทุนและกันไฟล์ดิบเข้า main context |
| **T3 Hard Reasoning** (debugging, architecture, review) | `inherit` | Handle on main model if already T3-class / ทำบนโมเดลหลักหากเหมาะสมอยู่แล้ว |
| **T4 Frontier** (formal proofs, novel algorithms) | `pro` | Escalate when T3 reasoning is insufficient / ยกระดับเมื่อ T3 ไม่เพียงพอ |
| **Context Pressure Yellow (≥50%)** | `research` / `flash` | Offload multi-file reads & long logs / บังคับ offload งานอ่านหลายไฟล์หรือ log ยาวไป subagent |
| **Context Pressure Red (≥75%)** | — | Prompt `/compact` or `scout: handoff` / แนะนำ `/compact` หรือใช้ `scout: handoff` เปิดแชตใหม่แบบสะอาด |

---

## Testing / การทดสอบ

Run the stdlib unit test suite (covers tokenizer, 24 KB rule cap, cross-agent scanners, output hygiene, handoff, outcome learning, and Antigravity hook contracts):

```powershell
python -E -X utf8 skills/context-scout/tests/test_ctx_scout.py -v
```

---

## Security & Privacy / ความปลอดภัยและความเป็นส่วนตัว

- **100% Local & Offline:** Zero network calls and zero telemetry. Config files, keys, and chat content never leave your machine.
- **Opt-In `--probe` Guardrail:** Live stdio MCP probing spawns configured commands locally, so it is disabled by default and should only be used on trusted repositories.
- **Safe `PreToolUse` Hygiene:** Only rewrites safe, idempotent single commands (`git log`, `pytest`); compound commands with pipes, chains, or redirections are never modified.
- **Windows Isolated Python (`-E`):** Hook commands run with `python -E -X utf8` to avoid conflicts with third-party `PYTHONHOME` / `PYTHONPATH` environment variables.
- **Isolated Plugin Data:** Preferences, outcomes, and savings ledgers are stored under `PLUGIN_DATA` (`~/.gemini/antigravity/plugin_data/context-scout/`), keeping workspaces clean.

> - **100% Local & Offline:** ไม่ส่งข้อมูล config, API keys หรือข้อความแชตออกนอกเครื่อง ไม่มี telemetry
> - **Opt-In `--probe`:** ปิดไว้เป็นค่าเริ่มต้น ควรใช้เฉพาะกับ repository ที่เชื่อถือได้
> - **Safe Hygiene & Isolated Runtime:** ไม่แตะคำสั่ง shell ที่ซับซ้อน ใช้ flag `-E` กัน `PYTHONHOME` ชนบน Windows และเก็บ state แยกไว้ใต้ `PLUGIN_DATA`

---

## License

Released under the **MIT License**. See [LICENSE](./LICENSE) for details.
