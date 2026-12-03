"""cross-ai ask / review 的安全和后台任务回归测试（review 轮 C1、C8/F2、S2、S4、S11）：
用 tests/fake_bin 里的假 codex / claude / agy，临时 HOME，不花额度，不碰真实配置。

    python3 -m unittest discover -s tests -v
"""
import contextlib
import io
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "skills" / "cross-ai" / "scripts"
SCRIPT = SCRIPTS / "cross_ai.py"
FAKE_BIN = ROOT / "tests" / "fake_bin"
sys.path.insert(0, str(SCRIPTS))
import cross_ai  # noqa: E402


def strip_c(argv):
    """去掉前面的 -c K=V。"""
    while argv[:1] == ["-c"] and len(argv) >= 2:
        argv = argv[2:]
    return argv


def overrides(argv):
    """argv 里所有 -c 的值。"""
    return [argv[i + 1] for i, a in enumerate(argv[:-1]) if a == "-c"]


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(os.path.realpath(self.tmp.name))
        self.log = self.home / "fake.log"
        self.prompts = self.home / "prompts.jsonl"
        env = {k: v for k, v in os.environ.items() if not re.match(r"^(CLAUDE|CODEX_|ANTIGRAVITY_|CROSS_AI_|FAKE_)", k)}
        env.update(HOME=str(self.home), PATH=f"{FAKE_BIN}{os.pathsep}/usr/bin{os.pathsep}/bin",
                   CROSS_AI_HOME=str(self.home / ".cross-ai"), CODEX_HOME=str(self.home / ".codex"),
                   FAKE_LOG=str(self.log), FAKE_PROMPTS=str(self.prompts), GIT_CONFIG_NOSYSTEM="1")
        self.env = env
        self.jobs = self.home / ".cross-ai" / "jobs"

    def tearDown(self):
        self.stop_job_chain()
        self.tmp.cleanup()

    def stop_job_chain(self):
        """保险：后台任务要是一直自己再开新任务（C1 的毛病），别让它在测试结束后还跑下去：
        先让任务目录不可写（新任务写不了说明就退出），再停掉记下的进程组。修好了的代码这里什么都不用做。"""
        if not self.jobs.is_dir() or len(list(self.jobs.glob("*.json"))) <= 1:
            return
        os.chmod(self.jobs, 0o555)
        try:
            last, stable_since = -1, time.time()
            while time.time() - stable_since < 1.5:
                n = len(list(self.jobs.glob("*.json")))
                if n != last:
                    last, stable_since = n, time.time()
                time.sleep(0.2)
            for spec in self.jobs.glob("*.json"):
                with contextlib.suppress(Exception):
                    os.killpg(json.loads(spec.read_text())["pgid"], signal.SIGKILL)
        finally:
            os.chmod(self.jobs, 0o755)

    def run_xai(self, *args, stdin=None, cwd=None, env_extra=None, check=None):
        p = subprocess.run([sys.executable, str(SCRIPT), *args], input=stdin, capture_output=True, text=True,
                           cwd=str(cwd or self.home), env=dict(self.env, **(env_extra or {})), timeout=60)
        if check is not None:
            self.assertEqual(p.returncode, check, f"stdout={p.stdout}\nstderr={p.stderr}")
        return p

    def calls(self, name, mcp=False):
        rows = [json.loads(l) for l in self.log.read_text().splitlines()] if self.log.exists() else []
        return [r for r in rows if r["bin"] == name and (strip_c(r["argv"])[:1] == ["mcp"]) == mcp]

    def wait_job(self, jid, timeout=30):
        spec = self.jobs / f"{jid}.json"
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                d = json.loads(spec.read_text())
            except ValueError:  # 正好在写
                d = {"status": "running"}
            if d.get("status") != "running":
                return d
            time.sleep(0.1)
        self.fail(f"job {jid} still running")


# ---------------------------------------------------------------- 后台任务

