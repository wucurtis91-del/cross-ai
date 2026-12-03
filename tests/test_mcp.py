"""xai_mcp（cross-ai mcp）的测试：临时 HOME + tests/fake_bin 里的假 claude / codex / agy，不碰真实配置。

    python3 -m unittest discover -s tests -v
"""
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
import xai_mcp as xm  # noqa: E402

SECRET = "sekrit-value-123456"

CLAUDE_SERVERS = {
    "fs": {"type": "stdio", "command": "npx", "args": ["-y", "@modelcontextprotocol/server-filesystem", "/work"]},
    "keyed": {"command": "node", "args": ["server.js"], "env": {"API_KEY": SECRET}},
    "remote": {"type": "http", "url": "https://mcp.example.com/mcp", "headers": {"Authorization": "Bearer ${EXAMPLE_TOKEN}"}},
    "legacy": {"type": "sse", "url": "https://old.example.com/sse"},
}
CODEX_ROWS = [
    {"name": "code-review", "enabled": False, "disabled_reason": None,
     "transport": {"type": "stdio", "command": "/bin/sh", "args": ["-c", "exec node ./server.mjs"], "env": None,
                   "env_vars": ["PATH", "CODEX_HOME"], "cwd": "/opt/x/.codex/plugins/cache/openai-bundled/code-review/1/."}},
    {"name": "app-tools", "enabled": True, "disabled_reason": None,
     "transport": {"type": "stdio", "command": "/Applications/Some.app/Contents/Resources/node", "args": [], "env": None,
                   "env_vars": [], "cwd": None}},
    {"name": "fs", "enabled": True, "disabled_reason": None,
     "transport": {"type": "stdio", "command": "npx", "args": ["-y", "@modelcontextprotocol/server-filesystem", "/other"],
                   "env": None, "env_vars": [], "cwd": None}},
    {"name": "docs", "enabled": True, "disabled_reason": None,
     "transport": {"type": "streamable_http", "url": "https://docs.example.com/mcp", "bearer_token_env_var": None,
                   "http_headers": None, "env_http_headers": {"X-Api-Key": "DOCS_KEY"}, "http_headers_helper": None}},
    {"name": "sleepy", "enabled": False, "disabled_reason": None,
     "transport": {"type": "stdio", "command": "sleepy-mcp", "args": [], "env": None, "env_vars": [], "cwd": None}},
]
AGY_SERVERS = {"fs": {"command": "npx", "args": ["-y", "@modelcontextprotocol/server-filesystem", "/work"]}}


class McpCliTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.log = self.home / "fake.log"
        env = {k: v for k, v in os.environ.items() if not re.match(r"^(CLAUDE|CODEX_|ANTIGRAVITY_|CROSS_AI_|FAKE_)", k)}
        env.update(HOME=str(self.home), PATH=f"{FAKE_BIN}{os.pathsep}/usr/bin{os.pathsep}/bin",
                   CROSS_AI_HOME=str(self.home / ".cross-ai"), CODEX_HOME=str(self.home / ".codex"), FAKE_LOG=str(self.log))
        self.env = env
        self.write_claude(CLAUDE_SERVERS)
        self.write_codex(CODEX_ROWS)
        self.write_agy(AGY_SERVERS)

    def tearDown(self):
        self.tmp.cleanup()

    # 三家的配置文件（假 CLI 也读写这些地方）
    def write_claude(self, servers):
        (self.home / ".claude.json").write_text(json.dumps({"numStartups": 7, "mcpServers": servers}))

    def write_codex(self, rows):
        (self.home / ".codex").mkdir(exist_ok=True)
        (self.home / ".codex" / "fake_mcp.json").write_text(json.dumps(rows))

    def write_agy(self, servers):
        (self.home / ".gemini" / "config").mkdir(parents=True, exist_ok=True)
        (self.home / ".gemini" / "config" / "mcp_config.json").write_text(json.dumps({"mcpServers": servers}))

    def run_xai(self, *args, env_extra=None, check=None):
        p = subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True, text=True, cwd=self.home,
                           env=dict(self.env, **(env_extra or {})), timeout=60)
        if check is not None:
            self.assertEqual(p.returncode, check, f"stdout={p.stdout}\nstderr={p.stderr}")
        return p

    def adds(self):
        if not self.log.exists():
            return []
        rows = [json.loads(x) for x in self.log.read_text().splitlines()]
        return [(r["bin"], r["argv"]) for r in rows if r["argv"][:2] in (["mcp", "add"], ["mcp", "add-json"])]

    def matrix(self):
        out = json.loads(self.run_xai("mcp", "status", "--json", check=0).stdout)
        return {n: {v: (c["cell"] if c else "—") for v, c in cells.items()} for n, cells in out["servers"].items()}

    # ---------------------------------------------------------------- status
    def test_status_matrix(self):
        p = self.run_xai("mcp", "status", check=0)
        self.assertRegex(p.stdout, r"keyed \*\s+✓\s+—\s+—")
        self.assertRegex(p.stdout, r"fs\s+✓\s+≠\s+✓")
        self.assertRegex(p.stdout, r"sleepy\s+—\s+停用\s+—")
        self.assertIn("不管（各家自带或 mcp_ignore）：app-tools、code-review", p.stdout)
        self.assertIn("codex mcp list --json", p.stdout)
        self.assertNotIn(SECRET, p.stdout)
        m = self.matrix()
        self.assertEqual(m["docs"], {"claude": "—", "codex": "✓", "agy": "—"})
        self.assertNotIn("code-review", m)
        j = self.run_xai("mcp", "status", "--json", check=0).stdout
        self.assertNotIn(SECRET, j)  # JSON 也只给环境变量名
        self.assertIn('"API_KEY"', j)
        self.assertEqual(self.adds(), [])

    def test_mcp_ignore_from_config(self):
        (self.home / ".cross-ai").mkdir()
        (self.home / ".cross-ai" / "config.json").write_text(json.dumps({"mcp_ignore": ["legacy", "docs"]}))
        m = self.matrix()
        self.assertNotIn("legacy", m)
        self.assertNotIn("docs", m)

    # ---------------------------------------------------------------- sync
    def test_sync_is_dry_run_by_default(self):
        p = self.run_xai("mcp", "sync", check=0)
        self.assertIn("预演", p.stdout)
        self.assertIn("codex mcp add remote --url https://mcp.example.com/mcp --bearer-token-env-var EXAMPLE_TOKEN", p.stdout)
        self.assertIn("claude mcp add-json -s user docs", p.stdout)
        self.assertIn("${DOCS_KEY}", p.stdout)  # 只是引用环境变量名，不算秘密，照样显示
        self.assertIn("带明文值（env API_KEY），加 --include-env 才同步", p.stdout)
        self.assertIn("Codex  fs：已经有同名的", p.stdout)
        self.assertIn("Antigravity  legacy：Antigravity 不支持 sse", p.stdout)
        self.assertIn("Antigravity  remote：值里有 ${…}", p.stdout)
        self.assertIn("sleepy：在 Codex 里停用了", p.stdout)
        self.assertEqual(self.adds(), [])
        self.assertEqual(json.loads((self.home / ".claude.json").read_text())["mcpServers"], CLAUDE_SERVERS)

    def test_sync_apply_uses_official_commands(self):
        p = self.run_xai("mcp", "sync", "--apply", "--include-env", check=0)
        self.assertNotIn(SECRET, p.stdout + p.stderr)
        self.assertIn("--env 'API_KEY=***'", p.stdout)
        self.assertIn("完成 4 条，失败 0 条", p.stdout)
        adds = self.adds()
        self.assertIn(("claude", ["mcp", "add-json", "-s", "user", "docs",
                                  json.dumps({"type": "http", "url": "https://docs.example.com/mcp",
                                              "headers": {"X-Api-Key": "${DOCS_KEY}"}})]), adds)
        self.assertIn(("codex", ["mcp", "add", "remote", "--url", "https://mcp.example.com/mcp",
                                 "--bearer-token-env-var", "EXAMPLE_TOKEN"]), adds)
        self.assertIn(("codex", ["mcp", "add", "keyed", "--env", f"API_KEY={SECRET}", "--", "node", "server.js"]), adds)
        self.assertIn(("agy", ["mcp", "add", "--env", f"API_KEY={SECRET}", "keyed", "node", "server.js"]), adds)
        self.assertEqual(len(adds), 4)
        m = self.matrix()  # 同步以后再看：补上的都在了，原有的不一样的那个没动
        self.assertEqual(m["keyed"], {"claude": "✓", "codex": "✓", "agy": "✓"})
        self.assertEqual(m["docs"], {"claude": "✓", "codex": "✓", "agy": "—"})
        self.assertEqual(m["fs"], {"claude": "✓", "codex": "≠", "agy": "✓"})
        claude_cfg = json.loads((self.home / ".claude.json").read_text())
        self.assertEqual(claude_cfg["numStartups"], 7)  # 假 claude 写回时保留了其他键
        calls = [json.loads(x) for x in (self.home / ".cross-ai" / "calls.jsonl").read_text().splitlines()]
        self.assertEqual(sum(1 for c in calls if c.get("kind") == "mcp-add" and c["ok"]), 4)
        self.assertNotIn(SECRET, (self.home / ".cross-ai" / "calls.jsonl").read_text())
        p = self.run_xai("mcp", "sync", "--include-env", check=0)  # 再跑一次没有要补的
        self.assertIn("没有要补的", p.stdout)

    def test_only_and_to_filters(self):
        self.run_xai("mcp", "sync", "--apply", "--include-env", "--only", "keyed", "--to", "agy", check=0)
        self.assertEqual(self.adds(), [("agy", ["mcp", "add", "--env", f"API_KEY={SECRET}", "keyed", "node", "server.js"])])
        p = self.run_xai("mcp", "sync", "--only", "nope,code-review", check=0)
        self.assertIn("没有叫 nope 的服务器", p.stdout)
        self.assertIn("没有叫 code-review 的服务器（各家自带", p.stdout)

    def test_apply_failure_is_reported_without_leaking(self):
        p = self.run_xai("mcp", "sync", "--apply", "--include-env", "--to", "codex", env_extra={"FAKE_MCP_FAIL": "keyed"}, check=1)
        self.assertIn("✗ codex mcp add keyed", p.stdout)
        self.assertIn("fake add failed", p.stdout)
        self.assertNotIn(SECRET, p.stdout + p.stderr)
        self.assertIn("失败 1 条", p.stdout)

    def test_unreadable_target_is_not_written(self):
        p = self.run_xai("mcp", "sync", "--apply", "--include-env", env_extra={"FAKE_CODEX_MCP_BROKEN": "1"}, check=0)
        self.assertIn("Codex：读不到现有配置，不往里加", p.stdout)
        self.assertFalse(any(b == "codex" for b, _ in self.adds()))

    def test_missing_cli_is_skipped(self):
        if any(Path(d, "agy").exists() for d in ("/opt/homebrew/bin", "/usr/local/bin")):
            self.skipTest("find_bin 也会去这些目录找，本机装在那里就测不了「没装」")
        bin_dir = self.home / "bin"
        bin_dir.mkdir()
        for name in ("_common.py", "_mcp.py", "claude", "codex"):
            (bin_dir / name).symlink_to(FAKE_BIN / name)
        p = self.run_xai("mcp", "sync", "--apply", "--include-env", env_extra={"PATH": f"{bin_dir}{os.pathsep}/usr/bin{os.pathsep}/bin"}, check=0)
        self.assertIn("Antigravity：没装命令行，跳过", p.stdout)
        self.assertFalse(any(b == "agy" for b, _ in self.adds()))

    def test_agy_command_starting_with_dash_and_codex_to_claude_stdio(self):
        self.write_claude({})
        self.write_agy({})
        self.write_codex([{"name": "dashy", "enabled": True, "transport": {"type": "stdio", "command": "-weird", "args": ["a b"],
                                                                         "env": None, "env_vars": [], "cwd": None}}])
        self.run_xai("mcp", "sync", "--apply", check=0)
        adds = dict(self.adds())
        self.assertEqual(adds["agy"], ["mcp", "add", "dashy", "--", "-weird", "a b"])
        self.assertEqual(json.loads(adds["claude"][-1]), {"type": "stdio", "command": "-weird", "args": ["a b"]})

    def test_skips_what_official_commands_cannot_express(self):
        self.write_claude({
            "with-cwd": {"command": "node", "args": ["s.js"], "cwd": "/srv/app"},
            "hdr": {"type": "http", "url": "https://h.example.com/mcp", "headers": {"X-Team": "${TEAM}", "X-Org": "${ORG}"}},
            "query": {"type": "http", "url": "https://q.example.com/mcp?key=abcd1234"},
            "bad.name": {"command": "x"},
        })
        self.write_codex([])
        self.write_agy({})
        p = self.run_xai("mcp", "sync", check=0)
        self.assertIn("Codex  with-cwd：设了工作目录", p.stdout)
        self.assertIn("Codex  hdr：codex mcp add 只能设", p.stdout)
        self.assertIn("Codex  query：带明文值（网址里的查询参数或令牌）", p.stdout)
        self.assertIn("Codex  bad.name：Codex 的服务器名只能有", p.stdout)
        self.assertIn("agy mcp add bad.name x", p.stdout)
        p = self.run_xai("mcp", "sync", "--include-env", "--only", "query", "--to", "agy", check=0)
        self.assertIn("agy mcp add query 'https://q.example.com/mcp?***'", p.stdout)
        self.assertNotIn("abcd1234", p.stdout)

    def test_english_output(self):
        p = self.run_xai("mcp", "sync", env_extra={"CROSS_AI_LANG": "en"}, check=0)
        self.assertIn("Dry run", p.stdout)
        self.assertIn("has literal values (env API_KEY)", p.stdout)


