"""密钥不外传、临时文件不变成幽灵会话（review 轮 S5、S6、C7）：
cross-ai mcp status / sync 不打印参数和网址里的密钥；transfer claude→codex 导入的是隐去密钥的副本；
transfer 临时放进 ~/.claude/projects 的记录，导入时恰好赶上一次同步也不会被当成用户的会话导出。
临时 HOME + tests/fake_bin，不花额度，不碰真实配置。

    python3 -m unittest discover -s tests -v
"""
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "skills" / "cross-ai" / "scripts"
SCRIPT = SCRIPTS / "cross_ai.py"
SYNC = ROOT / "sync" / "ai_sync.py"
FAKE_BIN = ROOT / "tests" / "fake_bin"


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(os.path.realpath(self.tmp.name))
        self.log = self.home / "fake.log"
        env = {k: v for k, v in os.environ.items() if not re.match(r"^(CLAUDE|CODEX_|ANTIGRAVITY_|CROSS_AI_|FAKE_)", k)}
        env.update(HOME=str(self.home), PATH=f"{FAKE_BIN}{os.pathsep}/usr/bin{os.pathsep}/bin",
                   CROSS_AI_HOME=str(self.home / ".cross-ai"), CODEX_HOME=str(self.home / ".codex"), FAKE_LOG=str(self.log))
        self.env = env

    def tearDown(self):
        self.tmp.cleanup()

    def run_xai(self, *args, env_extra=None, check=0):
        p = subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True, text=True, cwd=str(self.home),
                           env=dict(self.env, **(env_extra or {})), timeout=60)
        if check is not None:
            self.assertEqual(p.returncode, check, f"{args}\nstdout={p.stdout}\nstderr={p.stderr}")
        return p

    def rows(self, name):
        return [r for r in map(json.loads, self.log.read_text().splitlines()) if r["bin"] == name] if self.log.exists() else []


# ---------------------------------------------------------------- S5：MCP 参数里的密钥

LINEAR = "lin_api_9f8e7d6c5b4a39281706"
BRAVE = "BSAxyz123secretvalue456"
URLTOK = "AbCdEf0123456789GhIjKlMnOp"
GHTOK = "ghp_abcdefghijklmnopqrstuvwxyz0123456789"
SECRETS = (LINEAR, BRAVE, URLTOK, GHTOK)
SERVERS = {
    "linear": {"command": "npx", "args": ["-y", "mcp-remote", "https://mcp.example.com/sse", "--header",
                                          f"Authorization: Bearer {LINEAR}"]},
    "brave": {"command": "npx", "args": ["-y", "brave-mcp", f"--api-key={BRAVE}"]},
    "tok": {"type": "http", "url": f"https://hooks.example.com/mcp/{URLTOK}/sse"},
    "envarg": {"command": "docker", "args": ["run", "-e", f"GITHUB_TOKEN={GHTOK}", "img"]},
    "plain": {"command": "node", "args": ["server.js", "--port", "3000", "--key-file", "/etc/k.pem"]},
}


class McpSecretArgsTest(Base):
    def setUp(self):
        super().setUp()
        (self.home / ".claude.json").write_text(json.dumps({"mcpServers": SERVERS}))
        (self.home / ".codex").mkdir()
        (self.home / ".codex" / "fake_mcp.json").write_text("[]")
        (self.home / ".gemini" / "config").mkdir(parents=True)
        (self.home / ".gemini" / "config" / "mcp_config.json").write_text(json.dumps({"mcpServers": {}}))

    def assertNoSecrets(self, text):
        for s in SECRETS:
            self.assertNotIn(s, text)

    def test_status_masks_secrets_in_args_and_url_paths(self):
        p = self.run_xai("mcp", "status", "--json")
        self.assertNoSecrets(p.stdout + p.stderr)
        data = json.loads(p.stdout)
        text = json.dumps(data)
        self.assertIn("--api-key=***", text)
        self.assertIn("Authorization: Bearer ***", text)
        self.assertIn("https://hooks.example.com/mcp/***/sse", text)
        self.assertIn("GITHUB_TOKEN=***", text)
        self.assertIn('"--port", "3000", "--key-file", "/etc/k.pem"', text)  # 普通参数照常显示
        p = self.run_xai("mcp", "status")
        self.assertNoSecrets(p.stdout + p.stderr)

    def test_sync_skips_servers_with_secrets_in_args_unless_include_env(self):
        p = self.run_xai("mcp", "sync")
        self.assertNoSecrets(p.stdout + p.stderr)
        for name in ("linear", "brave", "envarg"):
            self.assertRegex(p.stdout, rf"Codex  {name}：带明文值（参数里的密钥）")
        self.assertIn("Codex  tok：带明文值（网址里的查询参数或令牌）", p.stdout)
        self.assertIn("codex mcp add plain -- node server.js --port 3000 --key-file /etc/k.pem", p.stdout)
        p = self.run_xai("mcp", "sync", "--include-env")
        self.assertNoSecrets(p.stdout + p.stderr)
        self.assertIn("'--api-key=***'", p.stdout)
        p = self.run_xai("mcp", "sync", "--include-env", "--apply", "--to", "codex", check=None)
        self.assertNoSecrets(p.stdout + p.stderr)
        stored = (self.home / ".codex" / "fake_mcp.json").read_text()
        self.assertIn(BRAVE, stored)  # 真的执行时把原值交给官方命令
        self.assertNoSecrets((self.home / ".cross-ai" / "calls.jsonl").read_text())

    def test_failed_add_does_not_echo_the_secret(self):
        p = self.run_xai("mcp", "sync", "--include-env", "--apply", "--to", "codex", "--only", "brave",
                         env_extra={"FAKE_MCP_FAIL": "brave"}, check=None)
        self.assertNoSecrets(p.stdout + p.stderr)


