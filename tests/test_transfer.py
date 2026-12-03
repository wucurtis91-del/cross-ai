"""cross-ai transfer 的测试：临时 HOME 里放编出来的三家记录，用 tests/fake_bin 里的假 codex / claude / agy，不花额度。

    python3 -m unittest discover -s tests -v
"""
import contextlib
import io
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "skills" / "cross-ai" / "scripts"
SCRIPT = SCRIPTS / "cross_ai.py"
FAKE_BIN = ROOT / "tests" / "fake_bin"
sys.path.insert(0, str(SCRIPTS))
import xai_cards as xcards  # noqa: E402
import xai_transcripts as xt  # noqa: E402
import xai_transfer as tr  # noqa: E402

CODEX_ID = "11111111-cccc-7000-8000-000000000001"
TS_RE = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z$")
ENV_KEYS = ("HOME", "CROSS_AI_HOME", "CODEX_HOME", "CROSS_AI_LANG", "CLAUDE_CODE_SESSION_ID", "CODEX_THREAD_ID")


def jl(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    return path


def ev(ts, item):
    return {"type": "event_msg", "timestamp": ts, "payload": {"type": "item_completed", "item": item}}


def q(v):
    return json.dumps(v, ensure_ascii=False)


class Fixtures:
    """编出来的记录：一段 Codex（以用户的问题结尾）、一段 Antigravity（以助手结尾）、一段 Claude。"""

    def build(self, h):
        self.proj = h / "proj"
        self.agyproj = h / "agy proj"
        self.cproj = h / "cproj"
        for d in (self.proj, self.agyproj, self.cproj):
            d.mkdir()
        jl(h / f".codex/sessions/2026/12/05/rollout-2026-12-05T09-00-00-{CODEX_ID}.jsonl", [
            {"type": "session_meta", "timestamp": "2026-12-05T09:00:00Z", "payload": {"cwd": str(self.proj), "git": {"branch": "feat/t"}}},
            ev("2026-12-05T09:00:01.250Z", {"type": "UserMessage", "content": [{"type": "text", "text": "<environment_context>e</environment_context>把 parser 改成流式"}]}),
            {"type": "response_item", "timestamp": "2026-12-05T09:00:02Z", "payload": {"type": "function_call", "name": "update_plan", "arguments": json.dumps(
                {"plan": [{"step": "读代码", "status": "completed"}, {"step": "改 parser", "status": "in_progress"}]})}},
            ev("2026-12-05T09:00:03Z", {"type": "CommandExecution", "command": ["/bin/zsh", "-lc", "rg -n parse src " + "x" * 400]}),
            ev("2026-12-05T09:00:04Z", {"type": "FileChange", "changes": {str(self.proj / "src/parser.py"): {"type": "update", "unified_diff": "@@"}}}),
            ev("2026-12-05T09:00:05Z", {"type": "AgentMessage", "content": [{"type": "Text", "text": "改好了，parser 现在按行读。"}]}),
            ev("2026-12-05T09:00:06Z", {"type": "UserMessage", "content": [{"type": "text", "text": "测试呢"}]}),
            ev("2026-12-05T09:00:07Z", {"type": "UserMessage", "content": [{"type": "text", "text": "顺便看看性能"}]}),
        ])
        ag = h / ".gemini/antigravity"
        jl(ag / "brain/conv-tr/.system_generated/logs/transcript.jsonl", [
            {"source": "USER_EXPLICIT", "type": "USER_INPUT", "created_at": "2026-12-05T10:00:00.123456789Z", "content": "<USER_REQUEST>帮我把 README 翻成英文</USER_REQUEST>"},
            {"source": "MODEL", "type": "PLANNER_RESPONSE", "created_at": "2026-12-05T10:00:02Z", "content": "开始。", "tool_calls": [
                {"name": "write_file", "args": {"Path": q(str(self.agyproj / "README.en.md")), "Content": q("# Hi")}}]},
            {"source": "MODEL", "type": "PLANNER_RESPONSE", "created_at": "2026-12-05T10:00:03Z", "content": "翻好了。"},
        ])
        con = sqlite3.connect(str(ag / "conversation_summaries.db"))
        con.execute("CREATE TABLE conversation_summaries (conversation_id TEXT, title TEXT, workspace_uris TEXT)")
        con.execute("INSERT INTO conversation_summaries VALUES (?,?,?)",
                    ("conv-tr", "README 翻译", json.dumps([self.agyproj.as_uri()])))
        con.commit()
        con.close()
        jl(h / ".claude/projects" / xt.claude_project_dirname(os.path.realpath(self.cproj)) / "c-tr.jsonl", [
            {"type": "user", "timestamp": "2026-12-05T11:00:00Z", "cwd": os.path.realpath(self.cproj), "message": {"content": "解释一下这个电路"}},
            {"type": "assistant", "timestamp": "2026-12-05T11:00:05Z", "message": {"content": [
                {"type": "text", "text": "先看节点电压。"}, {"type": "tool_use", "name": "Bash", "input": {"command": "ls", "description": "List"}}]}},
        ])


class TransferCliTest(Fixtures, unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.log = self.home / "fake.log"
        env = {k: v for k, v in os.environ.items() if not re.match(r"^(CLAUDE|CODEX_|ANTIGRAVITY_|CROSS_AI_)", k)}
        env.update(HOME=str(self.home), PATH=f"{FAKE_BIN}{os.pathsep}/usr/bin{os.pathsep}/bin",
                   CROSS_AI_HOME=str(self.home / ".cross-ai"), CODEX_HOME=str(self.home / ".codex"), FAKE_LOG=str(self.log))
        self.env = env
        self.build(self.home)

    def tearDown(self):
        self.tmp.cleanup()

    def run_xai(self, *args, cwd=None, env_extra=None, check=None):
        p = subprocess.run([sys.executable, str(SCRIPT), "transfer", *args], capture_output=True, text=True,
                           cwd=cwd or self.home, env=dict(self.env, **(env_extra or {})), timeout=60)
        if check is not None:
            self.assertEqual(p.returncode, check, f"stdout={p.stdout}\nstderr={p.stderr}")
        return p

    def calls(self, name=None):
        rows = [json.loads(l) for l in self.log.read_text().splitlines()] if self.log.exists() else []
        return [r for r in rows if name is None or r["bin"] == name]

    def in_home(self):
        """在本进程里用临时 HOME 调 xai_transcripts（测试结束还原环境变量）。"""
        saved = {k: os.environ.get(k) for k in ENV_KEYS}
        self.addCleanup(lambda: [os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v) for k, v in saved.items()])
        for k in ENV_KEYS:
            os.environ.pop(k, None)
        os.environ.update(HOME=str(self.home), CROSS_AI_HOME=str(self.home / ".cross-ai"), CODEX_HOME=str(self.home / ".codex"))

    def check_claude_jsonl(self, text, sid, cwd):
        """合成的 Claude Code 会话：结构、一问一答、uuid 链、必要字段。返回消息行。"""
        rows = [json.loads(l) for l in text.splitlines()]
        self.assertEqual(rows[-1], {"type": "custom-title", "customTitle": rows[-1]["customTitle"], "sessionId": sid})
        msgs = rows[:-1]
        self.assertEqual([m["type"] for m in msgs], ["user", "assistant"] * (len(msgs) // 2))
        self.assertIsNone(msgs[0]["parentUuid"])
        for prev, m in zip(msgs, msgs[1:]):
            self.assertEqual(m["parentUuid"], prev["uuid"])
            self.assertLessEqual(prev["timestamp"], m["timestamp"])
        self.assertEqual(len({m["uuid"] for m in msgs}), len(msgs))
        for m in msgs:
            self.assertEqual((m["sessionId"], m["cwd"], m["isSidechain"], m["userType"]), (sid, os.path.realpath(cwd), False, "external"))
            self.assertRegex(m["timestamp"], TS_RE)
            self.assertTrue(m["version"])
            self.assertEqual(m["message"]["role"], m["type"])
            if m["type"] == "user":
                self.assertIsInstance(m["message"]["content"], str)
            else:
                msg = m["message"]
                self.assertEqual((msg["type"], msg["model"], msg["stop_reason"]), ("message", "<synthetic>", "end_turn"))
                self.assertTrue(msg["id"])
                self.assertTrue(msg["content"] and all(set(b) == {"type", "text"} and b["type"] == "text" and b["text"] for b in msg["content"]))
                self.assertEqual(set(msg["usage"].values()), {0})
        self.assertNotIn("tool_use", text)
        return msgs

    # ---------------------------------------------------------------- Codex → Claude
    def test_codex_to_claude_writes_resumable_session(self):
        p = self.run_xai("--to", "claude", "--from", "codex", "--session", "11111111-cccc", check=0)
        sid = re.search(r"claude --resume ([0-9a-f-]{36})", p.stdout).group(1)
        self.assertIn(f"cd ~/proj && claude --resume {sid}", p.stdout)  # 家目录下、不用转义：写成 ~/…
        path = self.home / ".claude/projects" / xt.claude_project_dirname(os.path.realpath(self.proj)) / f"{sid}.jsonl"
        text = path.read_text(encoding="utf-8")
        msgs = self.check_claude_jsonl(text, sid, self.proj)
        self.assertEqual({m["version"] for m in msgs}, {"9.9.9"})  # 用的是装着的 claude 的版本号
        self.assertEqual({m["gitBranch"] for m in msgs}, {"feat/t"})
        first = msgs[0]["message"]["content"]
        self.assertTrue(first.startswith(f"[cross-ai] 从 Codex 转来的对话（2026-12-05，原会话 {CODEX_ID}"), first)
        self.assertIn("把 parser 改成流式", first)
        self.assertEqual(msgs[0]["timestamp"], "2026-12-05T09:00:01.250Z")
        said = "\n".join(b["text"] for m in msgs if m["type"] == "assistant" for b in m["message"]["content"])
        self.assertIn("[工具] update_plan：2 项，未完成：改 parser", said)
        self.assertIn("[工具] apply_patch：", said)
        shell = next(l for l in said.splitlines() if l.startswith("[工具] shell："))
        self.assertLessEqual(len(shell), 200)
        self.assertIn("测试呢\n\n顺便看看性能", msgs[2]["message"]["content"])  # 连着的两条用户消息合成一条
        card = msgs[-1]["message"]["content"]
        self.assertEqual(len(card), 1)  # 原记录以用户的问题结尾：另起一条只有交接摘要的助手消息
        self.assertIn("交接摘要", card[0]["text"])
        self.assertIn("src/parser.py", card[0]["text"])
        self.assertIn(["--version"], [c["argv"] for c in self.calls("claude")])
        self.assertIn('"to": "claude"', (self.home / ".cross-ai/calls.jsonl").read_text())

        self.in_home()  # 读回来：sync 把它当成用户自己的对话
        s = xt.parse_session("claude", sid)
        self.assertFalse(s["automated"])
        self.assertEqual(s["title"], "把 parser 改成流式（转自 Codex）")
        self.assertEqual(s["cwd"], os.path.realpath(self.proj))
        self.assertEqual(xt.current_session("claude", cwd=str(self.proj))["id"], sid)

    def test_codex_host_defaults_to_claude_and_current_thread(self):
        p = self.run_xai(env_extra={"CODEX_THREAD_ID": CODEX_ID}, check=0)
        self.assertIn("claude --resume", p.stdout)

    def test_english_note(self):
        p = self.run_xai("--to", "claude", "--from", "codex", env_extra={"CROSS_AI_LANG": "en"}, cwd=self.proj, check=0)
        sid = re.search(r"claude --resume ([0-9a-f-]{36})", p.stdout).group(1)
        path = next((self.home / ".claude/projects").glob(f"*/{sid}.jsonl"))
        first = json.loads(path.read_text().splitlines()[0])["message"]["content"]
        self.assertTrue(first.startswith(f"[cross-ai] Transferred from Codex (2026-12-05, original session {CODEX_ID}"))
        self.in_home()
        self.assertFalse(xt.parse_session("claude", str(path))["automated"])

    # ---------------------------------------------------------------- Antigravity → Claude / Codex
    def test_agy_to_claude_card_appended_to_last_reply(self):
        p = self.run_xai("--to", "claude", "--from", "agy", check=0)
        sid = re.search(r"claude --resume ([0-9a-f-]{36})", p.stdout).group(1)
        # 带空格的目录要加引号；引号里的 ~ 不会展开，所以写 "$HOME/…"，不写 '~/…'
        self.assertIn('cd "$HOME/agy proj" && claude --resume', p.stdout)
        self.assertNotIn("'~", p.stdout)
        self.assertNotIn('"~', p.stdout)
        path = self.home / ".claude/projects" / xt.claude_project_dirname(os.path.realpath(self.agyproj)) / f"{sid}.jsonl"
        msgs = self.check_claude_jsonl(path.read_text(encoding="utf-8"), sid, self.agyproj)
        self.assertEqual(len(msgs), 2)
        self.assertTrue(msgs[0]["message"]["content"].startswith("[cross-ai] 从 Antigravity 转来的对话（2026-12-05，原会话 conv-tr，「README 翻译」）"))
        self.assertEqual(msgs[0]["timestamp"], "2026-12-05T10:00:00.123Z")
        last = [b["text"] for b in msgs[-1]["message"]["content"]]
        self.assertEqual(len(last), 2)  # 原来的回答 + 交接摘要
        self.assertIn("翻好了。", last[0])
        self.assertIn("[工具] write_file：", last[0])
        self.assertIn("交接摘要", last[1])

    def test_agy_to_codex_imports_synthesized_transcript(self):
        p = self.run_xai("--to", "codex", "--from", "agy", check=0)
        self.assertIn("codex resume thread-fake-1", p.stdout)
        imp = self.calls("codex-import")
        self.assertEqual(len(imp), 1)
        self.assertEqual(os.path.realpath(imp[0]["cwd"]), os.path.realpath(self.agyproj))
        src = Path(imp[0]["path"])  # Codex 只认 ~/.claude/projects 里的会话：临时放进去，导入完连同新建的文件夹一起删掉
        self.assertEqual(os.path.realpath(src.parent),
                         os.path.realpath(self.home / ".claude/projects" / xt.claude_project_dirname(os.path.realpath(self.agyproj))))
        self.assertFalse(src.exists())
        self.assertFalse(src.parent.exists())
        sid = src.stem
        msgs = self.check_claude_jsonl(imp[0]["content"], sid, self.agyproj)
        self.assertIn("从 Antigravity 转来的对话", msgs[0]["message"]["content"])
        self.assertFalse(list((self.home / ".claude/projects").glob(f"*/{sid}.jsonl")))  # 没往 Claude 里写

    # ---------------------------------------------------------------- Claude → Codex（官方导入，原样交给 Codex）
    def test_claude_to_codex_imports_original_file(self):
        p = self.run_xai("--session", "c-tr", check=0)  # 没有 --to、不在任何一家里：默认转到 Codex
        self.assertIn("thread-fake-1", p.stdout)
        self.assertIn("codex resume thread-fake-1", p.stdout)
        imp = self.calls("codex-import")[0]
        self.assertTrue(imp["path"].endswith("/c-tr.jsonl"))
        self.assertEqual(imp["cwd"], os.path.realpath(self.cproj))  # 用原会话的工作目录

    def test_claude_to_codex_minimal_v01_session(self):
        proj = self.home / ".claude" / "projects" / "-tmp-proj"
        proj.mkdir(parents=True)
        (proj / "abc-123.jsonl").write_text('{"type":"user","message":{"content":"hi"}}\n')
        p = self.run_xai("--session", "abc-123", check=0)
        self.assertIn("codex resume thread-fake-1", p.stdout)
        p = self.run_xai("--session", "abc-123", env_extra={"FAKE_CODEX_BARE_COMPLETED": "1"}, check=0)  # 旧版 Codex：看导入记录
        self.assertIn("codex resume thread-fake-1", p.stdout)

    def test_claude_file_outside_projects_is_rejected_clearly(self):
        f = self.home / "elsewhere" / "s.jsonl"
        f.parent.mkdir()
        f.write_text('{"type":"user","message":{"content":"hi"}}\n')
        p = self.run_xai("--to", "codex", "--session", str(f), check=2)
        self.assertIn("Codex 没导入：external agent session was not detected", p.stderr)
        self.assertIn("~/.claude/projects", p.stderr)

    # ---------------------------------------------------------------- → Antigravity（要花额度）
    def test_to_agy_needs_confirm_cost(self):
        p = self.run_xai("--to", "agy", "--from", "claude", "--session", "c-tr", check=2)
        self.assertIn("tokens", p.stdout)
        self.assertIn("--confirm-cost", p.stderr)
        self.assertEqual(self.calls("agy"), [])
        self.assertFalse((self.home / ".cross-ai" / "transfers").exists())

    def test_to_agy_with_confirm_cost_seeds_conversation(self):
        (self.home / ".cross-ai").mkdir()
        (self.home / ".cross-ai/config.json").write_text(json.dumps({"agy_seed_model": "fake-seed-model"}))
        p = self.run_xai("--to", "agy", "--from", "claude", "--session", "c-tr", "--confirm-cost", check=0)
        self.assertIn("agy --conversation conv-fake-1", p.stdout)
        self.assertNotIn("不是单纯的 OK", p.stdout)
        (call,) = self.calls("agy")
        argv = call["argv"]
        self.assertEqual(call["depth"], "1")
        seed = Path(argv[argv.index("--add-dir") + 1])
        self.assertEqual(sorted(f.name for f in seed.iterdir()), ["card.md", "transcript.md"])
        self.assertIn("解释一下这个电路", (seed / "transcript.md").read_text(encoding="utf-8"))
        self.assertIn("先看节点电压。\n[工具] Bash：List", (seed / "transcript.md").read_text(encoding="utf-8"))
        self.assertEqual(argv[argv.index("--model") + 1], "fake-seed-model")
        self.assertIn("--output-format", argv)
        self.assertTrue(argv[-1].startswith("--print=[cross-ai] 从 Claude 转来的对话（2026-12-05，原会话 c-tr"))
        self.assertIn(str(seed / "transcript.md"), argv[-1])
        self.assertIn('"conversation": "conv-fake-1"', (self.home / ".cross-ai/calls.jsonl").read_text())

    def test_to_agy_falls_back_to_default_models_and_logs_estimate(self):
        (self.home / ".cross-ai").mkdir()
        (self.home / ".cross-ai/config.json").write_text(json.dumps({"default_models": {"agy": "fake-default-model"}}))
        self.run_xai("--to", "agy", "--from", "claude", "--session", "c-tr", "--confirm-cost", check=0)
        argv = self.calls("agy")[0]["argv"]
        self.assertEqual(argv[argv.index("--model") + 1], "fake-default-model")
        row = json.loads((self.home / ".cross-ai/calls.jsonl").read_text().splitlines()[-1])
        self.assertEqual(row["tokens"], 42)
        self.assertGreater(row["est_tokens"], tr.AGY_BASE_TOKENS)

    def test_codex_to_agy(self):
        p = self.run_xai("--to", "agy", "--from", "codex", "--confirm-cost", check=0)
        self.assertIn("agy --conversation conv-fake-1", p.stdout)
        argv = self.calls("agy")[0]["argv"]
        seed = Path(argv[argv.index("--add-dir") + 1])
        md = (seed / "transcript.md").read_text(encoding="utf-8")
        self.assertIn("把 parser 改成流式", md)
        self.assertIn("顺便看看性能", md)

    # ---------------------------------------------------------------- 试运行、拦截
    def test_dry_run_writes_nothing(self):
        for args in (("--to", "claude", "--from", "codex"), ("--to", "codex", "--from", "agy"),
                     ("--to", "codex", "--session", "c-tr"), ("--to", "agy", "--from", "codex")):
            p = self.run_xai(*args, "--dry-run", check=0)
            self.assertIn("试运行", p.stdout)
        self.assertEqual(self.calls(), [])
        self.assertEqual([p.name for p in (self.home / ".claude/projects").iterdir()], [xt.claude_project_dirname(os.path.realpath(self.cproj))])
        self.assertFalse((self.home / ".cross-ai").exists())

    def test_refusals(self):
        self.assertIn("不用转", self.run_xai("--to", "codex", "--from", "codex", check=2).stderr)
        self.assertIn("被 cross-ai 调用", self.run_xai("--to", "claude", env_extra={"CROSS_AI_DEPTH": "1"}, check=2).stderr)
        self.assertIn("找不到", self.run_xai("--to", "claude", "--session", "nope-nope", check=2).stderr)
        self.assertIn("不认识", self.run_xai("--to", "gpt", check=2).stderr)

    def test_no_session_anywhere(self):
        empty = tempfile.TemporaryDirectory()
        self.addCleanup(empty.cleanup)
        p = self.run_xai("--to", "agy", env_extra={"HOME": empty.name, "CODEX_HOME": empty.name + "/.codex"}, cwd=empty.name, check=2)
        self.assertIn("不知道要转哪一段", p.stderr)


class TransferUnitTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.saved = {k: os.environ.get(k) for k in ENV_KEYS}
        for k in ENV_KEYS:
            os.environ.pop(k, None)
        os.environ.update(HOME=str(self.home), CROSS_AI_HOME=str(self.home / ".cross-ai"), CODEX_HOME=str(self.home / ".codex"))

    def tearDown(self):
        for k, v in self.saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.tmp.cleanup()

    def test_claude_dirname_matches_claude_code(self):
        # 期望值是用 Claude Code 2.1 的原函数（JavaScript）对同样的输入算出来的
        self.assertEqual(xt.claude_project_dirname("/tmp/a b.c/😀/中文_x"), "-tmp-a-b-c-------x")  # emoji 占两个 UTF-16 码元
        self.assertEqual(xt.claude_project_dirname("/home/dev/" + "a" * 195), "-home-dev-" + "a" * 190 + "-vewzzu")
        long = "/work/" + "very-long-folder-name/" * 10 + "项目 😀/end"
        self.assertEqual(xt.claude_project_dirname(long), ("-work-" + "very-long-folder-name-" * 10)[:200] + "-1gbes5")
        self.assertEqual(xt.claude_project_dirname("/Users/x/My Project"), "-Users-x-My-Project")

    def test_project_dir_prefers_existing_folder(self):
        target = self.home / "w"
        target.mkdir()
        root = self.home / ".claude/projects"
        self.assertEqual(tr.claude_project_dir(str(target)), root / xt.claude_project_dirname(os.path.realpath(target)))
        existing = root / xt.claude_project_dirname(str(target))  # 按原样路径（不是真实路径）建的老文件夹
        existing.mkdir(parents=True)
        if str(target) != os.path.realpath(target):
            self.assertEqual(tr.claude_project_dir(str(target)), existing)

    def session(self, turns, kind="Codex"):
        return {"kind": kind, "id": "s-1", "path": "/x/s-1.jsonl", "title": "t", "cwd": "/w", "branch": "", "start": "",
                "end": "", "turns": turns}

    def turn(self, role, text="", tools=(), ts="2026-12-05T09:00:00Z"):
        return {"role": role, "ts": ts, "text": text, "tools": [
            {"name": "x", "summary": s, "paths": [], "command": None, "todos": None, "shown": True} for s in tools]}

    def test_conversation_alternates_and_brackets(self):
        s = self.session([self.turn("assistant", "先说两句"), self.turn("assistant", "", ["Bash：ls " + "y" * 500]),
                          self.turn("user", "<command-name>/clear</command-name>"), self.turn("user", "问题一"),
                          self.turn("user", "补充"), self.turn("assistant", "回答")])
        turns, stats = tr.conversation(s, tr.card_message(s, tr.handoff_card(s)))
        self.assertEqual([t["role"] for t in turns], ["user", "assistant", "user", "assistant"])
        self.assertTrue(turns[0]["blocks"][0].startswith("[cross-ai] 从 Codex 转来的对话（"))
        self.assertNotIn("先说两句", turns[0]["blocks"][0])  # 原记录以助手开头：转交说明单独成一条
        self.assertIn("先说两句", turns[1]["blocks"][0])
        tool_line = turns[1]["blocks"][0].splitlines()[-1]
        self.assertTrue(tool_line.startswith("[工具] Bash：ls") and len(tool_line) == 200)
        self.assertEqual(turns[2]["blocks"], ["问题一\n\n补充"])  # 系统塞的 /clear 去掉、连着的合并
        self.assertEqual(len(turns[3]["blocks"]), 2)
        self.assertEqual((stats["tools_dropped"], stats["turns_dropped"]), (0, 0))

    def test_size_cap_drops_tools_first_then_turns(self):
        tools_heavy = [self.turn(r, f"第 {i} 句", ["Bash：" + "z" * 300] * 20) for i, r in enumerate(["user", "assistant"] * 60)]
        _, text, stats = tr.synthesize(self.session(tools_heavy), str(self.home))
        self.assertGreater(stats["tools_dropped"], 0)
        self.assertEqual(stats["turns_dropped"], 0)
        self.assertLess(len(text.encode()), tr.CAP_BYTES)
        self.assertIn("第 0 句", text)
        self.assertIn(f"省略了最早的 {stats['tools_dropped']} 条工具摘要和最早的 0 段对话", text)

        text_heavy = [self.turn(r, f"第 {i} 句 " + "字" * 3000, ["Bash：ls"]) for i, r in enumerate(["user", "assistant"] * 60)]
        _, text, stats = tr.synthesize(self.session(text_heavy), str(self.home))
        self.assertEqual(stats["tools_dropped"], 120)
        self.assertGreater(stats["turns_dropped"], 0)
        self.assertLess(len(text.encode()), tr.CAP_BYTES)
        rows = [json.loads(l) for l in text.splitlines()][:-1]
        self.assertEqual([r["type"] for r in rows], ["user", "assistant"] * (len(rows) // 2))
        c = [r["message"]["content"] for r in rows]
        body = [b for x in c for b in ([x] if isinstance(x, str) else [blk["text"] for blk in x])][:-1]  # 不算交接摘要
        self.assertFalse(any("第 0 句 " in b for b in body))
        self.assertTrue(any(b.startswith("第 119 句") for b in body))

        huge = [self.turn("user", "开头" + "长" * 300_000 + "结尾")]
        _, text, _ = tr.synthesize(self.session(huge), str(self.home))
        self.assertLess(len(text.encode()), tr.CAP_BYTES)
        self.assertIn("结尾", text)

    def test_timestamps(self):
        self.assertEqual(tr._fmt_ts(tr._parse_ts("2026-12-05T10:00:00.123456789Z")), "2026-12-05T10:00:00.123Z")
        self.assertEqual(tr._fmt_ts(tr._parse_ts("2026-12-05T18:00:00+08:00")), "2026-12-05T10:00:00.000Z")
        self.assertEqual(tr._fmt_ts(tr._parse_ts("1796000000000")), tr._fmt_ts(tr._parse_ts("1796000000")))
        self.assertIsNone(tr._parse_ts("yesterday"))
        line = tr._timeline([{"ts": ""}, {"ts": "2026-12-05T10:00:05Z"}, {"ts": "2026-12-05T10:00:01Z"}, {"ts": "bad"}])
        self.assertEqual([tr._fmt_ts(d)[11:19] for d in line], ["10:00:05"] * 4)

    def test_card_is_xai_cards_card(self):
        s = self.session([self.turn("user", "把 parser 改成流式"), self.turn("assistant", "改好了")])
        _, text, _ = tr.synthesize(s, str(self.home))
        last = json.loads(text.splitlines()[-2])["message"]["content"][-1]["text"]
        self.assertEqual(last, tr.card_message(s, xcards.render_card(xcards.build_card(s))))
        self.assertTrue(last.startswith("（交接摘要：cross-ai 按 Codex 的原记录自动整理"))
        self.assertIn("## 交接卡 · Codex · t", last)
        self.assertIn("- 目标：把 parser 改成流式", last)
        # 之后给这段合成会话生成交接卡时，交接卡那段不算「进展」
        self.assertEqual(xcards.strip_card_note("改好了\n\n" + last), "改好了")

        err = io.StringIO()
        with mock.patch.object(tr.xcards, "build_card", side_effect=ValueError("boom")), contextlib.redirect_stderr(err):
            card = tr.handoff_card(s)
        self.assertEqual(card, "## 交接卡 · Codex\n- 完整记录：/x/s-1.jsonl")
        self.assertIn("交接卡生成出错", err.getvalue())

if __name__ == "__main__":
    unittest.main()
