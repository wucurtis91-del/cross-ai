"""cross-ai sync 的测试：在临时 HOME 里放三家的假对话记录，检查导出、汇总、钩子和安装。

    python3 -m unittest discover -s tests -v
"""
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SYNC = ROOT / "sync" / "ai_sync.py"
UUID = "33333333-aaaa-7000-8000-00000000c0de"


def jl(path: Path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")


class SyncTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        h = self.home
        jl(h / ".claude/projects/-tmp-p/c1.jsonl", [
            {"type": "user", "timestamp": "2026-12-03T01:00:00Z", "cwd": "/tmp/p", "message": {"content": "帮我看看电路题 key=sk-ant-abcdefghijklmnopqrstuvwxyz"}},
            {"type": "assistant", "timestamp": "2026-12-03T01:00:05Z", "message": {"content": [{"type": "text", "text": "先看节点电压"}]}},
        ])
        jl(h / ".claude/projects/-tmp-p/c2.jsonl", [
            {"type": "user", "timestamp": "2026-12-03T01:10:00Z", "message": {"content": "[cross-ai] 你正被 Codex 通过命令行调用"}},
            {"type": "assistant", "timestamp": "2026-12-03T01:10:05Z", "message": {"content": [{"type": "text", "text": "好的"}]}},
        ])
        jl(h / f".codex/sessions/2026/12/03/rollout-2026-12-03T01-20-00-{UUID}.jsonl", [
            {"type": "session_meta", "timestamp": "2026-12-03T01:20:00Z", "payload": {"cwd": "/tmp/q"}},
            {"type": "event_msg", "timestamp": "2026-12-03T01:20:01Z", "payload": {"type": "item_completed", "item": {"type": "UserMessage", "content": [{"type": "text", "text": "<environment_context>x</environment_context>写个排序函数"}]}}},
            {"type": "event_msg", "timestamp": "2026-12-03T01:20:09Z", "payload": {"type": "item_completed", "item": {"type": "CommandExecution", "command": ["/bin/zsh", "-lc", "ls"]}}},
            {"type": "event_msg", "timestamp": "2026-12-03T01:20:10Z", "payload": {"type": "item_completed", "item": {"type": "AgentMessage", "content": [{"type": "Text", "text": "写好了"}]}}},
        ])
        jl(h / ".gemini/antigravity/brain/conv-1/.system_generated/logs/transcript.jsonl", [
            {"source": "USER_EXPLICIT", "type": "USER_INPUT", "created_at": "2026-12-03T01:30:00Z", "content": "<USER_REQUEST>OLED 屏幕护眼吗</USER_REQUEST><ADDITIONAL_METADATA>x</ADDITIONAL_METADATA>"},
            {"source": "MODEL", "type": "PLANNER_RESPONSE", "created_at": "2026-12-03T01:30:05Z", "content": "看 PWM 频率", "tool_calls": [{"name": "search_web", "args": {"query": "\"oled pwm\""}}]},
        ])
        self.env = {k: v for k, v in os.environ.items() if not re.match(r"^(CLAUDE|CODEX_|CROSS_AI_)", k)}
        self.env.update(HOME=str(h), CROSS_AI_HOME=str(h / ".cross-ai"))
        self.chats = h / ".cross-ai" / "chats"

    def tearDown(self):
        self.tmp.cleanup()

    def sync(self, *args, stdin="", env_extra=None):
        p = subprocess.run([sys.executable, str(SYNC), *args], input=stdin, capture_output=True, text=True,
                           env=dict(self.env, **(env_extra or {})), cwd=self.home, timeout=60)
        self.assertEqual(p.returncode, 0, p.stderr)
        return p.stdout

    def test_exports_all_three_and_recent(self):
        res = json.loads(self.sync("once"))
        self.assertEqual((res["Claude"], res["Codex"], res["Antigravity"]), (2, 1, 1))
        claude = next((self.chats / "claude").glob("*_c1.md")).read_text()
        self.assertIn("[已隐去]", claude)
        self.assertNotIn("sk-ant-", claude)
        codex = next((self.chats / "codex").glob("*_0000c0de.md")).read_text()
        self.assertIn("写个排序函数", codex)
        self.assertNotIn("environment_context", codex)
        self.assertIn("> 工具 shell：ls", codex)
        agy = (self.chats / "antigravity" / "INDEX.md").read_text()
        self.assertIn("OLED 屏幕护眼吗", agy)
        recent = (self.chats / "RECENT.md").read_text()
        self.assertIn("帮我看看电路题", recent)
        self.assertIn("写个排序函数", recent)
        # 别的 AI 调过来的会话不算「用户刚聊过」，只出现在自动任务里
        recent_top = recent.split("## 最近的自动任务")[0]
        self.assertNotIn("你正被 Codex", recent_top)

    def test_hooks_inject_only_the_other_two(self):
        self.sync("once")
        out = json.loads(self.sync("hook", "codex", "prompt", stdin=json.dumps({"session_id": "s1"})))
        ctx = out["hookSpecificOutput"]["additionalContext"]
        self.assertIn("帮我看看电路题", ctx)
        self.assertIn("OLED", ctx)
        self.assertNotIn("写个排序函数", ctx)
        # 同一个会话第二次：没有新东西，什么都不输出
        self.assertEqual(self.sync("hook", "codex", "prompt", stdin=json.dumps({"session_id": "s1"})).strip(), "")
        out = json.loads(self.sync("hook", "agy", "pre", stdin=json.dumps({"conversationId": "c9", "lastUserInput": "hi"})))
        self.assertIn("写个排序函数", out["injectSteps"][0]["systemMessage"]["systemMessage"])
        self.assertEqual(self.sync("hook", "agy", "pre", stdin=json.dumps({"conversationId": "c9", "lastUserInput": "hi"})).strip(), "{}")
        self.assertEqual(json.loads(self.sync("hook", "agy", "stop", stdin="{}")), {"decision": "allow"})

    def test_antigravity_cli_conversations_are_exported(self):
        cli = self.home / ".gemini/antigravity-cli/brain"
        jl(cli / "cli-1/.system_generated/logs/transcript.jsonl", [
            {"source": "USER_EXPLICIT", "type": "USER_INPUT", "created_at": "2026-12-03T02:00:00Z", "content": "<USER_REQUEST>命令行里问的问题</USER_REQUEST>"},
            {"source": "MODEL", "type": "PLANNER_RESPONSE", "created_at": "2026-12-03T02:00:05Z", "content": "命令行里的回答"},
        ])
        jl(cli / "cli-2/.system_generated/logs/transcript.jsonl", [
            {"source": "USER_EXPLICIT", "type": "USER_INPUT", "created_at": "2026-12-03T02:10:00Z",
             "content": "<USER_REQUEST>[cross-ai]（给 Antigravity：这次调用不能运行任何终端命令）\n[cross-ai] 你正被 Claude 通过命令行调用</USER_REQUEST>"},
            {"source": "MODEL", "type": "PLANNER_RESPONSE", "created_at": "2026-12-03T02:10:05Z", "content": "OK"},
        ])
        res = json.loads(self.sync("once"))
        self.assertEqual(res["Antigravity"], 3)
        index = (self.chats / "antigravity" / "INDEX.md").read_text()
        self.assertIn("[命令行里问的问题]", index)
        self.assertIn("（自动）[[cross-ai]（给 Antigravity", index)  # cross-ai 自己调过去的不算用户聊的
        self.assertIn("命令行里的回答", (self.chats / "RECENT.md").read_text().split("## 最近的自动任务")[0])

    def test_hook_runs_in_isolated_mode(self):
        p = subprocess.run([sys.executable, "-I", str(SYNC), "hook", "claude", "prompt"], input=json.dumps({"session_id": "iso"}),
                           capture_output=True, text=True, env=self.env, cwd=self.home, timeout=60)
        self.assertEqual(p.returncode, 0, p.stderr)
        ctx = json.loads(p.stdout)["hookSpecificOutput"]["additionalContext"]
        self.assertIn("写个排序函数", ctx)
        self.assertNotIn("帮我看看电路题", ctx)  # 不注入自己这一家

    def test_hooks_silent_inside_cross_ai_callee(self):
        self.sync("once")
        out = self.sync("hook", "claude", "prompt", stdin=json.dumps({"session_id": "s2"}), env_extra={"CROSS_AI_DEPTH": "1"})
        self.assertEqual(out.strip(), "{}")

    def test_install_and_uninstall_keep_existing_hooks(self):
        settings = self.home / ".claude" / "settings.json"
        mine = {"type": "command", "command": "echo mine"}
        settings.write_text(json.dumps({"model": "x", "hooks": {"Stop": [{"matcher": "", "hooks": [mine]}]}}))
        (self.home / ".codex").mkdir(exist_ok=True)
        (self.home / ".gemini" / "config").mkdir(parents=True, exist_ok=True)
        self.sync("install")
        self.sync("install")  # 装两次不重复
        d = json.loads(settings.read_text())
        cmds = [h["command"] for g in d["hooks"]["Stop"] for h in g["hooks"]]
        self.assertEqual(len([c for c in cmds if "ai_sync.py hook" in c]), 1)
        self.assertIn("echo mine", cmds)
        self.assertIn("ai_sync.py hook codex prompt", (self.home / ".codex" / "hooks.json").read_text())
        self.assertIn("cross-ai-sync", json.loads((self.home / ".gemini" / "config" / "hooks.json").read_text()))
        self.assertTrue(list((self.home / ".claude").glob("settings.json.bak-cross-ai-*")))
        self.sync("uninstall")
        d = json.loads(settings.read_text())
        self.assertEqual(d["model"], "x")
        self.assertEqual([h["command"] for g in d["hooks"]["Stop"] for h in g["hooks"]], ["echo mine"])
        self.assertNotIn("UserPromptSubmit", d["hooks"])
        self.assertNotIn("cross-ai-sync", json.loads((self.home / ".gemini" / "config" / "hooks.json").read_text()))

    # ---------------------------------------------------------------- v0.2：交接卡、健康检查、额度提醒
    def run_with_fake_quota(self, args, stdin="", note="QUOTA-NOTE {host}", env_extra=None, code=""):
        """在子进程里塞一个假的 xai_quota 模块再跑 ai_sync.py（真的 xai_quota 在不在都一样）。"""
        prog = textwrap.dedent(f"""
            import runpy, sys, types
            m = types.ModuleType("xai_quota")
            calls = []
            def low_quota_note(host, threshold=None):
                calls.append(host)
                note = {note!r}
                if note == "RAISE":
                    raise RuntimeError("boom")
                return note.format(host=host) if note else None
            def refresh(vendors=None):
                calls.append("refresh")
                if {note!r} == "RAISE":
                    raise RuntimeError("boom")
            m.low_quota_note, m.refresh = low_quota_note, refresh
            sys.modules["xai_quota"] = m
            sys.argv = [{str(SYNC)!r}] + {list(args)!r}
        """) + (code or f"runpy.run_path({str(SYNC)!r}, run_name='__main__')\n")
        p = subprocess.run([sys.executable, "-c", prog], input=stdin, capture_output=True, text=True,
                           env=dict(self.env, **(env_extra or {})), cwd=self.home, timeout=60)
        self.assertEqual(p.returncode, 0, p.stderr)
        return p.stdout

    def test_cards_and_handoff(self):
        self.sync("once")
        card = next((self.chats / "cards" / "claude").glob("*_c1.md")).read_text()
        self.assertTrue(card.startswith("## 交接卡 · Claude · 帮我看看电路题"))
        self.assertIn("- 进展：先看节点电压", card)
        self.assertIn("- 接着聊：`claude --resume c1`", card)
        self.assertNotIn("sk-ant-", card)
        codex = next((self.chats / "cards" / "codex").glob("*_0000c0de.md")).read_text()
        self.assertIn("- 最近跑的命令：`ls`", codex)
        self.assertIn("- 完整记录：~/.cross-ai/chats/codex/", codex)
        handoff = (self.chats / "HANDOFF.md").read_text()
        for want in ("帮我看看电路题", "写个排序函数", "OLED 屏幕护眼吗"):
            self.assertIn(want, handoff)
        self.assertNotIn("你正被 Codex", handoff)  # 只放用户亲自聊的
        self.assertTrue(list((self.chats / "cards" / "claude").glob("*_c2.md")))  # 自动任务也有卡，只是不进 HANDOFF
        # 标题改了：导出文件换名字，旧卡片也跟着删掉
        with (self.home / ".claude/projects/-tmp-p/c1.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps({"type": "custom-title", "customTitle": "改过的标题"}, ensure_ascii=False) + "\n")
        self.sync("once")
        cards = [p.name for p in (self.chats / "cards" / "claude").glob("*_c1.md")]
        self.assertEqual(len(cards), 1)
        self.assertIn("改过的标题", cards[0])
        self.assertEqual(len(list((self.home / ".cross-ai/sync/cards/claude").glob("*_c1.json"))), 1)
        self.assertIn("改过的标题", (self.chats / "HANDOFF.md").read_text())

    def test_old_state_without_cards_gets_cards(self):
        self.sync("once")
        state_file = self.home / ".cross-ai/sync/state.json"
        state = json.loads(state_file.read_text())
        for v in state["Claude"].values():
            v.pop("cv", None)  # 像 v0.1 留下的 state
        state_file.write_text(json.dumps(state))
        for p in (self.chats / "cards" / "claude").glob("*.md"):
            p.unlink()
        (self.home / ".cross-ai/sync/fingerprints.json").unlink()
        res = json.loads(self.sync("once"))
        self.assertEqual(res["Claude"], 2)
        self.assertEqual(len(list((self.chats / "cards" / "claude").glob("*.md"))), 2)
        # 钩子里补卡有时间上限：补不完先不记指纹，下一轮接着补
        for p in (self.chats / "cards" / "claude").glob("*.md"):
            p.unlink()
        for p in (self.home / ".cross-ai/sync/cards/claude").glob("*.json"):
            p.unlink()
        code = textwrap.dedent(f"""
            import json, runpy
            g = runpy.run_path({str(SYNC)!r}, run_name="ai_sync_under_test")
            first = g["sync_once"](wait=1, force=True, backfill=-1)  # 截止时间已过：一个都不补
            fp = json.loads(g["FP_FILE"].read_text())
            second = g["sync_once"](wait=1)  # 没记指纹，所以照样会跑
            print(json.dumps([first, fp, second, json.loads(g["FP_FILE"].read_text()) != []]))
        """)
        p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=self.env, cwd=self.home, timeout=60)
        self.assertEqual(p.returncode, 0, p.stderr)
        first, fp, second, recorded = json.loads(p.stdout)
        self.assertEqual((first["Claude"], first.get("cards_pending"), fp), (0, True, []))
        self.assertEqual((second["Claude"], second.get("cards_pending"), recorded), (2, None, True))
        self.assertEqual(len(list((self.chats / "cards" / "claude").glob("*.md"))), 2)

    def test_hook_injects_at_most_two_cards_within_budget(self):
        long_files = [{"type": "tool_use", "name": "Edit", "input": {"file_path": f"/tmp/p/{'deep/' * 12}file{i}.py"}} for i in range(15)]
        long_cmds = [{"type": "tool_use", "name": "Bash", "input": {"command": f"echo {'y' * 190} {i}"}} for i in range(5)]
        for sid in ("big1", "big2"):
            jl(self.home / f".claude/projects/-tmp-p/{sid}.jsonl", [
                {"type": "user", "timestamp": "2026-12-03T02:00:00Z", "cwd": "/tmp/p", "message": {"content": f"{sid} 的目标 " + "很长" * 150}},
                {"type": "assistant", "timestamp": "2026-12-03T02:00:05Z", "message": {"content": long_files + long_cmds}},
                {"type": "assistant", "timestamp": "2026-12-03T02:00:09Z", "message": {"content": [{"type": "text", "text": "进展" * 400}]}},
                {"type": "user", "timestamp": "2026-12-03T02:01:00Z", "message": {"content": "最后的要求 " + "细节" * 200}},
            ])
        self.sync("once")
        out = json.loads(self.sync("hook", "agy", "pre", stdin=json.dumps({"conversationId": "c1", "lastUserInput": "hi"})))
        msg = out["injectSteps"][0]["systemMessage"]["systemMessage"]
        blocks = msg.split("\n\n")
        cards = [b for b in blocks if b.startswith("## 交接卡")]
        self.assertEqual(len(cards), 2)
        self.assertLessEqual(sum(len(c) for c in cards), 2500)
        self.assertTrue(all(len(c) <= 1500 for c in cards))
        self.assertEqual(len([b for b in blocks if b.startswith("- [")]), 1)  # 第三段照旧给几行摘要
        self.assertTrue(msg.startswith("【cross-ai · Claude / Codex 的最新动态】"))
        out = json.loads(self.sync("hook", "agy", "pre", stdin=json.dumps({"conversationId": "c2", "lastUserInput": "hi"}),
                                   env_extra={"CROSS_AI_LANG": "en"}))
        msg = out["injectSteps"][0]["systemMessage"]["systemMessage"]
        self.assertTrue(msg.startswith("[cross-ai · latest from Claude / Codex]"))
        self.assertEqual(msg.count("## Handoff card · "), 2)

    def corrupt_codex(self, name, size=4000, data=None):
        p = self.home / ".codex/sessions/2026/12/03" / name
        p.parent.mkdir(parents=True, exist_ok=True)
        if data is None:  # 「Codex 改了格式」：都是合法 JSON，但没有一行认得出来
            line = json.dumps({"type": "brand_new_event", "payload": {"text": "x" * 100}}) + "\n"
            data = (line * (size // len(line) + 1)).encode()
        p.write_bytes(data)
        t = time.time() + 60
        os.utime(p, (t, t))
        return p

    def test_health_banner_and_one_time_hook_warning(self):
        bad = self.corrupt_codex("rollout-2026-12-03T05-00-00-11111111-dddd-7000-8000-000000000001.jsonl")
        res = json.loads(self.sync("once"))
        self.assertEqual(res["health"]["Codex"]["reason"], "no_turns")
        recent = (self.chats / "RECENT.md").read_text()
        self.assertTrue(recent.startswith("> ⚠ cross-ai 读不出 Codex 最新的对话记录（解析出 0 个回合；"), recent[:80])
        self.assertIn(bad.name, recent.splitlines()[0])
        self.assertIn("帮我看看电路题", recent)  # 别的照常同步
        status = self.sync("status")
        self.assertIn("⚠ cross-ai 读不出 Codex", status)
        self.assertIn("⚠ cross-ai cannot read the latest Codex transcript (parsed 0 turns;", self.sync("status", env_extra={"CROSS_AI_LANG": "en"}))
        ctx = json.loads(self.sync("hook", "claude", "prompt", stdin=json.dumps({"session_id": "h1"})))["hookSpecificOutput"]["additionalContext"]
        self.assertIn("⚠ cross-ai 读不出 Codex", ctx)
        self.assertIn("ai_sync.py status", ctx)
        # 同一天第二次（换个会话、也有新动态）不再提醒
        jl(self.home / ".gemini/antigravity/brain/conv-2/.system_generated/logs/transcript.jsonl", [
            {"source": "USER_EXPLICIT", "type": "USER_INPUT", "created_at": "2026-12-03T03:00:00Z", "content": "<USER_REQUEST>新问题</USER_REQUEST>"}])
        ctx = json.loads(self.sync("hook", "claude", "prompt", stdin=json.dumps({"session_id": "h2"})))["hookSpecificOutput"]["additionalContext"]
        self.assertIn("新问题", ctx)
        self.assertNotIn("⚠", ctx)
        # 修好了（记录又读得出来）：提醒消失
        jl(bad, [{"type": "event_msg", "timestamp": "2026-12-03T05:00:01Z", "payload": {"type": "item_completed", "item": {
            "type": "UserMessage", "content": [{"type": "text", "text": "修好了 " + "z" * 1200}]}}}])
        res = json.loads(self.sync("once"))
        self.assertNotIn("health", res)
        self.assertFalse((self.chats / "RECENT.md").read_text().startswith(">"))
        self.assertNotIn("⚠", self.sync("status"))
        self.assertNotIn("health", json.loads((self.home / ".cross-ai/sync/state.json").read_text()))

    def test_health_parser_raises_and_unlisted_files(self):
        self.corrupt_codex("rollout-2026-12-03T06-00-00-11111111-dddd-7000-8000-000000000002.jsonl.zst", data=b"not zstd" * 200)
        res = json.loads(self.sync("once"))
        self.assertEqual(res["health"]["Codex"]["reason"], "parse_error")
        self.assertIn("Error(", res["health"]["Codex"]["error"])  # 3.14 起是 ZstdError，之前是 RuntimeError
        self.assertIn("（解析出错：", (self.chats / "RECENT.md").read_text().splitlines()[0])
        # 状态库换了列名：库里有会话，记录文件也在，但一个都列不出来
        db = self.home / ".codex/state_5.sqlite"
        con = sqlite3.connect(str(db))
        con.execute("CREATE TABLE threads (id TEXT, path_v2 TEXT, source TEXT)")
        con.execute("INSERT INTO threads VALUES (?, ?, 'cli')", (UUID, "x"))
        con.commit()
        con.close()
        res = json.loads(self.sync("once"))
        self.assertEqual(res["health"]["Codex"]["reason"], "unlisted")
        self.assertIn("一个会话都列不出来", self.sync("status"))
        # 太小的新文件（刚开的对话）不拿来判断；3 天前的旧文件也不管
        db.unlink()
        for p in (self.home / ".codex/sessions").rglob("*.zst"):
            p.unlink()
        self.corrupt_codex("rollout-2026-12-03T07-00-00-11111111-dddd-7000-8000-000000000003.jsonl", size=200)
        old = self.corrupt_codex("rollout-2026-11-01T07-00-00-11111111-dddd-7000-8000-000000000004.jsonl")
        os.utime(old, (time.time() - 5 * 86400,) * 2)
        res = json.loads(self.sync("once"))
        self.assertNotIn("health", res)

    def test_quota_note_in_hook(self):
        self.sync("once")
        out = json.loads(self.run_with_fake_quota(["hook", "claude", "prompt"], stdin=json.dumps({"session_id": "q1"})))
        ctx = out["hookSpecificOutput"]["additionalContext"]
        self.assertIn("写个排序函数", ctx)
        self.assertTrue(ctx.endswith("QUOTA-NOTE claude"))
        # 没有新动态时也要提醒额度
        out = json.loads(self.run_with_fake_quota(["hook", "claude", "prompt"], stdin=json.dumps({"session_id": "q1"})))
        self.assertEqual(out["hookSpecificOutput"]["additionalContext"], "QUOTA-NOTE claude")
        out = json.loads(self.run_with_fake_quota(["hook", "agy", "pre"], stdin=json.dumps({"conversationId": "q2", "lastUserInput": "a"})))
        self.assertTrue(out["injectSteps"][0]["systemMessage"]["systemMessage"].endswith("QUOTA-NOTE agy"))
        # 额度模块出错、返回 None：钩子照常
        out = json.loads(self.run_with_fake_quota(["hook", "codex", "prompt"], stdin=json.dumps({"session_id": "q3"}), note="RAISE"))
        self.assertNotIn("QUOTA", out["hookSpecificOutput"]["additionalContext"])
        self.assertEqual(self.run_with_fake_quota(["hook", "codex", "prompt"], stdin=json.dumps({"session_id": "q3"}), note="").strip(), "")
        # 被 cross-ai 调起的子进程：什么都不加
        self.assertEqual(self.run_with_fake_quota(["hook", "claude", "prompt"], stdin=json.dumps({"session_id": "q4"}),
                                                  env_extra={"CROSS_AI_DEPTH": "1"}).strip(), "{}")

    def test_watch_refreshes_quota_at_most_every_ten_minutes(self):
        code = textwrap.dedent(f"""
            g = runpy.run_path({str(SYNC)!r}, run_name="ai_sync_under_test")
            last = g["maybe_refresh_quota"](0.0, now=1000.0)
            last = g["maybe_refresh_quota"](last, now=1500.0)
            last = g["maybe_refresh_quota"](last, now=1601.0)
            print(json.dumps([calls.count("refresh"), last]))
        """)
        out = self.run_with_fake_quota([], code="import json\n" + code)
        self.assertEqual(json.loads(out), [2, 1601.0])
        out = self.run_with_fake_quota([], note="RAISE", code="import json\n" + code)  # refresh 出错不影响循环
        self.assertEqual(json.loads(out), [2, 1601.0])
        missing = textwrap.dedent(f"""
            import json, runpy, sys
            sys.modules["xai_quota"] = None  # 模块不存在
            g = runpy.run_path({str(SYNC)!r}, run_name="ai_sync_under_test")
            print(json.dumps([g["maybe_refresh_quota"](0.0, now=1000.0), g["quota_note"]("claude")]))
        """)
        p = subprocess.run([sys.executable, "-c", missing], capture_output=True, text=True, env=self.env, cwd=self.home, timeout=60)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(json.loads(p.stdout), [1000.0, ""])


if __name__ == "__main__":
    unittest.main()
