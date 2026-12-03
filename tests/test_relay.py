"""cross_ai.py 同进程里的测试：--allow-cmd 的放行 / 拒绝规则，后台任务在 Windows 分支上不碰 POSIX 的进程函数。
不调任何命令行，不碰真实配置。

    python3 -m unittest discover -s tests -v
"""
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parent.parent / "skills" / "cross-ai" / "scripts"
sys.path.insert(0, str(SCRIPTS))
import cross_ai  # noqa: E402
import xai_common as xc  # noqa: E402


class AllowCmdTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.env = mock.patch.dict(os.environ, {"HOME": str(self.dir), "CROSS_AI_HOME": str(self.dir / "data")})
        self.env.start()
        os.environ.pop("CROSS_AI_LANG", None)

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def refused(self, prefix, write=False):
        err = io.StringIO()
        with contextlib.redirect_stderr(err), self.assertRaises(SystemExit) as cm:
            cross_ai.allowed_commands([prefix], write)
        self.assertEqual(cm.exception.code, 2)
        return err.getvalue()

    def test_read_only_refuses_write_capable_prefixes(self):
        for prefix in ("rm", "rm -rf build", "/bin/rm", "rmdir", "mv", "cp -r", "sed", "sed -i", "sed -n",
                       "find", "find . -name x", "tee", "dd", "chmod", "xargs", "sudo", "env",
                       "git", "git push", "git push origin main", "git commit -m x", "git reset --hard", "git checkout",
                       "git clean -fd", "git restore", "git stash", "git branch -D x", "git -C repo log", "git --no-pager",
                       "/usr/bin/git push", "python3", "python3 -c", "bash", "bash -lc", "sh -c", "node",
                       "ls > out.txt", "cat a >> b", "ls; rm x", "ls && rm x", "ls | tee x", "echo `rm x`", "echo $(rm x)",
                       "'rm' x", "'unbalanced"):
            self.assertIn("不能放行", self.refused(prefix), prefix)  # $( 带括号：任何模式都拒绝

    def test_read_only_allows_plain_read_commands(self):
        ok = ["git log", "git diff --stat", "git show", "git status", "ls", "cat", "rg", "grep -n", "head", "wc -l",
              "npm test", "pytest -q", "cargo test", "go test ./..."]
        self.assertEqual(cross_ai.allowed_commands(ok, False), ok)

    def test_write_mode_allows_anything_that_keeps_the_rule_intact(self):
        self.assertEqual(cross_ai.allowed_commands(["rm", "git push", "make > log"], True), ["rm", "git push", "make > log"])
        for prefix in ("*", "a (b)", "x)", "ls\nrm -rf /", "   "):
            self.refused(prefix, write=True)

    def test_whitespace_is_normalised_and_duplicates_dropped(self):
        self.assertEqual(cross_ai.allowed_commands(["  git   log ", "git log", "ls\t-la"], False), ["git log", "ls -la"])

    def test_config_allow_commands(self):
        xc.write_json(xc.config_path(), {"allow_commands": "git log"})  # 一个字符串也认
        self.assertEqual(cross_ai.allowed_commands(["ls"], False), ["git log", "ls"])
        xc.write_json(xc.config_path(), {"allow_commands": ["git log", 3, None, "ls"]})  # 不是字符串的跳过
        self.assertEqual(cross_ai.allowed_commands([], False), ["git log", "ls"])
        xc.write_json(xc.config_path(), {"allow_commands": ["git push"]})
        err = io.StringIO()
        with contextlib.redirect_stderr(err), self.assertRaises(SystemExit):
            cross_ai.allowed_commands([], False)
        self.assertIn("config.json", err.getvalue())

    def test_english_messages(self):
        with mock.patch.dict(os.environ, {"CROSS_AI_LANG": "en"}):
            msg = self.refused("git push")
        self.assertIn("Cannot allow", msg)
        self.assertIn("matches the start of the command only", msg)


