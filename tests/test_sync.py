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

    def test_standing_rule_index_survives_quiet_sessions(self):
        index = self.home / ".cross-ai/memory/INDEX.md"
        index.parent.mkdir(parents=True)
        index.write_text("PRIVATE BODY")
        os.utime(index, (1, 1))
        for sid in ("first", "second"):
            payload = json.dumps({"session_id": sid})
            first = self.sync("hook", "codex", "prompt", stdin=payload)
            self.assertIn("memory/INDEX.md", first)
            self.assertNotIn("PRIVATE BODY", first)
            self.assertNotIn("memory/INDEX.md", self.sync("hook", "codex", "prompt", stdin=payload))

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
        long_files = [{"type": "tool_use", "name": "Edit", "input": {"file_path": f"/work/p/{'deep/' * 12}file{i}.py"}} for i in range(15)]
        long_cmds = [{"type": "tool_use", "name": "Bash", "input": {"command": f"echo {'y' * 190} {i}"}} for i in range(5)]
        for sid in ("big1", "big2"):
            jl(self.home / f".claude/projects/-tmp-p/{sid}.jsonl", [
                {"type": "user", "timestamp": "2026-12-03T02:00:00Z", "cwd": "/work/p", "message": {"content": f"{sid} 的目标 " + "很长" * 150}},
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

    # ---------------------------------------------------------------- v0.2b：库函数、记忆、摘要文件、安装选项
    def run_lib(self, body, env_extra=None):
        """在子进程里把 ai_sync.py 当库 import 进来（g 是模块自己的全局变量：改了 g 里的函数，模块里的调用也跟着变；
        runpy.run_path 返回的只是一份拷贝），跑 body，body 最后 print 一行 JSON。"""
        code = textwrap.dedent(f"""
            import importlib.util, json, sys
            spec = importlib.util.spec_from_file_location("ai_sync", {str(SYNC)!r})
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            g = vars(mod)
        """) + textwrap.dedent(body)
        p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                           env=dict(self.env, **(env_extra or {})), cwd=self.home, timeout=60)
        self.assertEqual(p.returncode, 0, p.stderr)
        return json.loads(p.stdout.strip().splitlines()[-1])

    def config(self, **cfg):
        path = self.home / ".cross-ai" / "config.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(cfg))

    def memory(self, path, text, age=0.0):
        path = self.home / path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        t = time.time() - age
        os.utime(path, (t, t))
        return path

    def test_hook_context_library_api(self):
        self.sync("once")
        res = self.run_lib("""
            first = g["hook_context"]("codex", "prompt", {"session_id": "lib1"})
            again = g["hook_context"]("codex", "prompt", {"session_id": "lib1"}, sync=False)
            stop = g["hook_context"]("agy", "stop", {"conversationId": "c"})
            pre = g["hook_context"]("agy", "pre", {"conversationId": "c", "lastUserInput": "x"})
            dup = g["hook_context"]("agy", "pre", {"conversationId": "c", "lastUserInput": "x"})
            outs = [g["format_hook_output"](h, e, m) for h, e, m in (("claude", "prompt", "M"), ("codex", "prompt", None),
                    ("claude", "prompt", None), ("agy", "pre", "M"), ("agy", "pre", None), ("agy", "stop", None))]
            try:
                g["hook_context"]("gemini", "prompt", {})
                bad = "no error"
            except ValueError:
                bad = "ValueError"
            print(json.dumps([first, again, stop, pre, dup, outs, bad]))
        """)
        first, again, stop, pre, dup, outs, bad = res
        self.assertIn("帮我看看电路题", first)  # Claude 的交接卡
        self.assertIn("OLED", first)
        self.assertNotIn("写个排序函数", first)  # 不附自己这一家
        self.assertEqual((again, stop, dup), (None, None, None))
        self.assertIn("写个排序函数", pre)
        self.assertEqual(json.loads(outs[0])["hookSpecificOutput"]["additionalContext"], "M")
        self.assertEqual(outs[1:3], ["", "{}"])
        self.assertEqual(json.loads(outs[3])["injectSteps"][0]["systemMessage"]["systemMessage"], "M")
        self.assertEqual(outs[4:], ["{}", '{"decision": "allow"}'])
        self.assertEqual(bad, "ValueError")
        # 被 cross-ai 调起的子进程里：None，而且不同步（不写任何东西）
        data_dir = self.home / ".cross-ai"
        before = sorted(str(p) for p in data_dir.rglob("*"))
        res = self.run_lib("""
            print(json.dumps(g["hook_context"]("claude", "prompt", {"session_id": "deep"})))
        """, env_extra={"CROSS_AI_DEPTH": "2"})
        self.assertIsNone(res)
        self.assertEqual(sorted(str(p) for p in data_dir.rglob("*")), before)

    def test_peer_memories_in_hooks_and_recent(self):
        h = self.home
        self.memory(".claude/projects/-tmp-p/memory/MEMORY.md", "- [prefers short answers](short.md)\n")  # 索引：不算
        self.memory(".claude/projects/-tmp-p/memory/short.md",
                    "---\nname: short\ndescription: 用户喜欢短回答 key=sk-ant-abcdefghijklmnopqrstuvwxyz\ntype: feedback\n---\n正文\n")
        self.memory(".claude/projects/-tmp-p/memory/plain.md", "\n\n# 每周一交作业\n细节\n", age=60)
        self.memory(".claude/projects/-tmp-p/memory/old.md", "三天前的记忆\n", age=3 * 86400)
        (h / ".codex").mkdir(exist_ok=True)
        self.memory(".codex/memories/rollout_summaries/r1.md", "Codex 记下：构建要先跑 make gen\n", age=120)
        self.memory(".codex/memories/raw_memories.md", "待整理的原料\n")  # 默认不算
        self.memory("notes/agy-mem/oled.md", "OLED 偏好：开深色模式\n", age=30)
        self.config(memory_globs={"agy": ["~/notes/agy-mem/*.md"], "Codex": ["$CODEX_HOME/memories/**/*.md", "!raw_memories.md"]})
        self.sync("once")
        recent = (self.chats / "RECENT.md").read_text()
        section = recent.split("## 最近 48 小时新增的记忆\n\n")[1].split("\n\n")[0].splitlines()
        self.assertEqual(len(section), 4, section)
        self.assertTrue(section[0].startswith("- [Claude "), section)  # 新的在前
        self.assertIn("~/.claude/projects/-tmp-p/memory/short.md：用户喜欢短回答 key=[已隐去]", section[0])
        self.assertTrue(any("[Antigravity " in l and "~/notes/agy-mem/oled.md：OLED 偏好：开深色模式" in l for l in section))
        self.assertTrue(any("plain.md：每周一交作业" in l for l in section))
        self.assertTrue(any("[Codex " in l and "rollout_summaries/r1.md：Codex 记下" in l for l in section))
        for absent in ("MEMORY.md", "old.md", "raw_memories", "sk-ant-"):
            self.assertNotIn(absent, recent)
        self.assertLess(recent.index("新增的记忆"), recent.index("## 最近的自动任务"))
        # 钩子：只附另外两家的，最多 3 条
        ctx = json.loads(self.sync("hook", "codex", "prompt", stdin=json.dumps({"session_id": "m1"})))["hookSpecificOutput"]["additionalContext"]
        mem_lines = [l for l in ctx.splitlines() if "新增记忆" in l]
        self.assertEqual(len(mem_lines), 3)
        self.assertTrue(mem_lines[0].startswith("- [Claude 新增记忆 "))
        self.assertIn("] short.md：用户喜欢短回答", mem_lines[0])
        self.assertIn("- [Antigravity 新增记忆 ", ctx)
        self.assertNotIn("[Codex 新增记忆", ctx)
        self.assertIn("对话和新增的记忆", ctx.splitlines()[1])
        ctx = json.loads(self.sync("hook", "claude", "prompt", stdin=json.dumps({"session_id": "m2"})))["hookSpecificOutput"]["additionalContext"]
        self.assertIn("[Codex 新增记忆", ctx)
        self.assertNotIn("[Claude 新增记忆", ctx)
        out = json.loads(self.sync("hook", "agy", "pre", stdin=json.dumps({"conversationId": "m3", "lastUserInput": "x"}),
                                   env_extra={"CROSS_AI_LANG": "en"}))
        self.assertIn("- [Claude new memory ", out["injectSteps"][0]["systemMessage"]["systemMessage"])
        # 同一段对话再来一次：没新东西；之后只多了一条记忆（对话没变）：只附它，指纹也认得出记忆变了
        self.assertEqual(self.sync("hook", "codex", "prompt", stdin=json.dumps({"session_id": "m1"})).strip(), "")
        time.sleep(0.05)
        self.memory(".claude/projects/-tmp-p/memory/new.md", "刚记下的\n")
        ctx = json.loads(self.sync("hook", "codex", "prompt", stdin=json.dumps({"session_id": "m1"})))["hookSpecificOutput"]["additionalContext"]
        self.assertIn("new.md：刚记下的", ctx)
        self.assertIn("新增的记忆", ctx.splitlines()[1])
        self.assertNotIn("交接卡", ctx)
        self.assertIn("new.md：刚记下的", (self.chats / "RECENT.md").read_text())
        # 配成空列表就关掉这一家
        self.config(memory_globs={"claude": [], "codex": [], "agy": []})
        self.assertEqual(json.loads(self.sync("once"))["changed"], True)
        self.assertNotIn("新增的记忆", (self.chats / "RECENT.md").read_text())

    def test_digest_files(self):
        self.config(digest={"claude": "~/.claude/rules/cross-ai-recent.md", "agy": "$HOME/.gemini/config/rules/cross-ai-recent.md"})
        self.memory(".claude/projects/-tmp-p/memory/short.md", "Claude 的记忆\n")
        self.sync("once")
        claude = (self.home / ".claude/rules/cross-ai-recent.md").read_text()
        agy = (self.home / ".gemini/config/rules/cross-ai-recent.md").read_text()
        self.assertTrue(claude.startswith("<!-- cross-ai:digest"))
        self.assertIn("# Codex / Antigravity 最近在聊什么", claude)
        for want in ("写个排序函数", "OLED 屏幕护眼吗", "完整记录：~/.cross-ai/chats/codex/"):
            self.assertIn(want, claude)
        self.assertNotIn("帮我看看电路题", claude)  # 自己这一家不放
        self.assertNotIn("Claude 的记忆", claude)
        self.assertTrue(agy.startswith("---\ntrigger: always_on\ndescription: "))
        self.assertNotIn(": ", agy.split("\n")[2][len("description: "):])  # YAML 里不能再有「: 」
        self.assertIn("\n---\n\n<!-- cross-ai:digest", agy)
        self.assertIn("帮我看看电路题", agy)
        self.assertIn("写个排序函数", agy)
        self.assertNotIn("OLED", agy)
        self.assertIn("~/.claude/projects/-tmp-p/memory/short.md：Claude 的记忆", agy)
        self.assertNotIn("你正被 Codex", agy)  # 只放用户亲自聊的
        # 删掉了：没有新动态也会补回来；同名的别人的文件不覆盖
        (self.home / ".claude/rules/cross-ai-recent.md").unlink()
        self.assertEqual(json.loads(self.sync("once"))["changed"], True)
        self.assertTrue((self.home / ".claude/rules/cross-ai-recent.md").exists())
        self.config(digest={"claude": "~/.claude/rules/mine.md"})
        mine = self.home / ".claude/rules/mine.md"
        mine.write_text("我自己的规则\n")
        (self.home / ".cross-ai/sync/fingerprints.json").unlink()  # 让这一轮真的同步
        p = subprocess.run([sys.executable, str(SYNC), "once"], capture_output=True, text=True, env=self.env, timeout=60)
        self.assertEqual(mine.read_text(), "我自己的规则\n")
        self.assertIn("不是 cross-ai 写的", p.stderr)
        # 很多很长的对话：每份都不超过约 6 KB
        self.config(digest={"claude": "~/.claude/rules/cross-ai-recent.md", "agy": "~/.gemini/config/rules/cross-ai-recent.md"})
        for i in range(10):
            jl(self.home / f".codex/sessions/2026/12/04/rollout-2026-12-04T0{i}-00-00-44444444-aaaa-7000-8000-00000000000{i}.jsonl", [
                {"type": "session_meta", "timestamp": "2026-12-04T01:20:00Z", "payload": {"cwd": f"/work/{'long-dir-' * 8}{i}"}},
                {"type": "event_msg", "timestamp": "2026-12-04T01:20:01Z", "payload": {"type": "item_completed", "item": {
                    "type": "UserMessage", "content": [{"type": "text", "text": f"问题{i} " + "很长的问题" * 80}]}}},
                {"type": "event_msg", "timestamp": "2026-12-04T01:20:10Z", "payload": {"type": "item_completed", "item": {
                    "type": "AgentMessage", "content": [{"type": "Text", "text": "很长的回答" * 100}]}}},
            ])
        for i in range(10):
            self.memory(f".claude/projects/-tmp-p/memory/m{i}.md", f"记忆{i} " + "内容" * 80 + "\n")
        self.sync("once")
        for path in (self.home / ".claude/rules/cross-ai-recent.md", self.home / ".gemini/config/rules/cross-ai-recent.md"):
            text = path.read_text()
            self.assertLessEqual(len(text.encode("utf-8")), 6000, path)
            self.assertIn("## 最近的对话", text)
            self.assertGreaterEqual(text.count("完整记录："), 2)
        self.assertIn("新增的记忆", (self.home / ".gemini/config/rules/cross-ai-recent.md").read_text())

    def test_install_digest_home_python_and_uninstall(self):
        (self.home / ".codex").mkdir(exist_ok=True)
        (self.home / ".gemini" / "config").mkdir(parents=True, exist_ok=True)
        data = self.home / "my data"  # 带空格：命令里要正确加引号
        env = {k: v for k, v in self.env.items() if k != "CROSS_AI_HOME"}
        run = lambda *a: subprocess.run([sys.executable, str(SYNC), *a], capture_output=True, text=True, env=env, cwd=self.home, timeout=60)
        p = run("install", "--digest", "--home", str(data), "--python", sys.executable)
        self.assertEqual(p.returncode, 0, p.stderr)
        cfg = json.loads((data / "config.json").read_text())
        self.assertEqual(cfg["digest"], {"claude": "~/.claude/rules/cross-ai-recent.md", "agy": "~/.gemini/config/rules/cross-ai-recent.md"})
        self.assertFalse((self.home / ".cross-ai").exists())  # 全都写到 --home 那里
        self.assertTrue((data / "chats/RECENT.md").exists())
        self.assertIn("写个排序函数", (self.home / ".claude/rules/cross-ai-recent.md").read_text())
        self.assertIn("帮我看看电路题", (self.home / ".gemini/config/rules/cross-ai-recent.md").read_text())
        settings = json.loads((self.home / ".claude/settings.json").read_text())
        cmd = settings["hooks"]["UserPromptSubmit"][0]["hooks"][0]["command"]
        self.assertTrue(cmd.startswith(f"/usr/bin/env 'CROSS_AI_HOME={data}' "), cmd)
        self.assertIn(" -I ", cmd)
        self.assertTrue(cmd.endswith("ai_sync.py hook claude prompt"), cmd)
        agy_cmd = json.loads((self.home / ".gemini/config/hooks.json").read_text())["cross-ai-sync"]["PreInvocation"][0]["command"]
        self.assertIn(f"'CROSS_AI_HOME={data}'", agy_cmd)
        # 钩子命令照原样交给 shell 跑：读写的是 --home 那个目录
        hp = subprocess.run(cmd, shell=True, input=json.dumps({"session_id": "home1"}), capture_output=True, text=True,
                            env=env, cwd=self.home, timeout=60)
        self.assertEqual(hp.returncode, 0, hp.stderr)
        self.assertIn("写个排序函数", json.loads(hp.stdout)["hookSpecificOutput"]["additionalContext"])
        self.assertIn("claude:home1", json.loads((data / "sync/hook_watermarks.json").read_text()))
        # 再装一次（不带 --home）：旧的钩子被认出来换掉，不会重复；已有的 digest 配置不动
        (data / "config.json").write_text(json.dumps({"digest": {"claude": "~/x.md"}}))
        p = subprocess.run([sys.executable, str(SYNC), "install", "--digest"], capture_output=True, text=True,
                           env=dict(env, CROSS_AI_HOME=str(data)), cwd=self.home, timeout=60)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("已经配了 digest", p.stdout)
        settings = json.loads((self.home / ".claude/settings.json").read_text())
        cmds = [h["command"] for g in settings["hooks"]["UserPromptSubmit"] for h in g["hooks"]]
        self.assertEqual(len(cmds), 1)
        self.assertIn(f"CROSS_AI_HOME={data}", cmds[0])  # 环境变量里的 CROSS_AI_HOME 也写进去
        # uninstall：钩子、install 写的摘要文件、默认的 digest 配置都去掉；别人的文件不碰
        (data / "config.json").write_text(json.dumps({"digest": {"claude": "~/.claude/rules/cross-ai-recent.md",
                                                                 "agy": "~/.gemini/config/rules/cross-ai-recent.md"}, "lang": "zh"}))
        (self.home / ".gemini/config/rules/cross-ai-recent.md").write_text("别人写的\n")
        p = run("uninstall", "--home", str(data))
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertFalse((self.home / ".claude/rules/cross-ai-recent.md").exists())
        self.assertEqual((self.home / ".gemini/config/rules/cross-ai-recent.md").read_text(), "别人写的\n")
        self.assertEqual(json.loads((data / "config.json").read_text()), {"lang": "zh"})
        self.assertNotIn("ai_sync.py", (self.home / ".claude/settings.json").read_text())
        self.assertNotIn("cross-ai-sync", (self.home / ".gemini/config/hooks.json").read_text())
        # 找不到的 --python：报错退出，什么都不改
        p = run("install", "--python", str(self.home / "no-such-python"))
        self.assertNotEqual(p.returncode, 0)
        self.assertNotIn("ai_sync.py", (self.home / ".claude/settings.json").read_text())

    def test_daemon_files_per_platform(self):
        # 第二道保险：PATH 最前面放一个假的 launchctl，万一桩没换上也碰不到真的 launchd
        fake = self.home / "fake-bin"
        fake.mkdir()
        (fake / "launchctl").write_text(f"#!/bin/sh\necho \"$@\" >> {self.home / 'launchctl.log'}\n")
        (fake / "launchctl").chmod(0o755)
        res = self.run_lib("""
            import plistlib
            calls = []
            g["_launchctl"] = lambda *a: calls.append(list(a))  # 不碰真的 launchd
            out = {}
            out["mac"] = g["install_daemon"]("/opt/py 3/bin/python3", "/data/x home", platform="darwin")
            plist = plistlib.loads(g["PLIST"].read_bytes())
            out["mac_again"] = g["install_daemon"]("/usr/bin/python3", None, platform="darwin")
            plist2 = plistlib.loads(g["PLIST"].read_bytes())
            out["mac_rm"] = g["install_daemon"]("/usr/bin/python3", None, remove=True, platform="darwin")
            out["mac_rm_again"] = g["install_daemon"]("/usr/bin/python3", None, remove=True, platform="darwin")
            out["linux"] = g["install_daemon"]("/opt/$py/python3", "/data/50% $home", platform="linux")
            unit = g["SYSTEMD_UNIT"].read_text()
            out["linux_rm"] = g["install_daemon"]("/usr/bin/python3", None, remove=True, platform="linux")
            out["win"] = g["install_daemon"]("C:/Py/python.exe", "C:/data", platform="win32")
            out["win_rm"] = g["install_daemon"]("C:/Py/python.exe", None, remove=True, platform="win32")
            print(json.dumps([out, plist, plist2, [c[0] for c in calls], g["PLIST"].exists(), unit, str(g["SYNC_DIR"]), str(g["SCRIPT"])]))
        """, env_extra={"PATH": f"{fake}{os.pathsep}{self.env.get('PATH', '')}"})
        self.assertFalse((self.home / "launchctl.log").exists())  # 全被桩接住了
        out, plist, plist2, calls, plist_left, unit, sync_dir, script = res
        self.assertEqual(plist["Label"], "com.cross-ai.sync")
        self.assertEqual(plist["ProgramArguments"], ["/opt/py 3/bin/python3", "-I", script, "watch"])
        env = plist["EnvironmentVariables"]
        self.assertEqual(env["CROSS_AI_HOME"], "/data/x home")
        self.assertTrue(env["PATH"].startswith(str(fake)))  # 带上安装时的 PATH：launchd 默认的找不到 zstd、agy 这些
        self.assertEqual(plist["StandardErrorPath"], sync_dir + "/watch.log")
        self.assertTrue(plist["KeepAlive"] and plist["RunAtLoad"])
        self.assertEqual(list(plist2["EnvironmentVariables"]), ["PATH"])  # 没给 --home 就不写 CROSS_AI_HOME
        self.assertEqual(calls, ["bootstrap", "bootout", "bootstrap", "bootout"])  # 重装先卸再装；卸掉时只卸一次
        self.assertFalse(plist_left)
        self.assertEqual(out["mac_rm_again"], [])
        self.assertIn('ExecStart="/opt/$$py/python3" "-I" "' + script + '" "watch"', unit)  # ExecStart 里 $ 写成 $$
        self.assertIn("Restart=always", unit)
        self.assertIn('Environment="CROSS_AI_HOME=/data/50%% $home"', unit)  # systemd 里 % 要写成 %%
        self.assertIn('Environment="PATH=' + str(fake), unit)
        self.assertIn("WantedBy=default.target", unit)
        self.assertIn("systemctl --user daemon-reload && systemctl --user enable --now cross-ai-sync.service", "\n".join(out["linux"]))
        self.assertIn("systemctl --user disable --now cross-ai-sync.service", "\n".join(out["linux_rm"]))
        self.assertIn("~/.config/systemd/user/cross-ai-sync.service", "\n".join(out["linux_rm"]))
        win = "\n".join(out["win"])
        self.assertIn('setx CROSS_AI_HOME "C:/data" && schtasks /Create /F /SC ONLOGON /TN cross-ai-sync /TR', win)
        self.assertIn('\\"C:/Py/python.exe\\" -I', win)
        self.assertIn("schtasks /Delete /F /TN cross-ai-sync", "\n".join(out["win_rm"]))

    def test_shell_path_never_puts_tilde_in_quotes(self):
        res = self.run_lib(f"""
            h = {str(self.home)!r}
            print(json.dumps([g["shell_path"](h + "/a/b.py"), g["shell_path"](h + "/My Docs/b.py"),
                              g["shell_path"](h + "/we$ird dir/x"), g["shell_path"]("/opt/x y/z")]))
        """)
        self.assertEqual(res, ["~/a/b.py", '"$HOME/My Docs/b.py"', f"'{self.home}/we$ird dir/x'", "'/opt/x y/z'"])


if __name__ == "__main__":
    unittest.main()
