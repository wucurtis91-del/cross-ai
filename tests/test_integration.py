"""几个模块拼在一起的测试：cross_ai.py 加载全部扩展、钩子附上交接卡和（真的 xai_quota 给的）额度提醒、
transfer 合成的会话再被 sync 读回来。临时 HOME，假命令行，不花额度。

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
SCRIPT = ROOT / "skills" / "cross-ai" / "scripts" / "cross_ai.py"
SYNC = ROOT / "sync" / "ai_sync.py"
FAKE_BIN = ROOT / "tests" / "fake_bin"
CODEX_ID = "22222222-dddd-7000-8000-000000000002"


def jl(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    return path


def ev(ts, item):
    return {"type": "event_msg", "timestamp": ts, "payload": {"type": "item_completed", "item": item}}


class IntegrationTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = h = Path(self.tmp.name)
        self.proj = h / "proj"
        self.proj.mkdir()
        self.data = h / ".cross-ai"
        env = {k: v for k, v in os.environ.items() if not re.match(r"^(CLAUDE|CODEX_|ANTIGRAVITY_|CROSS_AI_)", k)}
        env.update(HOME=str(h), PATH=f"{FAKE_BIN}{os.pathsep}/usr/bin{os.pathsep}/bin", CROSS_AI_HOME=str(self.data),
                   CODEX_HOME=str(h / ".codex"), FAKE_LOG=str(h / "fake.log"))
        self.env = env
        # 一段刚聊过的 Codex 对话：改了文件、跑了命令、还有没做完的待办
        jl(h / f".codex/sessions/2026/12/05/rollout-2026-12-05T09-00-00-{CODEX_ID}.jsonl", [
            {"type": "session_meta", "timestamp": "2026-12-05T09:00:00Z", "payload": {"cwd": str(self.proj)}},
            ev("2026-12-05T09:00:01Z", {"type": "UserMessage", "content": [{"type": "text", "text": "把 parser 改成流式"}]}),
            {"type": "response_item", "timestamp": "2026-12-05T09:00:02Z", "payload": {"type": "function_call", "name": "update_plan",
             "arguments": json.dumps({"plan": [{"step": "读代码", "status": "completed"}, {"step": "补测试", "status": "pending"}]})}},
            ev("2026-12-05T09:00:03Z", {"type": "CommandExecution", "command": ["/bin/zsh", "-lc", "pytest -q"]}),
            ev("2026-12-05T09:00:04Z", {"type": "FileChange", "changes": {str(self.proj / "src/parser.py"): {"type": "update"}}}),
            ev("2026-12-05T09:00:05Z", {"type": "AgentMessage", "content": [{"type": "Text", "text": "改好了，parser 现在按行读。"}]}),
        ])

    def tearDown(self):
        self.tmp.cleanup()

    def call(self, argv, stdin="", check=0):
        p = subprocess.run([sys.executable, *map(str, argv)], input=stdin, capture_output=True, text=True,
                           env=self.env, cwd=self.home, timeout=60)
        if check is not None:
            self.assertEqual(p.returncode, check, f"stdout={p.stdout}\nstderr={p.stderr}")
        return p

    def hook(self, host, session_id):
        p = self.call([SYNC, "hook", host, "prompt"], stdin=json.dumps({"session_id": session_id}))
        out = p.stdout.strip()
        return json.loads(out)["hookSpecificOutput"]["additionalContext"] if out and out != "{}" else ""

    def test_cli_loads_every_extension(self):
        p = self.call([SCRIPT, "--help"])
        for cmd in ("transfer", "quota", "statusline", "rules", "mcp", "ask", "review", "check"):
            self.assertRegex(p.stdout, rf"\b{cmd}\b")
        self.assertNotIn("加载失败", p.stderr)
        self.assertNotIn("出错", p.stderr)
        version = re.search(r'^VERSION = "([^"]+)"', (SCRIPT.parent / "xai_common.py").read_text(encoding="utf-8"), re.M).group(1)
        self.assertIn(version, self.call([SCRIPT, "--version"]).stdout)

    def test_hook_gets_card_and_low_quota_note_from_the_real_quota_cache(self):
        quota = self.data / "quota"
        quota.mkdir(parents=True)
        (quota / "claude.json").write_text(json.dumps({"fetched_at": "2099-01-01T00:00:00Z", "source": "statusline", "windows": [
            {"name": "5h", "remaining_percent": 6, "resets_at_iso": "2099-01-01T05:00:00Z"},
            {"name": "weekly", "remaining_percent": 70, "resets_at_iso": "2099-01-05T00:00:00Z"}]}))
        (quota / "codex.json").write_text(json.dumps({"fetched_at": "2099-01-01T00:00:00Z", "source": "codex-rollout", "windows": [
            {"name": "5h", "remaining_percent": 64, "resets_at_iso": "2099-01-01T05:00:00Z"}]}))

        msg = self.hook("claude", "s1")
        self.assertIn("## 交接卡 · Codex · 把 parser 改成流式", msg)  # 交接卡（xai_cards），不只是一行摘要
        self.assertIn("src/parser.py", msg)
        self.assertIn("pytest -q", msg)
        self.assertIn("[待办] 补测试", msg)
        self.assertIn("[cross-ai] 额度提醒：Claude 的「5 小时」额度只剩 6%", msg)
        self.assertIn("Codex 剩 64%", msg)
        self.assertIn("cross-ai transfer --to codex", msg)
        self.assertTrue((self.data / "chats/HANDOFF.md").read_text().count("## 交接卡 · Codex") == 1)

        again = self.hook("claude", "s2")  # 另一段对话：卡片照样附，额度提醒同一次重置之前不再重复
        self.assertIn("## 交接卡 · Codex", again)
        self.assertNotIn("额度提醒", again)
        # Codex 自己不缺额度：它那边只有交接卡之类的（这里没有别家的新对话），没有额度提醒
        self.assertNotIn("额度提醒", self.hook("codex", "s3"))

    def test_transfer_to_claude_then_sync_reads_it_back(self):
        p = self.call([SCRIPT, "transfer", "--from", "codex", "--to", "claude", "--session", CODEX_ID[:13]])
        sid = re.search(r"claude --resume ([0-9a-f-]{36})", p.stdout).group(1)
        self.call([SYNC, "once"])
        handoff = (self.data / "chats/HANDOFF.md").read_text(encoding="utf-8")
        claude_card = next(c for c in handoff.split("\n\n## ") if "交接卡 · Claude" in c)
        self.assertIn("把 parser 改成流式（转自 Codex）", claude_card)
        self.assertIn("- 目标：把 parser 改成流式", claude_card)  # 去掉了 [cross-ai] 转交说明
        self.assertIn("- 进展：改好了，parser 现在按行读。", claude_card)  # 交接卡本身不算进展
        self.assertNotIn("交接摘要：cross-ai", claude_card)
        recent = (self.data / "chats/RECENT.md").read_text(encoding="utf-8").split("## 最近的自动任务")[0]
        self.assertIn("转自 Codex", recent)  # 转过来的对话算用户亲自聊的
        self.assertTrue(list((self.data / "chats/cards/claude").glob(f"*_{sid[-8:]}.md")))


if __name__ == "__main__":
    unittest.main()
