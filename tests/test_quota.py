"""xai_quota 的测试：合成的 Codex 对话记录、假的 agy usage / CodexBar、状态栏输入，临时 HOME，不碰真实配置。

    python3 -m unittest discover -s tests -v
"""
import contextlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "skills" / "cross-ai" / "scripts"
SCRIPT = SCRIPTS / "cross_ai.py"
FAKE_BIN = ROOT / "tests" / "fake_bin"
sys.path.insert(0, str(SCRIPTS))
import xai_common as xc  # noqa: E402
import xai_quota as xq  # noqa: E402

FAR = 4070908800  # 2099-01-01T00:00:00Z：重置时间放在很远的将来，测试不会过期
FAR_ISO = "2099-01-01T00:00:00Z"

STATUS_IN = {
    "session_id": "00000000-0000-0000-0000-000000000001", "cwd": "/tmp/proj",
    "model": {"id": "claude-fake", "display_name": "Fake Opus"},
    "context_window": {"used_percentage": 42, "remaining_percentage": 58, "context_window_size": 200000},
    "rate_limits": {"five_hour": {"used_percentage": 23, "resets_at": FAR},
                    "seven_day": {"used_percentage": 90.5, "resets_at": FAR + 7 * 86400}},
}


def token_count(ts, rl):
    return {"timestamp": ts, "type": "event_msg", "payload": {"type": "token_count", "info": None, "rate_limits": rl}}


def rate_limits(primary, secondary=None, plan="plus", limit_id="codex"):
    return {"limit_id": limit_id, "limit_name": None, "primary": primary, "secondary": secondary,
            "credits": {"has_credits": False, "unlimited": False, "balance": None},
            "plan_type": plan, "rate_limit_reached_type": None}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.log = self.home / "fake.log"
        env = {"HOME": str(self.home), "CROSS_AI_HOME": str(self.home / ".cross-ai"),
               "CODEX_HOME": str(self.home / ".codex"), "FAKE_LOG": str(self.log),
               "PATH": f"{FAKE_BIN}{os.pathsep}/usr/bin{os.pathsep}/bin",
               "CROSS_AI_CODEXBAR": str(self.home / "no-codexbar")}
        self.patch = mock.patch.dict(os.environ, env)
        self.patch.start()
        for k in ("CROSS_AI_LANG", "FAKE_AGY_USAGE", "CROSS_AI_STATUSLINE", "CROSS_AI_DEPTH"):
            os.environ.pop(k, None)

    def tearDown(self):
        self.patch.stop()
        self.tmp.cleanup()

    def calls(self, name):
        if not self.log.exists():
            return []
        return [r for r in map(json.loads, self.log.read_text().splitlines()) if r["bin"] == name]

    def write_rollout(self, day, stem, rows, mtime):
        d = self.home / ".codex" / "sessions" / day
        d.mkdir(parents=True, exist_ok=True)
        p = d / f"rollout-{stem}.jsonl"
        p.write_text("".join((r if isinstance(r, str) else json.dumps(r)) + "\n" for r in rows), encoding="utf-8")
        os.utime(p, (mtime, mtime))
        return p

    def write_cache(self, vendor, windows, fetched_at=None, **extra):
        rec = dict({"fetched_at": fetched_at or xq.iso(datetime.now(timezone.utc)), "source": "test", "windows": windows}, **extra)
        xq.write_cache(vendor, rec)

    def out(self, fn, *a, **kw):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            fn(*a, **kw)
        return buf.getvalue()


