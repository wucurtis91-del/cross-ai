"""cross-ai sync 的回归测试：钩子在各种意外情况下（配置写错、锁被占着、记录很大、编码不对、记录里有怪字符）
照样快速返回、不漏也不重复附别家的新动态、不泄露密钥。数据全是编出来的，跑在临时 HOME 里。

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

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
SYNC = ROOT / "sync" / "ai_sync.py"
CROSS_AI = ROOT / "skills" / "cross-ai" / "scripts" / "cross_ai.py"
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(ROOT / "skills" / "cross-ai" / "scripts"))
import sync_fixtures as fx  # noqa: E402
import xai_common as xc  # noqa: E402

CODEX_ROLLOUT = f".codex/sessions/2026/12/03/rollout-2026-12-03T01-20-00-{fx.UUID}.jsonl"
TOKEN = "ghp_" + "Z" * 36  # 编出来的、格式像 GitHub 令牌的字符串


def codex_line(kind, text, ts="2026-12-03T02:00:00Z"):
    return json.dumps({"type": "event_msg", "timestamp": ts, "payload": {"type": "item_completed", "item": {
        "type": kind, "content": [{"type": "text" if kind == "UserMessage" else "Text", "text": text}]}}}, ensure_ascii=False) + "\n"


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        now = time.time()
        for i, f in enumerate(fx.basic(self.home)):  # 最近（30 分钟以内）的动态，钩子才会附
            os.utime(f, (now - 300 + i, now - 300 + i))
        self.env = {k: v for k, v in os.environ.items() if not re.match(r"^(CLAUDE|CODEX_|CROSS_AI_|PYTHON)", k)}
        self.env.update(HOME=str(self.home), CROSS_AI_HOME=str(self.home / ".cross-ai"))
        self.data = self.home / ".cross-ai"
        self.chats = self.data / "chats"

    def tearDown(self):
        # 钩子在机器很慢、同步没做完时会开后台的 ai_sync.py once：等它结束再删临时目录
        try:
            pid = int((self.data / "sync" / "background.pid").read_text().strip())
        except (OSError, ValueError):
            pid = 0
        deadline = time.monotonic() + 30
        while pid and xc.pid_alive(pid) and time.monotonic() < deadline:
            time.sleep(0.1)
        self.tmp.cleanup()

    def run_py(self, args, stdin="", env_extra=None, check=True, isolated=False):
        cmd = [sys.executable] + (["-I"] if isolated else []) + [str(a) for a in args]
        data = stdin.encode("utf-8", "surrogatepass") if isinstance(stdin, str) else stdin
        p = subprocess.run(cmd, input=data, capture_output=True, env=dict(self.env, **(env_extra or {})),
                           cwd=self.home, timeout=60)
        if check:
            self.assertEqual(p.returncode, 0, p.stderr.decode("utf-8", "replace"))
        return p

    def sync(self, *args, stdin="", env_extra=None):
        return self.run_py([SYNC, *args], stdin=stdin, env_extra=env_extra).stdout.decode("utf-8")

    def hook(self, host, event, payload, env_extra=None):
        out = self.sync("hook", host, event, stdin=json.dumps(payload), env_extra=env_extra).strip()
        if not out or out == "{}":
            return None
        d = json.loads(out)
        if host == "agy":
            return d["injectSteps"][0]["systemMessage"]["systemMessage"] if "injectSteps" in d else None
        return d["hookSpecificOutput"]["additionalContext"]

    def run_lib(self, body, env_extra=None):
        """子进程里把 ai_sync.py 当库 import 进来（g 是模块自己的全局变量），跑 body，body 最后 print 一行 JSON。"""
        code = textwrap.dedent(f"""
            import importlib.util, json, os, sys, time
            from pathlib import Path
            spec = importlib.util.spec_from_file_location("ai_sync", {str(SYNC)!r})
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            g = vars(mod)
        """) + textwrap.dedent(body)
        p = self.run_py(["-c", code], env_extra=env_extra)
        return json.loads(p.stdout.decode("utf-8").strip().splitlines()[-1])

    def config(self, raw):
        path = self.data / "config.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(raw if isinstance(raw, str) else json.dumps(raw), encoding="utf-8")

    def append_codex(self, text, kind="AgentMessage"):
        with (self.home / CODEX_ROLLOUT).open("a", encoding="utf-8") as fh:
            fh.write(codex_line(kind, text))

    def all_text(self, *roots):
        """这些目录下所有文件的内容和文件名，拼成一大段。"""
        out = []
        for root in roots:
            for p in Path(root).rglob("*"):
                out.append(str(p))
                if p.is_file():
                    out.append(p.read_text(encoding="utf-8", errors="replace"))
        return "\n".join(out)


class ConfigTest(Base):
    """F4 / H5 / C10：config.json 里的值写错类型，钩子照样返回、同步照样进行。"""

    def test_wrong_config_types_never_break_hooks(self):
        for raw in ('{"inject_max_items": "three"}', '{"inject_max_items": 2.5e400}', '{"inject_max_items": [1]}',
                    '{"lang": 1}', '{"lang": ["en"]}', '{"memory_globs": {"claude": 5, "codex": [7, null]}}',
                    '{"digest": {"claude": 5}}', '[1, 2]'):
            with self.subTest(config=raw):
                self.config(raw)
                for p in (self.data / "sync").glob("*.json"):
                    p.unlink()
                p = self.run_py([SYNC, "hook", "claude", "prompt"], stdin=json.dumps({"session_id": raw}), isolated=True)
                ctx = json.loads(p.stdout)["hookSpecificOutput"]["additionalContext"]
                self.assertIn("写个排序函数", ctx)  # 照常同步、照常附上
                p = self.run_py([SYNC, "hook", "agy", "pre"], stdin=json.dumps({"conversationId": raw, "lastUserInput": "x"}), isolated=True)
                self.assertIn("injectSteps", json.loads(p.stdout))
                self.assertIn('"changed"', self.sync("once"))
                self.assertEqual(self.run_py([CROSS_AI, "statusline"], stdin="{}").returncode, 0)  # 状态栏不能变空

    def test_inject_max_items_zero_means_no_conversations(self):
        self.config({"inject_max_items": 0})
        self.assertIsNone(self.hook("claude", "prompt", {"session_id": "z"}))

    def test_scheduled_title_prefixes_as_a_single_string(self):
        fx.jl(self.home / ".claude/projects/-tmp-p/dinner.jsonl", [
            {"type": "user", "timestamp": "2026-12-03T03:00:00Z", "message": {"content": "Dinner plans for Friday"}},
            {"type": "assistant", "timestamp": "2026-12-03T03:00:05Z", "message": {"content": [{"type": "text", "text": "ok"}]}}])
        fx.jl(self.home / ".claude/projects/-tmp-p/daily.jsonl", [
            {"type": "user", "timestamp": "2026-12-03T03:10:00Z", "message": {"content": "Daily report"}},
            {"type": "assistant", "timestamp": "2026-12-03T03:10:05Z", "message": {"content": [{"type": "text", "text": "ok"}]}}])
        self.config({"scheduled_title_prefixes": "Daily"})
        self.sync("once")
        top, auto = (self.chats / "RECENT.md").read_text(encoding="utf-8").split("## 最近的自动任务")
        self.assertIn("Dinner plans", top)  # 不是按字母 D / a / i / l / y 一个个去比
        self.assertIn("Daily report", auto)


class OutputEncodingTest(Base):
    def test_hook_output_is_ascii_json_under_a_latin1_locale(self):
        """H6：标准输出不是 UTF-8（-I 下 PYTHONIOENCODING 不管用）时，钩子照样输出合法 JSON、退出码 0。"""
        env = {"LC_ALL": "en_US.ISO8859-1", "LANG": "en_US.ISO8859-1", "LC_CTYPE": "en_US.ISO8859-1"}
        p = self.run_py([SYNC, "hook", "claude", "prompt"], stdin=json.dumps({"session_id": "enc"}), env_extra=env, isolated=True)
        p.stdout.decode("ascii")  # 纯 ASCII
        self.assertIn("写个排序函数", json.loads(p.stdout)["hookSpecificOutput"]["additionalContext"])
        p = self.run_py([SYNC, "hook", "agy", "pre"], stdin=json.dumps({"conversationId": "enc", "lastUserInput": "é"}),
                        env_extra=env, isolated=True)
        p.stdout.decode("ascii")
        self.assertIn("帮我看看电路题", json.loads(p.stdout)["injectSteps"][0]["systemMessage"]["systemMessage"])


class WatermarkTest(Base):
    def test_update_seen_after_a_skipped_sync_is_still_injected(self):
        """H3 / C3：钩子这次的同步被跳过（state 还旧）、之后才同步进来的别家动态，下一次照样附上。"""
        self.sync("once")
        res = self.run_lib(f"""
            hc = g["hook_context"]
            first = hc("claude", "prompt", {{"session_id": "w1"}}, sync=False)
            with open({str(self.home / CODEX_ROLLOUT)!r}, "a", encoding="utf-8") as fh:
                fh.write({codex_line("AgentMessage", "FINAL-ANSWER")!r})
            time.sleep(0.05)
            second = hc("claude", "prompt", {{"session_id": "w1"}}, sync=False)  # 同步被跳过：state 里还没有
            g["sync_once"](wait=1)
            third = hc("claude", "prompt", {{"session_id": "w1"}}, sync=False)
            fourth = hc("claude", "prompt", {{"session_id": "w1"}}, sync=False)
            print(json.dumps([first, second, third, fourth]))
        """)
        first, second, third, fourth = res
        self.assertIn("写个排序函数", first)
        self.assertIsNone(second)
        self.assertIsNotNone(third)
        self.assertIn("FINAL-ANSWER", third)
        self.assertNotIn("OLED", third)  # 已经附过的不再附
        self.assertIsNone(fourth)

    def test_held_sync_lock_does_not_cause_repeated_injections(self):
        """H4 / C4：同步锁被长时间占着（watch、别家的钩子在同步大记录）时，同一轮里重复触发只附一次。"""
        self.sync("once")
        payload = {"conversationId": "c1", "lastUserInput": "same turn"}
        with xc.locked(self.data / "sync" / "lock", wait=0) as ok:
            self.assertTrue(ok)
            t0 = time.monotonic()
            outs = [self.hook("agy", "pre", payload) for _ in range(3)]
            self.assertLess((time.monotonic() - t0) / 3, 4.0)
        self.assertIn("写个排序函数", outs[0])
        self.assertEqual(outs[1:], [None, None])
        self.assertIsNone(self.hook("agy", "pre", payload))  # 锁放开之后也不再附

    def test_agy_same_text_on_a_new_turn_gets_new_updates(self):
        """C12：用户下一轮又说了同样的话（「继续」），这一轮之间别家的新动态照样附上。"""
        self.sync("once")
        self.assertIn("写个排序函数", self.hook("agy", "pre", {"conversationId": "t", "lastUserInput": "继续"}))
        self.assertIsNone(self.hook("agy", "pre", {"conversationId": "t", "lastUserInput": "继续"}))  # 同一轮
        self.assertIsNone(self.hook("agy", "stop", {"conversationId": "t"}))
        self.append_codex("PEER-NEW")
        out = self.hook("agy", "pre", {"conversationId": "t", "lastUserInput": "继续"})
        self.assertIsNotNone(out)
        self.assertIn("PEER-NEW", out)

    def test_watermarks_keep_no_prompt_text(self):
        """H8：lastUserInput 只记哈希：贴进来的长日志不会存进水位文件；落单的代理字符也不出错。"""
        self.sync("once")
        text = "SECRET-PROMPT " + "x" * 200000 + " \ud83d"
        self.assertIn("写个排序函数", self.hook("agy", "pre", {"conversationId": "big", "lastUserInput": text}))
        wm = (self.data / "sync" / "hook_watermarks.json").read_text(encoding="utf-8")
        self.assertNotIn("SECRET-PROMPT", wm)
        self.assertLess(len(wm), 5000)
        self.assertIsNone(self.hook("agy", "pre", {"conversationId": "big", "lastUserInput": text}))  # 同一轮照样认得出


class HookBudgetTest(Base):
    def big_claude_session(self, name="big", n=400):
        rows = [{"type": "user", "timestamp": "2026-12-03T04:00:00Z", "cwd": "/tmp/big", "message": {"content": "大记录里的问题"}}]
        rows += [{"type": "assistant", "timestamp": "2026-12-03T04:00:05Z", "message": {"content": [{"type": "text", "text": "段落 " * 50}]}}] * n
        p = fx.jl(self.home / f".claude/projects/-tmp-big/{name}.jsonl", rows)
        os.utime(p, (time.time() - 10,) * 2)
        return p

    def test_hook_defers_big_transcripts_and_has_a_time_budget(self):
        """H1：钩子里不解析大记录（交给后台的 once），同步有时间上限；后台的 once 再把它补上。"""
        big = self.big_claude_session()
        res = self.run_lib(f"""
            g["HOOK_MAX_BYTES"] = {big.stat().st_size - 1}
            spawned = []
            g["spawn_background_sync"] = lambda: spawned.append(1) or True
            ctx = g["hook_context"]("codex", "prompt", {{"session_id": "b1"}})
            exported = sorted(g["read_json"](g["STATE"]).get("Claude", {{}}))
            later = g["sync_once"](wait=1, backfill=None)  # 后台的 ai_sync.py once
            after = sorted(g["read_json"](g["STATE"]).get("Claude", {{}}))
            g["HOOK_SYNC_SECONDS"] = 0
            Path({str(self.home / ".claude/projects/-tmp-p/c1.jsonl")!r}).touch()
            budget = g["hook_sync"]()
            print(json.dumps([ctx, len(spawned), exported, later.get("Claude"), after, budget]))
        """)
        ctx, spawned, exported, later, after, budget = res
        self.assertIn("帮我看看电路题", ctx)  # 小的照常同步、照常附上
        self.assertNotIn("big", exported)
        self.assertGreaterEqual(spawned, 1)
        self.assertEqual(later, 1)
        self.assertIn("big", after)
        self.assertTrue(budget.get("cards_pending"))  # 超时：没做完的下次接着做
        self.assertGreaterEqual(spawned, 1)

    def test_progress_is_saved_when_a_sync_is_interrupted(self):
        """H2：同步途中定期存 state：被打断（钩子超时被杀）也不用从头再来。"""
        for i in range(4):
            fx.jl(self.home / f".claude/projects/-tmp-more/m{i}.jsonl", [
                {"type": "user", "timestamp": "2026-12-03T05:00:00Z", "message": {"content": f"问题 {i}"}}])
        res = self.run_lib("""
            g["STATE_SAVE_SECONDS"] = 0
            orig, calls = g["export"], []
            def export(kind, src, s=None):
                calls.append(1)
                if len(calls) == 4:
                    raise KeyboardInterrupt  # 像被杀掉一样，不走 except Exception
                return orig(kind, src, s)
            g["export"] = export
            try:
                g["sync_once"](wait=1, backfill=None)
            except KeyboardInterrupt:
                pass
            print(json.dumps(sum(len(g["read_json"](g["STATE"]).get(k, {})) for k in g["KINDS"])))
        """)
        self.assertGreaterEqual(res, 3)


class BrokenTranscriptTest(Base):
    def test_lone_surrogate_does_not_block_export(self):
        """H7：Claude 记录里落单的 UTF-16 代理字符（截断的 emoji）不让这段对话导不出来。"""
        path = self.home / ".claude/projects/-tmp-p/sur.jsonl"
        path.write_text(
            '{"type": "user", "timestamp": "2026-12-03T06:00:00Z", "message": {"content": "hello \\ud83d truncated"}}\n'
            '{"type": "assistant", "timestamp": "2026-12-03T06:00:05Z", "message": {"content": [{"type": "text", "text": "body \\udc00 end"}]}}\n',
            encoding="utf-8")
        p = self.run_py([SYNC, "once"])
        self.assertNotIn("UnicodeEncodeError", p.stderr.decode("utf-8", "replace"))
        state = json.loads((self.data / "sync" / "state.json").read_text(encoding="utf-8"))
        self.assertIn("sur", state["Claude"])
        md = (self.chats / "claude" / state["Claude"]["sur"]["file"]).read_text(encoding="utf-8")
        self.assertIn("hello", md)
        self.assertIn("end", md)

    def test_export_failures_are_reported_and_not_retried_every_round(self):
        """H7：导出失败的会话进健康检查，文件没变就不在每一轮重新解析。"""
        fx.jl(self.home / ".claude/projects/-tmp-p/fail.jsonl", [
            {"type": "user", "timestamp": "2026-12-03T07:00:00Z", "message": {"content": "要导出失败的对话 " + "z" * 2000}}])
        res = self.run_lib("""
            orig, parsed = g["export"], []
            def export(kind, src, s=None):
                if s and s["id"] == "fail":
                    raise OSError("disk full")
                return orig(kind, src, s)
            g["export"] = export
            parse = g["xt"].parse_session
            def counting(kind, src, meta=None):
                parsed.append(src["id"] if isinstance(src, dict) else src)
                return parse(kind, src, meta)
            g["xt"].parse_session = counting
            first = g["sync_once"](wait=1)
            n1 = parsed.count("fail")
            second = g["sync_once"](wait=1, force=True)
            print(json.dumps([first.get("health"), n1, parsed.count("fail") - n1]))
        """)
        health, n1, n2 = res
        self.assertEqual(health["Claude"]["reason"], "parse_error")
        self.assertIn("disk full", health["Claude"]["error"])
        self.assertEqual((n1, n2), (1, 0))

    def test_card_rebuild_failures_are_not_retried_every_round(self):
        """卡片格式升级后读不了的旧记录（比如后台找不到 zstd 的 .zst）：一小时内不再每轮重试，
        同一种错误一轮只记一行，以前导出的记录照旧列着。"""
        for sid in ("old1", "old2"):
            fx.jl(self.home / f".claude/projects/-tmp-p/{sid}.jsonl", [
                {"type": "user", "timestamp": "2026-12-03T07:00:00Z", "message": {"content": "以前导出过的对话 " + sid}}])
        res = self.run_lib("""
            g["sync_once"](wait=1)
            logs, parsed = [], []
            g["log"] = logs.append
            parse = g["xt"].parse_session
            def failing(kind, src, meta=None):
                sid = src["id"] if isinstance(src, dict) else src
                parsed.append(sid)
                if sid in ("old1", "old2"):
                    raise RuntimeError("needs zstd")
                return parse(kind, src, meta)
            g["xt"].parse_session = failing
            g["CARD_V"] += 1
            g["sync_once"](wait=1, force=True)
            first = [m for m in logs if "needs zstd" in m]
            g["sync_once"](wait=1, force=True)
            state = g["read_json"](g["STATE"])
            listed = sorted(sid for _, sid, _ in g["entries"](state, ["Claude"], with_ids=True))
            print(json.dumps([parsed.count("old1"), parsed.count("old2"), first, len([m for m in logs if "needs zstd" in m]), listed]))
        """)
        n1, n2, first, total, listed = res
        self.assertEqual((n1, n2), (1, 1))  # 第二轮没有再解析
        self.assertEqual(len(first), 1)  # 两个会话、同一种错误：一行
        self.assertIn("2", first[0])
        self.assertIn("old1", first[0])
        self.assertEqual(total, 1)
        self.assertTrue({"old1", "old2"} <= set(listed))  # 以前导出的照旧列着

    def test_codex_thread_opened_but_unused_is_not_a_health_problem(self):
        """C6：刚打开、还没说话的 Codex 对话（只有 session_meta 和设置）不算「Codex 改了格式」。"""
        p = self.home / ".codex/sessions/2026/12/03/rollout-2026-12-03T09-00-00-11111111-eeee-7000-8000-000000000001.jsonl"
        fx.jl(p, [
            {"type": "session_meta", "timestamp": "2026-12-03T09:00:00Z", "payload": {"cwd": "/tmp/q", "base_instructions": {"text": "i" * 9000}}},
            {"type": "event_msg", "timestamp": "2026-12-03T09:00:01Z", "payload": {"type": "thread_settings_applied", "model": "m"}},
        ])
        os.utime(p, (time.time() + 30,) * 2)
        res = json.loads(self.sync("once"))
        self.assertNotIn("health", res)
        self.assertFalse((self.chats / "RECENT.md").read_text(encoding="utf-8").startswith(">"))


class LanguageTest(Base):
    def test_switching_language_rerenders_cards_handoff_and_digest(self):
        """F5：换了界面语言，交接卡、HANDOFF.md 和摘要文件跟着换，不用等记录变化。"""
        self.config({"digest": {"claude": str(self.home / "digest.md")}})
        self.sync("once")
        self.assertTrue((self.chats / "HANDOFF.md").read_text(encoding="utf-8").startswith("# 交接卡"))
        res = json.loads(self.sync("once", env_extra={"CROSS_AI_LANG": "en"}))
        self.assertTrue(res["changed"])
        handoff = (self.chats / "HANDOFF.md").read_text(encoding="utf-8")
        self.assertTrue(handoff.startswith("# Handoff cards"))
        self.assertNotIn("## 交接卡", handoff)
        self.assertEqual(handoff.count("## Handoff card · "), 3)
        for card in (self.chats / "cards").rglob("*.md"):
            self.assertTrue(card.read_text(encoding="utf-8").startswith("## Handoff card · "), card.name)
        self.assertIn("# Recently in", (self.home / "digest.md").read_text(encoding="utf-8"))
        self.sync("once")  # 换回中文
        self.assertNotIn("Handoff card", (self.chats / "HANDOFF.md").read_text(encoding="utf-8"))


class PathTest(Base):
    def test_home_is_abbreviated_only_as_a_whole_path_prefix(self):
        """C11：家目录换成 ~ 只认整段前缀：/home/ann 不会把 /home/anna/x 变成 ~a/x。"""
        h = str(self.home)
        res = self.run_lib(f"""
            items = [("Codex", {{"title": "t", "cwd": {h + "a/x"!r}, "file": "f.md", "mtime": 0}}),
                     ("Codex", {{"title": "t", "cwd": {h + "/p"!r}, "file": "f.md", "mtime": 0}})]
            lines = g["format_entries"](items, "")
            health = g["health_lines"]({{"health": {{"Codex": {{"reason": "no_turns", "path": {h + "x/r.jsonl"!r}, "at": "now"}}}}}})
            print(json.dumps([lines, health]))
        """)
        lines, health = res
        self.assertNotIn("~", lines[0])
        self.assertTrue(lines[0].endswith("a/x）"), lines[0])
        self.assertIn("（~/p）", lines[2])
        self.assertIn(f"{h}x/r.jsonl", health[0])
        self.assertNotIn("~x", health[0])


class SecretTitleTest(Base):
    def test_secret_in_a_codex_thread_title_never_leaks(self):
        """S1：Codex 的对话标题（常常就是第一句话）也隐去密钥：导出、卡片、汇总、摘要、文件名、钩子里都没有。"""
        con = sqlite3.connect(str(self.home / ".codex/state_5.sqlite"))
        con.execute("CREATE TABLE threads (id TEXT, rollout_path TEXT, source TEXT, cwd TEXT, title TEXT, name TEXT, git_branch TEXT, updated_at INTEGER)")
        con.execute("INSERT INTO threads VALUES (?,?,?,?,?,?,?,?)",
                    (fx.UUID, str(self.home / CODEX_ROLLOUT), "vscode", "/tmp/q", f"use token {TOKEN} to push", "", None, 1))
        con.commit()
        con.close()
        digest = self.home / "rules" / "recent.md"
        self.config({"digest": {"claude": str(digest)}})
        self.sync("once")
        self.assertIn("use token", (self.chats / "codex" / "INDEX.md").read_text(encoding="utf-8"))
        self.assertNotIn("ghp_", self.all_text(self.data, digest.parent))
        ctx = self.hook("claude", "prompt", {"session_id": "s1"})
        self.assertIn("use token", ctx)
        self.assertNotIn("ghp_", ctx)

    def test_memory_summary_is_redacted_before_it_is_cut(self):
        """S8：记忆的一句话说明先隐去密钥再截短，截掉一半的令牌也不会漏出去。"""
        mem = self.home / ".claude/projects/-tmp-p/memory/token.md"
        mem.parent.mkdir(parents=True, exist_ok=True)
        mem.write_text("---\ndescription: " + "说明" * 50 + " " + TOKEN + "\n---\nbody\n", encoding="utf-8")
        res = self.run_lib(f"""
            print(json.dumps(g["memory_summary"](Path({str(mem)!r}))))
        """)
        self.assertNotIn("ghp_", res)


if __name__ == "__main__":
    unittest.main()
