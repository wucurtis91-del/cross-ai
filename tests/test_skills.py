"""skill 不共用时的测试：cross-ai skills（对照、补齐）、ask / review 附上 skill、交接卡和 transfer 注明对方没装的 skill。
临时 HOME 里放三家的 skill 文件夹；ask 用 tests/fake_bin 的假命令行，不花真实额度。

    python3 -m unittest discover -s tests -v
"""
import argparse
import contextlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "skills" / "cross-ai" / "scripts"
SCRIPT = SCRIPTS / "cross_ai.py"
FAKE_BIN = ROOT / "tests" / "fake_bin"
sys.path.insert(0, str(SCRIPTS))
import xai_cards as xcards  # noqa: E402
import xai_skills as xs  # noqa: E402
import xai_transcripts as xt  # noqa: E402
import xai_transfer as xtr  # noqa: E402


def skill_md(name, body="Do the thing.", desc="Use when testing."):
    return f"---\nname: {name}\ndescription: {desc}\n---\n\n# {name}\n\n{body}\n"


class SkillsBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.env = mock.patch.dict(os.environ, {"HOME": str(self.home), "CROSS_AI_HOME": str(self.home / ".cross-ai"),
                                                "CODEX_HOME": str(self.home / ".codex")})
        self.env.start()
        os.environ.pop("CROSS_AI_LANG", None)
        self.dirs = {"claude": self.home / ".claude" / "skills", "codex": self.home / ".codex" / "skills",
                     "agy": self.home / ".gemini" / "config" / "skills"}
        for d in self.dirs.values():
            d.mkdir(parents=True)
        xs._HASHES.clear()
        xs._FOUND.clear()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def make(self, vendor, name, text=None, extra=None):
        d = self.dirs[vendor] / name
        d.mkdir(parents=True, exist_ok=True)
        (d / "SKILL.md").write_text(text if text is not None else skill_md(name), encoding="utf-8")
        for rel, body in (extra or {}).items():
            (d / rel).parent.mkdir(parents=True, exist_ok=True)
            (d / rel).write_text(body, encoding="utf-8")
        xs._HASHES.clear()
        return d

    def cli(self, *argv):
        ap = argparse.ArgumentParser(prog="cross-ai")
        sub = ap.add_subparsers(dest="cmd", required=True)
        xs.register(sub)
        out, err, code = io.StringIO(), io.StringIO(), 0
        xs._HASHES.clear()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            args = ap.parse_args(["skills", *argv])
            try:
                args.func(args)
            except SystemExit as e:
                code = e.code
        return code, out.getvalue(), err.getvalue()

    def status(self):
        _, out, _ = self.cli("status", "--json")
        return {s["name"]: s for s in json.loads(out)["skills"]}


class StatusTest(SkillsBase):
    def test_missing_shared_and_different(self):
        self.make("claude", "only-claude")
        src = self.make("claude", "shared")
        os.symlink(src, self.dirs["codex"] / "shared")
        self.make("agy", "shared", skill_md("shared", "Another version."))
        st = self.status()
        oc = st["only-claude"]["apps"]
        self.assertEqual((oc["claude"]["state"], oc["codex"]["state"], oc["agy"]["state"]), ("same", "missing", "missing"))
        sh = st["shared"]["apps"]
        self.assertTrue(sh["claude"]["shared"] and sh["codex"]["shared"])
        self.assertEqual(sh["claude"]["group"], sh["codex"]["group"])
        self.assertEqual(sh["agy"]["state"], "differs")
        self.assertNotEqual(sh["agy"]["group"], sh["claude"]["group"])
        self.assertFalse(st["shared"]["ok"])

    def test_text_output_hides_matching_rows_unless_all(self):
        for v in ("claude", "codex", "agy"):
            self.make(v, "everywhere")
        self.make("codex", "lonely")
        _, out, _ = self.cli("status")
        self.assertIn("lonely", out)
        self.assertNotIn("everywhere ", out)
        self.assertIn("3 家都有、内容一样的 1 个", out)
        self.assertIn("cross-ai skills sync", out)
        _, out, _ = self.cli("status", "--all")
        self.assertIn("everywhere", out)

    def test_not_installed_app_and_dot_dirs_ignored(self):
        (self.home / ".gemini").rename(self.home / "gemini-gone")
        self.make("codex", ".system")  # Codex 自带的放在 .system 里
        self.make("claude", "x")
        st = self.status()
        self.assertNotIn(".system", st)
        self.assertEqual(st["x"]["apps"]["agy"]["state"], "not-installed")

    def test_english(self):
        self.make("claude", "x")
        with mock.patch.dict(os.environ, {"CROSS_AI_LANG": "en"}):
            _, out, _ = self.cli("status")
        self.assertIn("only in some", out)
        self.assertIsNone(re.search(r"[一-鿿]", out), out)


