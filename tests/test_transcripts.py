"""xai_transcripts 的测试：在临时 HOME 里放三家的假记录（tests/sync_fixtures.py），直接调用解析函数。

    python3 -m unittest discover -s tests -v
"""
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "skills" / "cross-ai" / "scripts"))
import sync_fixtures as fx  # noqa: E402
import xai_transcripts as xt  # noqa: E402

ENV_KEYS = ("HOME", "CROSS_AI_HOME", "CODEX_HOME", "CLAUDE_CODE_SESSION_ID", "CODEX_THREAD_ID", "CODEX_SESSION_ID", "CROSS_AI_LANG")


def tools(session):
    return [t for turn in session["turns"] for t in turn["tools"]]


def paths(session):
    return [p for t in tools(session) for p in t["paths"]]


def commands(session):
    return [t["command"] for t in tools(session) if t["command"]]


def todo_lists(session):
    return [t["todos"] for t in tools(session) if t["todos"] is not None]


class TranscriptsTest(unittest.TestCase):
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

    # ---------------------------------------------------------------- Claude
    def test_claude_session_fields_and_tools(self):
        s = xt.parse_session("claude", "c3-rich")
        self.assertEqual(s["kind"], "Claude")
        self.assertEqual(s["title"], "修复排序 bug")  # custom-title 优先于桌面版标题
        self.assertEqual(s["cwd"], "/work/demo-desktop")  # 桌面版元数据里的工作区
        self.assertEqual(s["branch"], "fix/sort")  # 最新的 gitBranch
        self.assertEqual((s["start"], s["end"]), ("2026-12-04T09:00:01.000Z", "2026-12-04T09:01:09.000Z"))
        self.assertFalse(s["automated"])
        self.assertEqual(s["resume"], "claude --resume c3-rich")
        self.assertEqual(paths(s), ["/work/demo/sort.py", "/work/demo/util.py", "/work/demo/tests/test_sort.py", "/work/demo/nb.ipynb"])
        self.assertEqual(commands(s), ["cat sort.py && git status"])
        todo_write, plan = todo_lists(s)
        self.assertEqual(todo_write, [{"text": "修边界", "status": "completed"}, {"text": "补测试", "status": "in_progress"},
                                      {"text": "更新文档", "status": "pending"}])
        self.assertEqual(plan, [{"text": "跑测试", "status": "pending"}])
        bash = next(t for t in tools(s) if t["name"] == "Bash")
        self.assertEqual(bash["summary"], "Bash：Show sort.py and status")
        self.assertTrue(all(t["shown"] for t in tools(s)))
        self.assertIsNone(next(t for t in tools(s) if t["name"] == "WebSearch")["command"])

    def test_claude_turn_order_redaction_and_skips(self):
        s = xt.parse_session("Claude", "c3-rich")
        texts = [(t["role"], t["text"]) for t in s["turns"]]
        self.assertEqual(texts[0][0], "user")
        self.assertTrue(texts[0][1].startswith("帮我修一下 sort.py 的 bug"))
        self.assertNotIn("ignore me", texts[0][1])  # system-reminder 去掉
        # 一条消息里「文字、工具、文字」拆成两个回合，顺序不变
        self.assertEqual(texts[1], ("assistant", "我先看看文件。"))
        self.assertEqual([t["name"] for t in s["turns"][1]["tools"]], ["Bash"])
        self.assertEqual(texts[2], ("assistant", "找到了：边界错了。"))
        everything = json.dumps(s, ensure_ascii=False)
        self.assertNotIn("sidechain should vanish", everything)
        self.assertNotIn("meta line", everything)
        self.assertNotIn("ghp_", everything)
        self.assertIn("[已隐去]", everything)
        # 系统以用户身份塞进来的 /命令回显仍是 user 回合，但 is_real_user 认得出
        clear = next(t for t in s["turns"] if "<command-name>" in t["text"])
        self.assertFalse(xt.is_real_user(clear["text"]))

    def test_merge_turns_alternates(self):
        s = xt.parse_session("Claude", "c3-rich")
        merged = xt.merge_turns(s["turns"])
        roles = [t["role"] for t in merged]
        self.assertEqual(roles, ["user", "assistant", "user", "assistant"])
        self.assertEqual(len([x for t in merged for x in t["tools"]]), len(tools(s)))
        self.assertIn("我先看看文件。\n\n找到了：边界错了。", merged[1]["text"])
        self.assertEqual(merged[1]["ts"], "2026-12-04T09:00:05.000Z")
        self.assertEqual(len(s["turns"]) > len(merged), True)  # 原列表不被改动

    def test_claude_desktop_scheduled_is_automated(self):
        s = xt.parse_session("Claude", "c4-sched")
        self.assertTrue(s["automated"])
        self.assertEqual(s["title"], "晨检")
        self.assertTrue(xt.parse_session("Claude", "c2")["automated"])  # [cross-ai] 开头

    # ---------------------------------------------------------------- Codex
    def test_codex_item_tools(self):
        s = xt.parse_session("codex", fx.CODEX_RICH)
        self.assertEqual(s["title"], "实现 spec 里的功能")
        self.assertEqual((s["cwd"], s["branch"]), ("/work/codex", "feat/x"))
        self.assertEqual(s["start"], "2026-12-04T10:00:01Z")
        self.assertEqual(commands(s), ["rg   -n TODO\n src"])
        self.assertEqual(paths(s), ["/work/codex/src/a.py", "/work/codex/src/new.py"])
        fc = next(t for t in tools(s) if t["paths"])
        self.assertEqual(fc["name"], "apply_patch")
        self.assertFalse(fc["shown"])  # v0.1 导出里没有这一行
        self.assertEqual(todo_lists(s), [[{"text": "读 spec", "status": "completed"}, {"text": "写代码", "status": "in_progress"}]])
        names = [t["name"] for t in tools(s) if t["shown"]]
        self.assertEqual(names, ["shell", "docs.search", "Gmail.gmail.search", "codex_app.automation_update", "plain_fn"])
        self.assertEqual(s["turns"][0]["text"], "[附件：spec.md]\n实现 spec 里的功能")
        self.assertFalse(s["automated"])
        self.assertEqual(s["resume"], f"codex resume {fx.CODEX_RICH}")

    def test_codex_legacy_format_tools(self):
        s = xt.parse_session("Codex", fx.CODEX_LEGACY)
        self.assertEqual(s["title"], "旧版对话")
        self.assertEqual(s["cwd"], "/work/legacy")
        self.assertEqual(commands(s), ["make test"])
        self.assertEqual(paths(s), ["lib/x.py", "lib/y.py"])
        self.assertEqual([t["role"] for t in xt.merge_turns(s["turns"]) if t["text"]], ["user", "assistant"])

    def test_codex_automated_and_listing(self):
        self.assertTrue(xt.parse_session("Codex", fx.CODEX_BEAT)["automated"])  # 自动化心跳
        self.assertTrue(xt.parse_session("Codex", fx.CODEX_ARCHIVED)["automated"])  # source = exec
        ids = [s["id"] for s in xt.list_sessions("Codex")]
        self.assertEqual(set(ids), {fx.CODEX_RICH, fx.CODEX_LEGACY, fx.CODEX_ARCHIVED, fx.CODEX_BEAT})  # 子代理、缺文件的不算
        mt = [s["mtime"] for s in xt.list_sessions("Codex")]
        self.assertEqual(mt, sorted(mt, reverse=True))
        arch = xt.find_session("Codex", fx.CODEX_ARCHIVED)
        self.assertIn("archived_sessions", arch["path"])

    def test_codex_plan_update_event_and_function_call_shell(self):
        p = fx.jl(self.home / ".codex/sessions/2026/12/05/rollout-2026-12-05T00-00-00-11111111-cccc-7000-8000-000000000009.jsonl", [
            {"type": "session_meta", "payload": {"cwd": "/work/p"}},
            {"type": "event_msg", "timestamp": "t1", "payload": {"type": "item_completed", "item": {"type": "UserMessage", "content": [{"type": "text", "text": "go"}]}}},
            {"type": "event_msg", "timestamp": "t2", "payload": {"type": "plan_update", "plan": [{"step": "a", "status": "done"}, {"step": "b"}]}},
            {"type": "event_msg", "timestamp": "t3", "payload": {"type": "item_completed", "item": {"type": "CommandExecution", "command": ["pytest", "-q", "tests dir"]}}},
            {"type": "event_msg", "timestamp": "t4", "payload": {"type": "item_completed", "item": {"type": "FileChange", "changes": [{"path": "x.py", "kind": "update"}]}}},
        ])
        s = xt.parse_session("Codex", str(p))
        self.assertEqual(todo_lists(s), [[{"text": "a", "status": "completed"}, {"text": "b", "status": "pending"}]])
        self.assertEqual(commands(s), ["pytest -q 'tests dir'"])
        self.assertEqual(paths(s), ["x.py"])
        self.assertEqual(s["id"], "11111111-cccc-7000-8000-000000000009")

    # ---------------------------------------------------------------- Antigravity
    def test_agy_tools(self):
        s = xt.parse_session("agy", "conv-rich")
        self.assertEqual(s["title"], "README Translation")
        self.assertEqual(s["cwd"], "/work/ag")
        self.assertIsNone(s["resume"])
        self.assertEqual(paths(s), ["/work/ag/README.en.md", "/work/ag/docs/a.md"])  # read_file 不算
        self.assertEqual(commands(s), ["npm   test\n -- --watch=false"])
        self.assertEqual(todo_lists(s), [[{"text": "翻译", "status": "in_progress"}, {"text": "校对", "status": "pending"}]])
        run = next(t for t in tools(s) if t["name"] == "run_command")
        self.assertEqual(run["summary"], "run_command：npm test -- --watch=false")
        self.assertEqual([t["role"] for t in s["turns"] if t["role"] == "user"], ["user", "user"])  # [plan review] 跳过
        ids = [x["id"] for x in xt.list_sessions("Antigravity")]
        self.assertNotIn("conv-child", ids)  # 子对话不列
        self.assertTrue(xt.parse_session("Antigravity", "conv-notitle")["automated"])

    def test_agy_older_tool_names(self):
        p = fx.jl(self.home / ".gemini/antigravity/brain/conv-old/.system_generated/logs/transcript.jsonl", [
            {"source": "USER_EXPLICIT", "type": "USER_INPUT", "created_at": "t", "content": "<USER_REQUEST>改一下</USER_REQUEST>"},
            {"source": "MODEL", "type": "PLANNER_RESPONSE", "created_at": "t", "tool_calls": [
                {"name": "replace_file_content", "args": {"TargetFile": fx.q("/w/a.ts")}},
                {"name": "write_to_file", "args": {"TargetFile": fx.q("/w/b.ts"), "CodeContent": fx.q("x")}},
                {"name": "view_file", "args": {"AbsolutePath": fx.q("/w/c.ts")}}]},
        ])
        s = xt.parse_session("Antigravity", str(p))
        self.assertEqual(s["id"], "conv-old")
        self.assertEqual(paths(s), ["/w/a.ts", "/w/b.ts"])

    def test_agy_cli_brain_is_listed_and_classified(self):
        cli = self.home / ".gemini/antigravity-cli"
        req = lambda text: [{"source": "USER_EXPLICIT", "type": "USER_INPUT", "created_at": "2026-12-05T00:00:00Z",
                             "content": f"<USER_REQUEST>\n{text}\n</USER_REQUEST>"},
                            {"source": "MODEL", "type": "PLANNER_RESPONSE", "created_at": "2026-12-05T00:00:01Z", "content": "OK"}]
        fx.jl(cli / "brain/cli-user/.system_generated/logs/transcript.jsonl", req("帮我看下这个报错"))
        fx.jl(cli / "brain/cli-slash/.system_generated/logs/transcript.jsonl", req("/plan [cross-ai] 你正被 Claude 通过命令行调用"))
        fx.jl(cli / "brain/cli-note/.system_generated/logs/transcript.jsonl", req("（给 Antigravity：这次调用不能运行任何终端命令。）\n[cross-ai] x"))
        fx.jl(cli / "brain/cli-xfer/.system_generated/logs/transcript.jsonl", req("[cross-ai] 从 Codex 转来的对话（2026-12-05，原会话 abc）\n继续"))
        con = sqlite3.connect(str(cli / "conversation_summaries.db"))
        con.execute("CREATE TABLE conversation_summaries (conversation_id TEXT, title TEXT, workspace_uris TEXT, parent_conversation_id TEXT, nesting_depth INTEGER)")
        con.execute("INSERT INTO conversation_summaries VALUES ('cli-user', '', '[\"file:///work/cli%20dir\"]', '', 0)")
        con.commit()
        con.close()
        listed = {s["id"]: s for s in xt.list_sessions("agy")}
        self.assertEqual(listed["cli-user"]["meta"]["app"], "cli")
        self.assertEqual(listed["conv-rich"]["meta"]["app"], "ide")
        s = xt.parse_session("agy", "cli-user")
        self.assertEqual((s["title"], s["cwd"], s["automated"]), ("帮我看下这个报错", "/work/cli dir", False))
        self.assertTrue(xt.parse_session("agy", "cli-slash")["automated"])
        self.assertTrue(xt.parse_session("agy", "cli-note")["automated"])
        self.assertFalse(xt.parse_session("agy", "cli-xfer")["automated"])  # transfer 过来、用户要接着聊的
        self.assertTrue(any(str(p).endswith("antigravity-cli/brain/cli-user/.system_generated/logs/transcript.jsonl") for p in xt.source_files()))

    # ---------------------------------------------------------------- 查找
    def test_find_session(self):
        self.assertEqual(xt.find_session("Claude", "c3-r")["id"], "c3-rich")  # 唯一的开头几位
        self.assertIsNone(xt.find_session("Codex", "11111111-bbbb"))  # 有好几个对得上：不猜
        self.assertIsNone(xt.find_session("Claude", "no-such-session"))
        path = self.home / ".claude/projects/-work-demo/c3-rich.jsonl"
        hit = xt.find_session("Claude", str(path))
        self.assertEqual((hit["id"], hit["title"]), ("c3-rich", "桌面版标题"))  # 带上元数据
        outside = fx.jl(self.home / "elsewhere/abc.jsonl", [{"type": "user", "message": {"content": "hi"}}])
        hit = xt.find_session("Claude", str(outside))
        self.assertEqual((hit["id"], hit["meta"]), ("abc", {}))
        self.assertEqual(xt.parse_session("Claude", str(outside))["turns"][0]["text"], "hi")
        with self.assertRaises(FileNotFoundError):
            xt.parse_session("Claude", "no-such-session")
        with self.assertRaises(ValueError):
            xt.list_sessions("gpt")

    def test_current_session(self):
        os.environ["CLAUDE_CODE_SESSION_ID"] = "c1"
        self.assertEqual(xt.current_session("claude")["id"], "c1")
        del os.environ["CLAUDE_CODE_SESSION_ID"]
        self.assertEqual(xt.current_session("claude", cwd="/work/demo")["id"], "c5-empty")  # 项目文件夹里最新的
        self.assertIsNone(xt.current_session("claude", cwd="/nowhere"))
        long_cwd = "/w/" + "x" * 230
        d = self.home / ".claude/projects" / (xt.claude_project_dirname(long_cwd)[:200] + "-1a2b3c")
        fx.jl(d / "long.jsonl", [{"type": "user", "message": {"content": "hi"}}])
        self.assertEqual(xt.current_session("claude", cwd=long_cwd)["id"], "long")
        self.assertEqual(xt.current_session("codex", cwd="/work/codex")["id"], fx.CODEX_RICH)  # 状态库里的 cwd
        self.assertEqual(xt.current_session("codex", cwd="/work/legacy")["id"], fx.CODEX_LEGACY)  # 记录里的 session_meta
        os.environ["CODEX_THREAD_ID"] = fx.CODEX_BEAT
        self.assertEqual(xt.current_session("codex", cwd="/work/codex")["id"], fx.CODEX_BEAT)
        self.assertEqual(xt.current_session("agy")["id"], xt.list_sessions("agy")[0]["id"])

    def test_broken_and_empty_files_do_not_crash(self):
        p = self.home / ".claude/projects/-x/bad.jsonl"
        p.parent.mkdir(parents=True)
        p.write_text('not json\n[1, 2]\n{"type": "user", "message": "oops"}\n{"type": "assistant", "message": {"content": [1, {"type": "tool_use"}]}}\n')
        s = xt.parse_session("Claude", "bad")
        self.assertEqual(len(s["turns"]), 1)
        self.assertEqual(s["turns"][0]["tools"][0]["name"], "None")
        self.assertEqual(xt.transcript_rows([]), [])
        e = fx.jl(self.home / ".gemini/antigravity/brain/conv-empty/.system_generated/logs/transcript.jsonl", [])
        self.assertEqual(xt.parse_session("agy", str(e))["turns"], [])

    # ---------------------------------------------------------------- 审查后补的回归测试
    def test_agy_prefers_the_untruncated_transcript(self):
        """C2：transcript.jsonl 把长正文截成头尾各约 2 KB；有 transcript_full.jsonl 时读它，长消息不丢中间。"""
        logs = self.home / ".gemini/antigravity/brain/conv-long/.system_generated/logs"
        middle = "中间的细节 " * 1500
        ask, reply = "开头的问题 " + middle + " 结尾的问题", "开头的回答 " + middle + " 结尾的回答"
        cut = lambda s: s[:700] + f"\n<truncated {len(s.encode()) - 4096} bytes>\n" + s[-700:]
        rows = lambda a, r, extra: [
            dict({"source": "USER_EXPLICIT", "type": "USER_INPUT", "created_at": "2026-12-04T16:00:00Z", "content": f"<USER_REQUEST>{a}</USER_REQUEST>"}, **extra),
            dict({"source": "MODEL", "type": "PLANNER_RESPONSE", "created_at": "2026-12-04T16:00:05Z", "content": r}, **extra)]
        short = fx.jl(logs / "transcript.jsonl", rows(cut(ask), cut(reply), {"truncated_fields": ["content"]}))
        fx.jl(logs / "transcript_full.jsonl", rows(ask, reply, {}))
        self.assertEqual([s["id"] for s in xt.list_sessions("agy")].count("conv-long"), 1)
        for ref in ("conv-long", str(short)):
            s = xt.parse_session("agy", ref)
            text = "\n".join(t["text"] for t in s["turns"])
            self.assertNotIn("<truncated", text)
            self.assertIn(middle.strip(), text)
            self.assertIn("结尾的回答", text)

    def test_codex_lines_split_only_on_newline(self):
        """C5：Codex 写 JSON 时不转义 U+2028 / U+2029 / U+0085，这些字符不能当成换行把一条记录切成两半。"""
        p = fx.jl(self.home / ".codex/sessions/2026/12/05/rollout-2026-12-05T10-00-00-11111111-ffff-7000-8000-000000000001.jsonl", [
            {"type": "session_meta", "timestamp": "2026-12-05T10:00:00Z", "payload": {"cwd": "/work/u"}},
            {"type": "event_msg", "timestamp": "2026-12-05T10:00:01Z", "payload": {"type": "item_completed", "item": {"type": "UserMessage", "content": [{"type": "text", "text": "first question"}]}}},
            {"type": "event_msg", "timestamp": "2026-12-05T10:00:02Z", "payload": {"type": "item_completed", "item": {"type": "AgentMessage", "content": [{"type": "Text", "text": "first answer"}]}}},
            {"type": "event_msg", "timestamp": "2026-12-05T10:00:03Z", "payload": {"type": "item_completed", "item": {"type": "UserMessage", "content": [{"type": "text", "text": "pasted from PDF: second line third"}]}}},
            {"type": "event_msg", "timestamp": "2026-12-05T10:00:04Z", "payload": {"type": "item_completed", "item": {"type": "AgentMessage", "content": [{"type": "Text", "text": "second\u0085answer"}]}}},
        ])
        s = xt.parse_session("codex", str(p))
        self.assertEqual([t["role"] for t in s["turns"]], ["user", "assistant", "user", "assistant"])
        self.assertIn("second line", s["turns"][2]["text"])
        self.assertIn("answer", s["turns"][3]["text"])

    def test_titles_are_redacted(self):
        """S1：各家元数据里的标题（常常就是第一句话）和正文一样隐去密钥。"""
        token = "ghp_" + "T" * 36
        con = sqlite3.connect(str(self.home / ".codex/state_5.sqlite"))
        con.execute("UPDATE threads SET title = ? WHERE id = ?", (f"push with {token} now", fx.CODEX_RICH))
        con.commit()
        con.close()
        con = sqlite3.connect(str(self.home / ".gemini/antigravity/conversation_summaries.db"))
        con.execute("UPDATE conversation_summaries SET title = ? WHERE conversation_id = 'conv-rich'", (f"agy {token}",))
        con.commit()
        con.close()
        with (self.home / ".claude/projects/-work-demo/c3-rich.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"type": "custom-title", "customTitle": f"claude {token}"}) + "\n")
        desk = next(self.home.glob("Library/Application Support/Claude/claude-code-sessions/*/*/local_1.json"))
        desk.write_text(json.dumps({"cliSessionId": "c3-rich", "title": f"desktop {token}", "cwd": "/work/demo-desktop"}), encoding="utf-8")
        for kind, ref in (("codex", fx.CODEX_RICH), ("agy", "conv-rich"), ("claude", "c3-rich")):
            listed = next(s for s in xt.list_sessions(kind) if s["id"] == ref)
            self.assertNotIn("ghp_", listed["title"])
            title = xt.parse_session(kind, ref)["title"]
            self.assertNotIn("ghp_", title)
            self.assertIn("[已隐去]", title)

    def test_tool_summaries_are_redacted_before_they_are_cut(self):
        """S8：工具说明先隐去密钥再截短；截掉一半的令牌（短于正则的最小长度）不会漏出去。"""
        token = "ghp_" + "Q" * 36
        cmd = ("cd /work/project && curl -sS -H 'Accept: application/vnd.github+json' -H 'Authorization: Bearer "
               + token + "' https://api.github.com/user")
        tools_ = [xt._codex_item_tool({"type": "CommandExecution", "command": ["/bin/zsh", "-lc", cmd]}),
                  xt._claude_tool({"type": "tool_use", "name": "Bash", "input": {"command": cmd, "description": "x" * 100 + " " + token}}),
                  xt._agy_tool({"name": "run_command", "args": {"CommandLine": fx.q(cmd)}})]
        for t in tools_:
            self.assertNotIn("ghp_", t["summary"])
            self.assertNotIn("ghp_", t["summary_en"])
            self.assertNotIn("ghp_", t["command"] or "")

    def test_todos_normalisation(self):
        self.assertIsNone(xt.todos_from("not a list"))
        self.assertEqual(xt.todos_from(["a", {"text": "b", "completed": True}, {"title": "c", "status": "Running"}, {"x": 1}, 3]),
                         [{"text": "a", "status": "pending"}, {"text": "b", "status": "completed"}, {"text": "c", "status": "in_progress"}])
        self.assertEqual(xt.patch_paths("*** Begin Patch\n*** Update File: a.py\n*** Move to: b.py\n*** Delete File: c.py\n*** End Patch"),
                         ["a.py", "b.py", "c.py"])

    def test_desktop_plan_increments(self):
        # Claude 桌面版的 update_plan 只在第一次发整份清单，之后发 advance / done+start，收尾的 wrap_up 全部打勾
        def ct(name, inp):
            return xt._claude_tool({"type": "tool_use", "name": name, "input": inp})
        full = ct("mcp__ccd_turn__update_plan", {"items": [{"content": "a", "status": "in_progress"},
                                                          {"content": "b", "status": "pending"}], "scope": "first_task"})
        self.assertEqual(len(full["todos"]), 2)
        self.assertNotIn("todo_ops", full)
        self.assertEqual(ct("mcp__ccd_turn__update_plan", {"advance": True})["todo_ops"], {"advance": True})
        self.assertEqual(ct("mcp__ccd_turn__update_plan", {"done": [1, 2.0, True, "3", float("inf"), float("nan")], "start": 4})["todo_ops"],
                         {"done": [1, 2], "start": 4})  # 布尔、字符串、inf / nan 不算步骤号，也不能让整段解析失败
        self.assertNotIn("todo_ops", ct("mcp__ccd_turn__update_plan", {"start": float("inf")}))
        self.assertNotIn("todo_ops", ct("mcp__ccd_turn__update_plan", {"start": True}))  # 认不出就当没更新
        self.assertEqual(ct("mcp__ccd_turn__wrap_up", {"recap": "x"})["todo_ops"], {"finish": True})
        self.assertNotIn("todo_ops", ct("mcp__ccd_turn__wrap_up", {"recap": "x", "ask": "?", "blocked": True}))  # 卡住等回答：清单照旧
        self.assertIsNone(ct("mcp__ccd_turn__wrap_up", {"recap": "x"})["todos"])

        def plan(*states):
            return [{"text": str(i + 1), "status": s} for i, s in enumerate(states)]
        P, I, C = "pending", "in_progress", "completed"
        self.assertEqual(xt.apply_todo_ops(plan(I, P, P), {"advance": True}), plan(C, I, P))
        self.assertEqual(xt.apply_todo_ops(plan(C, C, I), {"advance": True}), plan(C, C, C))  # 最后一步做完
        self.assertEqual(xt.apply_todo_ops(plan(P, C, P), {"advance": True}), plan(I, C, P))  # 没有进行中：从第一个没开始的开始
        self.assertEqual(xt.apply_todo_ops(plan(C, I, P, P), {"done": [2, 9], "start": 4}), plan(C, C, P, I))  # 越界的步骤号不管
        self.assertEqual(xt.apply_todo_ops(plan(I, P), {"finish": True}), plan(I, P))  # 收尾不改清单本身（卡片自己处理）
        before = plan(I, P)
        xt.apply_todo_ops(before, {"advance": True})
        self.assertEqual(before, plan(I, P))  # 不改原来的清单
        self.assertIsNone(xt.apply_todo_ops(None, {"advance": True}))  # 没有清单可套


if __name__ == "__main__":
    unittest.main()
