"""cross-ai 的测试：用 tests/fake_bin 里的假 codex / claude / agy，不花真实额度。

    python3 -m unittest discover -s tests -v
"""
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "skills" / "cross-ai" / "scripts" / "cross_ai.py"
FAKE_BIN = ROOT / "tests" / "fake_bin"


class CrossAITest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.log = self.home / "fake.log"
        env = {k: v for k, v in os.environ.items() if not re.match(r"^(CLAUDE|CODEX_|ANTIGRAVITY_|CROSS_AI_)", k)}
        env.update(HOME=str(self.home), PATH=f"{FAKE_BIN}{os.pathsep}/usr/bin{os.pathsep}/bin",
                   CROSS_AI_HOME=str(self.home / ".cross-ai"), CODEX_HOME=str(self.home / ".codex"),
                   FAKE_LOG=str(self.log), GIT_CONFIG_NOSYSTEM="1")
        self.env = env

    def tearDown(self):
        self.tmp.cleanup()

    def run_xai(self, *args, stdin=None, cwd=None, env_extra=None, check=None):
        env = dict(self.env, **(env_extra or {}))
        p = subprocess.run([sys.executable, str(SCRIPT), *args], input=stdin, capture_output=True, text=True,
                           cwd=cwd or self.home, env=env, timeout=60)
        if check is not None:
            self.assertEqual(p.returncode, check, f"stdout={p.stdout}\nstderr={p.stderr}")
        return p

    def calls(self, name=None):
        if not self.log.exists():
            return []
        rows = [json.loads(l) for l in self.log.read_text().splitlines()]
        return [r for r in rows if name is None or r["bin"] == name]

    # ---------------------------------------------------------------- ask
    def test_ask_codex_read_only_by_default(self):
        p = self.run_xai("ask", "--to", "codex", "--from", "claude", "hello there", check=0)
        self.assertIn("FAKE-CODEX sandbox=read-only", p.stdout)
        self.assertIn("Codex · 模型 fake-codex-model", p.stderr)
        argv = self.calls("codex")[0]["argv"]
        self.assertIn("--ephemeral", argv)
        self.assertEqual(self.calls("codex")[0]["depth"], "1")
        log = (self.home / ".cross-ai" / "calls.jsonl").read_text()
        self.assertNotIn("hello there", log)  # 记录里不留问题原文

    def test_refuses_to_call_itself(self):
        p = self.run_xai("ask", "--to", "codex", "--from", "codex", "x", check=2)
        self.assertIn("不要调用自己", p.stderr)

    def test_host_detected_from_env(self):
        p = self.run_xai("ask", "--to", "claude", "x", env_extra={"CLAUDECODE": "1"}, check=2)
        self.assertIn("不要调用自己", p.stderr)

    def test_callee_cannot_call_further(self):
        p = self.run_xai("ask", "--to", "agy", "x", env_extra={"CROSS_AI_DEPTH": "1"}, check=2)
        self.assertIn("不能再转调", p.stderr)

    def test_secrets_are_redacted_before_sending(self):
        p = self.run_xai("ask", "--to", "codex", "key is sk-ant-abcdefghijklmnopqrstu please", check=0)
        self.assertIn("secret_leaked=False", p.stdout)
        self.assertIn("疑似密钥", p.stderr)

    def test_stdin_prompt_and_file_attachment(self):
        f = self.home / "notes.md"
        f.write_text("# notes\nimportant fact\n")
        p = self.run_xai("ask", "--to", "claude", "--file", str(f), "-", stdin="what is in the file?", check=0)
        self.assertIn("FAKE-CLAUDE tools=Read,Grep,Glob", p.stdout)
        argv = self.calls("claude")[0]["argv"]
        self.assertIn("--no-session-persistence", argv)
        self.assertIn("--strict-mcp-config", argv)

    def test_write_mode_flags(self):
        self.run_xai("ask", "--to", "agy", "--write", "do it", check=0)
        argv = self.calls("agy")[0]["argv"]
        self.assertIn("accept-edits", argv)
        self.assertNotIn("--sandbox", argv)
        self.assertTrue(argv[-1].startswith("--print="))

    def test_huge_prompt_goes_to_agy_as_file(self):
        f = self.home / "big.md"
        f.write_text("汉" * 110_000, encoding="utf-8")
        p = self.run_xai("ask", "--to", "agy", "--file", str(f), "summarise", check=0)
        self.assertIn("FAKE-AGY read-file", p.stdout)
        argv = self.calls("agy")[0]["argv"]
        self.assertLess(len(argv[-1].encode()), 2000)

    def test_several_targets_in_parallel(self):
        p = self.run_xai("ask", "--to", "codex,agy", "--from", "claude", "compare", check=0)
        self.assertIn("## Codex", p.stdout)
        self.assertIn("## Antigravity", p.stdout)
        self.assertIn("mode=plan", p.stdout)

    def test_write_with_several_targets_refused(self):
        self.run_xai("ask", "--to", "codex,agy", "--write", "x", check=2)

    def test_agy_plan_stub_is_incomplete_not_success(self):
        p = self.run_xai("ask", "--to", "agy", "STUB-PLEASE", check=1)
        self.assertIn("Proceed", p.stderr)

    def test_agy_empty_answer_is_incomplete(self):
        p = self.run_xai("ask", "--to", "agy", "EMPTY-PLEASE", check=1)
        self.assertIn("没有回答", p.stderr)

    def test_keep_then_resume_codex(self):
        p = self.run_xai("ask", "--to", "codex", "--keep", "first", check=0)
        self.assertIn("11111111-2222-3333-4444-555555555555", p.stderr)
        self.assertNotIn("--ephemeral", self.calls("codex")[0]["argv"])
        p = self.run_xai("ask", "--to", "codex", "--resume", "11111111-2222-3333-4444-555555555555", "and then?", check=0)
        self.assertIn("FAKE-CODEX-RESUME 11111111-2222-3333-4444-555555555555", p.stdout)
        argv = self.calls("codex")[1]["argv"]
        self.assertEqual(argv[:2], ["exec", "resume"])
        self.assertIn('sandbox_mode="read-only"', argv)

    # ---------------------------------------------------------------- review
    def make_repo(self):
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
        (repo / "new.py").write_text("TOKEN = 'ghp_" + "a" * 36 + "'\n")
        return repo

    def test_review_two_reviewers_with_comparison(self):
        repo = self.make_repo()
        p = self.run_xai("review", "--to", "codex,claude", "--from", "agy", cwd=repo, check=0)
        self.assertIn("代码审查", p.stdout)
        self.assertIn("[high] off-by-one", p.stdout)
        self.assertIn("几家都提到的", p.stdout)
        self.assertIn("疑似密钥", p.stderr)
        codex_argv = self.calls("codex")[0]["argv"]
        self.assertIn("--output-schema", codex_argv)
        self.assertIn("read-only", codex_argv)

    def test_review_json_output(self):
        repo = self.make_repo()
        p = self.run_xai("review", "--to", "agy", "--json", cwd=repo, check=0)
        d = json.loads(p.stdout)
        findings = d["reviewers"][0]["review"]["findings"]
        self.assertEqual(len(findings), 2)
        self.assertEqual(findings[0]["severity"], "high")

    def test_review_outside_git_fails_clearly(self):
        p = self.run_xai("review", "--to", "codex", check=2)
        self.assertIn("git 仓库", p.stderr)

    def test_review_clean_tree_needs_base(self):
        repo = self.make_repo()
        subprocess.run(["git", "add", "."], cwd=repo, check=True, env=self.env)
        subprocess.run(["git", "commit", "-qm", "two"], cwd=repo, check=True, env=self.env)
        p = self.run_xai("review", "--to", "codex", cwd=repo, check=2)  # 在 main 上、没有改动
        self.assertIn("没有可审查的改动", p.stderr)
        p = self.run_xai("review", "--to", "codex", "--commit", "HEAD", cwd=repo, check=0)
        self.assertIn("提交 HEAD", p.stdout)

    # ---------------------------------------------------------------- background jobs
    def test_background_job_lifecycle(self):
        p = self.run_xai("ask", "--to", "codex", "--background", "-", stdin="slow question", check=0)
        jid = re.search(r"已在后台开始：([\w-]+)", p.stdout).group(1)
        self.run_xai("status", jid, "--wait", "30", check=0)
        p = self.run_xai("result", jid, check=0)
        self.assertIn("FAKE-CODEX", p.stdout)
        self.assertIn("slow question", p.stdout)
        p = self.run_xai("jobs", check=0)
        self.assertIn(jid, p.stdout)

    # ---------------------------------------------------------------- transfer
    def test_transfer_claude_session_to_codex(self):
        proj = self.home / ".claude" / "projects" / "-tmp-proj"
        proj.mkdir(parents=True)
        (proj / "abc-123.jsonl").write_text('{"type":"user","message":{"content":"hi"}}\n')
        p = self.run_xai("transfer", "--session", "abc-123", check=0)
        self.assertIn("thread-fake-1", p.stdout)
        self.assertIn("codex resume thread-fake-1", p.stdout)

    def test_transfer_only_to_codex(self):
        self.run_xai("transfer", "--to", "agy", check=2)

    # ---------------------------------------------------------------- quota / check
    def test_quota_and_check_do_not_print_email(self):
        p = self.run_xai("check", check=0)
        self.assertNotIn("someone@example.com", p.stdout)
        p = self.run_xai("quota", check=0)
        self.assertIn("Gemini 模型 · 5 小时：剩 80%", p.stdout)
        self.assertIn("还没用过", p.stdout)


if __name__ == "__main__":
    unittest.main()
