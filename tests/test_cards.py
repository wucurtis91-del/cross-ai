"""xai_cards（交接卡）的测试：用 tests/sync_fixtures.py 的假记录在临时 HOME 里解析，再按规则摘卡片。

    python3 -m unittest discover -s tests -v
"""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "skills" / "cross-ai" / "scripts"))
import sync_fixtures as fx  # noqa: E402
import xai_cards as xcards  # noqa: E402
import xai_transcripts as xt  # noqa: E402

ENV_KEYS = ("HOME", "CROSS_AI_HOME", "CODEX_HOME", "CROSS_AI_LANG")


def turn(role, text="", tools=None, ts="2026-12-05T08:00:00Z"):
    return {"role": role, "ts": ts, "text": text, "tools": tools or []}


def tool(name="x", paths=(), command=None, todos=None):
    return {"name": name, "summary": name, "paths": list(paths), "command": command, "todos": todos, "shown": True}


def session(turns, **kw):
    base = {"kind": "Codex", "id": "s1", "path": "/data/s1.jsonl", "mtime": 0, "title": "t", "cwd": "/w/proj",
            "branch": "", "start": "", "end": "2026-12-05T08:30:00Z", "automated": False, "resume": "codex resume s1",
            "meta": {}, "turns": turns}
    return dict(base, **kw)


class CardsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.saved = {k: os.environ.get(k) for k in ENV_KEYS}
        for k in ENV_KEYS:
            os.environ.pop(k, None)
        os.environ.update(HOME=str(self.home), CROSS_AI_HOME=str(self.home / ".cross-ai"), CODEX_HOME=str(self.home / ".codex"))
        fx.build(self.home, "rich")

    def tearDown(self):
        for k, v in self.saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.tmp.cleanup()

    # ---------------------------------------------------------------- 三家的真实格式
    def test_claude_card(self):
        c = xcards.card_for("Claude", "c3-rich", transcript="/data/chats/claude/x.md")
        self.assertEqual((c["kind"], c["id"], c["title"]), ("Claude", "c3-rich", "修复排序 bug"))
        self.assertTrue(c["goal"].startswith("帮我修一下 sort.py 的 bug 第二行说明"))
        self.assertNotIn("\n", c["goal"])
        self.assertEqual(c["latest_ask"], "再跑一遍测试")  # <command-name>/clear 不算用户说的
        self.assertEqual(c["status"], "全部通过。")
        # 桌面版元数据的 cwd 是 /work/demo-desktop：/work/demo/... 不在里面，不能误判成相对路径
        self.assertEqual(c["files"], ["/work/demo/sort.py", "/work/demo/util.py", "/work/demo/tests/test_sort.py", "/work/demo/nb.ipynb"])
        self.assertEqual(c["commands"], ["cat sort.py && git status"])
        self.assertEqual(c["todos"], [{"text": "跑测试", "status": "pending"}])  # 最后一份清单（update_plan）为准
        self.assertEqual((c["cwd"], c["branch"]), ("/work/demo-desktop", "fix/sort"))
        self.assertEqual(c["updated"], "2026-12-04 09:01 UTC")
        self.assertEqual((c["transcript"], c["resume"]), ("/data/chats/claude/x.md", "claude --resume c3-rich"))
        self.assertNotIn("ghp_", json.dumps(c, ensure_ascii=False))

    def test_codex_cards(self):
        c = xcards.card_for("Codex", fx.CODEX_RICH)
        self.assertEqual(c["goal"], "[附件：spec.md] 实现 spec 里的功能")
        self.assertEqual(c["latest_ask"], "再加个测试")
        self.assertEqual(c["status"], "加好了")
        self.assertEqual(c["files"], ["src/a.py", "src/new.py"])  # 在 cwd 里：相对路径
        self.assertEqual(c["commands"], ["rg -n TODO src"])
        self.assertEqual(c["todos"], [{"text": "写代码", "status": "in_progress"}])
        self.assertEqual(c["branch"], "feat/x")
        self.assertTrue(c["transcript"].endswith(f"{fx.CODEX_RICH}.jsonl"))  # 没给就用原始记录
        legacy = xcards.card_for("Codex", fx.CODEX_LEGACY)
        self.assertEqual((legacy["files"], legacy["commands"]), (["lib/x.py", "lib/y.py"], ["make test"]))
        self.assertEqual((legacy["goal"], legacy["latest_ask"], legacy["status"]), ("旧版格式的问题", "", "第二段回答"))

    def test_agy_card(self):
        c = xcards.card_for("agy", "conv-rich")
        self.assertEqual(c["goal"], "帮我把 README 翻译成英文")
        self.assertEqual(c["latest_ask"], "不用 USER_REQUEST 标签的输入")
        self.assertEqual(c["status"], "好，翻译完了。")
        self.assertEqual(c["files"], ["README.en.md", "docs/a.md"])  # read_file 不算
        self.assertEqual(c["commands"], ["npm test -- --watch=false"])
        self.assertEqual(c["todos"], [{"text": "翻译", "status": "in_progress"}, {"text": "校对", "status": "pending"}])
        self.assertEqual(c["resume"], "")

    # ---------------------------------------------------------------- 规则
    def test_goal_skips_greetings_transfer_note_and_injected_text(self):
        s = session([
            turn("user", "[cross-ai] 从 Codex 转来的对话（2026-12-05，原会话 abc）\n你好"),
            turn("user", "<command-name>/model</command-name>"),
            turn("user", xt.HEARTBEAT + "：x]"),
            turn("user", "帮我重构\n  parser 模块"),
            turn("assistant", "", [tool(command="ls")]),
            turn("assistant", "好的，先看结构。"),
            turn("user", "继续"),
            turn("assistant", "", [tool(command="pytest")]),
        ])
        c = xcards.build_card(s)
        self.assertEqual(c["goal"], "帮我重构 parser 模块")
        self.assertEqual(c["latest_ask"], "继续")
        self.assertEqual(c["status"], "好的，先看结构。")  # 最后一段有文字的助手回合
        self.assertEqual(xcards.strip_transfer_note("[cross-ai] Transferred from Codex (2026-12-05) fix the bug"), "fix the bug")
        self.assertEqual(xcards.strip_transfer_note("普通的话"), "普通的话")
        only = xcards.build_card(session([turn("user", "hi")]))
        self.assertEqual((only["goal"], only["latest_ask"], only["status"]), ("hi", "", ""))  # 只有寒暄时就用它
        empty = xcards.build_card(session([]))
        self.assertEqual((empty["goal"], empty["files"], empty["todos"]), ("", [], []))

    def test_files_commands_and_todos(self):
        home = str(self.home)
        tools = [tool(paths=[f"/w/proj/f{i}.py"]) for i in range(20)]
        tools += [tool(paths=["/w/proj/f3.py", f"{home}/notes/a.md", "rel/b.py", "/w/project2/x.py"])]
        tools += [tool(command=c) for c in ("a", "a", "b", "c", "d", "e", f"cat {home}/notes/a.md")]
        tools += [tool(todos=[{"text": "旧的", "status": "pending"}]),
                  tool(todos=[{"text": "做完了", "status": "completed"}, {"text": "进行中", "status": "in_progress"},
                              {"text": "还没做", "status": "pending"}])]
        c = xcards.build_card(session([turn("user", "改一堆文件"), turn("assistant", "", tools)]))
        self.assertEqual(c["files"][-4:], ["f3.py", "~/notes/a.md", "rel/b.py", "/w/project2/x.py"])  # 最近改的在后面，去重
        self.assertEqual(len(c["files"]), 15)
        self.assertEqual(c["files_more"], 8)  # 一共 23 个不同的文件（f3 重复）
        self.assertEqual(c["commands"], ["b", "c", "d", "e", "cat ~/notes/a.md"])  # 最后 5 条，相邻重复的只算一次
        self.assertEqual(c["todos"], [{"text": "进行中", "status": "in_progress"}, {"text": "还没做", "status": "pending"}])
        cleared = xcards.build_card(session([turn("assistant", "", [tool(todos=[{"text": "x", "status": "pending"}]), tool(todos=[])])]))
        self.assertEqual(cleared["todos"], [])  # 清单被清空了

    def test_desktop_plan_increments_follow_through(self):
        # 桌面版：整份清单 -> advance -> done/start，卡片要跟到最新；wrap_up 之后没有没做完的
        def ct(name, inp):
            return xt._claude_tool({"type": "tool_use", "name": name, "input": inp})
        items = [{"content": c, "status": "in_progress" if i == 0 else "pending"} for i, c in enumerate(["查", "改", "测", "报"])]
        steps = [ct("mcp__ccd_turn__update_plan", {"items": items, "scope": "first_task"}),
                 ct("mcp__ccd_turn__update_plan", {"advance": True}),
                 ct("mcp__ccd_turn__update_plan", {"done": [2], "start": 4})]
        c = xcards.build_card(session([turn("user", "修一下"), turn("assistant", "", steps)], kind="Claude"))
        self.assertEqual(c["todos"], [{"text": "测", "status": "pending"}, {"text": "报", "status": "in_progress"}])
        done = xcards.build_card(session([turn("user", "修一下"), turn("assistant", "", steps + [ct("mcp__ccd_turn__wrap_up", {"recap": "好了"})])],
                                         kind="Claude"))
        self.assertEqual(done["todos"], [])  # 正常收尾：界面上全打了勾
        # 卡住等用户回答的收尾：计划还开着（真实记录里接下来 app 回「step 4 of 4 is in progress」）
        blocked = xcards.build_card(session([turn("user", "修一下"), turn("assistant", "", steps + [
            ct("mcp__ccd_turn__wrap_up", {"recap": "等你", "ask": "选哪个？", "blocked": True})])], kind="Claude"))
        self.assertEqual(blocked["todos"], c["todos"])
        # 正常收尾之后，下一回合接着 advance：在收尾前的清单上接着走，不是在「全打勾」的上面
        later = xcards.build_card(session([turn("user", "修一下"), turn("assistant", "", steps + [ct("mcp__ccd_turn__wrap_up", {"recap": "好了"})]),
                                           turn("user", "继续"), turn("assistant", "", [ct("mcp__ccd_turn__update_plan", {"advance": True})])],
                                          kind="Claude"))
        self.assertEqual(later["todos"], [{"text": "测", "status": "in_progress"}])  # 「报」做完，开始唯一没做的「测」

    def test_session_written_by_transfer(self):
        # xai_transfer 合成的会话：说明自成一段（或整条就是说明），工具压成「[工具] …」行，最后附交接卡
        note = ("[cross-ai] 从 Codex 转来的对话（2026-12-05，原会话 abc，「t」）。下面是原来的记录：工具调用只留了一行摘要，"
                "最后一条是交接摘要。用户会接着往下聊。")
        c = xcards.build_card(session([
            turn("user", note + "\n\n把 parser 改成流式"),
            turn("assistant", "[工具] shell：ls\n[工具] apply_patch：src/a.py\n改好了。\n\n" + xcards.card_note("Codex")
                 + "\n\n## 交接卡 · Codex · t\n- 进展：旧的"),
        ]))
        self.assertEqual((c["goal"], c["status"]), ("把 parser 改成流式", "改好了。"))
        only_note = xcards.build_card(session([turn("user", note), turn("assistant", "hi"), turn("user", "接着做")]))
        self.assertEqual(only_note["goal"], "接着做")
        en = "[cross-ai] Transferred from Codex (2026-12-05, original session abc). The original transcript follows: … The user will continue from here."
        self.assertEqual(xcards.strip_transfer_note(en), "")
        self.assertEqual(xcards.strip_transfer_note(en + "\n\nfix it"), "fix it")
        imported = xcards.build_card(session([turn("user", "q"), turn("assistant", "<EXTERNAL SESSION IMPORTED>")], branch="HEAD"))
        self.assertEqual((imported["status"], imported["branch"]), ("", ""))  # Codex 导入的占位回复、游离 HEAD 都不算
        self.assertEqual(xcards.reply_text("[tool] Bash: ls\nDone.\n\n(Handoff summary, compiled by cross-ai from the X transcript; …)\n## c"),
                         "Done.")

    def test_scratch_and_temp_files_are_not_listed(self):
        home = str(self.home)
        os.environ["TMPDIR"] = "/custom/tmpdir/"
        try:
            paths = ["/tmp/x.py", "/private/tmp/claude-501/s/scratchpad/notes.md", "/var/folders/ab/T/y.txt",
                     "/private/var/folders/ab/T/z.txt", "/custom/tmpdir/w.txt",
                     f"{home}/Library/Application Support/Claude/scratch-workspaces/abc/draft.py",
                     "/w/proj/real.py", "rel/c.py", "/tmpfoo/kept.py", f"{home}/notes/kept.md"]
            c = xcards.build_card(session([turn("user", "改文件"), turn("assistant", "", [tool(paths=paths)])]))
            self.assertEqual(c["files"], ["real.py", "rel/c.py", "/tmpfoo/kept.py", "~/notes/kept.md"])
            self.assertEqual(c["files_more"], 0)
            # 会话本身就在临时目录里：相对路径也按完整路径判断
            tmp = xcards.build_card(session([turn("assistant", "", [tool(paths=["a.py", "/w/x.py"])])], cwd="/tmp/play"))
            self.assertEqual(tmp["files"], ["/w/x.py"])
        finally:
            os.environ.pop("TMPDIR", None)
        self.assertFalse(xcards.is_scratch_path(f"{home}/proj/a.py"))  # 家目录在临时目录里（测试、容器）也不算临时
        self.assertTrue(xcards.is_scratch_path(f"{home}/x/scratchpad/a.py"))

    def test_home_in_commands_respects_quotes(self):
        h = str(self.home)
        cmds = [f"cat {h}/notes/a.md", f'cat "{h}/My Docs/a.md"', f"cat '{h}/x'", f"tool --file={h}/a",
                f"PATH={h}/bin:{h}/.local/bin make", f"ls /data{h}/x", f"cd {h} && ls", f"ls {h}x/y"]
        c = xcards.build_card(session([turn("assistant", "", [tool(command=x) for x in cmds])]))
        got = [xcards._home_to_tilde(x) for x in cmds]
        self.assertEqual(got, ["cat ~/notes/a.md", 'cat "$HOME/My Docs/a.md"', f"cat '{h}/x'", "tool --file=$HOME/a",
                               "PATH=$HOME/bin:$HOME/.local/bin make", f"ls /data{h}/x", "cd ~ && ls", f"ls {h}x/y"])
        self.assertEqual(c["commands"], got[-5:])
        rendered = xcards.render_card(c)
        self.assertNotIn('"~', rendered)
        self.assertNotIn("'~", rendered)

    def test_long_assignment_only_lines_are_collapsed(self):
        long_val = "a" * 120
        cmds = [f"export API_TOKEN={long_val}", f'A="{long_val}" B=2', f"declare -x FOO='{long_val}'",
                f"PYTHONPATH=/{long_val} python3 run.py", "X=short", f"echo start\nexport BIG={long_val}\nmake"]
        c = xcards.build_card(session([turn("assistant", "", [tool(command=x) for x in cmds])]))
        self.assertEqual(c["commands"], ["A=… B=…", "declare -x FOO=…", xcards._cut(f"PYTHONPATH=/{long_val} python3 run.py", 200),
                                         "X=short", "echo start export BIG=… make"])
        self.assertEqual(xcards.collapse_assignments(f"export API_TOKEN={long_val}"), "export API_TOKEN=…")
        self.assertEqual(xcards.collapse_assignments(f'K="unterminated {long_val}\nrest"'), 'K=…\nrest"')

    def test_updated_falls_back_to_mtime(self):
        c = xcards.build_card(session([], end="", mtime=1796000000))
        self.assertEqual(c["updated"], "2026-11-30 00:53 UTC")

    # ---------------------------------------------------------------- 渲染
    def test_render_zh_and_en(self):
        c = xcards.card_for("Codex", fx.CODEX_RICH, transcript=str(self.home / ".cross-ai/chats/codex/x.md"))
        zh = xcards.render_card(c)
        self.assertTrue(zh.startswith("## 交接卡 · Codex · 实现 spec 里的功能\n"))
        for want in ("- 工作区：/work/codex · 分支 feat/x", "- 目标：[附件：spec.md] 实现 spec 里的功能", "- 最近的要求：再加个测试",
                     "- 进展：加好了", "- 改过的文件：src/a.py、src/new.py", "- 最近跑的命令：`rg -n TODO src`",
                     "- 没做完的待办：[进行中] 写代码", "- 完整记录：~/.cross-ai/chats/codex/x.md",
                     f"- 接着聊：`codex resume {fx.CODEX_RICH}`", "- 最后活动：2026-12-04 10:00 UTC"):
            self.assertIn(want, zh)
        self.assertNotIn(str(self.home), zh)  # 家目录写成 ~
        en = xcards.render_card(c, "en")
        self.assertTrue(en.startswith("## Handoff card · Codex"))
        for want in ("- Goal: ", "- Latest ask: ", "- Where it stands: ", "- Files touched: src/a.py, src/new.py",
                     "- Open todos: [in progress] 写代码", "- Resume: "):
            self.assertIn(want, en)
        os.environ["CROSS_AI_LANG"] = "en"
        self.assertEqual(xcards.render_card(c), en)  # 不给 lang 就跟界面语言
        self.assertEqual(xcards.render_card(json.loads(json.dumps(c)), "zh"), zh)  # 存成 JSON 再渲染一样

    def test_render_stays_within_limit(self):
        big = xcards.build_card(session([
            turn("user", "目标" * 300),
            turn("assistant", "", [tool(paths=[f"/w/proj/{'very_long_directory_name/' * 6}file{i}.py"]) for i in range(30)]
                 + [tool(command=f"echo {'x' * 300} {i}") for i in range(8)]
                 + [tool(todos=[{"text": f"任务{i}" * 30, "status": "pending"} for i in range(12)])]),
            turn("assistant", "进展" * 400),
            turn("user", "要求" * 300),
        ]))
        self.assertEqual(len(big["goal"]), 200)
        self.assertEqual(len(big["status"]), 600)
        for limit in (1500, 1000, 600, 300):
            text = xcards.render_card(big, limit=limit)
            self.assertLessEqual(len(text), limit, limit)
            self.assertTrue(text.startswith("## 交接卡 · Codex"))
        full = xcards.render_card(big)
        self.assertIn("- 完整记录：/data/s1.jsonl", full)  # 缩的是内容，不是出处
        self.assertIn("…", full)
        self.assertEqual(len(xcards.render_card(big, limit=40)), 40)  # 实在放不下就硬截断
        self.assertIn("``", xcards.render_card(xcards.build_card(session([turn("assistant", "", [tool(command="echo `date`")])]))))


if __name__ == "__main__":
    unittest.main()