# ---------------------------------------------------------------- S6 / C7：transfer → Codex

SID = "33333333-4444-4555-8666-777777777777"
ANT = "sk-ant-" + "k" * 30
AKIA = "AKIAABCDEFGHIJKLMNOP"
AWS_SECRET = "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"  # AWS 文档里的示例值


class TransferToCodexTest(Base):
    def setUp(self):
        super().setUp()
        (self.home / ".codex").mkdir()
        self.proj = self.home / "cproj"
        self.proj.mkdir()
        self.projects = self.home / ".claude" / "projects"
        d = self.projects / re.sub(r"[^A-Za-z0-9]", "-", str(self.proj))
        d.mkdir(parents=True)
        self.orig = d / f"{SID}.jsonl"
        rows = [
            {"type": "user", "uuid": "u1", "parentUuid": None, "sessionId": SID, "timestamp": "2026-12-05T11:00:00Z",
             "cwd": str(self.proj), "message": {"role": "user", "content": f"key {ANT} please"}},
            {"type": "assistant", "uuid": "a1", "parentUuid": "u1", "sessionId": SID, "timestamp": "2026-12-05T11:00:05Z",
             "cwd": str(self.proj), "message": {"role": "assistant", "content": [
                 {"type": "text", "text": "checking"}, {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "env"}}]}},
            {"type": "user", "uuid": "u2", "parentUuid": "a1", "sessionId": SID, "timestamp": "2026-12-05T11:00:06Z",
             "cwd": str(self.proj), "message": {"role": "user", "content": [
                 {"type": "tool_result", "tool_use_id": "t1", "content": f"AWS_ACCESS_KEY_ID={AKIA}"}]}},
        ]
        self.orig.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
        self.orig_bytes = self.orig.read_bytes()
        self.seen = self.home / "seen-during-import.txt"
        # 导入的同时跑一次同步（像 watch 常驻或某家的钩子恰好这时同步），并记下那一刻 ~/.claude/projects 里有什么
        self.on_import = (f"find {self.projects} -name '*.jsonl' >> {self.seen}; "
                          f"{sys.executable} {SYNC} once")

    def build_agy(self):
        ag = self.home / ".gemini" / "antigravity"
        t = ag / "brain" / "conv-tr" / ".system_generated" / "logs" / "transcript.jsonl"
        t.parent.mkdir(parents=True)
        t.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in [
            {"source": "USER_EXPLICIT", "type": "USER_INPUT", "created_at": "2026-12-05T10:00:00Z",
             "content": "<USER_REQUEST>translate the README</USER_REQUEST>"},
            {"source": "MODEL", "type": "PLANNER_RESPONSE", "created_at": "2026-12-05T10:00:03Z", "content": "done."}]) + "\n")
        agyproj = self.home / "agyproj"
        agyproj.mkdir()
        con = sqlite3.connect(str(ag / "conversation_summaries.db"))
        con.execute("CREATE TABLE conversation_summaries (conversation_id TEXT, title TEXT, workspace_uris TEXT)")
        con.execute("INSERT INTO conversation_summaries VALUES (?,?,?)", ("conv-tr", "README", json.dumps([agyproj.as_uri()])))
        con.commit()
        con.close()

    def claude_state(self):
        state = json.loads((self.home / ".cross-ai" / "sync" / "state.json").read_text())
        return state.get("Claude") or {}

    def test_claude_to_codex_imports_a_redacted_copy(self):
        """S6：原记录里有密钥时，交给 Codex 的是隐去了密钥的副本；原记录不动，副本用完删掉。"""
        p = self.run_xai("transfer", "--from", "claude", "--to", "codex", "--session", SID[:8], "--cwd", str(self.proj))
        self.assertIn("隐去了密钥的副本", p.stderr)
        imp = self.rows("codex-import")[0]
        for secret in (ANT, AKIA):
            self.assertNotIn(secret, imp["content"])
        self.assertIn("[已隐去]", imp["content"])
        self.assertNotEqual(os.path.realpath(imp["path"]), str(self.orig))
        copy_sid = Path(imp["path"]).stem
        self.assertEqual({json.loads(l)["sessionId"] for l in imp["content"].splitlines()}, {copy_sid})
        self.assertEqual(self.orig.read_bytes(), self.orig_bytes)
        self.assertEqual(sorted(p.name for p in self.projects.rglob("*") if p.is_file()), [self.orig.name])

    def test_claude_to_codex_redacts_an_aws_secret_access_key(self):
        """S6：AWS 的 secret access key 没有前缀，只有它也要导入隐去了的副本（它在 review 的复现里，之前漏了）。"""
        text = self.orig_bytes.decode().replace(ANT, "nothing").replace(f"AWS_ACCESS_KEY_ID={AKIA}", f"AWS_SECRET_ACCESS_KEY={AWS_SECRET}")
        self.orig.write_text(text, encoding="utf-8")
        self.run_xai("transfer", "--from", "claude", "--to", "codex", "--session", SID[:8], "--cwd", str(self.proj))
        imp = self.rows("codex-import")[0]
        self.assertNotEqual(os.path.realpath(imp["path"]), str(self.orig))
        self.assertNotIn(AWS_SECRET, imp["content"])
        self.assertIn("[已隐去]", imp["content"])

    def test_claude_to_codex_without_secrets_imports_the_original(self):
        self.orig.write_text(self.orig_bytes.decode().replace(ANT, "nothing").replace(AKIA, "nothing"), encoding="utf-8")
        self.run_xai("transfer", "--from", "claude", "--to", "codex", "--session", SID[:8], "--cwd", str(self.proj))
        self.assertEqual(os.path.realpath(self.rows("codex-import")[0]["path"]), str(self.orig))

    def test_redacted_copy_is_not_exported_by_a_concurrent_sync(self):
        """C7 / S6：副本在 ~/.claude/projects 里的那几秒恰好赶上同步，也不能被当成用户的又一个 Claude 会话。"""
        self.run_xai("transfer", "--from", "claude", "--to", "codex", "--session", SID[:8], "--cwd", str(self.proj),
                     env_extra={"FAKE_CODEX_ON_IMPORT": self.on_import})
        self.assertEqual(len(self.seen.read_text().split()), 2)  # 同步时副本确实在那里
        subprocess.run([sys.executable, str(SYNC), "once"], env=self.env, capture_output=True, timeout=60, check=True)
        self.assertEqual(list(self.claude_state()), [SID])  # 只有用户自己的那段
        exported = "".join(p.read_text() for p in (self.home / ".cross-ai" / "chats" / "claude").glob("*.md"))
        self.assertNotIn(ANT, exported)

    def test_agy_to_codex_temp_file_is_not_exported_by_a_concurrent_sync(self):
        """C7：Antigravity → Codex 时合成的临时 Claude 记录，导入时赶上同步也不会变成一段「Claude 会话」，
        事后也不会留在 RECENT.md / HANDOFF.md 里。"""
        self.orig.unlink()
        self.build_agy()
        self.run_xai("transfer", "--from", "agy", "--to", "codex", env_extra={"FAKE_CODEX_ON_IMPORT": self.on_import})
        self.assertEqual(len(self.seen.read_text().split()), 1)  # 同步时临时记录确实在那里
        subprocess.run([sys.executable, str(SYNC), "once"], env=self.env, capture_output=True, timeout=60, check=True)
        self.assertEqual(self.claude_state(), {})
        self.assertEqual([p for p in self.projects.rglob("*") if p.is_file()], [])  # 记录和标记都删了
        chats = self.home / ".cross-ai" / "chats"
        self.assertEqual([x.name for x in (chats / "claude").glob("*.md") if x.name != "INDEX.md"], [])
        self.assertNotIn("[Claude", (chats / "RECENT.md").read_text())
        handoff = chats / "HANDOFF.md"
        if handoff.exists():
            self.assertNotIn("README", handoff.read_text().split("Antigravity", 1)[0])


if __name__ == "__main__":
    unittest.main()
