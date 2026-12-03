"""安装 / 卸载的回归测试（review 轮 F1、F3、F6、F7、S3、S7 / C9、S9）：install.sh、ai_sync.py install / uninstall、
cross-ai statusline install / uninstall。全在临时 HOME 里跑，PATH 最前面放假的 launchctl 和 tests/fake_bin，
不花额度，不碰真实配置。

    python3 -m unittest discover -s tests -v
"""
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
INSTALL = ROOT / "install.sh"
SKILL = ROOT / "skills" / "cross-ai"
SCRIPT = SKILL / "scripts" / "cross_ai.py"
SYNC = ROOT / "sync" / "ai_sync.py"
FAKE_BIN = ROOT / "tests" / "fake_bin"
CJK = re.compile(r"[　-〿㐀-䶿一-鿿豈-﫿＀-￯]")


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = h = Path(os.path.realpath(self.tmp.name))
        for d in (".claude", ".codex", ".gemini/config"):
            (h / d).mkdir(parents=True)
        guard = h / "guard"
        guard.mkdir()
        self.launchctl_log = h / "launchctl.log"
        (guard / "launchctl").write_text(f"#!/bin/sh\necho \"$@\" >> '{self.launchctl_log}'\nexit 99\n")
        (guard / "launchctl").chmod(0o755)
        env = {k: v for k, v in os.environ.items() if not re.match(r"^(CLAUDE|CODEX_|ANTIGRAVITY_|CROSS_AI_|FAKE_)", k)}
        env.update(HOME=str(h), PATH=os.pathsep.join([str(guard), str(FAKE_BIN), "/usr/bin", "/bin"]),
                   CODEX_HOME=str(h / ".codex"), FAKE_LOG=str(h / "fake.log"))
        self.env = env
        self.settings = h / ".claude" / "settings.json"
        self.codex_hooks = h / ".codex" / "hooks.json"
        self.agy_hooks = h / ".gemini" / "config" / "hooks.json"

    def tearDown(self):
        self.assertFalse(self.launchctl_log.exists(), "launchctl must never run in tests")
        self.tmp.cleanup()

    def sync(self, *args, env_extra=None, check=0):
        p = subprocess.run([sys.executable, str(SYNC), *args], capture_output=True, text=True,
                           env=dict(self.env, **(env_extra or {})), cwd=str(self.home), timeout=120)
        if check is not None:
            self.assertEqual(p.returncode, check, f"{args}\n{p.stdout}\n{p.stderr}")
        return p

    def xai(self, *args, stdin=None, env_extra=None, check=0):
        p = subprocess.run([sys.executable, str(SCRIPT), *args], input=stdin, capture_output=True, text=True,
                           env=dict(self.env, **(env_extra or {})), cwd=str(self.home), timeout=120)
        if check is not None:
            self.assertEqual(p.returncode, check, f"{args}\n{p.stdout}\n{p.stderr}")
        return p

    def hook_cmds(self, path, event="UserPromptSubmit"):
        d = json.loads(path.read_text())
        return [h["command"] for g in (d.get("hooks") or {}).get(event, []) for h in g["hooks"]]


# ---------------------------------------------------------------- ai_sync.py install / uninstall

