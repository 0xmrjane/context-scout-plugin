#!/usr/bin/env python3
"""Unit tests for context-scout plugin (stdlib unittest)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

PLUGIN_ROOT = Path(__file__).resolve().parents[3]
SCRIPTS_DIR = PLUGIN_ROOT / "skills" / "context-scout" / "scripts"
HOOK_SCRIPT = PLUGIN_ROOT / "hooks" / "hook_runner.py"
CLAUDE_HOOK = PLUGIN_ROOT / "hooks" / "claude_hook.py"
GEMINI_HOOK = PLUGIN_ROOT / "hooks" / "gemini_hook.py"

if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import audit_engine  # noqa: E402
import router  # noqa: E402
import store  # noqa: E402
import tokenizer  # noqa: E402


class TestTokenizer(unittest.TestCase):
    def test_count_and_parse_size(self) -> None:
        self.assertEqual(tokenizer.count_tokens(""), 0)
        self.assertGreater(tokenizer.count_tokens("hello world"), 0)
        self.assertGreater(tokenizer.count_tokens("ทดสอบภาษาไทยสำหรับนับโทเค็น"), 4)
        self.assertEqual(tokenizer.parse_size("20k"), 20_000)
        self.assertEqual(tokenizer.parse_size("200k"), 200_000)
        self.assertEqual(tokenizer.parse_size("1m"), 1_000_000)
        self.assertEqual(tokenizer.parse_size("128000"), 128_000)
        with self.assertRaises(ValueError):
            tokenizer.parse_size("invalid")


class TestAuditEngine(unittest.TestCase):
    def test_antigravity_rules_cap_and_frontmatter(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ws = root / "ws"
            ws.mkdir()
            (ws / ".git").mkdir()
            (ws / "GEMINI.md").write_text("Always use strict types.\n" * 10, encoding="utf-8")
            rules_dir = ws / ".agents" / "rules"
            rules_dir.mkdir(parents=True)
            # Conditional rule (model_decision)
            (rules_dir / "cond.md").write_text(
                "---\ntrigger: model_decision\ndescription: Only for SQL\n---\n" + ("SELECT 1;\n" * 100),
                encoding="utf-8",
            )
            # Over-24KB rule
            (rules_dir / "huge.md").write_text("x" * 25_000, encoding="utf-8")

            rep = audit_engine.run_audit(workspace=ws, agent="antigravity", include_global=False)
            self.assertEqual(len(rep["rules"]), 2)
            self.assertEqual(len(rep["conditional_rules"]), 1)
            self.assertTrue(any(w["code"] == "RULE_OVER_24KB" for w in rep["warnings"]))
            self.assertGreater(len(rep["trim_recommendations"]), 0)

    def test_cross_agent_cursor_and_codex(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            (ws / "CLAUDE.md").write_text("Claude rules here.", encoding="utf-8")
            cdir = ws / ".cursor" / "rules"
            cdir.mkdir(parents=True)
            (cdir / "glob.mdc").write_text(
                "---\nglobs: '*.ts'\nalwaysApply: false\n---\nTS only",
                encoding="utf-8",
            )
            (ws / ".codex").mkdir()
            (ws / ".codex" / "config.toml").write_text(
                '[mcp_servers.notion]\ncommand = "npx"\nargs = ["@notionhq/notion-mcp-server"]\n',
                encoding="utf-8",
            )
            rep = audit_engine.run_audit(workspace=ws, agent="all", include_global=False)
            self.assertTrue(any(r["agent"] == "claude" for r in rep["rules"]))
            self.assertTrue(any(r["agent"] == "cursor" for r in rep["conditional_rules"]))
            self.assertTrue(any(m["name"] == "notion" and m["tokens"] == 17500 for m in rep["mcp_servers"]))


class TestRouterAndHooks(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory()
        self._old_env = os.environ.get("PLUGIN_DATA")
        os.environ["PLUGIN_DATA"] = self._td.name

    def tearDown(self) -> None:
        if self._old_env is None:
            os.environ.pop("PLUGIN_DATA", None)
        else:
            os.environ["PLUGIN_DATA"] = self._old_env
        self._td.cleanup()

    def test_trivial_and_tier_guessing(self) -> None:
        self.assertTrue(router.is_trivial("โอเคครับ"))
        self.assertTrue(router.is_trivial("yes, go ahead"))
        self.assertTrue(router.is_trivial("/compact"))
        self.assertFalse(router.is_trivial("ออกแบบระบบ authentication ใหม่"))
        self.assertEqual(router.guess_tier("rename foo to bar")[0], "T1")
        self.assertEqual(router.guess_tier("วิเคราะห์สาเหตุ deadlock ใน worker")[0], "T3")

    def test_outcome_learning_auto_bump(self) -> None:
        store.record_outcome("T1", "flash_lite", "weak")
        store.record_outcome("T1", "flash_lite", "weak")
        store.record_outcome("T1", "flash_lite", "ok")
        picks, notes = router.learned_picks()
        self.assertEqual(picks["T1"], "flash")
        self.assertTrue(any("bumped" in n for n in notes))

    def test_hook_runner_contracts(self) -> None:
        env = dict(os.environ)
        env["PLUGIN_DATA"] = self._td.name

        # 1. SessionStart
        payload = {"conversationId": "conv-1", "workspacePaths": [self._td.name]}
        res = subprocess.run(
            [sys.executable, "-E", "-X", "utf8", str(HOOK_SCRIPT), "session_start"],
            input=json.dumps(payload),
            text=True,
            capture_output=True,
            env=env,
            check=True,
        )
        out = json.loads(res.stdout)
        self.assertIn("injectSteps", out)
        # First step is Zero-Token user_markdown card, second is compact session rule
        self.assertIn("user_markdown", out["injectSteps"][0]["systemMessage"]["metadata"])
        rule_text = out["injectSteps"][1]["systemMessage"]["systemMessage"]
        self.assertLess(tokenizer.count_tokens(rule_text), 220)

        # 2. PreInvocation quick command (invocationNum == 0)
        pre_cmd = {
            "conversationId": "conv-1",
            "invocationNum": 0,
            "lastUserInput": "scout: status",
            "workspacePaths": [self._td.name],
        }
        res2 = subprocess.run(
            [sys.executable, "-E", "-X", "utf8", str(HOOK_SCRIPT), "pre_invocation"],
            input=json.dumps(pre_cmd),
            text=True,
            capture_output=True,
            env=env,
            check=True,
        )
        out2 = json.loads(res2.stdout)
        self.assertIn("user_markdown", out2["injectSteps"][0]["systemMessage"]["metadata"])

        # 3. PreInvocation skipped when invocationNum > 0
        pre_tool_followup = {
            "conversationId": "conv-1",
            "invocationNum": 2,
            "lastUserInput": "refactor the auth module",
            "workspacePaths": [self._td.name],
        }
        res3 = subprocess.run(
            [sys.executable, "-E", "-X", "utf8", str(HOOK_SCRIPT), "pre_invocation"],
            input=json.dumps(pre_tool_followup),
            text=True,
            capture_output=True,
            env=env,
            check=True,
        )
        self.assertEqual(json.loads(res3.stdout), {})

        # 4. PreToolUse Output Hygiene (safe rewrite vs untouched compound command)
        pre_git = {
            "toolCall": {"id": "t1", "name": "run_command", "args": {"CommandLine": "git log"}},
        }
        res4 = subprocess.run(
            [sys.executable, "-E", "-X", "utf8", str(HOOK_SCRIPT), "pre_tool"],
            input=json.dumps(pre_git),
            text=True,
            capture_output=True,
            env=env,
            check=True,
        )
        out4 = json.loads(res4.stdout)
        self.assertEqual(out4["decision"], "allow")
        self.assertEqual(out4["overwrite"]["CommandLine"], "git log -n 30 --oneline")

        pre_pipe = {
            "toolCall": {"id": "t2", "name": "run_command", "args": {"CommandLine": "git log | head -n 5"}},
        }
        res5 = subprocess.run(
            [sys.executable, "-E", "-X", "utf8", str(HOOK_SCRIPT), "pre_tool"],
            input=json.dumps(pre_pipe),
            text=True,
            capture_output=True,
            env=env,
            check=True,
        )
        out5 = json.loads(res5.stdout)
        self.assertEqual(out5, {"decision": "allow"})

        # 5. PreInvocation Smart Session Handoff (`scout: handoff`)
        pre_handoff = {
            "conversationId": "conv-1",
            "invocationNum": 0,
            "lastUserInput": "scout: handoff",
            "workspacePaths": [self._td.name],
            "artifactDirectoryPath": self._td.name,
        }
        res6 = subprocess.run(
            [sys.executable, "-E", "-X", "utf8", str(HOOK_SCRIPT), "pre_invocation"],
            input=json.dumps(pre_handoff),
            text=True,
            capture_output=True,
            env=env,
            check=True,
        )
        out6 = json.loads(res6.stdout)
        self.assertIn("HANDOFF REQUESTED", out6["injectSteps"][0]["systemMessage"]["systemMessage"])

    def test_command_hygiene_rules(self) -> None:
        self.assertEqual(router.compact_command("git log")[0], "git log -n 30 --oneline")
        self.assertIsNone(router.compact_command("git log -n 5")[0])
        self.assertEqual(router.compact_command("pytest tests/")[0], "pytest tests/ -q --tb=short")
        self.assertIsNone(router.compact_command("pytest -v tests/")[0])
        self.assertIsNone(router.compact_command("git log; echo done")[0])

    def test_claude_and_gemini_host_adapters(self) -> None:
        env = dict(os.environ)
        env["PLUGIN_DATA"] = self._td.name

        # Claude Code: UserPromptSubmit quick command -> zero-token block/reason
        c_cmd = {"prompt": "scout: status", "cwd": self._td.name}
        res_c1 = subprocess.run(
            [sys.executable, "-E", "-X", "utf8", str(CLAUDE_HOOK), "user_prompt"],
            input=json.dumps(c_cmd),
            text=True,
            capture_output=True,
            env=env,
            check=True,
        )
        out_c1 = json.loads(res_c1.stdout)
        self.assertEqual(out_c1["decision"], "block")
        self.assertIn("context-scout", out_c1["reason"])

        # Claude Code: PreToolUse Bash hygiene rewrite
        c_bash = {"tool_name": "Bash", "tool_input": {"command": "git log"}}
        res_c2 = subprocess.run(
            [sys.executable, "-E", "-X", "utf8", str(CLAUDE_HOOK), "pre_tool"],
            input=json.dumps(c_bash),
            text=True,
            capture_output=True,
            env=env,
            check=True,
        )
        out_c2 = json.loads(res_c2.stdout)
        self.assertEqual(out_c2["hookSpecificOutput"]["updatedInput"]["command"], "git log -n 30 --oneline")

        # Gemini CLI: BeforeAgent micro-hint
        g_prompt = {"prompt": "refactor the auth module", "cwd": self._td.name}
        res_g = subprocess.run(
            [sys.executable, "-E", "-X", "utf8", str(GEMINI_HOOK), "before_agent"],
            input=json.dumps(g_prompt),
            text=True,
            capture_output=True,
            env=env,
            check=True,
        )
        out_g = json.loads(res_g.stdout)
        self.assertEqual(out_g["hookSpecificOutput"]["hookEventName"], "BeforeAgent")
        self.assertIn("gemini-2.5-pro", out_g["hookSpecificOutput"]["additionalContext"])


if __name__ == "__main__":
    unittest.main()