class SourcesTest(Base):
    def test_codex_newest_rate_limits_from_rollouts(self):
        now = time.time()
        self.write_rollout("2026/11/01", "2026-11-01T10-00-00-11111111-0000-7000-8000-00000000000a", [
            {"timestamp": "2026-11-01T10:00:00Z", "type": "session_meta", "payload": {"id": "x"}},
            token_count("2026-11-01T10:01:00Z", rate_limits({"used_percent": 40.0, "window_minutes": 300, "resets_at": FAR},
                                                            {"used_percent": 10.0, "window_minutes": 10080, "resets_at": FAR + 86400})),
            token_count("2026-11-01T10:05:00Z", None),
        ], now - 7200)
        self.write_rollout("2026/11/02", "2026-11-02T08-00-00-11111111-0000-7000-8000-00000000000b", [
            "{not json",
            token_count("2026-11-02T08:00:00.123Z", rate_limits({"used_percent": 20.0, "window_minutes": 43200, "resets_at": FAR}, plan="free")),
            token_count("2026-11-02T09:00:00Z", rate_limits({"used_percent": 99.0, "window_minutes": 300, "resets_at": FAR}, limit_id="other")),
        ], now - 60)
        rec = xq.codex_from_rollouts()
        self.assertEqual(rec["source"], "codex-rollout")
        self.assertEqual(rec["plan"], "free")
        self.assertEqual(rec["fetched_at"], "2026-11-02T08:00:00Z")
        self.assertEqual(rec["windows"], [{"name": "30d", "remaining_percent": 80.0, "resets_at_iso": FAR_ISO, "minutes": 43200}])

    def test_codex_plus_windows_and_legacy_resets_in_seconds(self):
        self.write_rollout("2026/11/03", "2026-11-03T08-00-00-11111111-0000-7000-8000-00000000000c", [
            token_count("2026-11-03T08:00:00Z", rate_limits({"used_percent": 25.0, "window_minutes": 300, "resets_in_seconds": 3600},
                                                            {"used_percent": 60.0, "window_minutes": 10080, "resets_at": FAR})),
        ], time.time())
        rec = xq.codex_from_rollouts()
        names = [(w["name"], w["remaining_percent"], w["resets_at_iso"]) for w in rec["windows"]]
        self.assertEqual(names, [("5h", 75.0, "2026-11-03T09:00:00Z"), ("weekly", 40.0, FAR_ISO)])

    def test_codex_without_rollouts(self):
        self.assertIsNone(xq.codex_from_rollouts())
        self.write_rollout("2026/11/04", "2026-11-04T08-00-00-11111111-0000-7000-8000-00000000000d",
                           [token_count("2026-11-04T08:00:00Z", None)], time.time())
        self.assertIsNone(xq.codex_from_rollouts())

    def test_parse_agy_usage_json_tsv_and_old_text(self):
        text = (FAKE_BIN / "agy_usage.json").read_text(encoding="utf-8")
        ws = xq.parse_agy_usage(text)
        self.assertEqual(len(ws), 4)
        g5 = next(w for w in ws if w["group"] == "Gemini Models" and w["name"] == "5h")
        self.assertEqual((g5["remaining_percent"], g5["resets_at_iso"], g5["minutes"]), (80.0, "2099-01-01T05:00:00Z", 300))
        unused = [w for w in ws if w["group"] == "Claude and GPT models"]
        self.assertTrue(all(w["remaining_percent"] == 100 and w["resets_at_iso"] is None for w in unused))
        # JSON 里没有 groups 时退回 response 里的制表符文字
        only_tsv = xq.parse_agy_usage(json.dumps({"response": json.loads(text)["response"]}))
        self.assertEqual([(w["group"], w["name"], w["remaining_percent"]) for w in only_tsv],
                         [(w["group"], w["name"], w["remaining_percent"]) for w in ws])
        old = xq.parse_agy_usage("Gemini Models\tFive Hour Limit\t80%\t2099-01-01T10:00:00Z\n"
                                 "Claude and GPT models\tWeekly Limit\t95%\t0001-01-01T00:00:00Z")
        self.assertEqual([(w["name"], w["remaining_percent"], w["resets_at_iso"]) for w in old],
                         [("5h", 80.0, "2099-01-01T10:00:00Z"), ("weekly", 95.0, None)])
        self.assertEqual(xq.parse_agy_usage("garbage"), [])
        self.assertEqual(xq.parse_agy_usage(""), [])

    def test_parse_time_formats(self):
        self.assertEqual(xq.iso(xq.parse_time(FAR)), FAR_ISO)
        self.assertEqual(xq.iso(xq.parse_time(FAR * 1000)), FAR_ISO)
        self.assertEqual(xq.iso(xq.parse_time(819271625)), "2026-12-18T07:27:05Z")  # Swift 参考时间（2001 年起）
        self.assertEqual(xq.iso(xq.parse_time("2026-12-03T05:17:23.75Z")), "2026-12-03T05:17:23Z")
        self.assertEqual(xq.iso(xq.parse_time("2026-12-03T05:17:23.123456789+00:00")), "2026-12-03T05:17:23Z")
        for v in (None, "", 0, True, "1970-01-01T00:00:00Z", "0001-01-01T00:00:00Z", "nope"):
            self.assertIsNone(xq.parse_time(v), v)

    def test_codexbar_history_and_cli_json(self):
        hist = self.home / "Library" / "Application Support" / "com.steipete.codexbar" / "history"
        hist.mkdir(parents=True)
        (hist / "claude.json").write_text(json.dumps({"version": 1, "accounts": {}, "unscoped": [
            {"name": "session", "windowMinutes": 300, "entries": [
                {"capturedAt": "2026-11-30T10:00:00Z", "resetsAt": "2099-01-01T01:00:00Z", "usedPercent": 50},
                {"capturedAt": "2026-11-30T11:00:00Z", "resetsAt": "2099-01-01T01:00:00Z", "usedPercent": 11}]},
            {"name": "weekly", "windowMinutes": 10080, "entries": [
                {"capturedAt": "2026-11-30T11:00:00Z", "resetsAt": "2099-01-05T00:00:00Z", "usedPercent": 75}]}]}))
        (hist / "codex.json").write_text(json.dumps({"version": 1, "preferredAccountKey": "codex:acct", "unscoped": [],
                                                     "accounts": {"codex:acct": [{"name": "monthly", "windowMinutes": 43200, "entries": [
                                                         {"capturedAt": "2026-11-30T12:00:00Z", "resetsAt": FAR_ISO, "usedPercent": 20}]}]}}))
        rec = xq.codexbar_from_history("claude")
        self.assertEqual(rec["fetched_at"], "2026-11-30T11:00:00Z")
        self.assertEqual([(w["name"], w["remaining_percent"]) for w in rec["windows"]], [("5h", 89.0), ("weekly", 25.0)])
        rec = xq.codexbar_from_history("codex")
        self.assertEqual([(w["name"], w["remaining_percent"]) for w in rec["windows"]], [("30d", 80.0)])
        self.assertIsNone(xq.codexbar_from_history("agy"))

        cli = json.dumps([{"provider": "codex", "usage": {"primary": {"usedPercent": 1}}},
                          {"provider": "claude", "usage": {
                              "primary": {"usedPercent": 30, "windowMinutes": 300, "resetsAt": "2099-01-01T05:00:00Z"},
                              "secondary": {"usedPercent": 70, "windowMinutes": 10080, "resetsAt": 4070908800},
                              "tertiary": {"usedPercent": 10, "windowMinutes": 10080, "resetsAt": None},
                              "updatedAt": "2026-11-30T12:00:00Z"}}])
        rec = xq.parse_codexbar_json("log line\n" + cli, "claude")
        self.assertEqual([(w["name"], w["remaining_percent"]) for w in rec["windows"]],
                         [("5h", 70.0), ("weekly", 30.0), ("weekly#2", 90.0)])
        self.assertEqual(xq.window_label(rec["windows"][2]), "每周（另一个）")
        self.assertIsNone(xq.parse_codexbar_json("not json", "claude"))

    def test_claude_from_statusline(self):
        rec = xq.claude_from_statusline(STATUS_IN)
        self.assertEqual([(w["name"], w["remaining_percent"], w["minutes"]) for w in rec["windows"]],
                         [("5h", 77.0, 300), ("weekly", 9.5, 10080)])
        spend = xq.claude_from_statusline({"rate_limits": {"spend_limit": {"used_percentage": 120, "resets_at": FAR, "period": "monthly"}}})
        self.assertEqual(spend["windows"][0], {"name": "spend", "remaining_percent": 0.0, "resets_at_iso": FAR_ISO, "period": "monthly"})
        self.assertIsNone(xq.claude_from_statusline({"model": {}}))
        self.assertIsNone(xq.claude_from_statusline({"rate_limits": {}}))