class SyncInstallTest(Base):
    def test_empty_object_settings_get_hooks(self):
        """F1：{} 是合法的 JSON，不能当成读不懂而跳过。"""
        self.settings.write_text("{}\n")
        self.codex_hooks.write_text("{}")
        p = self.sync("install")
        self.assertNotIn("Skipped", p.stdout)
        self.assertNotIn("跳过", p.stdout)
        self.assertTrue(any("ai_sync.py" in c for c in self.hook_cmds(self.settings)))
        self.assertTrue(any("ai_sync.py" in c for c in self.hook_cmds(self.codex_hooks)))

    def test_install_uninstall_install_round_trip(self):
        """F1：uninstall 留下 {}，再装一次照样装上 Claude 和 Codex 的钩子。"""
        self.sync("install")
        self.sync("uninstall")
        for path in (self.settings, self.codex_hooks):
            self.assertNotIn("ai_sync.py", path.read_text())
        p = self.sync("install")
        self.assertNotIn("跳过", p.stdout)
        self.assertTrue(any("ai_sync.py" in c for c in self.hook_cmds(self.settings)))
        self.assertTrue(any("ai_sync.py" in c for c in self.hook_cmds(self.codex_hooks)))
        self.assertIn("cross-ai-sync", json.loads(self.agy_hooks.read_text()))

    def test_codex_trust_note_only_when_codex_hooks_were_written(self):
        self.codex_hooks.write_text("{ // mine\n}")
        p = self.sync("install")
        self.assertIn("跳过", p.stdout)
        self.assertNotIn("信任新钩子", p.stdout)
        self.assertEqual(self.codex_hooks.read_text(), "{ // mine\n}")
        self.codex_hooks.write_text("{}")
        self.assertIn("信任新钩子", self.sync("install").stdout)

    def test_unparseable_antigravity_hooks_are_left_alone(self):
        """S7 / C9：带注释、多余逗号的 hooks.json 不能被覆盖成只剩 cross-ai 的钩子（用户自己的钩子就没了）。"""
        text = '{\n  // my own hooks\n  "my-guard": {"PreInvocation": [{"type": "command", "command": "echo g"}]},\n}\n'
        self.agy_hooks.write_text(text)
        p = self.sync("install")
        self.assertEqual(self.agy_hooks.read_text(), text)
        self.assertIn("跳过", p.stdout)
        self.assertIn(str(self.agy_hooks), p.stdout)
        self.sync("uninstall")
        self.assertEqual(self.agy_hooks.read_text(), text)

    def test_non_object_antigravity_hooks_do_not_crash(self):
        self.agy_hooks.write_text("[]")
        self.sync("install")
        self.assertEqual(self.agy_hooks.read_text(), "[]")
        self.sync("uninstall")
        self.assertEqual(self.agy_hooks.read_text(), "[]")

    def test_valid_antigravity_hooks_keep_the_users_own(self):
        self.agy_hooks.write_text(json.dumps({"my-guard": {"PreInvocation": [{"type": "command", "command": "echo g"}]}}))
        self.sync("install")
        self.assertEqual(sorted(json.loads(self.agy_hooks.read_text())), ["cross-ai-sync", "my-guard"])
        self.sync("uninstall")
        self.assertEqual(sorted(json.loads(self.agy_hooks.read_text())), ["my-guard"])

    @unittest.skipIf(os.name == "nt", "POSIX 权限位")
    def test_permissions_and_symlinks_are_kept(self):
        """S3：settings.json 里常有令牌（0600），改完不能变成 0644；配置文件是符号链接的话改它指向的文件，链接留着。"""
        self.settings.write_text(json.dumps({"env": {"ANTHROPIC_AUTH_TOKEN": "x"}}))
        os.chmod(self.settings, 0o600)
        dot = self.home / "dotfiles"
        dot.mkdir()
        (dot / "codex-hooks.json").write_text('{"hooks": {}}')
        self.codex_hooks.symlink_to(dot / "codex-hooks.json")
        old = os.umask(0o022)
        try:
            self.sync("install")
            self.assertEqual(stat.S_IMODE(self.settings.stat().st_mode), 0o600)
            self.assertTrue(self.codex_hooks.is_symlink())
            self.assertIn("ai_sync.py", (dot / "codex-hooks.json").read_text())
            self.sync("uninstall")
            self.assertEqual(stat.S_IMODE(self.settings.stat().st_mode), 0o600)
            self.assertTrue(self.codex_hooks.is_symlink())
            self.assertNotIn("ai_sync.py", (dot / "codex-hooks.json").read_text())
        finally:
            os.umask(old)


# ---------------------------------------------------------------- 状态栏和 --home