class SyncTest(SkillsBase):
    def test_dry_run_changes_nothing(self):
        self.make("claude", "foo", extra={"references/a.md": "A"})
        code, out, _ = self.cli("sync")
        self.assertEqual(code, 0)
        self.assertIn("→ Codex", out)
        self.assertIn("→ Antigravity", out)
        self.assertIn("预演", out)
        self.assertFalse((self.dirs["codex"] / "foo").exists())

    def test_apply_copies_with_marker_then_nothing_to_do(self):
        self.make("claude", "foo", extra={"references/a.md": "A", "__pycache__/x.pyc": "junk"})
        code, out, _ = self.cli("sync", "--apply")
        self.assertEqual(code, 0, out)
        for v in ("codex", "agy"):
            d = self.dirs[v] / "foo"
            self.assertFalse(d.is_symlink())
            self.assertEqual((d / "references" / "a.md").read_text(), "A")
            self.assertFalse((d / "__pycache__").exists())
            marker = json.loads((d / xs.MARKER).read_text())
            self.assertEqual(marker["source_vendor"], "claude")
        st = self.status()["foo"]
        self.assertTrue(st["ok"])
        self.assertEqual(st["apps"]["codex"]["copy"], "ok")
        _, out, _ = self.cli("sync")
        self.assertIn("没有要做的", out)

    def test_source_change_updates_copy_and_edited_copy_is_kept(self):
        src = self.make("claude", "foo")
        self.cli("sync", "--apply", "--to", "codex,agy")
        (src / "SKILL.md").write_text(skill_md("foo", "Version two."), encoding="utf-8")
        self.assertEqual(self.status()["foo"]["apps"]["codex"]["copy"], "outdated")
        (self.dirs["agy"] / "foo" / "SKILL.md").write_text(skill_md("foo", "My own edit."), encoding="utf-8")
        self.assertEqual(self.status()["foo"]["apps"]["agy"]["copy"], "edited")
        code, out, _ = self.cli("sync", "--apply")
        self.assertEqual(code, 0, out)
        self.assertIn("Version two.", (self.dirs["codex"] / "foo" / "SKILL.md").read_text())
        self.assertIn("My own edit.", (self.dirs["agy"] / "foo" / "SKILL.md").read_text())
        self.assertIn("手改过", out)
        code, out, _ = self.cli("sync", "--apply", "--force")
        self.assertEqual(code, 0, out)
        self.assertIn("Version two.", (self.dirs["agy"] / "foo" / "SKILL.md").read_text())
        backups = list((self.home / ".cross-ai" / "backups" / "skills" / "agy").iterdir())
        self.assertEqual(len(backups), 1)
        self.assertIn("My own edit.", (backups[0] / "SKILL.md").read_text())

    def test_conflicting_originals_need_from_and_force(self):
        self.make("claude", "foo", skill_md("foo", "Claude's."))
        self.make("codex", "foo", skill_md("foo", "Codex's."))
        code, out, _ = self.cli("sync", "--apply")
        self.assertEqual(code, 0)
        self.assertIn("--from", out)
        self.assertFalse((self.dirs["agy"] / "foo").exists())  # 不知道以谁为准，哪家都不补
        code, out, _ = self.cli("sync", "--apply", "--from", "claude")
        self.assertIn("Codex's.", (self.dirs["codex"] / "foo" / "SKILL.md").read_text())  # 没有 --force 不覆盖
        self.assertIn("Claude's.", (self.dirs["agy"] / "foo" / "SKILL.md").read_text())  # 缺的照补
        code, out, _ = self.cli("sync", "--apply", "--from", "claude", "--force")
        self.assertEqual(code, 0, out)
        self.assertIn("Claude's.", (self.dirs["codex"] / "foo" / "SKILL.md").read_text())
        bak = next((self.home / ".cross-ai" / "backups" / "skills" / "codex").iterdir())
        self.assertIn("Codex's.", (bak / "SKILL.md").read_text())

    def test_link_mode_and_linked_sources_stay_linked(self):
        self.make("claude", "foo")
        shared = self.home / "shared-skills" / "bar"
        shared.mkdir(parents=True)
        (shared / "SKILL.md").write_text(skill_md("bar"), encoding="utf-8")
        os.symlink(shared, self.dirs["claude"] / "bar")
        code, out, _ = self.cli("sync", "--apply", "--to", "codex")
        self.assertEqual(code, 0, out)
        self.assertFalse((self.dirs["codex"] / "foo").is_symlink())  # 原件是真文件夹：复制
        self.assertEqual(os.path.realpath(self.dirs["codex"] / "bar"), os.path.realpath(shared))  # 原件是链接：链过去
        self.cli("sync", "--apply", "--to", "agy", "--link")
        self.assertEqual(os.path.realpath(self.dirs["agy"] / "foo"), os.path.realpath(self.dirs["claude"] / "foo"))
        code, _, err = self.cli("sync", "--link", "--copy")
        self.assertEqual(code, 2)

    def test_skips_without_frontmatter_self_and_ignored(self):
        self.make("claude", "bare", "# no frontmatter\n")
        self.make("claude", "cross-ai")
        self.make("claude", "private-x")
        xs.xc.write_json(xs.xc.config_path(), {"skills_ignore": ["private-*"]})
        code, out, _ = self.cli("sync", "--apply")
        self.assertEqual(code, 0)
        self.assertIn("frontmatter", out)
        self.assertIn("install.sh", out)
        self.assertNotIn("private-x", out)
        for n in ("bare", "cross-ai", "private-x"):
            self.assertFalse((self.dirs["codex"] / n).exists(), n)
        self.cli("sync", "--apply", "--only", "bare", "--force")
        self.assertTrue((self.dirs["codex"] / "bare" / "SKILL.md").exists())

    def test_mcp_tools_in_skill_are_flagged(self):
        self.make("claude", "slacky", skill_md("slacky", "Call mcp__slack__post_message to post."))
        _, out, _ = self.cli("sync", "--to", "codex")
        self.assertIn("slack", out)
        self.assertIn("cross-ai mcp status", out)

    def test_only_unknown_name(self):
        self.make("claude", "foo")
        _, out, _ = self.cli("sync", "--only", "nope")
        self.assertIn("nope", out)
        self.assertIn("都没有", out)