class McpReadersTest(unittest.TestCase):
    """读配置的后备路径：同进程里直接调用，命令行用 mock 顶替。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.env = mock.patch.dict(os.environ, {"HOME": str(self.home), "CROSS_AI_HOME": str(self.home / ".cross-ai"),
                                                "CODEX_HOME": str(self.home / ".codex")})
        self.env.start()
        os.environ.pop("CROSS_AI_LANG", None)

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    @unittest.skipIf(xm.tomllib is None, "tomllib needs Python 3.11+")
    def test_codex_falls_back_to_config_toml(self):
        (self.home / ".codex").mkdir()
        (self.home / ".codex" / "config.toml").write_text(
            'model = "x"\n\n[mcp_servers.local]\ncommand = "node"\nargs = ["s.js"]\nenv_vars = ["GH_TOKEN"]\n\n'
            '[mcp_servers.local.env]\nMODE = "dev"\n\n'
            '[mcp_servers.web]\nurl = "https://w.example.com/mcp"\nbearer_token_env_var = "W_TOKEN"\nenabled = false\n')
        with mock.patch.object(xm.xc, "find_bin", return_value=None):
            servers, src, err = xm.read_codex()
        self.assertIsNone(err)
        self.assertEqual(src, "~/.codex/config.toml")
        self.assertEqual((servers["local"]["command"], servers["local"]["args"], servers["local"]["env"]),
                         ("node", ["s.js"], {"MODE": "dev"}))
        self.assertEqual(servers["local"]["env_vars"], ["GH_TOKEN"])
        self.assertEqual(servers["web"]["type"], "http")
        self.assertEqual(servers["web"]["headers"], {"Authorization": "Bearer ${W_TOKEN}"})
        self.assertFalse(servers["web"]["enabled"])

    def test_codex_unreadable_without_cli_or_config(self):
        with mock.patch.object(xm.xc, "find_bin", return_value=None):
            self.assertEqual(xm.read_codex()[0], {})

    def test_agy_falls_back_to_mcp_list(self):
        out = "NAME  TYPE   STATUS   COMMAND/URL\nrea   stdio  enabled  /opt/node /opt/rea mcp\nweb   http   disabled https://w.example.com/mcp\n"
        done = subprocess.CompletedProcess(["agy"], 0, stdout=out, stderr="")
        with mock.patch.object(xm.xc, "find_bin", return_value="/fake/agy"), mock.patch.object(xm.xc, "run", return_value=done) as run:
            servers, src, err = xm.read_agy()
        self.assertEqual(run.call_args[0][0], ["/fake/agy", "mcp", "list"])
        self.assertEqual(src, "agy mcp list")
        self.assertEqual((servers["rea"]["command"], servers["rea"]["args"]), ("/opt/node", ["/opt/rea", "mcp"]))
        self.assertTrue(servers["rea"]["partial"])
        self.assertEqual(servers["web"]["url"], "https://w.example.com/mcp")
        self.assertFalse(servers["web"]["enabled"])
        info = {"servers": {"rea": {"claude": None, "codex": None, "agy": servers["rea"]}}}
        acts = xm.plan(info, ["claude"])
        self.assertTrue(acts[0]["skip"])  # 只从表里看到的不当同步来源

    def test_agy_config_keys(self):
        (self.home / ".gemini" / "config").mkdir(parents=True)
        (self.home / ".gemini" / "config" / "mcp_config.json").write_text(json.dumps({"mcpServers": {
            "legacy-url": {"serverUrl": "https://l.example.com/mcp", "disabled": True},
            "vars": {"url": "https://v.example.com/mcp", "headers": {"X-K": "${K}"}, "variables": {"K": {}}}}}))
        servers, _, err = xm.read_agy()
        self.assertIsNone(err)
        self.assertEqual(servers["legacy-url"]["url"], "https://l.example.com/mcp")
        self.assertFalse(servers["legacy-url"]["enabled"])
        self.assertIn("variables", xm.why_not(servers["vars"], "claude"))

    def test_bundled_detection(self):
        rec = xm._rec("codex", "x", "stdio", "node", [], env_vars=["CODEX_HOME", "CODEX_CLI_PATH", "PATH"])
        self.assertTrue(xm.is_bundled(rec))
        self.assertTrue(xm.is_bundled(xm._rec("codex", "y", "stdio", "./Some Tool.app/Contents/MacOS/tool")))
        self.assertFalse(xm.is_bundled(xm._rec("codex", "z", "stdio", "node", [], env_vars=["GH_TOKEN", "PATH"])))

    def test_broken_claude_json_reported(self):
        (self.home / ".claude.json").write_text("{not json")
        servers, _, err = xm.read_claude()
        self.assertEqual(servers, {})
        self.assertIn("读不了", err)


if __name__ == "__main__":
    unittest.main()
