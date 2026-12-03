"""xai_common 和 cross_ai.py 扩展加载的测试（同进程里直接调用，不碰真实配置）。

    python3 -m unittest discover -s tests -v
"""
import argparse
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parent.parent / "skills" / "cross-ai" / "scripts"
sys.path.insert(0, str(SCRIPTS))
import xai_common as xc  # noqa: E402


class CommonTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.env = mock.patch.dict(os.environ, {"HOME": str(self.dir), "CROSS_AI_HOME": str(self.dir / "data")})
        self.env.start()
        os.environ.pop("CROSS_AI_LANG", None)

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def test_paths_follow_env_at_call_time(self):
        self.assertEqual(xc.data_dir(), self.dir / "data")
        self.assertEqual(xc.config_path(), self.dir / "data" / "config.json")
        with mock.patch.dict(os.environ, {"CODEX_HOME": str(self.dir / "cx")}):
            self.assertEqual(xc.codex_home(), self.dir / "cx")
        os.environ.pop("CODEX_HOME", None)
        self.assertEqual(xc.codex_home(), self.dir / ".codex")

    def test_language_from_env_then_config(self):
        self.assertEqual(xc.T("中文", "English"), "中文")
        xc.write_json(xc.config_path(), {"lang": "en"})
        self.assertEqual(xc.load_config(), {"lang": "en"})
        self.assertEqual(xc.T("中文", "English"), "English")
        os.environ["CROSS_AI_LANG"] = "zh"
        self.assertEqual(xc.T("中文", "English"), "中文")
        xc.config_path().write_text("[1, 2]")
        os.environ.pop("CROSS_AI_LANG")
        self.assertEqual(xc.load_config(), {})  # 不是对象也当空配置

    def test_json_io(self):
        p = self.dir / "a" / "b.json"
        self.assertEqual(xc.read_json(p), {})
        self.assertEqual(xc.read_json(p, []), [])
        xc.write_json(p, {"中": 1})
        self.assertEqual(xc.read_json(p), {"中": 1})
        self.assertIn("中", p.read_text(encoding="utf-8"))
        self.assertEqual([x.name for x in p.parent.iterdir()], ["b.json"])  # 没留临时文件
        p.write_text("{broken")
        self.assertEqual(xc.read_json(p, {"d": 1}), {"d": 1})

    def test_redact_and_scrub(self):
        text = "a sk-ant-" + "x" * 20 + " b ghp_" + "y" * 36 + " c AKIA" + "Z" * 16
        new, n = xc.scrub(text)
        self.assertEqual(n, 3)
        self.assertEqual(new, "a [已隐去] b [已隐去] c [已隐去]")
        self.assertEqual(xc.redact(text), new)
        self.assertEqual(xc.redact(None), "")
        self.assertEqual(xc.redact("-----BEGIN RSA PRIVATE KEY-----\nabc\n-----END RSA PRIVATE KEY-----"), "[已隐去]")
        # AWS secret access key（没有前缀，只认「键名 = 值」的写法）：环境变量、~/.aws/credentials、aws sts 的 JSON
        aws = "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"
        for line in (f"AWS_SECRET_ACCESS_KEY={aws}", f"aws_secret_access_key = {aws}", f'"SecretAccessKey": "{aws}"',
                     f"export AWS_SECRET_ACCESS_KEY='{aws}'"):
            self.assertNotIn(aws, xc.redact(line), line)
        self.assertEqual(xc.redact("set the secret access key in ~/.aws"), "set the secret access key in ~/.aws")

    def test_en_marks(self):
        """英文模式下把解析时写进正文的中文标记换成英文；别的字不动。"""
        self.assertEqual(xc.en_marks("key [已隐去] [粘贴内容]\nsee [附件：a.png、b.pdf]\n[自动化定时触发：daily]"),
                         "key [REDACTED] [pasted]\nsee [attachments: a.png, b.pdf]\n[scheduled run: daily]")
        self.assertEqual(xc.en_marks("plain 中文 text"), "plain 中文 text")
        self.assertEqual(xc.en_marks(""), "")
        self.assertIsNone(xc.en_marks(None))

    def _check_lock(self):
        lock = self.dir / "locks" / "lock"
        with xc.locked(lock, wait=0) as ok1:
            self.assertTrue(ok1)
            with xc.locked(lock, wait=0.1) as ok2:
                self.assertFalse(ok2)
        with xc.locked(lock, wait=0) as ok3:
            self.assertTrue(ok3)

    def test_lock_with_fcntl(self):
        if xc.fcntl is None:
            self.skipTest("没有 fcntl")
        self._check_lock()

    def test_lock_without_fcntl(self):
        with mock.patch.object(xc, "fcntl", None):
            self._check_lock()
            stale = self.dir / "locks" / "lock.lck"
            stale.write_text("")
            old = stale.stat().st_mtime - xc.STALE_LOCK_SECONDS - 5
            os.utime(stale, (old, old))
            with xc.locked(self.dir / "locks" / "lock", wait=0) as ok:
                self.assertTrue(ok)  # 崩溃留下的旧锁文件不会永远卡住

    def test_lock_without_fcntl_follows_the_owner_process(self):
        """H9：没有 fcntl 时按锁文件里记的进程号判断：拿锁的进程还在，锁再旧也不抢（长时间的同步不会去刷新它）；
        进程已经不在了（被钩子超时杀掉），马上接手，不用等 STALE_LOCK_SECONDS。"""
        lock = self.dir / "locks" / "lock"
        lck = lock.with_name("lock.lck")
        lck.parent.mkdir(parents=True, exist_ok=True)
        with mock.patch.object(xc, "fcntl", None):
            child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
            try:
                lck.write_text(str(child.pid))
                old = time.time() - xc.STALE_LOCK_SECONDS - 60
                os.utime(lck, (old, old))
                with xc.locked(lock, wait=0.2) as ok:
                    self.assertFalse(ok)
                self.assertEqual(lck.read_text(), str(child.pid))
            finally:
                child.kill()
                child.wait()
            os.utime(lck, None)  # 刚写的锁文件，但进程已经不在了
            with xc.locked(lock, wait=0) as ok:
                self.assertTrue(ok)
                self.assertEqual(lck.read_text(), str(os.getpid()))
            self.assertFalse(lck.exists())

    def test_config_value_helpers(self):
        """F4：配置里的值写错类型时用默认值；0 是合法值；一个字符串也当成列表。"""
        cfg = {"a": "three", "b": 2.5e400, "c": 0, "d": "7", "e": 99, "f": True, "g": [1], "s": "Daily", "l": ["x", 3, "", "y"]}
        self.assertEqual([xc.cfg_int(cfg, k, 3, 0, 20) for k in "abcdefg"] + [xc.cfg_int(cfg, "missing", 3)], [3, 3, 0, 7, 20, 3, 3, 3])
        self.assertEqual((xc.cfg_strings(cfg, "s"), xc.cfg_strings(cfg, "l"), xc.cfg_strings(cfg, "c"), xc.cfg_strings(None, "s")),
                         (["Daily"], ["x", "y"], [], []))
        for bad in (1, ["en"], {"x": 1}):
            xc.write_json(xc.config_path(), {"lang": bad})
            self.assertEqual(xc.lang(), "zh")

    def test_child_env_and_log(self):
        with mock.patch.dict(os.environ, {"CLAUDE_CODE_ENTRYPOINT": "x", "CLAUDE_CODE_SESSION_ID": "s", "ANTHROPIC_BASE_URL": "u",
                                          "CROSS_AI_DEPTH": "0", "PATH": "/usr/bin"}):
            env = xc.child_env()
            self.assertEqual(xc.detect_host(), "claude")
        self.assertNotIn("CLAUDE_CODE_SESSION_ID", env)
        self.assertNotIn("ANTHROPIC_BASE_URL", env)
        self.assertEqual(env["CROSS_AI_DEPTH"], "1")
        self.assertTrue(env["PATH"].startswith(str(self.dir / ".local/bin")))
        xc.log_event({"kind": "t"})
        self.assertEqual(json.loads((self.dir / "data" / "calls.jsonl").read_text()), {"kind": "t"})