class LookupTest(SkillsBase):
    def test_find_prefers_own_app_then_builtin_then_plugin(self):
        self.make("codex", "foo", skill_md("foo", "codex"))
        self.make("claude", "foo", skill_md("foo", "claude"))
        self.assertEqual(xs.find("foo", prefer="codex")["vendor"], "codex")
        self.assertEqual(xs.find("foo", prefer="claude")["vendor"], "claude")
        sysd = self.home / ".codex" / "skills" / ".system" / "imagegen"
        sysd.mkdir(parents=True)
        (sysd / "SKILL.md").write_text(skill_md("imagegen"))
        self.assertEqual(xs.find("imagegen")["kind"], "builtin")
        plug = self.home / ".claude" / "plugins" / "cache" / "mk" / "study-desk" / "1.0.0" / "skills" / "study-explain"
        plug.mkdir(parents=True)
        (plug / "SKILL.md").write_text(skill_md("study-explain"))
        e = xs.find("study-desk:study-explain")
        self.assertEqual((e["kind"], e["name"]), ("plugin", "study-explain"))
        xs._FOUND.clear()
        self.assertIsNone(xs.find("study-desk:study-explain", plugins=False))
        self.assertIsNone(xs.find("nothing-here"))

    def test_status_for(self):
        src = self.make("claude", "foo")
        self.assertEqual(xs.status_for("codex", "foo"), "missing")
        self.make("codex", "foo", skill_md("foo", "other"))
        self.assertEqual(xs.status_for("codex", "foo"), "same")  # 不给 ref 只看有没有
        self.assertEqual(xs.status_for("codex", "foo", {"path": str(src)}), "differs")
        self.assertEqual(xs.status_for("codex", "plug:foo"), "same")
        (self.home / ".gemini").rename(self.home / "g")
        self.assertEqual(xs.status_for("agy", "foo"), "not-installed")

    def test_mentioned(self):
        names = {"jiujiastudy", "daily-practice", "pdf"}
        yes = ["用 /jiujiastudy 看一下", "照 $daily-practice 出题", "按 daily-practice skill 的规矩", "用jiujiastudy技能查",
               "skill: pdf", "按「daily-practice」这个技能", "follow the daily-practice skill", "按daily-practice的skill来"]
        no = ["读 ~/.claude/skills/jiujiastudy/SKILL.md", "https://example.com/pdf", "make a pdf of it", "the pdfs folder",
              "dailypractice", "skills/pdf/x", "daily-practice-extra skill"]
        for t in yes:
            self.assertTrue(xs.mentioned(t, names), t)
        for t in no:
            self.assertEqual(xs.mentioned(t, names), [], t)
        self.assertEqual(xs.mentioned("先 /pdf 再按 jiujiastudy skill", names), ["pdf", "jiujiastudy"])


