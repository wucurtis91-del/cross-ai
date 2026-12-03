"""install.sh：在临时 HOME 里跑，检查链接、英文版 skill 的副本、config.json 里的 lang、选项顺序。
假命令行（tests/fake_bin）放在 PATH 最前面，launchctl 换成一个只记录调用的假的；不花额度，不动真实配置。

    python3 -m unittest discover -s tests -v
"""
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
INSTALL = ROOT / "install.sh"
SKILL = ROOT / "skills" / "cross-ai"
FAKE_BIN = ROOT / "tests" / "fake_bin"
CJK = re.compile(r"[　-〿㐀-䶿一-鿿豈-﫿＀-￯]")


@unittest.skipUnless(shutil.which("bash"), "needs bash")
class InstallScriptTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = h = Path(self.tmp.name)
        for d in (".claude", ".codex", ".gemini/config"):
            (h / d).mkdir(parents=True)
        guard = h / "guard"
        guard.mkdir()
        self.launchctl_log = h / "launchctl.log"
        (guard / "launchctl").write_text(f"#!/bin/sh\necho \"$@\" >> '{self.launchctl_log}'\nexit 99\n")
        (guard / "launchctl").chmod(0o755)
        env = {k: v for k, v in os.environ.items() if not re.match(r"^(CLAUDE|CODEX_|ANTIGRAVITY_|CROSS_AI_)", k)}
        env.update(HOME=str(h), PATH=os.pathsep.join([str(guard), str(FAKE_BIN), "/usr/bin", "/bin"]),
                   CODEX_HOME=str(h / ".codex"), FAKE_LOG=str(h / "fake.log"))
        self.env = env
        self.data = h / ".cross-ai"

    def tearDown(self):
        self.assertFalse(self.launchctl_log.exists(), "launchctl must never run in tests")
        self.tmp.cleanup()

    def install(self, *args, check=0):
        p = subprocess.run(["bash", str(INSTALL), *args], env=self.env, cwd=str(self.home),
                           capture_output=True, text=True, timeout=120)
        self.assertEqual(p.returncode, check, f"install.sh {args}\n{p.stdout}\n{p.stderr}")
        return p

    def links(self):
        return [self.home / d / "cross-ai" for d in (".claude/skills", ".codex/skills", ".gemini/config/skills")]

    def config(self, home=None):
        return json.loads(((home or self.data) / "config.json").read_text(encoding="utf-8"))

    def test_english_install_links_a_copy_with_the_english_skill(self):
        p = self.install("--lang", "en")
        copy = self.data / "skill-en" / "cross-ai"
        for link in self.links():
            self.assertTrue(link.is_symlink(), link)
            self.assertEqual(Path(os.readlink(link)), copy)
        self.assertEqual((copy / "SKILL.md").read_text(encoding="utf-8"), (SKILL / "SKILL.en.md").read_text(encoding="utf-8"))
        self.assertFalse((copy / "SKILL.en.md").exists())
        self.assertTrue((copy / "scripts" / "cross_ai.py").is_file())
        self.assertTrue((copy / "references" / "vendors.md").is_file())
        self.assertFalse(list(copy.rglob("__pycache__")))
        self.assertEqual(self.config()["lang"], "en")
        cmd = self.home / ".local" / "bin" / "cross-ai"
        self.assertEqual(Path(os.readlink(cmd)), SKILL / "scripts" / "cross_ai.py")  # 命令仍指向仓库里的脚本
        out = p.stdout + p.stderr
        self.assertFalse(CJK.search(out), out)
        # 再跑一次（不写 --lang）：沿用英文，副本更新
        (copy / "stale.txt").write_text("x")
        self.install()
        self.assertFalse((copy / "stale.txt").exists())
        self.assertEqual(Path(os.readlink(self.links()[0])), copy)

    def test_switch_back_to_chinese_keeps_other_config_keys(self):
        self.data.mkdir()
        (self.data / "config.json").write_text(json.dumps({"quota_warn_percent": 10}))
        self.install("--lang", "en")
        self.install("--lang", "zh")
        for link in self.links():
            self.assertEqual(Path(os.readlink(link)), SKILL)
        self.assertEqual(self.config(), {"quota_warn_percent": 10, "lang": "zh"})
        self.assertFalse((self.data / "skill-en" / "cross-ai").exists())

    def test_default_install_does_not_touch_config(self):
        self.install()
        for link in self.links():
            self.assertEqual(Path(os.readlink(link)), SKILL)
        self.assertFalse((self.data / "config.json").exists())

    def test_sync_options_in_any_order(self):
        alt = self.home / "alt"
        p = self.install("--sync", "--digest", "--lang", "en", "--home", str(alt))
        self.assertEqual(self.config()["lang"], "en")
        self.assertEqual(self.config(alt)["lang"], "en")  # 钩子读的数据目录也写上
        self.assertIn("digest", self.config(alt))
        settings = json.loads((self.home / ".claude" / "settings.json").read_text(encoding="utf-8"))
        cmds = [h["command"] for g in settings["hooks"]["UserPromptSubmit"] for h in g["hooks"]]
        self.assertTrue(any("CROSS_AI_HOME=" + str(alt) in c and "ai_sync.py" in c for c in cmds), cmds)
        out = p.stdout + p.stderr
        self.assertFalse(CJK.search(out), out)

    def test_unknown_option_without_sync_is_an_error(self):
        p = self.install("--daemon", check=1)
        self.assertIn("--daemon", p.stdout)
        self.assertFalse((self.home / ".local" / "bin" / "cross-ai").exists())
        self.install("--lang", "fr", check=1)

    def test_broken_config_is_left_alone(self):
        self.data.mkdir()
        (self.data / "config.json").write_text("{broken")
        self.install("--lang", "en")
        self.assertEqual((self.data / "config.json").read_text(), "{broken")

    def test_real_folder_is_not_replaced(self):
        real = self.home / ".claude" / "skills" / "cross-ai"
        real.mkdir(parents=True)
        (real / "mine.txt").write_text("keep")
        self.install()
        self.assertFalse(real.is_symlink())
        self.assertEqual((real / "mine.txt").read_text(), "keep")


if __name__ == "__main__":
    unittest.main()