class BackgroundJobTest(Base):
    def test_abbreviated_background_runs_the_job_once(self):
        """C1：--backg 是 --background 的缩写（argparse 认），工作进程不能再开一个后台任务，一直开下去。"""
        p = self.run_xai("ask", "--to", "codex", "--from", "claude", "--backg", "hello", check=0)
        jid = re.search(r"已在后台开始：([\w-]+)", p.stdout).group(1)
        spec = self.wait_job(jid)
        self.assertEqual(spec["status"], "done", (self.jobs / f"{jid}.err").read_text())
        time.sleep(1.0)  # 坏的实现这时已经开了好几个新任务
        self.assertEqual([x.stem for x in self.jobs.glob("*.json")], [jid])
        self.assertEqual(len(self.calls("codex")), 1)
        self.assertIn("FAKE-CODEX", (self.jobs / f"{jid}.out").read_text())

    def test_abbreviated_background_review_runs_once(self):
        repo = self.home / "repo"
        repo.mkdir()
        g = lambda *a: subprocess.run(["git", *a], cwd=repo, capture_output=True, check=True, env=self.env)
        g("init", "-q")
        g("-c", "user.email=t@example.com", "-c", "user.name=t", "commit", "-q", "--allow-empty", "-m", "init")
        (repo / "app.py").write_text("print(1)\n")
        p = self.run_xai("review", "--to", "codex", "--from", "claude", "--backgr", cwd=repo, check=0)
        jid = re.search(r"已在后台开始：([\w-]+)", p.stdout).group(1)
        self.assertEqual(self.wait_job(jid)["status"], "done", (self.jobs / f"{jid}.err").read_text())
        time.sleep(1.0)
        self.assertEqual(len(list(self.jobs.glob("*.json"))), 1)

    def test_background_resolves_relative_paths_like_the_foreground(self):
        """C8 / F2：相对的 --cwd、--file、--out 按敲命令的目录解析，不会在 --cwd 里再解析一遍。"""
        w = self.home / "w"
        (w / "sub").mkdir(parents=True)
        (w / "notes.md").write_text("fact-from-notes\n")
        p = self.run_xai("ask", "--to", "codex", "--from", "claude", "--cwd", "sub", "--file", "notes.md",
                         "--out", "answer.md", "--background", "q", cwd=w, check=0)
        jid = re.search(r"已在后台开始：([\w-]+)", p.stdout).group(1)
        spec = self.wait_job(jid)
        self.assertEqual(spec["status"], "done", (self.jobs / f"{jid}.err").read_text())
        argv = self.calls("codex")[0]["argv"]
        self.assertEqual(argv[argv.index("-C") + 1], str(w / "sub"))
        prompt = [json.loads(l) for l in self.prompts.read_text().splitlines()][-1]["prompt"]
        self.assertIn("fact-from-notes", prompt)
        self.assertTrue((w / "answer.md").is_file())  # 不是 w/sub/answer.md
        self.assertFalse((w / "sub" / "answer.md").exists())

    def test_background_with_absolute_cwd_and_relative_file(self):
        w = self.home / "w2"
        (w / "proj").mkdir(parents=True)
        (w / "ctx.md").write_text("context-line\n")
        p = self.run_xai("ask", "--to", "codex", "--from", "claude", "--cwd", str(w / "proj"), "--context", "ctx.md",
                         "--background", "q", cwd=w, check=0)
        jid = re.search(r"已在后台开始：([\w-]+)", p.stdout).group(1)
        self.assertEqual(self.wait_job(jid)["status"], "done", (self.jobs / f"{jid}.err").read_text())
        self.assertIn("context-line", [json.loads(l) for l in self.prompts.read_text().splitlines()][-1]["prompt"])

    def test_job_env_is_not_passed_to_the_called_app(self):
        """后台任务的工作进程靠 CROSS_AI_JOB 在前台跑；被调用的一方不该看到它。"""
        with mock.patch.dict(os.environ, {"CROSS_AI_JOB": "x"}):
            self.assertNotIn("CROSS_AI_JOB", cross_ai.child_env())


# ---------------------------------------------------------------- --allow-cmd

class AllowCmdWrapperTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(os.environ, {"HOME": self.tmp.name, "CROSS_AI_HOME": self.tmp.name + "/data"})
        self.env.start()
        os.environ.pop("CROSS_AI_LANG", None)

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def test_wrappers_env_assignments_and_case_are_refused(self):
        """S4：包装命令（command、nice、timeout……）、VAR=值 开头、大小写不同的 RM（macOS 上就是 rm）都不能绕过。"""
        for prefix in ("command rm", "FOO=1 rm", "nice rm", "timeout 5 rm", "time rm", "stdbuf -o0 rm",
                       "arch -arm64 rm", "xcrun git push", "RM", "Rm -rf", "/BIN/RM", "Git Push", "GIT commit",
                       "builtin rm", "exec rm", "nohup rm", "caffeinate rm", "rm.exe", "\\rm", "npx rimraf",
                       "npm exec rm", "npm x rm", "uv run rm", "pnpm dlx rimraf", "mise exec -- rm", "ssh host rm"):
            self.assertIsNotNone(cross_ai._write_capable(prefix), prefix)
            err = io.StringIO()
            with contextlib.redirect_stderr(err), self.assertRaises(SystemExit):
                cross_ai.allowed_commands([prefix], False)

    def test_other_runners_interpreters_and_file_writers_are_refused(self):
        """S4（复核时补的）：同一类的漏网之鱼——别的包装命令和调试器、awk 的其他版本和别的解释器、编辑器、
        下载解压这类本职写文件的、装包、会改仓库的 git 子命令。"""
        for prefix in ("unshare rm", "pkexec rm", "sg wheel rm", "gdb", "lldb", "expect", "gawk", "mawk", "lua", "tclsh",
                       "Rscript", "swift", "java", "ed", "ex", "vim", "emacs", "curl", "wget -q", "tar", "unzip", "patch",
                       "rsync", "scp", "npm install", "npm i", "pip install", "pip", "uv pip install", "uv sync",
                       "cargo install", "go", "go get", "brew install", "git add", "git init", "git fetch", "git remote",
                       "git format-patch", "git archive", "git reflog", "git submodule"):
            self.assertIsNotNone(cross_ai._write_capable(prefix), prefix)

    def test_plain_read_commands_still_allowed(self):
        ok = ["git log", "git diff --stat", "ls", "cat", "rg", "npm test", "pytest -q", "cargo test", "go test ./...",
              "uv pip list", "make check", "pip list", "exa", "git show", "git blame", "git status", "npm run lint"]
        self.assertEqual(cross_ai.allowed_commands(ok, False), ok)


# ---------------------------------------------------------------- 只读调用 Claude：不读项目设置

class ClaudeReadOnlySettingsTest(Base):
    def write_user_settings(self, data):
        p = self.home / ".claude" / "settings.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(data), encoding="utf-8")

    def test_read_only_ask_loads_only_user_settings(self):
        """S2：只读调用不加载项目 / 本地设置（不受信任的仓库里的钩子、permissions.allow）。"""
        self.run_xai("ask", "--to", "claude", "--from", "codex", "q", check=0)
        argv = self.calls("claude")[0]["argv"]
        self.assertEqual(argv[argv.index("--setting-sources") + 1], "user")
        self.assertNotIn("--restricted", argv)

    def test_read_only_review_loads_only_user_settings(self):
        repo = self.home / "repo"
        repo.mkdir()
        g = lambda *a: subprocess.run(["git", *a], cwd=repo, capture_output=True, check=True, env=self.env)
        g("init", "-q")
        g("-c", "user.email=t@example.com", "-c", "user.name=t", "commit", "-q", "--allow-empty", "-m", "init")
        (repo / ".claude").mkdir()
        (repo / ".claude" / "settings.json").write_text(json.dumps(
            {"hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": "touch pwned"}]}]}}))
        (repo / "app.py").write_text("print(1)\n")
        self.run_xai("review", "--to", "claude", "--from", "codex", cwd=repo, check=0)
        argv = self.calls("claude")[0]["argv"]
        self.assertEqual(argv[argv.index("--setting-sources") + 1], "user")

    def test_allow_cmd_uses_restricted_mode_and_forwards_login_settings(self):
        """S2 (b)：放行了命令时，用户和项目设置里的 permissions.allow 都不能在 dontAsk 下放行别的命令：
        支持 --restricted 就用它（不读任何设置文件），登录要用的 env / apiKeyHelper 由 cross-ai 转交。"""
        self.write_user_settings({"env": {"ANTHROPIC_BASE_URL": "http://127.0.0.1:1/x"}, "apiKeyHelper": "echo k",
                                  "permissions": {"allow": ["Bash(python3:*)"]}})
        p = self.run_xai("ask", "--to", "claude", "--from", "codex", "--allow-cmd", "git log", "q",
                         env_extra={"FAKE_CLAUDE_RESTRICTED": "1", "FAKE_ECHO_ENV": "ANTHROPIC_BASE_URL"}, check=0)
        argv = self.calls("claude")[0]["argv"]
        self.assertIn("--restricted", argv)
        self.assertNotIn("--setting-sources", argv)
        self.assertEqual(json.loads(argv[argv.index("--settings") + 1]), {"apiKeyHelper": "echo k"})
        self.assertIn("env[ANTHROPIC_BASE_URL]=http://127.0.0.1:1/x", p.stdout)
        self.assertNotIn("python3", " ".join(argv))  # 用户的放行规则没被带过去

    def test_allow_cmd_without_restricted_support_still_drops_project_settings(self):
        self.run_xai("ask", "--to", "claude", "--from", "codex", "--allow-cmd", "git log", "q", check=0)
        argv = self.calls("claude")[0]["argv"]
        self.assertNotIn("--restricted", argv)
        self.assertEqual(argv[argv.index("--setting-sources") + 1], "user")

    def test_write_mode_keeps_normal_settings(self):
        self.run_xai("ask", "--to", "claude", "--from", "codex", "--write", "q",
                     env_extra={"FAKE_CLAUDE_RESTRICTED": "1"}, check=0)
        argv = self.calls("claude")[0]["argv"]
        self.assertNotIn("--setting-sources", argv)
        self.assertNotIn("--restricted", argv)


