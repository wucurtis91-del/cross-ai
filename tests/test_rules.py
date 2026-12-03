"""xai_rules（cross-ai rules）的测试：临时 HOME 里放三家的说明文件，同进程里直接跑命令。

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
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "skills" / "cross-ai" / "scripts"
sys.path.insert(0, str(SCRIPTS))
import xai_rules as xr  # noqa: E402

CLAUDE_TEXT = "# 我的 Claude 规则\n\n- 用中文回答\n"
CODEX_TEXT = "Codex notes\n"


class RulesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.env = mock.patch.dict(os.environ, {"HOME": str(self.home), "CROSS_AI_HOME": str(self.home / ".cross-ai"),
                                                "CODEX_HOME": str(self.home / ".codex")})
        self.env.start()
        os.environ.pop("CROSS_AI_LANG", None)
        self.claude = self.home / ".claude" / "CLAUDE.md"
        self.codex = self.home / ".codex" / "AGENTS.md"
        self.agy = self.home / ".gemini" / "config" / "AGENTS.md"
        self.claude.parent.mkdir(parents=True)
        self.claude.write_text(CLAUDE_TEXT, encoding="utf-8")
        self.codex.parent.mkdir(parents=True)
        self.codex.write_text(CODEX_TEXT, encoding="utf-8")
        (self.home / ".gemini").mkdir()  # 装了 Antigravity，但还没有 config/AGENTS.md
        self.master = self.home / ".cross-ai" / "rules.md"

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def cli(self, *argv):
        """跑 `rules …`，返回 (退出码, 标准输出, 标准错误)。"""
        ap = argparse.ArgumentParser(prog="cross-ai")
        sub = ap.add_subparsers(dest="cmd", required=True)
        xr.register(sub)
        out, err, code = io.StringIO(), io.StringIO(), 0
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            args = ap.parse_args(["rules", *argv])
            try:
                args.func(args)
            except SystemExit as e:
                code = e.code
        return code, out.getvalue(), err.getvalue()

    def write_master(self, text):
        self.master.parent.mkdir(parents=True, exist_ok=True)
        self.master.write_text(text, encoding="utf-8")

    def states(self):
        _, out, _ = self.cli("status", "--json")
        return {t["vendor"]: t["state"] for t in json.loads(out)["targets"]}

    def backups(self, path):
        return sorted(path.parent.glob(path.name + ".bak-cross-ai-*"))

    # ---------------------------------------------------------------- 母本 → 各家
    def test_render_only_sections(self):
        master = ("共同规则\n\n<!-- only: claude,codex -->\n给 Claude 和 Codex\n<!-- /only -->\n\n"
                  "<!-- only: antigravity -->\n只给 agy\n<!-- /only -->\n\n结尾\n")
        self.assertEqual(xr.render(master, "claude"), "共同规则\n\n给 Claude 和 Codex\n\n结尾")
        self.assertEqual(xr.render(master, "agy"), "共同规则\n\n只给 agy\n\n结尾")  # antigravity 是 agy 的别名
        self.assertEqual(xr.render("<!-- cross-ai:rules end -->\nx\r\ny\r\n", "codex"), "x\ny")  # 标记行去掉，换行统一
        self.assertEqual(xr.master_problems(master), [])

    def test_master_problems(self):
        probs = xr.master_problems("<!-- only: claude, cursor -->\na\n<!-- only: codex -->\nb\n<!-- /only -->\n<!-- /only -->\n")
        text = "\n".join(probs)
        self.assertIn("cursor", text)
        self.assertIn("还没写", text)
        self.assertIn("多了一个", text)
        self.assertIn("一直没有", "\n".join(xr.master_problems("<!-- only: codex -->\nb\n")))
        self.assertIn("40 KB", "\n".join(xr.master_problems("x" * (41 * 1024))))

    # ---------------------------------------------------------------- apply / status
    def test_apply_inserts_block_and_keeps_outside_untouched(self):
        self.write_master("共同规则\n<!-- only: codex -->\nCodex 专用\n<!-- /only -->\n")
        self.assertEqual(self.states(), {"claude": "no-block", "codex": "no-block", "agy": "no-file"})
        code, out, _ = self.cli("apply")
        self.assertEqual(code, 0, out)
        claude = self.claude.read_text(encoding="utf-8")
        self.assertTrue(claude.startswith(CLAUDE_TEXT + "\n<!-- cross-ai:rules begin (edit ~/.cross-ai/rules.md, not here) -->\n"))
        self.assertIn("共同规则", claude)
        self.assertNotIn("Codex 专用", claude)
        self.assertIn("Codex 专用", self.codex.read_text(encoding="utf-8"))
        self.assertTrue(self.codex.read_text(encoding="utf-8").startswith(CODEX_TEXT))
        self.assertTrue(self.agy.exists())  # ~/.gemini 在，就新建 config/AGENTS.md
        self.assertEqual(self.states(), {"claude": "in-sync", "codex": "in-sync", "agy": "in-sync"})
        self.assertEqual(len(self.backups(self.claude)), 1)
        self.assertEqual(self.backups(self.claude)[0].read_text(encoding="utf-8"), CLAUDE_TEXT)
        self.assertEqual(self.backups(self.agy), [])  # 新建的文件没有可备份的

        code, out, _ = self.cli("apply")  # 再跑一次：都已同步，不写也不备份
        self.assertIn("已同步，不用改", out)
        self.assertEqual(len(self.backups(self.claude)), 1)

        self.write_master("改过的规则\n")
        self.assertEqual(self.states()["claude"], "out-of-date")
        self.cli("apply", "--to", "claude")
        self.assertEqual(self.states(), {"claude": "in-sync", "codex": "out-of-date", "agy": "out-of-date"})
        claude = self.claude.read_text(encoding="utf-8")
        self.assertTrue(claude.startswith(CLAUDE_TEXT))
        self.assertIn("改过的规则", claude)
        self.assertNotIn("共同规则", claude)
        self.assertEqual(claude.count("cross-ai:rules begin"), 1)

    def test_block_in_the_middle_is_replaced_in_place(self):
        self.write_master("新内容\n")
        self.cli("apply", "--to", "claude")
        text = self.claude.read_text(encoding="utf-8") + "\n## 块后面用户自己写的\n"
        self.claude.write_text(text, encoding="utf-8")
        self.write_master("更新的内容\n")
        self.cli("apply", "--to", "claude")
        after = self.claude.read_text(encoding="utf-8")
        self.assertTrue(after.startswith(CLAUDE_TEXT))
        self.assertTrue(after.endswith("<!-- cross-ai:rules end -->\n\n## 块后面用户自己写的\n"))
        self.assertIn("更新的内容", after)

    def test_dry_run_writes_nothing(self):
        self.write_master("规则一\n")
        code, out, _ = self.cli("apply", "--dry-run")
        self.assertEqual(code, 0)
        self.assertIn("+规则一", out)
        self.assertIn("预演", out)
        self.assertEqual(self.claude.read_text(encoding="utf-8"), CLAUDE_TEXT)
        self.assertFalse(self.agy.exists())
        self.assertEqual(self.backups(self.claude), [])

    def test_hand_edited_block_needs_force(self):
        self.write_master("规则一\n")
        self.cli("apply")
        self.claude.write_text(self.claude.read_text(encoding="utf-8").replace("规则一", "规则一（我手改的）"), encoding="utf-8")
        self.assertEqual(self.states()["claude"], "hand-edited")
        self.write_master("规则二\n")
        code, out, _ = self.cli("apply")
        self.assertEqual(code, 1)
        self.assertIn("手改", out)
        self.assertIn("我手改的", self.claude.read_text(encoding="utf-8"))  # 没被覆盖
        self.assertIn("规则二", self.codex.read_text(encoding="utf-8"))  # 别家照常更新
        code, out, _ = self.cli("apply", "--force")
        self.assertEqual(code, 0)
        self.assertNotIn("我手改的", self.claude.read_text(encoding="utf-8"))
        self.assertIn("我手改的", self.backups(self.claude)[-1].read_text(encoding="utf-8"))

    def test_broken_markers_are_left_alone(self):
        self.write_master("规则\n")
        broken = CLAUDE_TEXT + "<!-- cross-ai:rules begin (edit ~/.cross-ai/rules.md, not here) -->\n半截\n"
        self.claude.write_text(broken, encoding="utf-8")
        self.assertEqual(self.states()["claude"], "broken")
        code, out, _ = self.cli("apply", "--force")
        self.assertEqual(code, 1)
        self.assertIn("标记不完整", out)
        self.assertEqual(self.claude.read_text(encoding="utf-8"), broken)

    def test_missing_vendor_dir_is_skipped(self):
        (self.home / ".gemini").rmdir()
        self.write_master("规则\n")
        _, out, _ = self.cli("apply")
        self.assertIn("没装", out)
        self.assertFalse((self.home / ".gemini").exists())
        self.assertEqual(self.states()["agy"], "not-installed")

    def test_apply_without_master_fails(self):
        code, _, err = self.cli("apply")
        self.assertEqual(code, 2)
        self.assertIn("rules init", err)
        _, out, _ = self.cli("status")
        self.assertIn("还没有", out)
        self.assertNotIn("→ cross-ai rules apply", out)  # 没有母本时提示先 init

    def test_crlf_and_symlinked_target(self):
        real = self.home / "shared" / "CLAUDE.md"
        real.parent.mkdir()
        real.write_bytes(b"line one\r\nline two\r\n")
        self.claude.unlink()
        self.claude.symlink_to(real)
        self.write_master("规则\n")
        self.cli("apply", "--to", "claude")
        self.assertTrue(self.claude.is_symlink())  # 链接还在，写到了它指向的文件
        data = real.read_bytes()
        self.assertTrue(data.startswith(b"line one\r\nline two\r\n\n<!-- cross-ai:rules begin"))
        self.assertEqual(self.states()["claude"], "in-sync")
        self.cli("remove", "--to", "claude")
        self.assertEqual(real.read_bytes(), b"line one\r\nline two\r\n")

    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0, "root 不受文件权限限制")
    def test_unwritable_target_does_not_stop_the_others(self):
        self.write_master("规则\n")
        self.claude.parent.chmod(0o500)  # 目录只读：备份和替换都写不了
        try:
            code, out, _ = self.cli("apply")
        finally:
            self.claude.parent.chmod(0o700)
        self.assertEqual(code, 1)
        self.assertIn("写不了", out)
        self.assertEqual(self.claude.read_text(encoding="utf-8"), CLAUDE_TEXT)
        self.assertIn("规则", self.codex.read_text(encoding="utf-8"))

    def test_backups_are_pruned(self):
        for i in range(xr.KEEP_BACKUPS + 3):
            xr.backup(self.claude)
        self.assertEqual(len(self.backups(self.claude)), xr.KEEP_BACKUPS)

    # ---------------------------------------------------------------- remove
    def test_remove_restores_original(self):
        self.write_master("规则\n")
        self.cli("apply")
        code, out, _ = self.cli("remove", "--dry-run")
        self.assertIn("会去掉", out)
        self.assertIn("cross-ai:rules", self.claude.read_text(encoding="utf-8"))
        code, out, _ = self.cli("remove")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.claude.read_text(encoding="utf-8"), CLAUDE_TEXT)
        self.assertEqual(self.codex.read_text(encoding="utf-8"), CODEX_TEXT)
        self.assertFalse(self.agy.exists())  # 文件里只有托管块：去掉后删掉文件
        self.assertTrue(self.backups(self.agy))  # 删之前有备份
        _, out, _ = self.cli("remove")
        self.assertIn("没有托管块", out)

    def test_remove_hand_edited_needs_force(self):
        self.write_master("规则\n")
        self.cli("apply", "--to", "codex")
        self.codex.write_text(self.codex.read_text(encoding="utf-8").replace("规则", "我的规则"), encoding="utf-8")
        code, _, _ = self.cli("remove", "--to", "codex")
        self.assertEqual(code, 1)
        self.assertIn("我的规则", self.codex.read_text(encoding="utf-8"))
        code, _, _ = self.cli("remove", "--to", "codex", "--force")
        self.assertEqual(code, 0)
        self.assertEqual(self.codex.read_text(encoding="utf-8"), CODEX_TEXT)

    # ---------------------------------------------------------------- init
    def test_init_from_vendor_wraps_for_the_other_two(self):
        self.write_master("旧规则\n")
        self.cli("apply", "--to", "claude")  # CLAUDE.md 里已经有一个托管块：init 不把它算进去
        self.master.unlink()
        code, out, _ = self.cli("init", "--from", "claude")
        self.assertEqual(code, 0, out)
        master = self.master.read_text(encoding="utf-8")
        self.assertEqual(master, "<!-- only: codex,agy -->\n" + CLAUDE_TEXT.strip("\n") + "\n<!-- /only -->\n")
        self.assertIn("only: codex,agy", out)
        self.cli("apply", "--force")
        claude = self.claude.read_text(encoding="utf-8")
        self.assertEqual(claude.count("用中文回答"), 1)  # Claude 不会读到两份
        self.assertIn("用中文回答", self.codex.read_text(encoding="utf-8"))
        self.assertIn("用中文回答", self.agy.read_text(encoding="utf-8"))

    def test_init_refuses_to_overwrite_without_force(self):
        self.write_master("我的母本\n")
        code, _, err = self.cli("init")
        self.assertEqual(code, 2)
        self.assertIn("--force", err)
        self.assertEqual(self.master.read_text(encoding="utf-8"), "我的母本\n")
        code, out, _ = self.cli("init", "--force")
        self.assertEqual(code, 0)
        self.assertIn("only: codex", self.master.read_text(encoding="utf-8"))  # 模板
        self.assertEqual(self.backups(self.master)[0].read_text(encoding="utf-8"), "我的母本\n")

    def test_init_from_path_and_errors(self):
        src = self.home / "notes.md"
        src.write_text("\n\n从文件来的规则\n", encoding="utf-8")
        code, _, _ = self.cli("init", "--from", str(src))
        self.assertEqual(code, 0)
        self.assertEqual(self.master.read_text(encoding="utf-8"), "从文件来的规则\n")
        code, _, err = self.cli("init", "--force", "--from", str(self.home / "nope.md"))
        self.assertEqual(code, 2)
        self.assertIn("找不到", err)
        code, _, err = self.cli("init", "--force", "--from", "agy")  # ~/.gemini/config/AGENTS.md 不存在
        self.assertEqual(code, 2)

    def test_english_output(self):
        os.environ["CROSS_AI_LANG"] = "en"
        self.write_master("rule\n")
        _, out, _ = self.cli("status")
        self.assertIn("no managed block", out)
        _, out, _ = self.cli("apply", "--dry-run")
        self.assertIn("Dry run", out)

    def test_unknown_target_rejected(self):
        self.write_master("rule\n")
        code, _, err = self.cli("apply", "--to", "cursor")
        self.assertEqual(code, 2)
        self.assertIn("cursor", err)


class RulesCliTest(unittest.TestCase):
    """通过 cross_ai.py 入口跑：确认 rules / mcp 两个子命令注册上了。"""

    def test_registered_in_main_cli(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE", "CODEX_", "ANTIGRAVITY_", "CROSS_AI_"))}
            env.update(HOME=tmp, CROSS_AI_HOME=str(Path(tmp) / ".cross-ai"), CODEX_HOME=str(Path(tmp) / ".codex"),
                       PATH=f"/usr/bin{os.pathsep}/bin")
            script = str(SCRIPTS / "cross_ai.py")
            p = subprocess.run([sys.executable, script, "--help"], capture_output=True, text=True, env=env, timeout=60)
            self.assertIn("rules", p.stdout)
            self.assertIn("mcp", p.stdout)
            p = subprocess.run([sys.executable, script, "rules", "status"], capture_output=True, text=True, env=env, timeout=60)
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertIn("rules init", p.stdout)


if __name__ == "__main__":
    unittest.main()
