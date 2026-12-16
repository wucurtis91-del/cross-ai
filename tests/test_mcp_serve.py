"""Exercise the MCP wire protocol and the real command handlers with fake vendor CLIs."""
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "skills/cross-ai/scripts/cross_ai.py"
CLIENT = {"name": "test-client", "version": "1"}
META = {"io.modelcontextprotocol/protocolVersion": "2026-07-28",
        "io.modelcontextprotocol/clientCapabilities": {}, "io.modelcontextprotocol/clientInfo": CLIENT}


def request(id_, method, **params):
    return {"jsonrpc": "2.0", "id": id_, "method": method, "params": params}


def call(id_, name, **arguments):
    return request(id_, "tools/call", name=name, arguments=arguments)


HANDSHAKE = [request(1, "initialize", protocolVersion="2025-11-25", capabilities={}, clientInfo=CLIENT),
             {"jsonrpc": "2.0", "method": "notifications/initialized"}]


class ServerTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.env = {"HOME": str(self.home), "PATH": os.pathsep.join([str(ROOT / "tests/fake_bin"), "/usr/bin", "/bin"]),
                    "CODEX_HOME": str(self.home / ".codex"), "CROSS_AI_HOME": str(self.home / ".cross-ai"),
                    "CROSS_AI_LANG": "en", "FAKE_LOG": str(self.home / "log"),
                    "FAKE_PROMPTS": str(self.home / "prompts")}

    def start(self, flags=()):
        p = subprocess.Popen([sys.executable, "-I", str(SCRIPT), "mcp", "serve", *flags],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             text=True, cwd=self.home, env=self.env)
        self.addCleanup(p.__exit__, None, None, None)
        self.addCleanup(p.kill)
        timer = threading.Timer(15, p.kill)
        timer.start()
        self.addCleanup(timer.cancel)
        return p

    def exchange(self, *messages, handshake=True, flags=()):
        lines = [*HANDSHAKE, *messages] if handshake else messages
        p = self.start(flags)
        expected = {m.get("id") if isinstance(m, dict) else None for m in lines
                    if not isinstance(m, dict) or "id" in m}
        p.stdin.write("".join((m if isinstance(m, str) else json.dumps(m)) + "\n" for m in lines))
        p.stdin.flush()
        replies = {}
        while expected - replies.keys():
            line = p.stdout.readline()
            self.assertTrue(line, "MCP server closed stdout before all replies arrived")
            reply = json.loads(line)
            self.assertEqual(reply["jsonrpc"], "2.0")
            self.assertNotIn(reply["id"], replies, "duplicate reply")
            replies[reply["id"]] = reply
        p.stdin.close()
        self.assertEqual(p.stdout.read(), "")
        self.assertEqual(p.wait(), 0, p.stderr.read())
        return replies

    def test_team_tools_only_inspect_one_run_without_acks_or_execution(self):
        def cli(*args):
            return json.loads(subprocess.check_output([sys.executable, str(SCRIPT), "team", *args, "--json"],
                                                       cwd=self.home, env=self.env))
        run = cli("create", "--from", "codex", "question")["id"]
        cli("send", run, "--sender", "task1", "hello")
        r = self.exchange(call(2, "team_status", id=run), call(3, "team_inbox", id=run),
                          call(4, "team_status", id=run, write=True), call(5, "team_inbox", id="../.."))
        self.assertEqual(r[2]["result"]["structuredContent"]["unread"], 1)
        self.assertNotIn("hello", str(r[2]))
        self.assertEqual(r[3]["result"]["structuredContent"]["messages"][0]["body"], "hello")
        self.assertTrue(r[4]["result"]["isError"])
        self.assertTrue(r[5]["result"]["isError"])
        self.assertEqual(len(cli("inbox", run)["messages"]), 1)
        self.assertFalse((self.home / "log").exists())

    def test_handoff_only_filters_catalog_and_rejects_direct_calls(self):
        team = json.loads(subprocess.check_output(
            [sys.executable, str(SCRIPT), "team", "create", "--from", "claude", "--max-calls", "0",
             "offline", "--json"], cwd=self.home, env=self.env))["id"]
        for modern in (False, True):
            with self.subTest(modern=modern):
                meta = {"_meta": META} if modern else {}
                requests = [request(2, "tools/list", **meta)]
                for i, (name, arguments) in enumerate([
                    ("team_status", {"id": team}), ("team_inbox", {"id": team}),
                    ("ask", {"to": "codex", "prompt": "test"}), ("review", {"to": "codex"}),
                    ("check", {}), ("quota", {}),
                ], 3):
                    requests.append(request(i, "tools/call", name=name, arguments=arguments, **meta))
                r = self.exchange(*requests, handshake=not modern, flags=("--handoff-only",))
                self.assertEqual({t["name"] for t in r[2]["result"]["tools"]}, {"team_status", "team_inbox"})
                self.assertEqual(r[3]["result"]["structuredContent"]["coordinator"], "claude")
                self.assertEqual(r[4]["result"]["structuredContent"]["messages"], [])
                for i in range(5, 9):
                    self.assertEqual(r[i]["error"]["code"], -32602)
        self.assertFalse((self.home / "log").exists())
        self.assertFalse((self.home / "prompts").exists())

    def test_handshake_catalog_and_ping(self):
        replies = self.exchange(request("list", "tools/list"), request(3, "ping"))
        self.assertEqual(set(replies), {1, "list", 3})
        init = replies[1]["result"]
        self.assertEqual(init["protocolVersion"], "2025-11-25")
        self.assertEqual(init["serverInfo"]["name"], "cross-ai")
        self.assertIn("tools", init["capabilities"])
        schemas = {t["name"]: t["inputSchema"] for t in replies["list"]["result"]["tools"]}
        self.assertEqual(set(schemas), {"ask", "review", "quota", "check", "team_status", "team_inbox"})
        self.assertNotIn("write", schemas["ask"]["properties"])
        self.assertFalse(schemas["ask"]["additionalProperties"])
        self.assertEqual(replies[3]["result"], {})

    def test_current_revision_without_handshake(self):
        replies = self.exchange(request(1, "tools/list", _meta=META), request(2, "server/discover", _meta=META),
                                request(3, "tools/call", name="quota", _meta=META),
                                request(4, "tools/list", _meta={**META, "io.modelcontextprotocol/protocolVersion": "future"}),
                                handshake=False)
        for id_ in (1, 2, 3):
            self.assertEqual(replies[id_]["result"]["resultType"], "complete")
        self.assertTrue(replies[1]["result"]["tools"])
        self.assertIn("ttlMs", replies[1]["result"])
        self.assertIn("2026-07-28", replies[2]["result"]["supportedVersions"])
        self.assertEqual(replies[4]["error"]["code"], -32022)
        bad = self.exchange(request(5, "tools/list", _meta={**META, "io.modelcontextprotocol/clientInfo": []}),
                            handshake=False)
        self.assertEqual(bad[5]["error"]["code"], -32602)

    def test_ask_passes_readonly_options_and_redacts_files(self):
        proj = self.home / "project"
        proj.mkdir()
        (proj / "notes.txt").write_text("notes: sk-ant-abcdefghijklmnopqrstu")
        (self.home / ".cross-ai").mkdir(exist_ok=True)  # the MCP ask stays read-only even with default_write on
        (self.home / ".cross-ai" / "config.json").write_text('{"default_write": true}')
        replies = self.exchange(call(2, "ask", to="codex", prompt="-", files=["notes.txt"],
                                     cwd=str(proj), model="test-model", effort="high", timeout=10),
                                request(3, "ping"))
        self.assertIn("sandbox=read-only secret_leaked=False", replies[2]["result"]["content"][0]["text"])
        self.assertEqual(replies[3]["result"], {})
        sent = json.loads((self.home / "prompts").read_text())["prompt"]
        self.assertIn("notes:", sent)
        self.assertNotIn("sk-ant-", sent)
        argv = [json.loads(s) for s in (self.home / "log").read_text().splitlines()][-1]
        self.assertEqual(argv["cwd"], str(proj))
        self.assertEqual(argv["depth"], "1")
        self.assertIn("test-model", argv["argv"])
        self.assertIn('model_reasoning_effort="high"', argv["argv"])

    def test_review_returns_findings_and_redacts_focus_and_patch(self):
        repo = self.home / "repo"
        repo.mkdir()
        subprocess.run(["git", "init", "-q"], cwd=repo, env=self.env, check=True)
        secret = "sk-ant-abcdefghijklmnopqrstu"
        (repo / "app.py").write_text("example = '" + secret + "'\n")
        reply = self.exchange(call(2, "review", to="agy", cwd=str(repo), focus="look for " + secret,
                                   adversarial=True))[2]["result"]
        self.assertIn("off-by-one", reply["content"][0]["text"])
        self.assertEqual(reply["structuredContent"]["reviewers"][0]["target"], "agy")
        sent = json.loads((self.home / "prompts").read_text())["prompt"]
        self.assertIn("look for ", sent)
        self.assertNotIn(secret, sent)
        self.assertIn("--sandbox", json.loads((self.home / "log").read_text())["argv"])

    def test_diagnostics(self):
        replies = self.exchange(call(2, "quota"), call(3, "check"))
        self.assertTrue(replies[2]["result"]["structuredContent"]["agy"]["windows"])
        report = replies[3]["result"]["content"][0]["text"]
        self.assertIn("codex-cli 0.0.0-fake", report)
        self.assertNotIn("someone@example.com", report)

    def test_bad_messages_do_not_call_a_vendor_or_stop_the_server(self):
        for message, code in (("{", -32700), ([], -32600)):
            with self.subTest(message=message):
                reply = self.exchange(message, request(9, "ping"))
                self.assertEqual(reply[None]["error"]["code"], code)
                self.assertEqual(reply[9]["result"], {})
        replies = self.exchange(request(2, "bad/method"), request(3, "tools/call", name="unknown"),
                                request(4, "tools/call", name="ask", arguments=[]),
                                call(5, "ask", to="claude", prompt="x", write=True),
                                call(6, "ask", to="codex", prompt="x", timeout=True),
                                call(7, "review", to="agy", base="main", commit="HEAD"),
                                call(8, "check", unexpected=1), call(9, "ask", prompt="x"),
                                {"jsonrpc": "2.0", "method": "tools/call", "params": {"name": "check"}})
        self.assertEqual(set(replies), set(range(1, 10)))
        self.assertEqual(replies[2]["error"]["code"], -32601)
        for id_ in (3, 4):
            self.assertEqual(replies[id_]["error"]["code"], -32602)
        for id_ in range(5, 10):
            self.assertTrue(replies[id_]["result"]["isError"])
        self.assertFalse((self.home / "log").exists())

    def test_legacy_version_negotiation_and_missing_initialization(self):
        replies = self.exchange(request(9, "tools/list"), request(2, "initialize", protocolVersion="future",
                                clientInfo=CLIENT, capabilities={}), handshake=False)
        self.assertIn("error", replies[9])
        self.assertEqual(replies[2]["result"]["protocolVersion"], "2025-11-25")
        for asked in ("2025-06-18", "2025-03-26"):
            older = self.exchange(request(1, "initialize", protocolVersion=asked, clientInfo=CLIENT, capabilities={}),
                                  handshake=False)
            self.assertEqual(older[1]["result"]["protocolVersion"], asked)

    def test_timeout_and_incomplete_answer_are_tool_errors(self):
        self.env["FAKE_SLEEP"] = "2"
        reply = self.exchange(call(2, "ask", to="codex", prompt="hello", timeout=1))[2]["result"]
        self.assertTrue(reply["isError"])
        self.assertIn("1 s", reply["content"][0]["text"])
        self.env.pop("FAKE_SLEEP")
        reply = self.exchange(call(2, "ask", to="agy", prompt="STUB-PLEASE"))[2]["result"]
        self.assertTrue(reply["isError"])
        self.assertIn("plan", reply["content"][0]["text"])

    @unittest.skipUnless(os.name == "posix", "process group cancellation is POSIX-specific")
    def test_cancel_and_disconnect_during_vendor_call(self):
        self.env["FAKE_SLEEP"] = "30"
        for disconnect in (False, True):
            with self.subTest(disconnect=disconnect):
                prompt_log = self.home / "prompts"
                if prompt_log.exists():
                    prompt_log.unlink()
                p = self.start()
                msgs = [*HANDSHAKE, call(2, "ask", to="codex", prompt="slow")]
                p.stdin.write("".join(json.dumps(m) + "\n" for m in msgs))
                p.stdin.flush()
                self.assertEqual(json.loads(p.stdout.readline())["id"], 1)
                deadline = time.monotonic() + 8
                while not prompt_log.exists() and time.monotonic() < deadline:
                    time.sleep(0.02)
                self.assertTrue(prompt_log.exists(), "fake CLI did not start")
                if not disconnect:
                    p.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/cancelled",
                                              "params": {"requestId": 2}}) + "\n")
                    p.stdin.write(json.dumps(request(3, "ping")) + "\n")
                    p.stdin.flush()
                    self.assertEqual(json.loads(p.stdout.readline())["id"], 3)
                p.stdin.close()
                self.assertEqual(p.wait(timeout=5), 0)
                self.assertEqual(p.stdout.read(), "")

    def test_depth_and_caller_guards(self):
        for env, flags, why in [({"CROSS_AI_DEPTH": "1"}, (), "cannot call another app"),
                                ({"CLAUDECODE": "1"}, (), "Do not call yourself"),
                                ({}, ("--from", "claude"), "Do not call yourself")]:
            with self.subTest(env=env, flags=flags):
                self.env.update(env)
                replies = self.exchange(call(2, "ask", to="claude", prompt="hello"),
                                        call(3, "review", to="claude"), flags=flags)
                for id_ in (2, 3):
                    self.assertTrue(replies[id_]["result"]["isError"])
                    self.assertIn(why, replies[id_]["result"]["content"][0]["text"])
                for k in env:
                    self.env.pop(k)
        self.assertFalse((self.home / "log").exists())