def claude_line(role, content, **kw):
    return json.dumps(dict({"type": role, "timestamp": "2026-12-10T00:00:00Z", "cwd": "/tmp/proj", "sessionId": "s1",
                            "message": {"role": role, "content": content}}, **kw))


class TranscriptCardTest(SkillsBase):
    def claude_session(self):
        lines = [
            claude_line("user", "帮我看看作业"),
            claude_line("assistant", [{"type": "text", "text": "好"},
                                      {"type": "tool_use", "id": "t1", "name": "Skill", "input": {"skill": "jiujiastudy"}}]),
            claude_line("user", "<command-message>daily-practice</command-message>\n<command-name>daily-practice</command-name>"),
            claude_line("user", "<command-name>/model</command-name>"),  # 内置命令带斜杠，不是 skill
            claude_line("user", "<command-name>my-notes</command-name>"),  # 哪家都找不到：多半是自定义命令，不算
            claude_line("assistant", [{"type": "tool_use", "id": "t2", "name": "Read",
                                       "input": {"file_path": f"{self.home}/.claude/skills/pdf/SKILL.md"}}]),
            # 查资料时读了别人仓库里的 SKILL.md：不算用了它（绝对路径、相对路径都一样）
            claude_line("assistant", [{"type": "tool_use", "id": "t3", "name": "Read",
                                       "input": {"file_path": f"{self.home}/repo/plugins/eq/skills/thesis/SKILL.md"}},
                                      {"type": "tool_use", "id": "t4", "name": "Bash",
                                       "input": {"command": "cat vertical-plugins/eq/skills/comps/SKILL.md"}}]),
            claude_line("assistant", [{"type": "tool_use", "id": "t5", "name": "Skill",
                                       "input": {"skill": "anthropic-skills:xlsx"}}]),  # Claude 自带的：磁盘上找不到也列
            claude_line("assistant", [{"type": "text", "text": "做完了"}]),
        ]
        p = self.home / "s1.jsonl"
        p.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return xt.parse_session("claude", str(p))

    def test_claude_skill_tool_typed_command_and_read(self):
        self.make("claude", "jiujiastudy")
        self.make("agy", "daily-practice")
        self.make("claude", "pdf")
        (self.home / "repo/plugins/eq/skills/thesis").mkdir(parents=True)
        (self.home / "repo/plugins/eq/skills/thesis/SKILL.md").write_text(skill_md("thesis"), encoding="utf-8")
        card = xcards.build_card(self.claude_session())
        names = [s["name"] for s in card["skills"]]
        self.assertEqual(names, ["jiujiastudy", "daily-practice", "pdf", "anthropic-skills:xlsx"])
        paths = {s["name"]: s["path"] for s in card["skills"]}
        self.assertEqual(paths["jiujiastudy"], str(self.dirs["claude"] / "jiujiastudy" / "SKILL.md"))  # 按名字找到的
        self.assertEqual(paths["daily-practice"], str(self.dirs["agy"] / "daily-practice" / "SKILL.md"))  # 别家有的
        self.assertEqual(paths["anthropic-skills:xlsx"], "")  # 哪家都没有：没有路径
        text = xcards.render_card(card)
        self.assertIn("用到的 skill：jiujiastudy（~/.claude/skills/jiujiastudy/SKILL.md）", text)

    def test_reader_sees_which_skills_it_lacks(self):
        self.make("claude", "jiujiastudy")
        self.make("claude", "pdf")
        self.make("codex", "pdf")
        card = xcards.build_card(self.claude_session())
        text = xcards.render_card(card, reader="codex")
        self.assertIn("jiujiastudy（你这边没装，说明在 ~/.claude/skills/jiujiastudy/SKILL.md）", text)
        self.assertIn("、pdf、anthropic-skills:xlsx（你这边没装）", text)  # Codex 有 pdf：不注明
        line = next(x for x in text.splitlines() if x.startswith("- 用到的 skill"))
        for name in ("daily-practice", "my-notes", "thesis", "comps"):  # 哪家都找不到的命令、别人仓库里的 SKILL.md
            self.assertNotIn(name, line)
        with mock.patch.dict(os.environ, {"CROSS_AI_LANG": "en"}):
            text = xcards.render_card(card, reader="codex")
        self.assertIn("jiujiastudy (not installed here; instructions: ~/.claude/skills/jiujiastudy/SKILL.md)", text)

    def test_codex_and_agy_reads_of_skill_md(self):
        t = xt._codex_call({"type": "custom_tool_call", "name": "exec",
                            "input": 'await tools.exec_command({cmd:"cat /Users/x/.codex/skills/foo/SKILL.md"})'})
        self.assertEqual([s["name"] for s in t["skills"]], ["foo"])
        self.assertFalse(t["shown"])
        t = xt._codex_call({"type": "function_call", "name": "exec_command",
                            "arguments": json.dumps({"cmd": "sed -n 1,80p ~/.codex/skills/bar/SKILL.md"})})
        self.assertEqual(t["skills"], [{"name": "bar", "path": f"{self.home}/.codex/skills/bar/SKILL.md", "via": "read"}])
        self.assertEqual(xt.skill_refs("cat vertical-plugins/eq/skills/comps/SKILL.md",
                                       "curl https://x.io/a/skills/web/SKILL.md", "./skills/rel/SKILL.md"), [])
        t = xt._agy_tool({"name": "read_file", "args": {"Path": '"/Users/x/.gemini/config/skills/baz/SKILL.md"'}})
        self.assertEqual([s["name"] for s in t["skills"]], ["baz"])
        self.assertIsNone(xt._codex_call({"type": "custom_tool_call", "name": "exec", "input": "ls"}))

    def test_card_size_limit_still_holds(self):
        for i in range(8):
            self.make("claude", f"skill-number-{i}")
        session = {"kind": "Claude", "id": "x", "cwd": "/tmp", "turns": [
            {"role": "user", "ts": "", "text": "x" * 300, "tools": []},
            {"role": "assistant", "ts": "", "text": "y" * 900, "tools": [
                xt._tool("Skill", "Skill：a", skills=[{"name": f"skill-number-{i}", "path": ""}]) for i in range(8)]}]}
        card = xcards.build_card(session)
        self.assertEqual(len(card["skills"]), 8)
        for limit in (1500, 600, 300):
            self.assertLessEqual(len(xcards.render_card(card, limit=limit, reader="codex")), limit)