class RelayHelpersTest(unittest.TestCase):
    """xai_common 里给 ask / review / transfer 用的：shell_path、花费估算、默认模型、后台进程（含 Windows 分支）。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.env = mock.patch.dict(os.environ, {"HOME": str(self.dir), "CROSS_AI_HOME": str(self.dir / "data")})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def test_shell_path_never_puts_tilde_inside_quotes(self):
        h = str(self.dir)
        self.assertEqual(xc.shell_path(f"{h}/proj/sub"), "~/proj/sub")
        self.assertEqual(xc.shell_path(h), "~")
        self.assertEqual(xc.shell_path(f"{h}/agy proj"), '"$HOME/agy proj"')
        self.assertEqual(xc.shell_path(f"{h}/a$b"), xc.shlex.quote(f"{h}/a$b"))  # $ 在双引号里会展开：整个单引号
        self.assertEqual(xc.shell_path(f"{h}/it's"), '"$HOME/it\'s"')
        self.assertEqual(xc.shell_path("/opt/x y"), "'/opt/x y'")
        self.assertEqual(xc.shell_path(f"{h}x/proj"), f"{h}x/proj")  # 只是开头一样，不是家目录下
        for p in (f"{h}/agy proj", f"{h}/it's", f"{h}/a$b", f"{h}/proj"):
            self.assertNotRegex(xc.shell_path(p), r"['\"]~")

    @unittest.skipIf(os.name == "nt", "要 POSIX sh")
    def test_shell_path_hints_really_cd_there(self):
        import subprocess
        for name in ("proj", "agy proj", "it's here", "a$b", "x!y"):
            d = self.dir / name
            d.mkdir()
            out = subprocess.run(["/bin/sh", "-c", f"cd {xc.shell_path(d)} && pwd -P"], capture_output=True, text=True,
                                 env={"HOME": str(self.dir), "PATH": "/usr/bin:/bin"}).stdout.strip()
            self.assertEqual(out, os.path.realpath(d), name)

    def test_estimate_and_default_models(self):
        self.assertEqual(xc.estimate_cost("agy", 3000), 31_000)
        self.assertEqual(xc.estimate_cost("claude", 1), 50_001)
        self.assertEqual(xc.estimate_cost("codex", 0), 15_000)
        self.assertIsNone(xc.default_model("agy"))
        xc.write_json(xc.config_path(), {"default_models": {"Gemini": "g-1", "claude": " c-1 ", "codex": 3}})
        self.assertEqual(xc.default_model("agy"), "g-1")
        self.assertEqual(xc.default_model("claude"), "c-1")
        self.assertIsNone(xc.default_model("codex"))  # 不是字符串：不算
        xc.write_json(xc.config_path(), {"default_models": ["x"]})
        self.assertIsNone(xc.default_model("agy"))
        self.assertEqual([xc.as_int(v) for v in ("1,234", 42, "", None, "x")], [1234, 42, None, None, None])

    def test_posix_process_helpers(self):
        if os.name == "nt":
            self.skipTest("POSIX")
        self.assertEqual(xc.detached_popen_kwargs(), {"start_new_session": True})
        self.assertEqual(xc.process_group(), os.getpgid(0))
        self.assertTrue(xc.pid_alive(os.getpid()))
        self.assertFalse(xc.pid_alive(None))
        self.assertFalse(xc.pid_alive(0))
        with mock.patch.object(xc.os, "killpg") as killpg, mock.patch.object(xc.os, "kill") as kill:
            xc.kill_tree(123, 456)
            killpg.assert_called_once_with(456, xc.signal.SIGTERM)
            xc.kill_tree(123, os.getpgid(0))  # 自己所在的组：只停那个进程
            kill.assert_called_once_with(123, xc.signal.SIGTERM)

    def test_windows_process_helpers_never_use_posix_calls(self):
        def boom(*a, **k):
            raise AssertionError("Windows 上不该调用 POSIX 的进程函数")
        ran = []

        def fake_run(cmd, stdin_text, env, cwd, timeout):
            ran.append(cmd)
            return mock.Mock(returncode=0, stdout="SUCCESS", stderr="")
        with mock.patch.object(xc, "IS_WINDOWS", True), mock.patch.object(xc.os, "kill", boom), \
                mock.patch.object(xc.os, "killpg", boom, create=True), mock.patch.object(xc.os, "getpgid", boom, create=True), \
                mock.patch.object(xc, "run", fake_run):
            kw = xc.detached_popen_kwargs()
            self.assertNotIn("start_new_session", kw)
            self.assertTrue(kw["creationflags"] & xc.CREATE_NEW_PROCESS_GROUP)
            self.assertIsNone(xc.process_group())
            self.assertFalse(xc.pid_alive(12345))  # 这里没有 ctypes.windll：当它不在，不崩
            xc.kill_tree(4321, None)
            self.assertEqual(ran, [["taskkill", "/T", "/F", "/PID", "4321"]])
        with mock.patch.object(xc, "IS_WINDOWS", True), \
                mock.patch.object(xc, "run", lambda *a: mock.Mock(returncode=128, stdout="", stderr="not found")):
            with self.assertRaises(OSError):
                xc.kill_tree(1)


class ExtensionLoadingTest(unittest.TestCase):
    """cross_ai.load_extensions：模块在就加载、同名命令被替换、坏模块不拖累别的命令。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = Path(self.tmp.name)
        (d / "xai_test_ext_ok.py").write_text(textwrap.dedent("""
            def register(sub):
                q = sub.add_parser("quota", help="replaced quota")
                q.add_argument("--json", action="store_true")
                q.set_defaults(func=lambda a: print("EXT-QUOTA", a.json))
                sub.add_parser("hello", help="new command").set_defaults(func=lambda a: print("EXT-HELLO"))
        """))
        (d / "xai_test_ext_broken.py").write_text("raise RuntimeError('boom')\n")
        (d / "xai_test_ext_badreg.py").write_text("def register(sub):\n    raise ValueError('bad')\n")
        sys.path.insert(0, str(d))
        import cross_ai
        self.cross_ai = cross_ai

    def tearDown(self):
        sys.path.remove(self.tmp.name)
        for m in ("xai_test_ext_ok", "xai_test_ext_broken", "xai_test_ext_badreg"):
            sys.modules.pop(m, None)
        self.tmp.cleanup()

    def parser(self):
        ap = argparse.ArgumentParser(prog="t")
        sub = ap.add_subparsers(dest="cmd", required=True)
        sub.add_parser("quota", aliases=["q"], help="builtin").set_defaults(func=lambda a: print("BUILTIN"))
        sub.add_parser("check").set_defaults(func=lambda a: print("CHECK"))
        return ap, sub

    def run_cmd(self, ap, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            args = ap.parse_args(list(argv))
            args.func(args)
        return out.getvalue()

    def test_extension_replaces_and_adds(self):
        ap, sub = self.parser()
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            loaded = self.cross_ai.load_extensions(sub, ("xai_test_ext_missing", "xai_test_ext_broken",
                                                         "xai_test_ext_badreg", "xai_test_ext_ok"))
        self.assertEqual(loaded, ["xai_test_ext_ok"])
        self.assertIn("xai_test_ext_broken", err.getvalue())
        self.assertIn("xai_test_ext_badreg", err.getvalue())
        self.assertNotIn("xai_test_ext_missing", err.getvalue())  # 没有这个模块：安静跳过
        self.assertEqual(self.run_cmd(ap, "quota", "--json").strip(), "EXT-QUOTA True")
        self.assertEqual(self.run_cmd(ap, "hello").strip(), "EXT-HELLO")
        self.assertEqual(self.run_cmd(ap, "check").strip(), "CHECK")
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            ap.parse_args(["q"])  # 旧命令的别名跟着一起去掉
        help_text = ap.format_help()
        self.assertNotIn("builtin", help_text)  # 旧的 quota 不再出现在帮助里
        self.assertEqual(help_text.count("replaced quota"), 1)
        self.assertIn("{check,quota,hello}", help_text)
        self.assertEqual(sub.add_parser.__name__, "add_parser")  # 用完还原

    def test_main_loads_configured_extensions(self):
        out = io.StringIO()
        with mock.patch.object(self.cross_ai, "EXTENSIONS", ("xai_test_ext_ok",)), \
                mock.patch.object(sys, "argv", ["cross-ai", "hello"]), contextlib.redirect_stdout(out):
            self.cross_ai.main()
        self.assertEqual(out.getvalue().strip(), "EXT-HELLO")


if __name__ == "__main__":
    unittest.main()