class WindowsJobsTest(unittest.TestCase):
    """模拟 Windows：后台任务用新进程组启动、按 pid 判断死活、用 taskkill 取消；不调用 os.setsid / killpg / getpgid / kill。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.jobs = Path(self.tmp.name) / "jobs"

        def boom(*a, **k):
            raise AssertionError("Windows 上不该调用 POSIX 的进程函数")
        self.patches = [mock.patch.object(xc, "IS_WINDOWS", True), mock.patch.object(cross_ai, "JOBS", self.jobs),
                        mock.patch.object(xc.os, "kill", boom), mock.patch.object(xc.os, "killpg", boom, create=True),
                        mock.patch.object(xc.os, "getpgid", boom, create=True)]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self.tmp.cleanup()

    def test_start_job_uses_new_process_group(self):
        with mock.patch.object(cross_ai.subprocess, "Popen") as popen, \
                mock.patch.object(sys, "argv", ["cross_ai.py", "ask", "--to", "codex", "--background", "q"]), \
                contextlib.redirect_stdout(io.StringIO()):
            cross_ai.start_job("ask", ["codex"], self.tmp.name, "q")
        kw = popen.call_args.kwargs
        self.assertNotIn("start_new_session", kw)
        self.assertTrue(kw["creationflags"] & xc.CREATE_NEW_PROCESS_GROUP)
        (spec,) = [json.loads(p.read_text()) for p in self.jobs.glob("*.json")]
        self.assertNotIn("--background", spec["argv"])

    def test_worker_records_no_process_group(self):
        jid = "1203-000000-abcd"
        self.jobs.mkdir()
        (self.jobs / f"{jid}.json").write_text(json.dumps({"id": jid, "kind": "ask", "targets": ["codex"], "cwd": self.tmp.name,
                                                           "argv": ["jobs"], "stdin": None, "status": "running",
                                                           "created": xc.now_iso()}))
        with mock.patch.object(cross_ai.subprocess, "run", return_value=mock.Mock(returncode=0)):
            cross_ai._job_worker(jid)
        spec = json.loads((self.jobs / f"{jid}.json").read_text())
        self.assertEqual((spec["pid"], spec["pgid"], spec["status"]), (os.getpid(), None, "done"))

    def test_cancel_uses_taskkill(self):
        jid = "1203-000000-beef"
        self.jobs.mkdir()
        (self.jobs / f"{jid}.json").write_text(json.dumps({"id": jid, "kind": "ask", "targets": ["agy"], "cwd": self.tmp.name,
                                                           "argv": [], "status": "running", "created": xc.now_iso(),
                                                           "pid": 4242, "pgid": None}))
        ran = []
        with mock.patch.object(xc, "pid_alive", return_value=True), \
                mock.patch.object(xc, "run", lambda cmd, *a: ran.append(cmd) or mock.Mock(returncode=0, stdout="", stderr="")), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            cross_ai.cmd_cancel(mock.Mock(id=jid))
        self.assertEqual(ran, [["taskkill", "/T", "/F", "/PID", "4242"]])
        self.assertIn("已取消", out.getvalue())
        self.assertEqual(json.loads((self.jobs / f"{jid}.json").read_text())["status"], "cancelled")

    def test_status_of_running_job_does_not_kill_it(self):
        jid = "1203-000000-cafe"
        self.jobs.mkdir()
        (self.jobs / f"{jid}.json").write_text(json.dumps({"id": jid, "kind": "ask", "targets": ["agy"], "cwd": self.tmp.name,
                                                           "argv": [], "status": "running", "created": xc.now_iso(),
                                                           "pid": 4242, "pgid": None}))
        with mock.patch.object(xc, "pid_alive", return_value=True) as alive, contextlib.redirect_stdout(io.StringIO()) as out:
            cross_ai.cmd_status(mock.Mock(id=jid, wait=None))
        alive.assert_called_with(4242)
        self.assertIn("running", out.getvalue())


if __name__ == "__main__":
    unittest.main()