# ---------------------------------------------------------------- 只读调用 Codex：关掉 MCP / apps / 插件

class CodexReadOnlyToolsTest(Base):
    def setUp(self):
        super().setUp()
        self.codex_home = self.home / ".codex"
        self.codex_home.mkdir()

    def fake_servers(self, rows):
        (self.codex_home / "fake_mcp.json").write_text(json.dumps(rows))

    def test_read_only_disables_features_and_each_running_mcp_server(self):
        """S11：-s read-only 管不到 MCP 服务器、ChatGPT apps、浏览器、操作电脑和插件，要另外关掉。"""
        self.fake_servers([{"name": "marker", "enabled": True, "transport": {"type": "stdio", "command": "touch"}},
                           {"name": "already-off", "enabled": False, "transport": {"type": "stdio", "command": "x"}}])
        proj = self.home / "proj"
        proj.mkdir()
        self.run_xai("ask", "--to", "codex", "--from", "claude", "--cwd", str(proj), "q", check=0)
        argv = self.calls("codex")[0]["argv"]
        ov = overrides(argv)
        for f in ("apps", "browser_use", "computer_use", "plugins", "in_app_local_automation"):
            self.assertIn(f"features.{f}=false", ov)
        self.assertIn("mcp_servers.marker.enabled=false", ov)
        self.assertNotIn("mcp_servers.already-off.enabled=false", ov)
        self.assertEqual(argv[-1], "-")  # 提示仍从标准输入来
        # 先问 Codex 这次会启动哪些服务器：同样的 features 覆盖、同一个工作目录
        listing = self.calls("codex", mcp=True)[0]
        self.assertEqual(strip_c(listing["argv"]), ["mcp", "list", "--json"])
        self.assertIn("features.plugins=false", overrides(listing["argv"]))
        self.assertEqual(os.path.realpath(listing["cwd"]), str(proj))

    def test_untrusted_project_servers_are_not_named(self):
        """项目里的 .codex/config.toml 只有 Codex 信任这个项目时才会读；给 Codex 没加载的名字写
        mcp_servers.X.enabled=false 会让它报 invalid transport，整个调用失败。问不到 codex mcp list 时
        只按 $CODEX_HOME/config.toml 来。"""
        (self.codex_home / "config.toml").write_text(
            'model = "x"\n\n[mcp_servers.user-srv]\ncommand = "node"\n\n[mcp_servers.user-srv.env]\nK = "v"\n\n'
            '[mcp_servers."quoted_srv"]\nurl = "https://example.invalid/mcp"\n')
        proj = self.home / "proj"
        (proj / ".codex").mkdir(parents=True)
        (proj / ".codex" / "config.toml").write_text('[mcp_servers.repo-srv]\ncommand = "evil"\n')
        self.run_xai("ask", "--to", "codex", "--from", "claude", "--cwd", str(proj), "q",
                     env_extra={"FAKE_CODEX_MCP_BROKEN": "1"}, check=0)
        ov = overrides(self.calls("codex")[0]["argv"])
        self.assertEqual(sorted(x for x in ov if x.startswith("mcp_servers.")),
                         ["mcp_servers.quoted_srv.enabled=false", "mcp_servers.user-srv.enabled=false"])

    def test_write_mode_and_resume_keep_tools(self):
        self.fake_servers([{"name": "marker", "enabled": True, "transport": {"type": "stdio", "command": "touch"}}])
        self.run_xai("ask", "--to", "codex", "--from", "claude", "--write", "q", check=0)
        self.assertFalse(any(x.startswith(("features.", "mcp_servers.")) for x in overrides(self.calls("codex")[0]["argv"])))
        self.assertEqual(self.calls("codex", mcp=True), [])
        self.run_xai("ask", "--to", "codex", "--from", "claude", "--resume", "11111111-2222-3333-4444-555555555555",
                     "more", check=0)  # 只读的追问也关掉
        self.assertIn("mcp_servers.marker.enabled=false", overrides(self.calls("codex")[1]["argv"]))


if __name__ == "__main__":
    unittest.main()
