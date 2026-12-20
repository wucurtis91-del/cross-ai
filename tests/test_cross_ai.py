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


def is_mcp_call(argv):
    """去掉前面的 -c K=V 以后是不是 mcp 子命令。"""
    while argv[:1] == ["-c"] and len(argv) >= 2:
        argv = argv[2:]
    return argv[:1] == ["mcp"]


def claude_allowed_tools(argv):
    """Collect the permission rules sent to the non-interactive Claude client."""
    return [argv[i + 1] for i, flag in enumerate(argv) if flag == "--allowedTools"]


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

    def calls(self, name=None, mcp=False):
        """假命令行被调用的记录。默认不含 mcp 子命令（只读调用 Codex 前会先跑一次 codex -c … mcp list --json）；
        mcp=True 只看 mcp 子命令。"""
        if not self.log.exists():
            return []
        rows = [json.loads(l) for l in self.log.read_text().splitlines()]
        return [r for r in rows if (name is None or r["bin"] == name) and is_mcp_call(r["argv"]) == mcp]

    # ---------------------------------------------------------------- ask
    def test_ask_codex_read_only_by_default(self):
        # codex exec --json 不打印模型名：从 $CODEX_HOME/config.toml 最上面的 model 读
        (self.home / ".codex").mkdir(exist_ok=True)
        (self.home / ".codex" / "config.toml").write_text('model = "fake-codex-model"\n\n[profiles.x]\nmodel = "other"\n')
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
        self.assertIn("FAKE-CLAUDE tools=Read,Grep,Glob,WebSearch,WebFetch", p.stdout)
        argv = self.calls("claude")[0]["argv"]
        self.assertIn("--no-session-persistence", argv)
        self.assertIn("--strict-mcp-config", argv)

    def test_claude_read_only_can_search_and_fetch_without_shell_or_edits(self):
        self.default_write()
        self.run_xai("ask", "--to", "claude", "--from", "codex", "--read-only", "research", check=0)
        argv = self.calls("claude")[0]["argv"]
        self.assertCountEqual(argv[argv.index("--tools") + 1].split(","),
                              ["Read", "Grep", "Glob", "WebSearch", "WebFetch"])
        self.assertCountEqual(claude_allowed_tools(argv), ["WebSearch", "WebFetch"])
        self.assertNotIn("acceptEdits", argv)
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

    # ---------------------------------------------------------------- 配置项 default_write
    def default_write(self):
        cfg = self.home / ".cross-ai" / "config.json"
        cfg.parent.mkdir(parents=True, exist_ok=True)
        cfg.write_text(json.dumps({"default_write": True}))

    def test_default_write_makes_single_ask_writable_with_tools(self):
        self.default_write()
        p = self.run_xai("ask", "--to", "codex", "--from", "claude", "do it", check=0)
        self.assertIn("FAKE-CODEX sandbox=workspace-write", p.stdout)
        self.assertIn("default_write", p.stderr)
        argv = self.calls("codex")[0]["argv"]
        self.assertFalse(any(x.startswith(("features.", "mcp_servers.")) for x in argv))
        self.assertEqual(self.calls("codex", mcp=True), [])
        self.run_xai("ask", "--to", "agy", "--from", "claude", "do it", check=0)
        self.assertIn("accept-edits", self.calls("agy")[0]["argv"])
        self.run_xai("ask", "--to", "claude", "--from", "codex", "do it", check=0)
        argv = self.calls("claude")[0]["argv"]
        self.assertIn("acceptEdits", argv)
        self.assertNotIn("--setting-sources", argv)
        self.assertNotIn("--tools", argv)
        self.assertCountEqual(claude_allowed_tools(argv), ["WebSearch", "WebFetch"])

    def test_read_only_flag_overrides_default_write(self):
        self.default_write()
        p = self.run_xai("ask", "--to", "codex", "--from", "claude", "--read-only", "look", check=0)
        self.assertIn("FAKE-CODEX sandbox=read-only", p.stdout)
        self.assertNotIn("default_write", p.stderr)
        self.assertIn("features.plugins=false", self.calls("codex")[0]["argv"])
        self.run_xai("ask", "--to", "codex", "--write", "--read-only", "x", check=2)

    def test_without_config_ask_stays_read_only(self):
        p = self.run_xai("ask", "--to", "codex", "--from", "claude", "look", check=0)
        self.assertIn("FAKE-CODEX sandbox=read-only", p.stdout)
        self.assertNotIn("default_write", p.stderr)

    def test_default_write_keeps_several_targets_read_only(self):
        self.default_write()
        p = self.run_xai("ask", "--to", "codex,agy", "--from", "claude", "compare", check=0)
        self.assertIn("sandbox=read-only", p.stdout)
        self.assertIn("mode=plan", p.stdout)
        self.assertIn("只读", p.stderr)

    def test_default_write_does_not_widen_team_dispatch(self):
        self.default_write()
        p = self.run_xai("ask", "--to", "codex", "--from", "claude", "look", env_extra={"CROSS_AI_DISPATCH": "d1"},
                         check=0)
        self.assertIn("FAKE-CODEX sandbox=read-only", p.stdout)

    def test_default_write_falls_back_to_read_only_when_workspace_busy(self):
        self.default_write()
        locks = self.home / ".cross-ai" / "locks"
        locks.mkdir(parents=True, exist_ok=True)
        (locks / "other.writer").write_text(json.dumps({"pid": os.getpid(), "cwd": str(self.home.resolve()), "git": False}))
        p = self.run_xai("ask", "--to", "codex", "--from", "claude", "do it", check=0)
        self.assertIn("FAKE-CODEX sandbox=read-only", p.stdout)
        self.assertIn("改为只读", p.stderr)
        self.assertIn("features.plugins=false", self.calls("codex")[0]["argv"])
        p = self.run_xai("ask", "--to", "codex", "--from", "claude", "--write", "do it", check=2)  # 点名的照样报错
        self.assertIn("写入", p.stderr)
        self.assertEqual(len(self.calls("codex")), 1)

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

    @unittest.skipIf(os.name == "nt", "进程组是 POSIX 的；Windows 分支在 test_relay.py 里模拟")
    def test_cancel_background_job_stops_the_whole_group(self):
        p = self.run_xai("ask", "--to", "codex", "--background", "slow", env_extra={"FAKE_SLEEP": "30"}, check=0)
        jid = re.search(r"已在后台开始：([\w-]+)", p.stdout).group(1)
        spec_path = self.home / ".cross-ai" / "jobs" / f"{jid}.json"
        deadline = time.time() + 20
        while time.time() < deadline and "pid" not in json.loads(spec_path.read_text()):
            time.sleep(0.1)
        while time.time() < deadline and not self.calls("codex"):  # 等假 codex 真的开始睡
            time.sleep(0.1)
        spec = json.loads(spec_path.read_text())
        self.assertIsInstance(spec["pgid"], int)
        p = self.run_xai("cancel", jid, check=0)
        self.assertIn("已取消", p.stdout)
        deadline = time.time() + 10
        while time.time() < deadline:
            try:
                os.killpg(spec["pgid"], 0)
            except OSError:
                break
            time.sleep(0.1)
        else:
            self.fail("后台任务的进程组还在")
        self.assertEqual(json.loads(spec_path.read_text())["status"], "cancelled")
        self.assertIn("cancelled", self.run_xai("status", jid, check=0).stdout)

    # ---------------------------------------------------------------- --allow-cmd
    def test_allow_cmd_agy_read_only_uses_settings_and_keeps_sandbox(self):
        p = self.run_xai("ask", "--to", "agy", "--allow-cmd", "git log", "--allow-cmd", "  ls  ", "q", check=0)
        self.assertIn("allow=command(git log)|command(ls)", p.stdout)
        argv = self.calls("agy")[0]["argv"]
        self.assertEqual(json.loads(argv[argv.index("--settings") + 1]),
                         {"permissions": {"allow": ["command(git log)", "command(ls)"]}})
        self.assertEqual(argv[argv.index("--mode") + 1], "plan")
        self.assertIn("--sandbox", argv)
        self.assertIn("只能运行以这些开头的终端命令：`git log`、`ls`", argv[-1])
        self.assertNotIn("不能运行任何终端命令", argv[-1])
        self.assertTrue(argv[-1].startswith("--print=[cross-ai]"))  # 同步脚本靠第一行的标记认出是 cross-ai 调的
        row = json.loads((self.home / ".cross-ai" / "calls.jsonl").read_text().splitlines()[-1])
        self.assertEqual(row["allow_cmds"], ["git log", "ls"])

    def test_without_allow_cmd_agy_is_told_it_cannot_run_commands(self):
        self.run_xai("ask", "--to", "agy", "q", check=0)
        argv = self.calls("agy")[0]["argv"]
        self.assertNotIn("--settings", argv)
        self.assertIn("不能运行任何终端命令", argv[-1])

    def test_allow_cmd_agy_write_mode(self):
        self.run_xai("ask", "--to", "agy", "--write", "--allow-cmd", "npm test", "do it", check=0)
        argv = self.calls("agy")[0]["argv"]
        self.assertIn("accept-edits", argv)
        self.assertNotIn("--sandbox", argv)
        self.assertIn('"command(npm test)"', argv[argv.index("--settings") + 1])
        self.assertIn("除了改文件，只能运行", argv[-1])

    def test_allow_cmd_claude_read_only(self):
        self.run_xai("ask", "--to", "claude", "--allow-cmd", "git log", "--allow-cmd", "rg", "q", check=0)
        argv = self.calls("claude")[0]["argv"]
        self.assertCountEqual(argv[argv.index("--tools") + 1].split(","),
                              ["Read", "Grep", "Glob", "WebSearch", "WebFetch", "Bash"])
        self.assertCountEqual(claude_allowed_tools(argv),
                              ["Read", "Grep", "Glob", "WebSearch", "WebFetch", "Bash(git log:*)", "Bash(rg:*)"])
        self.assertEqual(argv[argv.index("--permission-mode") + 1], "dontAsk")  # 没批准的拒绝，压过用户的默认模式
        self.assertNotIn("acceptEdits", argv)

    def test_allow_cmd_claude_write_mode(self):
        self.run_xai("ask", "--to", "claude", "--write", "--allow-cmd", "npm test", "q", check=0)
        argv = self.calls("claude")[0]["argv"]
        self.assertNotIn("--tools", argv)
        self.assertCountEqual(claude_allowed_tools(argv), ["WebSearch", "WebFetch", "Bash(npm test:*)"])
        self.assertEqual(argv[argv.index("--permission-mode") + 1], "acceptEdits")

    def test_allow_cmd_is_a_no_op_for_codex(self):
        p = self.run_xai("ask", "--to", "codex", "--allow-cmd", "git log", "q", check=0)
        self.assertIn("对 Codex 不起作用", p.stderr)
        argv = self.calls("codex")[0]["argv"]
        self.assertFalse(any("git log" in x for x in argv))
        self.assertIn("Codex", self.run_xai("ask", "--help", check=0).stdout.split("--allow-cmd", 1)[1])

    def test_allow_cmd_refuses_write_capable_prefixes(self):
        for prefix in ("rm", "rm -rf", "mv", "cp", "sed -i", "find", "git push", "git commit -m", "git reset",
                       "git checkout", "git clean", "tee", "ls > out.txt", "git", "/bin/rm"):
            p = self.run_xai("ask", "--to", "agy", "--allow-cmd", prefix, "q", check=2)
            self.assertIn("只读模式下不能放行", p.stderr, prefix)
        self.assertIn("ask --write", p.stderr)
        self.assertEqual(self.calls(), [])  # 一家都没调
        p = self.run_xai("review", "--to", "agy", "--allow-cmd", "git push", check=2)  # 审查总是只读
        self.assertIn("git push", p.stderr)
        p = self.run_xai("ask", "--to", "agy", "--background", "--allow-cmd", "rm", "q", check=2)  # 放后台之前就拦下
        self.assertFalse((self.home / ".cross-ai" / "jobs").exists())

    def test_allow_cmd_rule_breaking_characters_refused_even_with_write(self):
        for prefix in ("*", "echo (x)", "git log\nrm -rf /", ""):
            p = self.run_xai("ask", "--to", "agy", "--write", "--allow-cmd", prefix, "q", check=2)
            self.assertIn("--allow-cmd" if not prefix else "不能放行", p.stderr, prefix)
        self.assertEqual(self.calls(), [])

    def test_allow_commands_from_config(self):
        cfg = self.home / ".cross-ai" / "config.json"
        cfg.parent.mkdir()
        cfg.write_text(json.dumps({"allow_commands": ["git log"]}))
        self.run_xai("ask", "--to", "agy", "--allow-cmd", "ls", "--allow-cmd", "git log", "q", check=0)
        argv = self.calls("agy")[0]["argv"]
        self.assertEqual(json.loads(argv[argv.index("--settings") + 1])["permissions"]["allow"],
                         ["command(git log)", "command(ls)"])
        cfg.write_text(json.dumps({"allow_commands": ["rm -rf"]}))
        p = self.run_xai("ask", "--to", "agy", "q", check=2)
        self.assertIn("config.json", p.stderr)
        self.run_xai("ask", "--to", "agy", "--write", "q", check=0)  # 改文件模式下放行

    def test_review_passes_allow_cmd(self):
        repo = self.make_repo()
        self.run_xai("review", "--to", "agy,claude", "--allow-cmd", "git log", cwd=repo, check=0)
        argv = self.calls("agy")[0]["argv"]
        self.assertIn("command(git log)", argv[argv.index("--settings") + 1])
        self.assertIn("Bash(git log:*)", self.calls("claude")[0]["argv"])

    # ---------------------------------------------------------------- 花费估算、默认模型
    def test_cost_line_before_calling_and_estimate_vs_actual_in_log(self):
        p = self.run_xai("ask", "--to", "agy,claude", "--from", "codex", "x" * 300, check=0)
        rows = [json.loads(l) for l in (self.home / ".cross-ai" / "calls.jsonl").read_text().splitlines()]
        by = {r["to"]: r for r in rows}
        for t, base in (("agy", 30_000), ("claude", 50_000)):
            self.assertEqual(by[t]["est_tokens"], base + -(-by[t]["prompt_chars"] // 3))
            name = {"agy": "Antigravity", "claude": "Claude Code"}[t]
            line = f"预计花费：{name} 约 {by[t]['est_tokens']:,} tokens"
            self.assertIn(line, p.stderr)
            self.assertLess(p.stderr.index(line), p.stderr.index("· 模型"))  # 先说花费，再出结果
        self.assertEqual(by["agy"]["tokens"], 42)
        self.assertEqual(by["claude"]["tokens"], 12)
        p = self.run_xai("ask", "--to", "codex", "q", env_extra={"CROSS_AI_LANG": "en"}, check=0)
        self.assertRegex(p.stderr, r"Estimated cost: Codex ~15,\d{3} tokens")
        row = json.loads((self.home / ".cross-ai" / "calls.jsonl").read_text().splitlines()[-1])
        self.assertEqual(row["tokens"], 1234)

    def test_default_models_from_config(self):
        cfg = self.home / ".cross-ai" / "config.json"
        cfg.parent.mkdir()
        cfg.write_text(json.dumps({"default_models": {"antigravity": "agy-m", "claude": "claude-m", "codex": "codex-m"}}))
        p = self.run_xai("ask", "--to", "agy,codex", "--from", "claude", "q", check=0)
        agy, codex = self.calls("agy")[0]["argv"], self.calls("codex")[0]["argv"]
        self.assertEqual(agy[agy.index("--model") + 1], "agy-m")
        self.assertEqual(codex[codex.index("-m") + 1], "codex-m")
        self.assertIn("· 模型 agy-m", p.stderr)
        self.run_xai("ask", "--to", "claude", "--model", "override", "q", check=0)  # --model 优先
        claude = self.calls("claude")[0]["argv"]
        self.assertEqual(claude[claude.index("--model") + 1], "override")

    # transfer 的测试在 tests/test_transfer.py

    # ---------------------------------------------------------------- quota / check
    def test_quota_and_check_do_not_print_email(self):
        p = self.run_xai("check", check=0)
        self.assertNotIn("someone@example.com", p.stdout)
        p = self.run_xai("quota", check=0)
        self.assertIn("Gemini 模型 · 5 小时：剩 80%", p.stdout)
        self.assertIn("还没用过", p.stdout)


if __name__ == "__main__":
    unittest.main()