class StatuslineHomeTest(Base):
    def payload(self, used=95):
        return json.dumps({"session_id": "s", "model": {"id": "m"},
                           "rate_limits": {"five_hour": {"used_percentage": used, "resets_at": int(time.time()) + 3600}}})

    def run_shell(self, cmd, stdin):
        p = subprocess.run(cmd, shell=True, input=stdin, capture_output=True, text=True, env=self.env,
                           cwd=str(self.home), timeout=60)
        self.assertEqual(p.returncode, 0, p.stderr)
        return p.stdout

    def check_quota_note_reaches_the_hook(self, data):
        settings = json.loads(self.settings.read_text())
        self.run_shell(settings["statusLine"]["command"], self.payload())
        self.assertTrue((data / "quota" / "claude.json").is_file())  # 和钩子读的是同一个目录
        self.assertFalse((self.home / ".cross-ai" / "quota" / "claude.json").exists())
        hook = next(c for c in self.hook_cmds(self.settings) if "ai_sync.py" in c)
        out = json.loads(self.run_shell(hook, json.dumps({"session_id": "s1"})))
        self.assertIn("5%", out["hookSpecificOutput"]["additionalContext"])

    def test_statusline_installed_after_sync_install_home(self):
        """F3：ai_sync.py install --home X 之后装状态栏，状态栏要把额度记到 X（钩子在那里读）。"""
        data = self.home / "xhome"
        self.sync("install", "--home", str(data))
        self.xai("statusline", "install")
        cmd = json.loads(self.settings.read_text())["statusLine"]["command"]
        self.assertIn(f"CROSS_AI_HOME={data}", cmd)
        self.check_quota_note_reaches_the_hook(data)
        p = self.xai("check", check=None)
        self.assertIn(str(data), p.stdout)  # check 提醒同步钩子用的是另一个数据目录

    def test_sync_install_home_after_statusline(self):
        data = self.home / "xhome"
        self.xai("statusline", "install")
        self.sync("install", "--home", str(data))
        self.check_quota_note_reaches_the_hook(data)
        self.sync("uninstall")
        self.xai("statusline", "uninstall")
        self.assertNotIn("statusLine", json.loads(self.settings.read_text()))

    def test_plain_uninstall_finds_the_home_from_the_hooks(self):
        """F3：install --home X --digest 以后，不带 --home 的 uninstall 也删掉 X 配置的摘要文件。"""
        data = self.home / "xhome"
        self.sync("install", "--home", str(data), "--digest")
        digests = [self.home / ".claude/rules/cross-ai-recent.md", self.home / ".gemini/config/rules/cross-ai-recent.md"]
        for d in digests:
            self.assertTrue(d.is_file(), d)
        self.sync("uninstall")
        for d in digests:
            self.assertFalse(d.exists(), d)
        self.assertNotIn("digest", json.loads((data / "config.json").read_text()))
        self.assertNotIn("ai_sync.py", self.settings.read_text())

    @unittest.skipIf(os.name == "nt", "POSIX 权限位")
    def test_statusline_keeps_settings_mode(self):
        """S3：statusline install / uninstall 不把 0600 的 settings.json 改成 0644。"""
        self.settings.write_text(json.dumps({"env": {"ANTHROPIC_AUTH_TOKEN": "x"}}))
        os.chmod(self.settings, 0o600)
        old = os.umask(0o022)
        try:
            self.xai("statusline", "install")
            self.assertEqual(stat.S_IMODE(self.settings.stat().st_mode), 0o600)
            self.xai("statusline", "uninstall")
            self.assertEqual(stat.S_IMODE(self.settings.stat().st_mode), 0o600)
        finally:
            os.umask(old)


# ---------------------------------------------------------------- install.sh