class RefreshTest(Base):
    def test_agy_ttl_and_force(self):
        snap = xq.refresh(["agy"])
        self.assertEqual(len(self.calls("agy")), 1)
        self.assertEqual(self.calls("agy")[0]["argv"], ["usage", "--output-format", "json"])
        self.assertEqual(snap["agy"]["source"], "agy-usage")
        self.assertEqual(len(snap["agy"]["windows"]), 4)
        xq.refresh(["agy"])  # 10 分钟内不再起进程
        self.assertEqual(len(self.calls("agy")), 1)
        xq.refresh("agy", force=True)
        self.assertEqual(len(self.calls("agy")), 2)
        cache = xq.read_cache("agy")
        old = xq.iso(datetime.now(timezone.utc) - timedelta(minutes=11))
        xq.write_cache("agy", dict(cache, tried_at=old, fetched_at=old))
        xq.refresh(["agy"])
        self.assertEqual(len(self.calls("agy")), 3)

    def test_agy_failure_is_recorded_and_not_retried_right_away(self):
        xq.refresh(["agy"])
        os.environ["FAKE_AGY_USAGE"] = "fail"
        snap = xq.refresh(["agy"], force=True)
        self.assertIn("not logged in", snap["agy"]["error"])
        self.assertIn("登录", snap["agy"]["error"])
        self.assertEqual(len(snap["agy"]["windows"]), 4)  # 之前读到的还留着
        n = len(self.calls("agy"))
        xq.refresh(["agy"])
        self.assertEqual(len(self.calls("agy")), n)
        os.environ.pop("FAKE_AGY_USAGE")
        snap = xq.refresh(["agy"], force=True)
        self.assertIsNone(snap["agy"]["error"])

    def test_old_agy_without_json_output_falls_back_to_text(self):
        os.environ["FAKE_AGY_USAGE"] = "old"
        snap = xq.refresh(["agy"])
        self.assertEqual([c["argv"] for c in self.calls("agy")], [["usage", "--output-format", "json"], ["usage"]])
        self.assertEqual([(w["name"], w["remaining_percent"]) for w in snap["agy"]["windows"]], [("5h", 80.0), ("weekly", 95.0)])

    def test_agy_not_installed(self):
        with mock.patch.object(xc, "find_bin", return_value=None):
            snap = xq.refresh(["agy"])
        self.assertIn("没装", snap["agy"]["error"])
        self.assertEqual(snap["agy"]["windows"], [])
        self.assertEqual(self.calls("agy"), [])

    def test_codex_and_claude_refresh_keep_the_newest(self):
        self.write_rollout("2019/01/01", "2019-01-01T08-00-00-11111111-0000-7000-8000-00000000000e", [
            token_count("2019-01-01T08:00:00Z", rate_limits({"used_percent": 20.0, "window_minutes": 43200, "resets_at": FAR}))],
            time.time())
        snap = xq.refresh(["codex", "claude", "nonsense"])
        self.assertEqual(snap["codex"]["source"], "codex-rollout")
        self.assertNotIn("claude", snap)  # 没有状态栏缓存、没有 CodexBar
        self.assertEqual(self.calls("agy"), [])
        # CodexBar 的记录比对话记录新：用它；状态栏刚写过的比 CodexBar 旧的记录新：留着状态栏的
        hist = self.home / "Library" / "Application Support" / "com.steipete.codexbar" / "history"
        hist.mkdir(parents=True)
        entry = {"capturedAt": "2020-01-01T12:00:00Z", "resetsAt": FAR_ISO, "usedPercent": 50}
        for name in ("codex", "claude"):
            (hist / f"{name}.json").write_text(json.dumps({"unscoped": [{"name": "session", "windowMinutes": 300, "entries": [entry]}]}))
        xq.record_statusline(STATUS_IN)
        snap = xq.refresh(["codex", "claude"])
        self.assertEqual(snap["codex"]["source"], "codexbar")
        self.assertEqual(snap["claude"]["source"], "statusline")

    def test_quota_claude_cli_via_codexbar(self):
        os.environ["CROSS_AI_CODEXBAR"] = str(FAKE_BIN / "CodexBarCLI")
        snap = xq.refresh(["claude"], claude_cli=True)
        self.assertEqual(snap["claude"]["source"], "codexbar-cli")
        argv = self.calls("CodexBarCLI")[0]["argv"]
        self.assertEqual(argv[:3], ["usage", "--provider", "claude"])
        self.assertIn("json", argv)
        os.environ["CROSS_AI_CODEXBAR"] = str(self.home / "missing")
        snap = xq.refresh(["claude"], claude_cli=True)
        self.assertIn("CodexBar", snap["claude"]["error"])


