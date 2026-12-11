"""本机插件目标（$CROSS_AI_HOME/plugins/*.py）的测试：用一个假的「回声」插件，不连任何真的模型，
别的几家用 tests/fake_bin 里的假命令行。

    python3 -m unittest tests.test_plugins -v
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
FAKE_BIN = ROOT / "tests" / "fake_bin"

ECHO_PLUGIN = '''
import json, os

REVIEW = {"verdict": "needs-attention", "summary": "echo review", "missing_context": [],
          "findings": [{"severity": "low", "title": "echo finding", "file": "app.py", "line_start": 2, "line_end": 2,
                        "confidence": 0.5, "body": "b", "recommendation": "r"}]}


def run(prompt, opts):
    log = os.environ.get("ECHO_LOG")
    if log:
        with open(log, "a", encoding="utf-8") as f:
            f.write(json.dumps({"prompt": prompt, "model": opts.model, "effort": opts.effort,
                                "timeout": opts.timeout}, ensure_ascii=False) + "\\n")
    if "RAISE" in prompt:
        raise RuntimeError("kaput")
    if "FAIL" in prompt:
        return {"ok": False, "error": "boom sk-ant-abcdefghijklmnopqrstu", "model": "echo-1"}
    if "EMPTY" in prompt:
        return {"ok": True, "answer": "  ", "incomplete": "nothing written"}
    if "<output_contract>" in prompt:
        return {"ok": True, "answer": json.dumps(REVIEW), "model": "echo-1", "tokens": 7}
    return {"ok": True, "answer": "ECHO says hi", "model": opts.model or "echo-1", "tokens": "1,234"}


TARGET = {"key": "echo", "aliases": ["parrot"], "name": "Echo model", "help": ("测试用的回声模型", "a test echo model"),
          "free": True, "run": run, "check": lambda: "ready to echo"}
'''


class PluginTargetTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.data = self.home / ".cross-ai"
        self.plugins = self.data / "plugins"
        self.plugins.mkdir(parents=True)
        self.echo_log = self.home / "echo.jsonl"
        self.log = self.home / "fake.log"
        env = {k: v for k, v in os.environ.items() if not re.match(r"^(CLAUDE|CODEX_|ANTIGRAVITY_|CROSS_AI_)", k)}
        env.update(HOME=str(self.home), PATH=f"{FAKE_BIN}{os.pathsep}/usr/bin{os.pathsep}/bin",
                   CROSS_AI_HOME=str(self.data), CODEX_HOME=str(self.home / ".codex"),
                   FAKE_LOG=str(self.log), ECHO_LOG=str(self.echo_log), GIT_CONFIG_NOSYSTEM="1")
        self.env = env
        (self.plugins / "echo_model.py").write_text(ECHO_PLUGIN, encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def run_xai(self, *args, cwd=None, env_extra=None, check=None):
        p = subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True, text=True,
                           cwd=cwd or self.home, env=dict(self.env, **(env_extra or {})), timeout=60)
        if check is not None:
            self.assertEqual(p.returncode, check, f"stdout={p.stdout}\nstderr={p.stderr}")
        return p

    def echo_calls(self):
        return [json.loads(l) for l in self.echo_log.read_text().splitlines()] if self.echo_log.exists() else []

    def calls_log(self):
        f = self.data / "calls.jsonl"
        return [json.loads(l) for l in f.read_text().splitlines()] if f.exists() else []

    def cli_calls(self, name):
        rows = [json.loads(l) for l in self.log.read_text().splitlines()] if self.log.exists() else []
        return [r for r in rows if r["bin"] == name]

    # ---------------------------------------------------------------- ask
    def test_ask_plugin_target(self):
        p = self.run_xai("ask", "--to", "echo", "--from", "claude", "hello there", check=0)
        self.assertEqual(p.stdout.strip(), "ECHO says hi")
        self.assertIn("预计花费：Echo model 免费（本机插件，不占额度）", p.stderr)
        self.assertIn("Echo model · 模型 echo-1", p.stderr)
        self.assertIn("1234 tokens", p.stderr)
        call = self.echo_calls()[0]
        self.assertTrue(call["prompt"].startswith("[cross-ai]（给模型：这次调用你没有任何工具"))
        self.assertIn("hello there", call["prompt"])
        self.assertEqual(call["timeout"], 900)
        row = self.calls_log()[-1]
        self.assertEqual((row["to"], row["ok"], row["tokens"]), ("echo", True, 1234))
        self.assertNotIn("hello there", json.dumps(row))
        self.assertEqual(self.cli_calls("agy") + self.cli_calls("codex") + self.cli_calls("claude"), [])

    def test_alias_model_effort_and_default_models(self):
        self.run_xai("ask", "--to", "parrot,echo", "--model", "m1", "--effort", "low", "q", check=0)
        calls = self.echo_calls()
        self.assertEqual(len(calls), 1)  # 别名和本名算同一家
        self.assertEqual((calls[0]["model"], calls[0]["effort"]), ("m1", "low"))
        (self.data / "config.json").write_text(json.dumps({"default_models": {"parrot": "m2"}}))
        self.run_xai("ask", "--to", "echo", "q", check=0)
        self.assertEqual(self.echo_calls()[-1]["model"], "m2")

    def test_help_and_unknown_target_list_plugins(self):
        out = self.run_xai("ask", "--help", check=0).stdout
        self.assertIn("本机插件：echo", out)
        self.assertIn("测试用的回声模型", out)
        p = self.run_xai("ask", "--to", "nope", "q", check=2)
        self.assertIn("本机插件：echo", p.stderr)

    def test_write_resume_refused_keep_allow_cmd_noted(self):
        p = self.run_xai("ask", "--to", "echo", "--write", "fix it", check=2)
        self.assertIn("--write 不能交给它", p.stderr)
        p = self.run_xai("ask", "--to", "echo", "--resume", "abc", "and?", check=2)
        self.assertIn("不能 --resume", p.stderr)
        self.assertEqual(self.echo_calls(), [])
        p = self.run_xai("ask", "--to", "echo", "--keep", "--allow-cmd", "git log", "q", check=0)
        self.assertIn("--keep 对它不起作用", p.stderr)
        self.assertIn("--allow-cmd 对 Echo model 不起作用", p.stderr)
        self.assertNotIn("会话 ID", p.stderr)

    def test_unpasted_files_are_flagged(self):
        small, big = self.home / "notes.md", self.home / "big.md"
        small.write_text("important fact\n")
        big.write_text("x" * 130_000)
        p = self.run_xai("ask", "--to", "echo", "--file", str(small), "--file", str(big), "summarise", check=0)
        self.assertIn("important fact", self.echo_calls()[0]["prompt"])
        self.assertIn("Echo model 读不了文件，这些没贴进问题", p.stderr)
        self.assertIn("big.md", p.stderr)

    def test_with_another_app_and_failures(self):
        p = self.run_xai("ask", "--to", "agy,echo", "--from", "claude", "compare", check=0)
        self.assertIn("## Antigravity", p.stdout)
        self.assertIn("## Echo model", p.stdout)
        self.assertEqual(len(self.cli_calls("agy")), 1)
        p = self.run_xai("ask", "--to", "agy,echo", "FAIL please", check=0)  # 插件失败不拖累别家
        self.assertIn("Failed" if "Failed" in p.stdout else "失败", p.stdout)
        self.assertNotIn("sk-ant-abcdefghijklmnopqrstu", p.stdout + p.stderr)  # 插件的报错也隐去密钥
        p = self.run_xai("ask", "--to", "echo", "RAISE please", check=1)
        self.assertIn("插件出错：RuntimeError('kaput')", p.stderr)
        p = self.run_xai("ask", "--to", "echo", "EMPTY please", check=1)
        self.assertIn("nothing written", p.stderr)

    def test_callee_cannot_call_plugins_either(self):
        p = self.run_xai("ask", "--to", "echo", "x", env_extra={"CROSS_AI_DEPTH": "1"}, check=2)
        self.assertIn("不能再转调", p.stderr)

    def test_background_job_loads_plugins_too(self):
        p = self.run_xai("ask", "--to", "echo", "--background", "q", check=0)
        jid = re.search(r"已在后台开始：([\w-]+)", p.stdout).group(1)
        self.run_xai("status", jid, "--wait", "30", check=0)
        self.assertIn("ECHO says hi", self.run_xai("result", jid, check=0).stdout)

    # ---------------------------------------------------------------- review
    def make_repo(self, big=False):
        repo = self.home / "repo"
        repo.mkdir()
        g = lambda *a: subprocess.run(["git", *a], cwd=repo, check=True, capture_output=True, env=self.env)
        g("init", "-q", "-b", "main")
        g("config", "user.email", "t@example.com")
        g("config", "user.name", "t")
        (repo / "app.py").write_text("def f(xs):\n    return [x for x in xs]\n")
        g("add", ".")
        g("commit", "-qm", "init")
        (repo / "app.py").write_text("def f(xs):\n    return [x for x in xs[:-1]]\n")
        if big:
            (repo / "data.py").write_text("".join(f"ROW_{i} = {i}\n" for i in range(9000)))
            g("add", "data.py")
        return repo

    def test_review_inlines_the_diff(self):
        repo = self.make_repo()
        p = self.run_xai("review", "--to", "echo", "--from", "claude", cwd=repo, check=0)
        self.assertIn("[low] echo finding", p.stdout)
        prompt = self.echo_calls()[0]["prompt"]
        self.assertIn("return [x for x in xs[:-1]]", prompt)
        self.assertTrue(prompt.startswith("[cross-ai]（给模型"))

    def test_review_too_long_for_a_plugin(self):
        repo = self.make_repo(big=True)
        p = self.run_xai("review", "--to", "echo", cwd=repo, check=2)
        self.assertIn("Echo model 读不了文件，审不了", p.stderr)
        p = self.run_xai("review", "--to", "echo,agy", "--from", "claude", cwd=repo, check=0)
        self.assertIn("## Echo model · 模型 ? · 0 秒：**没有完成**（改动太长，没发给它）", p.stdout)
        self.assertLess(p.stdout.index("## Echo model"), p.stdout.index("## Antigravity"))  # 顺序照 --to
        self.assertEqual(self.echo_calls(), [])
        self.assertEqual([r["to"] for r in self.calls_log()], ["agy"])  # 没发出去的不记

    # ---------------------------------------------------------------- 加载
    def test_broken_plugins_are_skipped_with_a_note(self):
        (self.plugins / "a_syntax.py").write_text("TARGET = {\n")
        (self.plugins / "b_norun.py").write_text("TARGET = {'key': 'norun', 'name': 'No run'}\n")
        (self.plugins / "c_clash.py").write_text("TARGET = {'key': 'codex', 'name': 'Fake', 'run': lambda p, o: {}}\n")
        (self.plugins / "z_alias.py").write_text("TARGET = {'key': 'other', 'aliases': ['parrot'], 'name': 'O', 'run': lambda p, o: {}}\n")
        (self.plugins / "_private.py").write_text("raise SystemExit('must not be imported')\n")
        (self.plugins / "notes.txt").write_text("not python")
        p = self.run_xai("ask", "--to", "echo", "q", check=0)
        self.assertEqual(p.stdout.strip(), "ECHO says hi")
        for name in ("a_syntax.py", "b_norun.py", "c_clash.py", "z_alias.py"):
            self.assertIn(f"{name} 没加载", p.stderr)
        self.assertIn("名字已经有了：codex", p.stderr)
        self.assertIn("名字已经有了：parrot", p.stderr)
        self.assertNotIn("_private", p.stderr)
        self.run_xai("ask", "--to", "codex", "q", check=0)  # 内置的照常
        self.assertTrue(self.cli_calls("codex"))

    def test_check_lists_plugins(self):
        (self.plugins / "plain.py").write_text("TARGET = {'key': 'plain', 'name': 'Plain', 'run': lambda p, o: {}}\n")
        out = self.run_xai("check", check=0).stdout
        self.assertIn("Echo model   ready to echo", out)
        self.assertRegex(out, r"Plain\s+本机插件（.*plain\.py）")

    def test_no_plugins_no_change(self):
        for f in self.plugins.iterdir():
            f.unlink()
        out = self.run_xai("ask", "--help", check=0).stdout
        self.assertNotIn("本机插件", out)
        p = self.run_xai("ask", "--to", "echo", "q", check=2)
        self.assertIn("不认识 --to echo。可选：codex、claude、agy（antigravity）。", p.stderr)

    def test_english(self):
        p = self.run_xai("ask", "--to", "echo", "q", env_extra={"CROSS_AI_LANG": "en"}, check=0)
        self.assertIn("Estimated cost: Echo model is free (local plugin, no quota)", p.stderr)
        self.assertTrue(self.echo_calls()[0]["prompt"].startswith("[cross-ai] (For the model: in this call you have no tools"))
        out = " ".join(self.run_xai("ask", "--help", env_extra={"CROSS_AI_LANG": "en"}).stdout.split())  # 帮助会折行
        self.assertIn("local plugins: echo (a test echo model)", out)


if __name__ == "__main__":
    unittest.main()