@unittest.skipUnless(shutil.which("bash"), "needs bash")
class InstallScriptSafetyTest(Base):
    def install(self, *args, env_extra=None, check=0):
        p = subprocess.run(["bash", str(INSTALL), *args], env=dict(self.env, **(env_extra or {})), cwd=str(self.home),
                           capture_output=True, text=True, timeout=120)
        self.assertEqual(p.returncode, check, f"install.sh {args}\n{p.stdout}\n{p.stderr}")
        return p

    def test_help_follows_the_language(self):
        """F6：英文模式下 --help 和 --lang 的报错都是英文。"""
        for args, extra in ((("--lang", "en", "--help"), None), (("--help",), {"CROSS_AI_LANG": "en"}),
                            (("--help", "--lang", "en"), None)):
            out = self.install(*args, env_extra=extra).stdout
            self.assertIn("./install.sh --sync", out)
            self.assertFalse(CJK.search(out), out)
        self.assertTrue(CJK.search(self.install("--help").stdout))  # 默认中文
        p = self.install("--lang", "fr", env_extra={"CROSS_AI_LANG": "en"}, check=1)
        self.assertIn("fr", p.stdout)
        self.assertFalse(CJK.search(p.stdout + p.stderr), p.stdout)
        p = self.install("--lang", env_extra={"CROSS_AI_LANG": "en"}, check=1)
        self.assertFalse(CJK.search(p.stdout + p.stderr), p.stdout)
        self.assertFalse((self.home / ".local" / "bin" / "cross-ai").exists())  # 只打印用法 / 报错，什么都没装

    def test_codex_skill_link_goes_to_codex_home(self):
        """F7：设了 CODEX_HOME（~/.codex 不存在）时，Codex 的 skill 链接放在 $CODEX_HOME/skills。"""
        shutil.rmtree(self.home / ".codex")
        codex_home = self.home / "codexhome"
        codex_home.mkdir()
        self.install(env_extra={"CODEX_HOME": str(codex_home)})
        link = codex_home / "skills" / "cross-ai"
        self.assertTrue(link.is_symlink())
        self.assertEqual(Path(os.readlink(link)), SKILL)
        self.assertFalse((self.home / ".codex").exists())

    def test_entries_cross_ai_did_not_create_are_left_alone(self):
        """S9：用户自己的 ~/.local/bin/cross-ai 文件、指向别处的 skill 链接不能被换掉。"""
        bin_ = self.home / ".local" / "bin"
        bin_.mkdir(parents=True)
        (bin_ / "cross-ai").write_text("#!/bin/sh\necho my own wrapper\n")
        mine = self.home / "my-skills" / "cross-ai"
        mine.mkdir(parents=True)
        claude_link = self.home / ".claude" / "skills" / "cross-ai"
        claude_link.parent.mkdir(parents=True)
        claude_link.symlink_to(mine)
        p = self.install()
        self.assertFalse((bin_ / "cross-ai").is_symlink())
        self.assertEqual((bin_ / "cross-ai").read_text(), "#!/bin/sh\necho my own wrapper\n")
        self.assertEqual(Path(os.readlink(claude_link)), mine)
        self.assertIn(str(claude_link), p.stdout)  # 说明跳过了哪个
        self.assertEqual(Path(os.readlink(self.home / ".codex" / "skills" / "cross-ai")), SKILL)  # 别的照常链接

    def test_links_cross_ai_created_are_updated(self):
        """以前 cross-ai 自己建的链接（指向这份仓库、英文副本，或者已经不在了的旧 cross-ai）照常更新。"""
        old = self.home / "old-clone" / "skills" / "cross-ai"  # 已经删掉的旧位置
        for d, target in ((".claude/skills", old), (".codex/skills", SKILL),
                          (".gemini/config/skills", self.home / ".cross-ai" / "skill-en" / "cross-ai")):
            link = self.home / d / "cross-ai"
            link.parent.mkdir(parents=True, exist_ok=True)
            link.symlink_to(target)
        bin_ = self.home / ".local" / "bin"
        bin_.mkdir(parents=True)
        (bin_ / "cross-ai").symlink_to(SCRIPT)
        self.install()
        for d in (".claude/skills", ".codex/skills", ".gemini/config/skills"):
            self.assertEqual(Path(os.readlink(self.home / d / "cross-ai")), SKILL, d)
        self.assertEqual(Path(os.readlink(bin_ / "cross-ai")), SCRIPT)


if __name__ == "__main__":
    unittest.main()