class NoteTest(Base):
    def setUp(self):
        super().setUp()
        self.write_cache("claude", [{"name": "5h", "remaining_percent": 9.0, "resets_at_iso": FAR_ISO, "minutes": 300},
                                    {"name": "weekly", "remaining_percent": 60.0, "resets_at_iso": "2099-01-05T00:00:00Z"}])
        self.write_cache("codex", [{"name": "30d", "remaining_percent": 80.0, "resets_at_iso": FAR_ISO}])
        self.write_cache("agy", [{"name": "5h", "group": "Gemini Models", "remaining_percent": 16.0, "resets_at_iso": FAR_ISO},
                                 {"name": "weekly", "group": "Claude and GPT models", "remaining_percent": 100.0, "resets_at_iso": None}])

    def test_note_once_per_window_reset(self):
        note = xq.low_quota_note("claude")
        self.assertIn("Claude 的「5 小时」额度只剩 9%", note)
        self.assertIn("Codex 剩 80%", note)
        self.assertIn("Antigravity 剩 16%", note)
        self.assertIn("cross-ai transfer --to codex", note)
        self.assertTrue(note.startswith("[cross-ai]"))
        self.assertIsNone(xq.low_quota_note("claude"))  # 同一个窗口、同一次重置之前只说一次
        state = xc.read_json(xq.quota_dir() / "notified.json")
        self.assertEqual(state["claude"], {"|5h": FAR_ISO})
        # 窗口重置过、又用到很低：再提醒
        self.write_cache("claude", [{"name": "5h", "remaining_percent": 5.0, "resets_at_iso": "2099-01-01T05:00:00Z"}])
        self.assertIn("5%", xq.low_quota_note("claude"))

    def test_thresholds_hosts_and_language(self):
        self.assertIsNone(xq.low_quota_note("codex"))
        self.assertIsNone(xq.low_quota_note("antigravity"))  # 16% > 15%
        note = xq.low_quota_note("agy", threshold=20)
        self.assertIn("Gemini 模型 · 5 小时", note)
        self.assertIn("transfer --to codex", note)
        self.assertIsNone(xq.low_quota_note("nobody"))
        xc.write_json(xc.config_path(), {"quota_warn_percent": 5, "lang": "en"})
        self.assertIsNone(xq.low_quota_note("claude"))  # 9% > 5%
        xc.write_json(xc.config_path(), {"lang": "en"})
        note = xq.low_quota_note("claude")
        self.assertIn("Quota: Claude's 5-hour limit is down to 9%", note)
        self.assertIn("Codex 80% left", note)

    def test_agy_note_judges_the_gemini_group(self):
        gem5 = {"name": "5h", "group": "Gemini Models", "remaining_percent": 10.0, "resets_at_iso": FAR_ISO}
        gemw = {"name": "weekly", "group": "Gemini Models", "remaining_percent": 60.0, "resets_at_iso": "2099-01-05T00:00:00Z"}
        cg = {"name": "weekly", "group": "Claude and GPT models", "remaining_percent": 100.0, "resets_at_iso": None}
        self.write_cache("agy", [gem5, gemw, cg])
        note = xq.low_quota_note("agy")
        self.assertIn("Antigravity 的「Gemini 模型 · 5 小时」额度只剩 10%", note)
        self.assertIn("agy 里的 Claude/GPT 模型还剩 100%，可以换用", note)
        self.assertIn("transfer --to codex", note)
        # 只有 Claude/GPT 那组见底：默认看 Gemini，不提醒；别家的提醒里 Antigravity 也按 Gemini 那组算
        self.write_cache("agy", [dict(gem5, remaining_percent=50.0), dict(cg, remaining_percent=5.0, resets_at_iso=FAR_ISO)])
        self.assertIsNone(xq.low_quota_note("agy"))
        self.assertIn("Antigravity 剩 50%", xq.low_quota_note("claude"))
        # 配置成看 Claude/GPT 那组：提醒它，并提 Gemini 还剩多少
        xc.write_json(xc.config_path(), {"agy_quota_group": "claude"})
        note = xq.low_quota_note("agy")
        self.assertIn("「Claude/GPT 模型 · 每周」额度只剩 5%", note)
        self.assertIn("agy 里的 Gemini 模型还剩 50%，可以换用", note)
        # 空字符串：所有组一起看（最紧的就是 5%），没有「换个模型」的说法
        xq.quota_dir().joinpath("notified.json").unlink()
        xc.write_json(xc.config_path(), {"agy_quota_group": ""})
        note = xq.low_quota_note("agy")
        self.assertIn("只剩 5%", note)
        self.assertNotIn("agy 里的", note)
        # 组名对不上（agy 改了名字）：退回到所有窗口；另一组也很紧时不说「可以换用」
        xq.quota_dir().joinpath("notified.json").unlink()
        xc.write_json(xc.config_path(), {"agy_quota_group": "Gemini", "lang": "en"})
        self.write_cache("agy", [dict(gem5, group="Pro models"), dict(cg, group="Flash models", remaining_percent=3.0, resets_at_iso=FAR_ISO)])
        self.assertIn("down to 3%", xq.low_quota_note("agy"))
        xq.quota_dir().joinpath("notified.json").unlink()
        self.write_cache("agy", [gem5, dict(cg, remaining_percent=12.0, resets_at_iso=FAR_ISO)])
        note = xq.low_quota_note("agy")
        self.assertIn("Gemini models · 5-hour limit is down to 10%", note)
        self.assertIn("In agy, Claude/GPT models still have 12% left.", note)
        self.assertNotIn("switching", note)
        self.assertEqual(xq.group_split([gem5, cg], "gemini"), ([gem5], {"Claude and GPT models": cg}))
        self.assertEqual(xq.group_split([gem5, cg], ""), ([gem5, cg], {}))

    def test_no_peers_or_peers_low(self):
        xq.cache_path("codex").unlink()
        xq.cache_path("agy").unlink()
        self.assertIn("cross-ai quota", xq.low_quota_note("claude"))
        self.write_cache("claude", [{"name": "5h", "remaining_percent": 4.0, "resets_at_iso": "2099-01-02T00:00:00Z"}])
        self.write_cache("codex", [{"name": "30d", "remaining_percent": 3.0, "resets_at_iso": FAR_ISO}])
        note = xq.low_quota_note("claude")
        self.assertIn("Codex 剩 3%", note)
        self.assertIn("也不宽裕", note)
        self.assertNotIn("transfer", note)

    def test_hooks_api_never_spawns(self):
        def boom(*a, **kw):
            raise AssertionError("spawned a process")
        with mock.patch.object(subprocess, "run", boom), mock.patch.object(subprocess, "Popen", boom), \
                mock.patch.object(xc, "run", boom):
            snap = xq.snapshot()
            self.assertEqual(snap["claude"]["lowest"]["name"], "5h")
            self.assertIsNotNone(xq.low_quota_note("claude"))
            self.assertEqual(xq.low_quota_note("claude", threshold="bad"), None)  # 出错也只返回 None

    def test_elapsed_windows_are_not_recommended_or_shown_as_confirmed(self):
        past = xq.iso(datetime.now(timezone.utc) - timedelta(seconds=20))
        self.write_cache("codex", [{"name": "5h", "remaining_percent": 2, "resets_at_iso": past}])
        snap = xq.snapshot()
        self.assertEqual(xq.best_vendor(snap), ("agy", 16))
        self.assertNotIn("transfer --to codex", xq.low_quota_note("claude"))
        self.assertNotIn("Codex 剩 100%", xq.compact_line({}))
        self.assertIn("待刷新", xq.render(snap))
        self.assertEqual(snap["codex"]["windows"][0]["reported_percent"], 2)

    def test_snapshot_passed_reset_and_max_age(self):
        past = xq.iso(datetime.now(timezone.utc) - timedelta(hours=1))
        self.write_cache("codex", [{"name": "5h", "remaining_percent": 2.0, "resets_at_iso": past}],
                         fetched_at=xq.iso(datetime.now(timezone.utc) - timedelta(hours=3)))
        w = xq.snapshot()["codex"]["windows"][0]
        self.assertTrue(w["reset_passed"])
        self.assertEqual(w["remaining_percent"], 100.0)
        self.assertEqual(w["label"], "5 小时")
        self.assertIsNone(xq.low_quota_note("codex"))
        snap = xq.snapshot(max_age=3600)
        self.assertNotIn("codex", snap)
        self.assertIn("claude", snap)
        self.assertGreaterEqual(xq.snapshot()["codex"]["age"], 3 * 3600 - 5)


