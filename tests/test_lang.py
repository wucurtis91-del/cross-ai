"""英文模式（CROSS_AI_LANG=en）的测试：主要命令的标准输出 / 标准错误、发给对方的提示、钩子附上的文字和摘要文件里
都不能有中文。临时 HOME，假命令行（tests/fake_bin），不花额度。

导出的 Markdown（chats/<家>/*.md、INDEX.md、RECENT.md）固定用中文，格式由 tests/golden 钉住，不在这里检查。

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
SCRIPTS = ROOT / "skills" / "cross-ai" / "scripts"
SCRIPT = SCRIPTS / "cross_ai.py"
SYNC = ROOT / "sync" / "ai_sync.py"
FAKE_BIN = ROOT / "tests" / "fake_bin"
sys.path.insert(0, str(SCRIPTS))
import xai_transcripts as xt  # noqa: E402

# 汉字、中文标点（、。「」【】）、全角符号（：，；（））
CJK = re.compile(r"[　-〿㐀-䶿一-鿿豈-﫿＀-￯]")
CODEX_ID = "44444444-eeee-7000-8000-0000000000e1"


def jl(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    return path


def ev(ts, item):
    return {"type": "event_msg", "timestamp": ts, "payload": {"type": "item_completed", "item": item}}


class EnglishModeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = h = Path(self.tmp.name)
        for d in (".claude", ".codex", ".gemini/config"):
            (h / d).mkdir(parents=True)
        self.proj = h / "proj"
        self.proj.mkdir()
        self.prompts = h / "prompts.jsonl"
        # launchctl 一定不能真的被调用：放一个会记下调用的假的在 PATH 最前面
        guard = h / "guard"
        guard.mkdir()
        self.launchctl_log = h / "launchctl.log"
        (guard / "launchctl").write_text(f"#!/bin/sh\necho \"$@\" >> '{self.launchctl_log}'\nexit 99\n")
        (guard / "launchctl").chmod(0o755)
        env = {k: v for k, v in os.environ.items() if not re.match(r"^(CLAUDE|CODEX_|ANTIGRAVITY_|CROSS_AI_)", k)}
        env.update(HOME=str(h), PATH=os.pathsep.join([str(guard), str(FAKE_BIN), "/usr/bin", "/bin"]),
                   CROSS_AI_HOME=str(h / ".cross-ai"), CODEX_HOME=str(h / ".codex"), FAKE_LOG=str(h / "fake.log"),
                   FAKE_PROMPTS=str(self.prompts), CROSS_AI_LANG="en", GIT_CONFIG_NOSYSTEM="1")
        self.env = env

    def tearDown(self):
        self.assertFalse(self.launchctl_log.exists(), "launchctl was called")
        self.tmp.cleanup()

    # ---------------------------------------------------------------- 小工具
    def run_py(self, script, *args, stdin=None, cwd=None, check=0, env_extra=None):
        p = subprocess.run([sys.executable, str(script), *map(str, args)], input=stdin, capture_output=True, text=True,
                           cwd=cwd or self.home, env=dict(self.env, **(env_extra or {})), timeout=60)
        if check is not None:
            self.assertEqual(p.returncode, check, f"{args}\nstdout={p.stdout}\nstderr={p.stderr}")
        self.assert_english(p.stdout + p.stderr, " ".join(map(str, args)))
        return p

    def xai(self, *args, **kw):
        return self.run_py(SCRIPT, *args, **kw)

    def sync(self, *args, **kw):
        return self.run_py(SYNC, *args, **kw)

    def assert_english(self, text, where):
        m = CJK.search(text or "")
        if m:
            i = m.start()
            self.fail(f"Chinese text in English mode ({where}): …{text[max(0, i - 60):i + 60]!r}…")

    def sent_prompts(self):
        rows = [json.loads(l) for l in self.prompts.read_text(encoding="utf-8").splitlines()] if self.prompts.exists() else []
        self.prompts.unlink(missing_ok=True)
        return rows

    def make_repo(self, name="repo", big=False):
        repo = self.home / name
        repo.mkdir()
        git = ["git", "-c", "user.email=t@example.com", "-c", "user.name=t"]
        subprocess.run(["git", "init", "-q"], cwd=repo, check=True, env=self.env)
        (repo / "app.py").write_text("def f(xs):\n    return xs[0]\n")
        subprocess.run(["git", "add", "."], cwd=repo, check=True, env=self.env)
        subprocess.run(git + ["commit", "-qm", "init"], cwd=repo, check=True, env=self.env)
        (repo / "app.py").write_text("def f(xs):\n    for i in range(len(xs) - 1):\n        print(xs[i])\n")
        (repo / "notes.txt").write_text("token sk-ant-abcdefghijklmnopqrstuvwxyz0123\n")
        if big:  # 改动超过 80 KB（新文件太大只列名字，所以改已提交的文件）
            (repo / "app.py").write_text("".join(f"value_{i} = {i}\n" for i in range(8000)))
        return repo

    def english_sessions(self):
        """一段英文的 Claude 对话和一段英文的 Codex 对话（改了文件、跑了命令、有待办）。"""
        h, proj = self.home, os.path.realpath(self.proj)
        jl(h / ".claude/projects" / xt.claude_project_dirname(proj) / "c-en.jsonl", [
            {"type": "user", "timestamp": "2026-12-05T11:00:00Z", "cwd": proj, "message": {"content": "Explain this circuit"}},
            {"type": "assistant", "timestamp": "2026-12-05T11:00:05Z", "message": {"content": [
                {"type": "text", "text": "Start with the node voltages."},
                {"type": "tool_use", "name": "Bash", "input": {"command": "ls", "description": "List files"}}]}},
        ])
        jl(h / f".codex/sessions/2026/12/05/rollout-2026-12-05T09-00-00-{CODEX_ID}.jsonl", [
            {"type": "session_meta", "timestamp": "2026-12-05T09:00:00Z", "payload": {"cwd": proj}},
            ev("2026-12-05T09:00:01Z", {"type": "UserMessage", "content": [{"type": "text", "text": "Make the parser streaming"}]}),
            {"type": "response_item", "timestamp": "2026-12-05T09:00:02Z", "payload": {"type": "function_call", "name": "update_plan",
             "arguments": json.dumps({"plan": [{"step": "read code", "status": "completed"}, {"step": "add tests", "status": "pending"}]})}},
            ev("2026-12-05T09:00:03Z", {"type": "CommandExecution", "command": ["/bin/zsh", "-lc", "pytest -q"]}),
            ev("2026-12-05T09:00:04Z", {"type": "FileChange", "changes": {proj + "/src/parser.py": {"type": "update"}}}),
            ev("2026-12-05T09:00:05Z", {"type": "AgentMessage", "content": [{"type": "Text", "text":
                "Done, the parser reads line by line. The token ghp_" + "a" * 36 + " is in .env."}]}),
            ev("2026-12-05T09:00:06Z", {"type": "UserMessage", "content": [{"type": "text", "text": "What about the tests?"}]}),
        ])
        # Claude 的一条记忆，里面有疑似密钥：钩子和摘要文件里要显示成英文的 [REDACTED]
        mem = h / ".claude/projects" / xt.claude_project_dirname(proj) / "memory" / "keys.md"
        mem.parent.mkdir(parents=True, exist_ok=True)
        mem.write_text("The deploy key is sk-ant-abcdefghijklmnopqrstuvwxyz0123\n", encoding="utf-8")

    # ---------------------------------------------------------------- --help
    def test_help_of_every_command_is_english(self):
        self.xai("--help")
        for cmd in ("ask", "review", "jobs", "status", "result", "cancel", "check", "transfer", "quota", "statusline",
                    "rules", "mcp"):
            self.xai(cmd, "--help")
        for sub in ("status", "apply", "init", "remove"):
            self.xai("rules", sub, "--help")
        for sub in ("status", "sync"):
            self.xai("mcp", sub, "--help")
        self.sync("--help")
        for cmd in ("once", "watch", "hook", "install", "uninstall", "status"):
            self.sync(cmd, "--help")

    # ---------------------------------------------------------------- 不调模型的命令
    def test_local_commands_are_english(self):
        self.xai("check")
        self.xai("quota")
        self.xai("quota", "--json")
        self.xai("rules", "status")
        self.xai("rules", "apply", check=2)  # 还没有母本
        self.xai("rules", "init")
        self.xai("rules", "apply", "--dry-run")
        self.xai("rules", "apply")
        self.xai("rules", "status")
        self.xai("rules", "remove")
        self.xai("mcp", "status")
        self.xai("mcp", "sync")
        self.xai("jobs")
        self.xai("status", "nope", check=2)
        self.xai("ask", "--to", "codex", "--from", "codex", "x", check=2)
        self.xai("ask", "--to", "nobody", "x", check=2)
        self.xai("ask", "--to", "codex", "--allow-cmd", "rm -rf", "x", check=2)
        self.xai("review", "--to", "codex", "--cwd", str(self.proj), check=2)  # 不是 git 仓库
        self.xai("transfer", "--to", "claude", check=2)  # 没有可转的对话
        self.xai("statusline", stdin=json.dumps({"model": {"display_name": "Opus"}, "context_window": {"used_percentage": 12},
                                                 "rate_limits": {"five_hour": {"used_percentage": 90, "resets_at": 4102444800}}}))
        self.xai("statusline", "install")
        self.xai("statusline", "uninstall")

    # ---------------------------------------------------------------- 发给对方的提示
    def test_prompts_sent_to_peers_are_english(self):
        notes = self.home / "handoff.md"
        notes.write_text("# Goal\nShip the parser.\n")
        self.xai("ask", "--to", "codex,claude,agy", "--allow-cmd", "git log", "--context", notes, "--file", notes,
                 "Is the key sk-ant-abcdefghijklmnopqrstuvwxyz0123 safe here?")
        self.xai("ask", "--to", "agy", "Read-only question")
        self.xai("ask", "--to", "claude", "--write", "Please fix it")
        self.xai("ask", "--to", "agy", "--write", "--allow-cmd", "npm test", "Please fix it")
        self.xai("ask", "--to", "codex", "--resume", "11111111-2222-3333-4444-555555555555", "And then?")
        p = self.xai("ask", "--to", "agy", "-", stdin="word " * 25_000)  # 太长：存成文件让 agy 自己读
        self.assertIn("FAKE-AGY read-file", p.stdout)
        prompts = self.sent_prompts()
        self.assertEqual(sorted({r["bin"] for r in prompts}), ["agy", "claude", "codex"])
        self.assertTrue(any("[REDACTED]" in r["prompt"] for r in prompts))
        for r in prompts:
            self.assert_english(r["prompt"], f"prompt to {r['bin']}")
        task = next(self.home.glob("**/task.md"), None)  # 临时目录用完就删了
        self.assertIsNone(task)

    def test_review_is_english(self):
        repo = self.make_repo()
        self.xai("review", "--to", "codex,claude,agy", "--focus", "races", "--adversarial", cwd=repo)
        self.xai("review", "--to", "codex", "--json", cwd=repo)
        repo2 = self.make_repo("big", big=True)  # 补丁太长：只给文件路径
        self.xai("review", "--to", "agy", cwd=repo2)
        prompts = self.sent_prompts()
        self.assertTrue(any("<output_contract>" in r["prompt"] for r in prompts))
        self.assertTrue(any("The change is too long to paste" in r["prompt"] for r in prompts))
        for r in prompts:
            self.assert_english(r["prompt"], f"review prompt to {r['bin']}")

    def test_background_job_messages_are_english(self):
        p = self.xai("ask", "--to", "codex", "--background", "Long question")
        jid = re.search(r"background: (\S+)", p.stdout).group(1)
        self.xai("status", jid, "--wait", "30")
        self.xai("result", jid)
        self.xai("cancel", jid)
        self.xai("jobs")

    # ---------------------------------------------------------------- transfer
    def test_transfer_is_english(self):
        self.english_sessions()
        self.xai("transfer", "--to", "codex", "--from", "claude", "--session", "c-en", "--dry-run")
        self.xai("transfer", "--to", "codex", "--from", "claude", "--session", "c-en")
        p = self.xai("transfer", "--to", "claude", "--from", "codex", "--session", CODEX_ID)
        sid = re.search(r"session: (\S+)", p.stdout).group(1)
        synthesized = next(self.home.glob(f".claude/projects/*/{sid}.jsonl")).read_text(encoding="utf-8")
        self.assert_english(synthesized, "synthesized Claude session")
        self.assertIn("[tool] update_plan: 2 items, open: add tests", synthesized)
        self.assertIn("[tool] apply_patch: ", synthesized)
        self.assertIn("[REDACTED]", synthesized)
        self.xai("transfer", "--to", "agy", "--from", "claude", "--session", "c-en", check=2)  # 要 --confirm-cost
        self.xai("transfer", "--to", "agy", "--from", "codex", "--session", CODEX_ID, "--confirm-cost")
        (prompt,) = [r["prompt"] for r in self.sent_prompts() if r["bin"] == "agy"]
        self.assert_english(prompt, "agy seed prompt")
        seed = next((self.home / ".cross-ai" / "transfers").iterdir())
        for f in ("transcript.md", "card.md"):
            text = (seed / f).read_text(encoding="utf-8")
            self.assert_english(text, f)
            self.assertIn("[REDACTED]", text)

    # ---------------------------------------------------------------- 同步：状态、钩子、摘要文件、安装
    def test_sync_hook_digest_and_install_are_english(self):
        self.english_sessions()
        self.sync("install", "--digest")
        self.sync("status")
        self.sync("once")
        for name in ("HANDOFF.md",):
            text = (self.home / ".cross-ai/chats" / name).read_text(encoding="utf-8")
            self.assert_english(text, name)
            self.assertIn("[REDACTED]", text)
        for f in (self.home / ".claude/rules/cross-ai-recent.md", self.home / ".gemini/config/rules/cross-ai-recent.md"):
            text = f.read_text(encoding="utf-8")
            self.assert_english(text, str(f))
            self.assertIn("[REDACTED]", text)
        # 导出的 Markdown 固定用中文的占位（格式由 golden 钉住）
        self.assertIn("[已隐去]", (self.home / ".cross-ai/chats/RECENT.md").read_text(encoding="utf-8"))
        p = self.sync("hook", "agy", "pre", stdin=json.dumps({"conversationId": "c1", "lastUserInput": "hi"}))
        msg = json.loads(p.stdout)["injectSteps"][0]["systemMessage"]["systemMessage"]
        self.assertIn("latest from Claude / Codex", msg)
        self.assertIn("Where it stands", msg)
        self.assertIn("[REDACTED]", msg)
        self.assertIn("new memory", msg)
        self.sync("uninstall")


if __name__ == "__main__":
    unittest.main()
