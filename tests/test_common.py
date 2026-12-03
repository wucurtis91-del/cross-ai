"""xai_common 和 cross_ai.py 扩展加载的测试（同进程里直接调用，不碰真实配置）。

    python3 -m unittest discover -s tests -v
"""
import argparse
import contextlib
import io
import json
import os
import sys
import tempfile
import textwrap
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
