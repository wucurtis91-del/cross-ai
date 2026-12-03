"""cross-ai sync 的测试：在临时 HOME 里放三家的假对话记录，检查导出、汇总、钩子和安装。

    python3 -m unittest discover -s tests -v
"""
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SYNC = ROOT / "sync" / "ai_sync.py"
UUID = "01a23a57-aaaa-7532-bf8f-df1865156eaf"


def jl(path: Path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")


class SyncTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        h = self.home
        jl(h / ".claude/projects/-tmp-p/c1.jsonl", [
            {"type": "user", "timestamp": "2026-12-03T01:00:00Z", "cwd": "/tmp/p", "message": {"content": "帮我看看电路题 key=sk-ant-abcdefghijklmnopqrstuvwxyz"}},
            {"type": "assistant", "timestamp": "2026-12-03T01:00:05Z", "message": {"content": [{"type": "text", "text": "先看节点电压"}]}},
        ])
        jl(h / ".claude/projects/-tmp-p/c2.jsonl", [
            {"type": "user", "timestamp": "2026-12-03T01:10:00Z", "message": {"content": "[cross-ai] 你正被 Codex 通过命令行调用"}},
            {"type": "assistant", "timestamp": "2026-12-03T01:10:05Z", "message": {"content": [{"type": "text", "text": "好的"}]}},
        ])
        jl(h / f".codex/sessions/2026/12/03/rollout-2026-12-03T01-20-00-{UUID}.jsonl", [
            {"type": "session_meta", "timestamp": "2026-12-03T01:20:00Z", "payload": {"cwd": "/tmp/q"}},
            {"type": "event_msg", "timestamp": "2026-12-03T01:20:01Z", "payload": {"type": "item_completed", "item": {"type": "UserMessage", "content": [{"type": "text", "text": "<environment_context>x</environment_context>写个排序函数"}]}}},
            {"type": "event_msg", "timestamp": "2026-12-03T01:20:09Z", "payload": {"type": "item_completed", "item": {"type": "CommandExecution", "command": ["/bin/zsh", "-lc", "ls"]}}},
            {"type": "event_msg", "timestamp": "2026-12-03T01:20:10Z", "payload": {"type": "item_completed", "item": {"type": "AgentMessage", "content": [{"type": "Text", "text": "写好了"}]}}},
        ])
        jl(h / ".gemini/antigravity/brain/conv-1/.system_generated/logs/transcript.jsonl", [
            {"source": "USER_EXPLICIT", "type": "USER_INPUT", "created_at": "2026-12-03T01:30:00Z", "content": "<USER_REQUEST>OLED 屏幕护眼吗</USER_REQUEST><ADDITIONAL_METADATA>x</ADDITIONAL_METADATA>"},
            {"source": "MODEL", "type": "PLANNER_RESPONSE", "created_at": "2026-12-03T01:30:05Z", "content": "看 PWM 频率", "tool_calls": [{"name": "search_web", "args": {"query": "\"oled pwm\""}}]},
        ])
        self.env = {k: v for k, v in os.environ.items() if not re.match(r"^(CLAUDE|CODEX_|CROSS_AI_)", k)}
        self.env.update(HOME=str(h), CROSS_AI_HOME=str(h / ".cross-ai"))
        self.chats = h / ".cross-ai" / "chats"

    def tearDown(self):
        self.tmp.cleanup()

    def sync(self, *args, stdin="", env_extra=None):
        p = subprocess.run([sys.executable, str(SYNC), *args], input=stdin, capture_output=True, text=True,
                           env=dict(self.env, **(env_extra or {})), cwd=self.home, timeout=60)
        self.assertEqual(p.returncode, 0, p.stderr)
        return p.stdout

    def test_exports_all_three_and_recent(self):
        res = json.loads(self.sync("once"))
        self.assertEqual((res["Claude"], res["Codex"], res["Antigravity"]), (2, 1, 1))
        claude = next((self.chats / "claude").glob("*_c1.md")).read_text()
        self.assertIn("[已隐去]", claude)
        self.assertNotIn("sk-ant-", claude)
        codex = next((self.chats / "codex").glob("*_65156eaf.md")).read_text()
        self.assertIn("写个排序函数", codex)
        self.assertNotIn("environment_context", codex)
        self.assertIn("> 工具 shell：ls", codex)
        agy = (self.chats / "antigravity" / "INDEX.md").read_text()
        self.assertIn("OLED 屏幕护眼吗", agy)
        recent = (self.chats / "RECENT.md").read_text()
        self.assertIn("帮我看看电路题", recent)
        self.assertIn("写个排序函数", recent)
        # 别的 AI 调过来的会话不算「用户刚聊过」，只出现在自动任务里
        recent_top = recent.split("## 最近的自动任务")[0]
        self.assertNotIn("你正被 Codex", recent_top)

    def test_hooks_inject_only_the_other_two(self):
        self.sync("once")
        out = json.loads(self.sync("hook", "codex", "prompt", stdin=json.dumps({"session_id": "s1"})))
        ctx = out["hookSpecificOutput"]["additionalContext"]
        self.assertIn("帮我看看电路题", ctx)
        self.assertIn("OLED", ctx)
        self.assertNotIn("写个排序函数", ctx)
        # 同一个会话第二次：没有新东西，什么都不输出
        self.assertEqual(self.sync("hook", "codex", "prompt", stdin=json.dumps({"session_id": "s1"})).strip(), "")
        out = json.loads(self.sync("hook", "agy", "pre", stdin=json.dumps({"conversationId": "c9", "lastUserInput": "hi"})))
        self.assertIn("写个排序函数", out["injectSteps"][0]["systemMessage"]["systemMessage"])
        self.assertEqual(self.sync("hook", "agy", "pre", stdin=json.dumps({"conversationId": "c9", "lastUserInput": "hi"})).strip(), "{}")
        self.assertEqual(json.loads(self.sync("hook", "agy", "stop", stdin="{}")), {"decision": "allow"})

    def test_antigravity_cli_conversations_are_exported(self):
        cli = self.home / ".gemini/antigravity-cli/brain"
        jl(cli / "cli-1/.system_generated/logs/transcript.jsonl", [
            {"source": "USER_EXPLICIT", "type": "USER_INPUT", "created_at": "2026-12-03T02:00:00Z", "content": "<USER_REQUEST>命令行里问的问题</USER_REQUEST>"},
            {"source": "MODEL", "type": "PLANNER_RESPONSE", "created_at": "2026-12-03T02:00:05Z", "content": "命令行里的回答"},
        ])
        jl(cli / "cli-2/.system_generated/logs/transcript.jsonl", [
            {"source": "USER_EXPLICIT", "type": "USER_INPUT", "created_at": "2026-12-03T02:10:00Z",
             "content": "<USER_REQUEST>[cross-ai]（给 Antigravity：这次调用不能运行任何终端命令）\n[cross-ai] 你正被 Claude 通过命令行调用</USER_REQUEST>"},
            {"source": "MODEL", "type": "PLANNER_RESPONSE", "created_at": "2026-12-03T02:10:05Z", "content": "OK"},
        ])
        res = json.loads(self.sync("once"))
        self.assertEqual(res["Antigravity"], 3)
        index = (self.chats / "antigravity" / "INDEX.md").read_text()
        self.assertIn("[命令行里问的问题]", index)
        self.assertIn("（自动）[[cross-ai]（给 Antigravity", index)  # cross-ai 自己调过去的不算用户聊的
        self.assertIn("命令行里的回答", (self.chats / "RECENT.md").read_text().split("## 最近的自动任务")[0])

    def test_hook_runs_in_isolated_mode(self):
        p = subprocess.run([sys.executable, "-I", str(SYNC), "hook", "claude", "prompt"], input=json.dumps({"session_id": "iso"}),
                           capture_output=True, text=True, env=self.env, cwd=self.home, timeout=60)
        self.assertEqual(p.returncode, 0, p.stderr)
        ctx = json.loads(p.stdout)["hookSpecificOutput"]["additionalContext"]
        self.assertIn("写个排序函数", ctx)
        self.assertNotIn("帮我看看电路题", ctx)  # 不注入自己这一家

    def test_hooks_silent_inside_cross_ai_callee(self):
        self.sync("once")
        out = self.sync("hook", "claude", "prompt", stdin=json.dumps({"session_id": "s2"}), env_extra={"CROSS_AI_DEPTH": "1"})
        self.assertEqual(out.strip(), "{}")

    def test_install_and_uninstall_keep_existing_hooks(self):
        settings = self.home / ".claude" / "settings.json"
        mine = {"type": "command", "command": "echo mine"}
        settings.write_text(json.dumps({"model": "x", "hooks": {"Stop": [{"matcher": "", "hooks": [mine]}]}}))
        (self.home / ".codex").mkdir(exist_ok=True)
        (self.home / ".gemini" / "config").mkdir(parents=True, exist_ok=True)
        self.sync("install")
        self.sync("install")  # 装两次不重复
        d = json.loads(settings.read_text())
        cmds = [h["command"] for g in d["hooks"]["Stop"] for h in g["hooks"]]
        self.assertEqual(len([c for c in cmds if "ai_sync.py hook" in c]), 1)
        self.assertIn("echo mine", cmds)
        self.assertIn("ai_sync.py hook codex prompt", (self.home / ".codex" / "hooks.json").read_text())
        self.assertIn("cross-ai-sync", json.loads((self.home / ".gemini" / "config" / "hooks.json").read_text()))
        self.assertTrue(list((self.home / ".claude").glob("settings.json.bak-cross-ai-*")))
        self.sync("uninstall")
        d = json.loads(settings.read_text())
        self.assertEqual(d["model"], "x")
        self.assertEqual([h["command"] for g in d["hooks"]["Stop"] for h in g["hooks"]], ["echo mine"])
        self.assertNotIn("UserPromptSubmit", d["hooks"])
        self.assertNotIn("cross-ai-sync", json.loads((self.home / ".gemini" / "config" / "hooks.json").read_text()))


if __name__ == "__main__":
    unittest.main()