class StatuslineInstallTest(Base):
    def settings(self):
        return self.home / ".claude" / "settings.json"

    def test_install_and_uninstall_restore_previous_status_line(self):
        original = {"theme": "dark", "hooks": {"Stop": []}, "statusLine": {"type": "command", "command": "echo old", "padding": 1}}
        self.settings().parent.mkdir(parents=True)
        self.settings().write_text(json.dumps(original), encoding="utf-8")
        xc.write_json(xc.config_path(), {"lang": "zh", "other": 1})
        out = self.out(xq.statusline_install)
        self.assertIn("已把 Claude Code 的状态栏设成 cross-ai statusline", out)
        data = json.loads(self.settings().read_text())
        self.assertTrue(xq.is_ours(data["statusLine"]))
        self.assertIn("cross_ai.py", data["statusLine"]["command"])
        self.assertEqual(data["statusLine"]["padding"], 1)
        self.assertEqual(data["theme"], "dark")
        cfg = xc.load_config()
        self.assertEqual(cfg["statusline_chain"], "echo old")
        self.assertEqual(cfg["statusline_prev"], original["statusLine"])
        self.assertEqual(cfg["other"], 1)
        backups = list(self.settings().parent.glob("settings.json.bak-cross-ai-*"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(json.loads(backups[0].read_text()), original)
        self.assertIn("不用再装", self.out(xq.statusline_install))  # 装两次不会把自己记成原来的命令
        self.assertEqual(xc.load_config()["statusline_chain"], "echo old")
        self.out(xq.statusline_uninstall)
        self.assertEqual(json.loads(self.settings().read_text()), original)
        cfg = xc.load_config()
        self.assertNotIn("statusline_chain", cfg)
        self.assertNotIn("statusline_prev", cfg)
        self.assertIn("不是 cross-ai 装的", self.out(xq.statusline_uninstall))

    def test_install_without_previous_status_line_and_symlinked_settings(self):
        real = self.home / "dotfiles" / "claude-settings.json"
        real.parent.mkdir()
        real.write_text(json.dumps({"model": "x"}), encoding="utf-8")
        self.settings().parent.mkdir(parents=True)
        self.settings().symlink_to(real)
        self.out(xq.statusline_install)
        self.assertTrue(self.settings().is_symlink())
        self.assertTrue(xq.is_ours(json.loads(real.read_text())["statusLine"]))
        self.assertNotIn("statusline_chain", xc.load_config())
        self.out(xq.statusline_uninstall)
        self.assertEqual(json.loads(real.read_text()), {"model": "x"})
        self.assertTrue(self.settings().is_symlink())

    def test_install_with_no_settings_file_and_broken_settings(self):
        self.out(xq.statusline_install)
        self.assertTrue(xq.is_ours(json.loads(self.settings().read_text())["statusLine"]))
        self.settings().write_text("{broken", encoding="utf-8")
        with contextlib.redirect_stderr(io.StringIO()) as err, self.assertRaises(SystemExit):
            xq.statusline_uninstall()
        self.assertIn("不是合法的 JSON", err.getvalue())
        self.assertEqual(self.settings().read_text(), "{broken")


class CLITest(Base):
    """通过 cross_ai.py 跑：扩展注册、状态栏输入输出、quota 的文字和 JSON。"""

    def run_xai(self, *args, stdin=None, check=0, env_extra=None):
        env = {k: v for k, v in os.environ.items() if not re.match(r"^(CLAUDE|CODEX_|ANTIGRAVITY_|CROSS_AI_)", k)}
        env.update(HOME=str(self.home), CROSS_AI_HOME=str(self.home / ".cross-ai"), CODEX_HOME=str(self.home / ".codex"),
                   CROSS_AI_CODEXBAR=str(self.home / "no-codexbar"))
        env.update(env_extra or {})
        p = subprocess.run([sys.executable, "-I", str(SCRIPT), *args], input=stdin, capture_output=True, text=True,
                           cwd=self.home, env=env, timeout=60)
        if check is not None:
            self.assertEqual(p.returncode, check, f"stdout={p.stdout}\nstderr={p.stderr}")
        return p

    def test_statusline_records_limits_and_prints_compact_line(self):
        self.write_cache("codex", [{"name": "30d", "remaining_percent": 80.0, "resets_at_iso": FAR_ISO}])
        p = self.run_xai("statusline", stdin=json.dumps(STATUS_IN))
        line = p.stdout.strip()
        self.assertEqual(line, "Fake Opus · 上下文 42% · 5h 剩 77% · 7d 剩 10% ⚠ · Codex 剩 80%")
        cache = xq.read_cache("claude")
        self.assertEqual(cache["source"], "statusline")
        self.assertEqual([w["name"] for w in cache["windows"]], ["5h", "weekly"])
        first = cache["fetched_at"]
        self.run_xai("statusline", stdin=json.dumps(STATUS_IN))  # 没变：一分钟内不重写
        self.assertEqual(xq.read_cache("claude")["fetched_at"], first)
        self.assertTrue(xq.record_statusline(dict(STATUS_IN, rate_limits={"five_hour": {"used_percentage": 50, "resets_at": FAR}})))
        d = json.loads(self.run_xai("quota", "--json").stdout)
        self.assertEqual(d["claude"]["windows"][0]["remaining_percent"], 50.0)
        # 没有 rate_limits（比如用 API key）时照样输出一行，不报错
        self.assertEqual(self.run_xai("statusline", stdin="{}").stdout.strip(), "5h 剩 50% · Codex 剩 80% · Antigravity 剩 50%")
        self.assertEqual(self.run_xai("statusline", stdin="not json").returncode, 0)

    def test_statusline_chain_gets_the_same_stdin(self):
        got = self.home / "chain_in.json"
        xc.write_json(xc.config_path(), {"statusline_chain": f"cat > '{got}'; echo CHAINED-LINE"})
        raw = json.dumps(STATUS_IN)
        p = self.run_xai("statusline", stdin=raw)
        self.assertEqual(p.stdout, "CHAINED-LINE\n")
        self.assertEqual(got.read_text(), raw)
        self.assertEqual(xq.read_cache("claude")["source"], "statusline")
        xc.write_json(xc.config_path(), {"statusline_chain": "exit 3"})  # 原来的命令坏了：退回自己的一行
        self.assertIn("Fake Opus", self.run_xai("statusline", stdin=raw).stdout)
        xc.write_json(xc.config_path(), {"statusline_chain": "cross-ai statusline"})  # 不会自己调自己
        self.assertIn("Fake Opus", self.run_xai("statusline", stdin=raw).stdout)

    def test_quota_text_json_and_claude_flag(self):
        self.write_rollout("2026/11/02", "2026-11-02T08-00-00-11111111-0000-7000-8000-00000000000f", [
            token_count("2026-11-02T08:00:00Z", rate_limits({"used_percent": 20.0, "window_minutes": 43200, "resets_at": FAR}, plan="free"))],
            time.time())
        p = self.run_xai("quota")
        self.assertIn("== Codex（Codex 对话记录", p.stdout)
        self.assertIn("free）", p.stdout)
        self.assertIn("30 天：剩 80%", p.stdout)
        self.assertIn("Gemini 模型 · 5 小时：剩 80%", p.stdout)
        self.assertIn("Claude/GPT 模型 · 每周：剩 100%（还没用过）", p.stdout)
        self.assertIn("statusline install", p.stdout)  # Claude 没数据时告诉用户怎么办
        self.assertIn("最宽裕：Codex", p.stdout)
        self.assertEqual(len(self.calls("agy")), 1)
        d = json.loads(self.run_xai("quota", "--json").stdout)
        self.assertEqual(sorted(d), ["agy", "codex"])
        self.assertEqual(len(self.calls("agy")), 1)  # 10 分钟内的缓存
        self.run_xai("quota", "--refresh")
        self.assertEqual(len(self.calls("agy")), 2)
        p = self.run_xai("quota", "--claude", env_extra={"CROSS_AI_CODEXBAR": str(FAKE_BIN / "CodexBarCLI")})
        self.assertIn("== Claude（CodexBar 命令行", p.stdout)
        self.assertIn("5 小时：剩 70%", p.stdout)
        p = self.run_xai("quota", env_extra={"CROSS_AI_LANG": "en"})
        self.assertIn("Gemini models · 5-hour: 80% left", p.stdout)

    def test_commands_registered_once(self):
        p = self.run_xai("--help")
        choices = re.search(r"\{([^}]*)\}", p.stdout).group(1).split(",")
        self.assertEqual(choices.count("quota"), 1)
        self.assertEqual(choices.count("statusline"), 1)
        self.assertIn("--refresh", self.run_xai("quota", "--help").stdout)
        self.assertIn("CodexBar", self.run_xai("check").stdout)


if __name__ == "__main__":
    unittest.main()