class TransferNoteTest(SkillsBase):
    def test_lines_for_missing_and_different(self):
        a = self.make("claude", "alpha")
        b = self.make("claude", "beta")
        self.make("codex", "beta", skill_md("beta", "different"))
        self.make("codex", "gamma")
        used = [{"name": "alpha", "path": str(a / "SKILL.md")}, {"name": "beta", "path": str(b / "SKILL.md")},
                {"name": "gamma", "path": ""}]
        lines = xs.handoff_lines(used, "codex")
        self.assertIn("Codex 没装这段对话用到的 skill：alpha（~/.claude/skills/alpha/SKILL.md）", lines[0])
        self.assertIn("beta", lines[1])
        self.assertIn("cross-ai skills sync --only alpha,beta --to codex", lines[2])
        self.assertEqual(xs.handoff_lines([{"name": "gamma", "path": ""}], "codex"), [])
        # Claude 自带的（磁盘上哪家都找不到）：照实说没装，但不给装不过去的 sync 命令
        lines = xs.handoff_lines([{"name": "anthropic-skills:xlsx", "path": ""}], "agy")
        self.assertIn("anthropic-skills:xlsx", lines[0])
        self.assertFalse(any("skills sync --only" in x for x in lines))
        self.assertIn("装不过去", lines[-1])

    def test_skill_notes_from_session(self):
        self.make("claude", "alpha")
        session = {"kind": "Claude", "id": "x", "cwd": "/tmp", "turns": [
            {"role": "user", "ts": "", "text": "hi there", "tools": []},
            {"role": "assistant", "ts": "", "text": "ok", "tools": [
                xt._tool("Skill", "Skill：alpha", skills=[{"name": "alpha", "path": ""}])]}]}
        self.assertIn("alpha", "\n".join(xtr.skill_notes(session, "agy")))
        card = xtr.handoff_card(session, "agy")
        self.assertIn("你这边没装", card)


