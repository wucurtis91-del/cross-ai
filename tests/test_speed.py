"""输出速度（xai_speed）：口径、Claude / Codex 的事件流计时、Antigravity 对话库、写给 QuotaIsland 的速度记录。

    python3 -m unittest tests.test_speed -v
"""
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "skills" / "cross-ai" / "scripts"
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(ROOT / "tests"))
import xai_speed as sp  # noqa: E402
import test_cross_ai as tc  # noqa: E402  只借它的假环境，不把它的测试再跑一遍


def varint(v):
    out = bytearray()
    while True:
        b = v & 0x7F
        v >>= 7
        out.append(b | (0x80 if v else 0))
        if not v:
            return bytes(out)


def fv(n, v):
    return varint(n << 3) + varint(v)


def fb(n, b):
    return varint(n << 3 | 2) + varint(len(b)) + b


def generation(out, ttft_ms, streaming_ms):
    dur = lambda ms: fv(1, int(ms // 1000)) + fv(2, int(ms % 1000 * 1_000_000))
    chat = fv(3, 1535) + fb(4, fv(2, 900) + fv(3, out)) + fb(11, dur(ttft_ms)) + fb(12, dur(streaming_ms))
    return fb(1, chat) + fb(4, b"exec")


class ResolveTest(unittest.TestCase):
    def test_streamed_requests_skip_the_wait_for_the_first_token(self):
        s = sp.resolve(688, 3763.8, 3736.8)
        self.assertTrue(s["streamed"])
        self.assertEqual(s["tps"], 184.1)

    def test_short_streams_and_buffered_flushes_use_the_whole_request(self):
        s = sp.resolve(160, 4200.9, 317.9)  # 插件在这次请求上显示的就是 35.4
        self.assertFalse(s["streamed"])
        self.assertEqual(s["tps"], 35.4)
        self.assertFalse(sp.resolve(800, 19_600, 600, 20_000)["streamed"])

    def test_nothing_to_measure(self):
        self.assertIsNone(sp.resolve(0, 100, 900))
        self.assertIsNone(sp.resolve(50))
        self.assertIsNone(sp.resolve(50, duration_ms=3))  # 不到 50 毫秒不算
        self.assertIsNone(sp.resolve("x", duration_ms=1000))

    def test_summary_and_text(self):
        a = sp.resolve(1000, 500, 10_000, at=1)
        b = sp.resolve(500, 500, 10_000, at=2)
        tiny = sp.resolve(4, duration_ms=2000, at=3)
        s = sp.summarize([a, b, tiny])
        self.assertEqual(s["latest"], 50.0)
        self.assertEqual(s["peak"], 100.0)
        self.assertEqual(s["requests"], 3)
        self.assertEqual(s["avg"], round(1504 * 1000 / 22_000, 1))
        with mock.patch.dict(os.environ, {"CROSS_AI_LANG": "en"}):
            self.assertIn("tok/s", sp.footer_text(s))
        self.assertEqual(sp.fmt(35.44), "35.4")
        self.assertEqual(sp.fmt(112.6), "113")
        self.assertEqual(sp.footer_text(None), "")


class StreamTest(unittest.TestCase):
    def test_claude_partial_messages(self):
        rec = sp.Recorder("claude", write=False)
        c = sp.ClaudeStream(rec)
        ev = lambda e, parent=None: json.dumps({"type": "stream_event", "event": e, "parent_tool_use_id": parent,
                                                "session_id": "s1"})
        rows = [
            (json.dumps({"type": "system", "subtype": "init", "session_id": "s1"}), 100.0),
            (json.dumps({"type": "system", "subtype": "status", "status": "requesting"}), 100.0),
            (ev({"type": "message_start"}), 101.5),
            (ev({"type": "content_block_start", "index": 0}), 101.5),
            (ev({"type": "content_block_delta", "index": 0}), 101.6),
            # 子代理的事件不算进这次请求
            (ev({"type": "message_delta", "usage": {"output_tokens": 99999}}, parent="toolu_1"), 102.0),
            (ev({"type": "message_delta", "usage": {"output_tokens": 400}}), 105.5),
            (ev({"type": "message_stop"}), 105.5),
            (json.dumps({"type": "result", "result": "done", "session_id": "s1"}), 105.6),
            ("not json", 105.7),
        ]
        for line, t in rows:
            c.feed(line, t)
        self.assertEqual(rec.session, "s1")
        self.assertEqual(c.result["result"], "done")
        self.assertEqual(len(rec.samples), 1)
        self.assertTrue(rec.samples[0]["streamed"])
        self.assertEqual(rec.samples[0]["tps"], 100.0)  # 第一个字 101.5 → 收完 105.5，4 秒 400 个

    def test_codex_turn_minus_tool_time(self):
        rec = sp.Recorder("codex", write=False)
        c = sp.CodexStream(rec)
        rows = [
            ({"type": "thread.started", "thread_id": "t1"}, 0),
            ({"type": "turn.started"}, 10.0),
            ({"type": "item.started", "item": {"id": "a", "type": "command_execution"}}, 13.0),
            ({"type": "item.completed", "item": {"id": "a", "type": "command_execution"}}, 17.0),
            ({"type": "item.completed", "item": {"id": "b", "type": "agent_message", "text": "x"}}, 19.0),
            ({"type": "turn.completed", "usage": {"input_tokens": 100, "output_tokens": 300}}, 20.0),
        ]
        for obj, t in rows:
            c.feed(json.dumps(obj), t)
        self.assertEqual(rec.session, "t1")
        self.assertEqual(c.usage["output_tokens"], 300)
        s = rec.samples[0]
        self.assertFalse(s["streamed"])
        self.assertEqual(s["ms"], 6000)  # 整轮 10 秒，减去跑命令 4 秒
        self.assertEqual(s["tps"], 50.0)

    def test_recorder_writes_a_record_for_quotaisland_and_prunes_old_ones(self):
        with tempfile.TemporaryDirectory() as td, mock.patch.dict(os.environ, {"CROSS_AI_HOME": td}):
            d = Path(td) / "speed"
            d.mkdir()
            old = d / "codex-old.json"
            old.write_text("{}")
            os.utime(old, (1, 1))
            rec = sp.Recorder("claude")
            rec.add(sp.resolve(300, 1000, 3000))  # 还不知道会话号：不写
            self.assertEqual(sorted(p.name for p in d.iterdir()), ["codex-old.json"])
            rec.session = "abc/../x"
            rec.add(sp.resolve(600, 1000, 6000))
            files = sorted(p.name for p in d.iterdir())
            self.assertEqual(files, ["claude-abc..x.json"])
            data = json.loads((d / files[0]).read_text())
            self.assertEqual((data["agent"], data["session"], len(data["samples"])), ("claude", "abc/../x", 2))
            self.assertEqual(data["samples"][-1]["tps"], 100.0)


class AntigravityTest(unittest.TestCase):
    def test_reads_new_generations_from_a_copy_of_the_conversation_db(self):
        with tempfile.TemporaryDirectory() as td, mock.patch.dict(os.environ, {"HOME": td}):
            d = Path(td) / ".gemini" / "antigravity-cli" / "conversations"
            d.mkdir(parents=True)
            db = sqlite3.connect(str(d / "conv-1.db"))
            db.execute("CREATE TABLE gen_metadata (idx INTEGER PRIMARY KEY, data BLOB)")
            db.execute("INSERT INTO gen_metadata VALUES (0, ?)", (generation(688, 3763.8, 3736.75),))
            db.execute("INSERT INTO gen_metadata VALUES (1, ?)", (b"\xff\xff\xff",))  # 认不出的跳过
            db.execute("INSERT INTO gen_metadata VALUES (2, ?)", (generation(160, 4200.9, 317.9),))
            db.commit()
            db.close()
            self.assertEqual(sp.agy_generation(generation(688, 3763.8, 3736.75))[0], 688)
            self.assertEqual(sp.agy_last_index("conv-1"), 2)
            s = sp.agy_summary("conv-1")
            self.assertEqual((s["requests"], s["latest"], s["streamed"]), (2, 35.4, False))
            later = sp.agy_summary("conv-1", after=0)  # 接着问时只算新的
            self.assertEqual(later["requests"], 1)
            self.assertIsNone(sp.agy_summary("missing"))
            self.assertIsNone(sp.agy_summary(None))


class EndToEndTest(unittest.TestCase):
    setUp, tearDown = tc.CrossAITest.setUp, tc.CrossAITest.tearDown
    run_xai, calls = tc.CrossAITest.run_xai, tc.CrossAITest.calls

    def speed_file(self, name):
        p = self.home / ".cross-ai" / "speed" / name
        self.assertTrue(p.exists(), f"没有速度记录 {p}")
        return json.loads(p.read_text())

    def test_claude_call_reports_speed_and_leaves_a_record(self):
        p = self.run_xai("ask", "--to", "claude", "--from", "codex", "hello", check=0,
                         env_extra={"FAKE_STREAM_DELAY": "0.3", "FAKE_OUT_TOKENS": "300"})
        self.assertIn("FAKE-CLAUDE", p.stdout)
        self.assertIn("tok/s", p.stderr)
        argv = self.calls("claude")[0]["argv"]
        self.assertEqual(argv[argv.index("--output-format") + 1], "stream-json")
        self.assertIn("--include-partial-messages", argv)
        rec = self.speed_file("claude-claude-sess-1.json")
        self.assertEqual(rec["samples"][0]["out"], 300)
        self.assertTrue(rec["samples"][0]["streamed"])
        row = json.loads((self.home / ".cross-ai" / "calls.jsonl").read_text().splitlines()[-1])
        self.assertEqual(row["tokens"], 305)
        self.assertGreater(row["speed"]["latest"], 0)

    def test_ephemeral_codex_call_still_reports_speed(self):
        p = self.run_xai("ask", "--to", "codex", "--from", "claude", "hello", check=0,
                         env_extra={"FAKE_STREAM_DELAY": "0.2", "FAKE_OUT_TOKENS": "200"})
        self.assertIn("FAKE-CODEX", p.stdout)
        self.assertIn("tok/s", p.stderr)
        argv = self.calls("codex")[0]["argv"]
        self.assertIn("--ephemeral", argv)
        self.assertIn("--json", argv)
        rec = self.speed_file("codex-11111111-2222-3333-4444-555555555555.json")
        self.assertFalse(rec["samples"][0]["streamed"])
        row = json.loads((self.home / ".cross-ai" / "calls.jsonl").read_text().splitlines()[-1])
        self.assertEqual(row["tokens"], 1234)
        self.assertIsNone(row["session"])  # 没有 --keep：照旧不报会话号

    def test_instant_fakes_report_no_speed(self):
        p = self.run_xai("ask", "--to", "claude", "--from", "codex", "hello", check=0)
        self.assertNotIn("tok/s", p.stderr)


if __name__ == "__main__":
    unittest.main()