class AskAttachTest(unittest.TestCase):
    """ask / review 附上 skill：用假命令行，看发给对方的提示和参数。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.log = self.home / "fake.log"
        self.prompts = self.home / "prompts.jsonl"
        env = {k: v for k, v in os.environ.items() if not re.match(r"^(CLAUDE|CODEX_|ANTIGRAVITY_|CROSS_AI_)", k)}
        env.update(HOME=str(self.home), PATH=f"{FAKE_BIN}{os.pathsep}/usr/bin{os.pathsep}/bin",
                   CROSS_AI_HOME=str(self.home / ".cross-ai"), CODEX_HOME=str(self.home / ".codex"),
                   FAKE_LOG=str(self.log), FAKE_PROMPTS=str(self.prompts), GIT_CONFIG_NOSYSTEM="1")
        self.env = env
        self.skill = self.home / ".claude" / "skills" / "grading"
        (self.skill / "references").mkdir(parents=True)
        (self.skill / "SKILL.md").write_text(skill_md("grading", "Mark every step; key sk-ant-abcdefghijklmnopqrstu."))
        (self.skill / "references" / "rubric.md").write_text("rubric")
        (self.home / ".codex").mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def run_xai(self, *args, check=0):
        p = subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True, text=True, cwd=self.home,
                           env=self.env, timeout=60)
        self.assertEqual(p.returncode, check, f"stdout={p.stdout}\nstderr={p.stderr}")
        return p

    def sent(self, name):
        rows = [json.loads(x) for x in self.prompts.read_text().splitlines()] if self.prompts.exists() else []
        return [r["prompt"] for r in rows if r["bin"] == name]

    def argv(self, name):
        rows = [json.loads(x) for x in self.log.read_text().splitlines()]
        return [r["argv"] for r in rows if r["bin"] == name and "-p" in r["argv"]]

    def test_explicit_skill_is_attached_with_folder(self):
        work = self.home / "work"
        work.mkdir()
        p = self.run_xai("ask", "--to", "claude", "--from", "codex", "--cwd", str(work), "--skill", "grading", "grade this")
        prompt = self.sent("claude")[0]
        self.assertIn("## 附上的 skill", prompt)
        self.assertIn("Mark every step", prompt)
        self.assertNotIn("sk-ant-abcdefghijklmnopqrstu", prompt)  # 附上的 skill 也隐去密钥
        self.assertIn("references/rubric.md", prompt)
        argv = self.argv("claude")[0]
        self.assertIn(os.path.realpath(self.skill), argv[argv.index("--add-dir") + 1:])
        self.assertIn("grading", p.stderr)
        self.assertIn("Claude Code 有同一份", p.stderr)

    def test_named_in_task_is_attached_automatically(self):
        p = self.run_xai("ask", "--to", "claude", "--from", "codex", "按 grading skill 批改这份作业")
        self.assertIn("Mark every step", self.sent("claude")[0])
        self.assertIn("问题里点名的", p.stderr)
        self.run_xai("ask", "--to", "claude", "--from", "codex", "--no-auto-skill", "按 grading skill 批改")
        self.assertNotIn("Mark every step", self.sent("claude")[1])
        self.run_xai("ask", "--to", "claude", "--from", "codex", "grading is hard")  # 只是提到这个词：不附
        self.assertNotIn("Mark every step", self.sent("claude")[2])

    def test_unknown_skill_fails_before_calling(self):
        p = self.run_xai("ask", "--to", "claude", "--from", "codex", "--skill", "nope", "x", check=2)
        self.assertIn("找不到 skill：nope", p.stderr)
        self.assertFalse(self.log.exists() and self.argv("claude"))

    def test_write_mode_does_not_add_skill_folder(self):
        work = self.home / "work"
        work.mkdir()
        self.run_xai("ask", "--to", "claude", "--from", "codex", "--cwd", str(work), "--write", "--skill", "grading", "fix it")
        self.assertNotIn("--add-dir", self.argv("claude")[0])
        self.assertIn("Mark every step", self.sent("claude")[0])

    def test_review_attaches_skill(self):
        repo = self.home / "repo"
        repo.mkdir()
        for c in (["init", "-q"], ["config", "user.email", "t@t"], ["config", "user.name", "t"]):
            subprocess.run(["git", *c], cwd=repo, check=True, env=self.env)
        (repo / "a.py").write_text("x = 1\n")
        subprocess.run(["git", "add", "."], cwd=repo, check=True, env=self.env)
        subprocess.run(["git", "commit", "-qm", "a"], cwd=repo, check=True, env=self.env)
        (repo / "a.py").write_text("x = 2\n")
        self.run_xai("review", "--to", "claude", "--from", "codex", "--cwd", str(repo), "--skill", "grading")
        prompt = self.sent("claude")[0]
        self.assertIn("Mark every step", prompt)
        self.assertLess(prompt.index("Mark every step"), prompt.index("<output_contract>"))


if __name__ == "__main__":
    unittest.main()
