"""测试用的假对话记录（全是编出来的数据）：三家的本机记录格式各写一些。

basic：tests/test_sync.py 原来 setUp 里的那份。
rich ：覆盖更多分支（工具调用、合并、桌面版元数据、Codex 状态库和旧格式、Antigravity 摘要库……）。

golden 测试用它们证明：把解析逻辑搬进 xai_transcripts 之后，导出的 Markdown 一个字节都没变。
重新生成 golden（只在确实要改导出格式时）：python3 tests/sync_fixtures.py regen
"""
import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

UUID = "33333333-aaaa-7000-8000-00000000c0de"
HERE = Path(__file__).resolve().parent
GOLDEN = HERE / "golden"
SYNC = HERE.parent / "sync" / "ai_sync.py"
T0 = 1796000000  # 固定的 mtime，让 INDEX / RECENT 里的时间可复现


def jl(path: Path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    return path


def basic(h: Path):
    """原 tests/test_sync.py setUp 的数据。返回写出的记录文件列表。"""
    return [
        jl(h / ".claude/projects/-tmp-p/c1.jsonl", [
            {"type": "user", "timestamp": "2026-12-03T01:00:00Z", "cwd": "/tmp/p", "message": {"content": "帮我看看电路题 key=sk-ant-abcdefghijklmnopqrstuvwxyz"}},
            {"type": "assistant", "timestamp": "2026-12-03T01:00:05Z", "message": {"content": [{"type": "text", "text": "先看节点电压"}]}},
        ]),
        jl(h / ".claude/projects/-tmp-p/c2.jsonl", [
            {"type": "user", "timestamp": "2026-12-03T01:10:00Z", "message": {"content": "[cross-ai] 你正被 Codex 通过命令行调用"}},
            {"type": "assistant", "timestamp": "2026-12-03T01:10:05Z", "message": {"content": [{"type": "text", "text": "好的"}]}},
        ]),
        jl(h / f".codex/sessions/2026/12/03/rollout-2026-12-03T01-20-00-{UUID}.jsonl", [
            {"type": "session_meta", "timestamp": "2026-12-03T01:20:00Z", "payload": {"cwd": "/tmp/q"}},
            {"type": "event_msg", "timestamp": "2026-12-03T01:20:01Z", "payload": {"type": "item_completed", "item": {"type": "UserMessage", "content": [{"type": "text", "text": "<environment_context>x</environment_context>写个排序函数"}]}}},
            {"type": "event_msg", "timestamp": "2026-12-03T01:20:09Z", "payload": {"type": "item_completed", "item": {"type": "CommandExecution", "command": ["/bin/zsh", "-lc", "ls"]}}},
            {"type": "event_msg", "timestamp": "2026-12-03T01:20:10Z", "payload": {"type": "item_completed", "item": {"type": "AgentMessage", "content": [{"type": "Text", "text": "写好了"}]}}},
        ]),
        jl(h / ".gemini/antigravity/brain/conv-1/.system_generated/logs/transcript.jsonl", [
            {"source": "USER_EXPLICIT", "type": "USER_INPUT", "created_at": "2026-12-03T01:30:00Z", "content": "<USER_REQUEST>OLED 屏幕护眼吗</USER_REQUEST><ADDITIONAL_METADATA>x</ADDITIONAL_METADATA>"},
            {"source": "MODEL", "type": "PLANNER_RESPONSE", "created_at": "2026-12-03T01:30:05Z", "content": "看 PWM 频率", "tool_calls": [{"name": "search_web", "args": {"query": "\"oled pwm\""}}]},
        ]),
    ]


def q(v):
    """Antigravity 把工具参数存成 JSON 编码过的字符串。"""
    return json.dumps(v, ensure_ascii=False)


CODEX_RICH = "11111111-bbbb-7000-8000-000000000001"
CODEX_LEGACY = "11111111-bbbb-7000-8000-000000000002"
CODEX_ARCHIVED = "11111111-bbbb-7000-8000-000000000003"
CODEX_SUB = "11111111-bbbb-7000-8000-000000000004"
CODEX_BEAT = "11111111-bbbb-7000-8000-000000000005"


def rich(h: Path):
    files = []
    p = h / ".claude/projects/-work-demo"
    files.append(jl(p / "c3-rich.jsonl", [
        {"type": "custom-title", "customTitle": "修复排序 bug"},
        {"type": "user", "timestamp": "2026-12-04T09:00:00.000Z", "cwd": "/work/demo", "gitBranch": "main", "isMeta": True, "message": {"content": "meta line"}},
        {"type": "user", "timestamp": "2026-12-04T09:00:01.000Z", "cwd": "/work/demo", "gitBranch": "main",
         "message": {"content": "<system-reminder>ignore me</system-reminder>帮我修一下 sort.py 的 bug\n第二行说明\n<pasted_content id=1>\nTraceback: boom\n</pasted_content>"}},
        {"type": "assistant", "timestamp": "2026-12-04T09:00:05.000Z", "cwd": "/work/demo", "gitBranch": "fix/sort",
         "message": {"content": [{"type": "thinking", "thinking": "hmm"}, {"type": "text", "text": "我先看看文件。"},
                                 {"type": "tool_use", "name": "Bash", "input": {"command": "cat sort.py && git status", "description": "Show   sort.py\nand status"}},
                                 {"type": "text", "text": "找到了：边界错了。"}]}},
        {"type": "user", "timestamp": "2026-12-04T09:00:06.000Z", "message": {"content": [{"type": "tool_result", "tool_use_id": "x", "content": "ok"}]}},
        {"type": "assistant", "timestamp": "2026-12-04T09:00:07.000Z", "isSidechain": True, "message": {"content": [{"type": "text", "text": "sidechain should vanish"}]}},
        {"type": "assistant", "timestamp": "2026-12-04T09:00:08.000Z", "message": {"content": [
            {"type": "tool_use", "name": "Edit", "input": {"file_path": "/work/demo/sort.py", "old_string": "a", "new_string": "b"}}]}},
        {"type": "assistant", "timestamp": "2026-12-04T09:00:09.000Z", "message": {"content": [
            {"type": "tool_use", "name": "MultiEdit", "input": {"file_path": "/work/demo/util.py", "edits": [{"old_string": "x", "new_string": "y"}]}},
            {"type": "tool_use", "name": "Write", "input": {"file_path": "/work/demo/tests/test_sort.py", "content": "print(1)"}},
            {"type": "tool_use", "name": "NotebookEdit", "input": {"notebook_path": "/work/demo/nb.ipynb", "new_source": "1"}},
            {"type": "tool_use", "name": "TodoWrite", "input": {"todos": [
                {"content": "修边界", "status": "completed", "activeForm": "修边界中"},
                {"content": "补测试", "status": "in_progress", "activeForm": "补测试中"},
                {"content": "更新文档", "status": "pending", "activeForm": "更新文档中"}]}},
            {"type": "tool_use", "name": "WebSearch", "input": {"query": "python  sort\tstability"}}]}},
        {"type": "assistant", "timestamp": "2026-12-04T09:00:10.000Z", "message": {"content": [
            {"type": "tool_use", "name": "mcp__ccd_turn__update_plan", "input": {"items": [{"content": "跑测试", "status": "pending"}], "scope": "first_task"}},
            {"type": "text", "text": "改好了，测试 token ghp_" + "b" * 36 + " 已隐去。"}]}},
        {"type": "user", "timestamp": "2026-12-04T09:01:00.000Z", "message": {"content": [{"type": "text", "text": "<command-name>/clear</command-name>"}]}},
        {"type": "user", "timestamp": "2026-12-04T09:01:05.000Z", "message": {"content": [{"type": "text", "text": "再跑一遍测试"}, {"type": "image", "source": {}}]}},
        {"type": "assistant", "timestamp": "2026-12-04T09:01:09.000Z", "message": {"content": [{"type": "text", "text": "全部通过。"}]}},
    ]))
    files.append(jl(p / "c4-sched.jsonl", [
        {"type": "user", "timestamp": "2026-12-04T07:00:00Z", "cwd": "/work/demo", "message": {"content": "每天早上的检查"}},
        {"type": "assistant", "timestamp": "2026-12-04T07:00:03Z", "message": {"content": [{"type": "text", "text": "检查完毕"}]}},
    ]))
    files.append(jl(p / "c5-empty.jsonl", [
        {"type": "assistant", "timestamp": "2026-12-04T06:00:00Z", "message": {"content": [{"type": "text", "text": "no user here"}]}},
    ]))
    desk = h / "Library/Application Support/Claude/claude-code-sessions/acct/org"
    desk.mkdir(parents=True, exist_ok=True)
    (desk / "local_1.json").write_text(json.dumps({"cliSessionId": "c3-rich", "title": "桌面版标题", "cwd": "/work/demo-desktop"}), encoding="utf-8")
    (desk / "local_2.json").write_text(json.dumps({"cliSessionId": "c4-sched", "title": "晨检", "isScheduledTask": True}), encoding="utf-8")

    cs = h / ".codex/sessions/2026/12/04"
    ev = lambda ts, item: {"type": "event_msg", "timestamp": ts, "payload": {"type": "item_completed", "item": item}}
    files.append(jl(cs / f"rollout-2026-12-04T10-00-00-{CODEX_RICH}.jsonl", [
        {"type": "session_meta", "timestamp": "2026-12-04T10:00:00Z", "payload": {"cwd": "/work/codex", "git": {"branch": "feat/x"}}},
        ev("2026-12-04T10:00:01Z", {"type": "UserMessage", "content": [{"type": "text", "text":
            "# Files mentioned by the user:\n\n## spec.md: /work/codex/spec.md\n\n## My request for Codex:\n实现 spec 里的功能"}]}),
        ev("2026-12-04T10:00:02Z", {"type": "Reasoning", "summary_text": []}),
        {"type": "response_item", "timestamp": "2026-12-04T10:00:03Z", "payload": {"type": "function_call", "name": "update_plan", "arguments": json.dumps(
            {"plan": [{"step": "读 spec", "status": "completed"}, {"step": "写代码", "status": "in_progress"}]})}},
        ev("2026-12-04T10:00:04Z", {"type": "CommandExecution", "command": ["/bin/zsh", "-lc", "rg   -n TODO\n src"]}),
        ev("2026-12-04T10:00:05Z", {"type": "McpToolCall", "server": "docs", "tool": "search", "arguments": {"q": "x"}}),
        ev("2026-12-04T10:00:06Z", {"type": "McpToolCall", "appName": "Gmail", "server": "codex_apps", "tool": "gmail.search"}),
        ev("2026-12-04T10:00:07Z", {"type": "FunctionCallOutput", "namespace": "codex_app", "name": "automation_update"}),
        ev("2026-12-04T10:00:08Z", {"type": "FunctionCallOutput", "name": "plain_fn"}),
        ev("2026-12-04T10:00:09Z", {"type": "FileChange", "changes": {
            "/work/codex/src/a.py": {"type": "update", "unified_diff": "@@ -1 +1 @@\n-a\n+b\n", "move_path": None},
            "/work/codex/src/new.py": {"type": "add", "content": "x = 1\n"}}}),
        ev("2026-12-04T10:00:10Z", {"type": "AgentMessage", "content": [{"type": "Text", "text": "  做完了，改了两个文件。  "}]}),
        ev("2026-12-04T10:00:11Z", {"type": "UserMessage", "content": [{"type": "input_text", "text": "<user_instructions>u</user_instructions>谢谢"}]}),
        ev("2026-12-04T10:00:12Z", {"type": "UserMessage", "content": [{"type": "text", "text": "再加个测试"}]}),
        ev("2026-12-04T10:00:13Z", {"type": "AgentMessage", "content": [{"type": "output_text", "text": "加好了"}]}),
    ]))
    files.append(jl(cs / f"rollout-2026-12-04T11-00-00-{CODEX_LEGACY}.jsonl", [
        {"type": "session_meta", "timestamp": "2026-12-04T11:00:00Z", "payload": {"cwd": "/work/legacy"}},
        {"type": "event_msg", "timestamp": "2026-12-04T11:00:01Z", "payload": {"type": "user_message", "message": "<environment_context>e</environment_context>旧版格式的问题"}},
        {"type": "response_item", "timestamp": "2026-12-04T11:00:02Z", "payload": {"type": "function_call", "name": "shell", "arguments": json.dumps({"command": ["bash", "-lc", "make test"]})}},
        {"type": "response_item", "timestamp": "2026-12-04T11:00:03Z", "payload": {"type": "custom_tool_call", "name": "apply_patch", "input":
            "*** Begin Patch\n*** Update File: lib/x.py\n@@\n-a\n+b\n*** Add File: lib/y.py\n+y\n*** End Patch"}},
        {"type": "event_msg", "timestamp": "2026-12-04T11:00:04Z", "payload": {"type": "agent_message", "message": "旧版的回答"}},
        {"type": "event_msg", "timestamp": "2026-12-04T11:00:05Z", "payload": {"type": "agent_message", "message": "第二段回答"}},
    ]))
    files.append(jl(h / f".codex/archived_sessions/rollout-2026-12-01T08-00-00-{CODEX_ARCHIVED}.jsonl", [
        {"type": "session_meta", "timestamp": "2026-12-01T08:00:00Z", "payload": {"cwd": "/work/old"}},
        ev("2026-12-01T08:00:01Z", {"type": "UserMessage", "content": [{"type": "text", "text": "归档了的对话"}]}),
        ev("2026-12-01T08:00:02Z", {"type": "AgentMessage", "content": [{"type": "Text", "text": "嗯"}]}),
    ]))
    files.append(jl(cs / f"rollout-2026-12-04T12-00-00-{CODEX_SUB}.jsonl", [
        ev("2026-12-04T12:00:01Z", {"type": "UserMessage", "content": [{"type": "text", "text": "子代理"}]}),
    ]))
    files.append(jl(cs / f"rollout-2026-12-04T13-00-00-{CODEX_BEAT}.jsonl", [
        ev("2026-12-04T13:00:01Z", {"type": "UserMessage", "content": [{"type": "text", "text":
            "<heartbeat>\n<automation_id>morning-brief</automation_id>\n<instructions>do it</instructions>\n</heartbeat>"}]}),
        ev("2026-12-04T13:00:02Z", {"type": "AgentMessage", "content": [{"type": "Text", "text": "简报：无事"}]}),
    ]))
    con = sqlite3.connect(str(h / ".codex/state_5.sqlite"))
    con.execute("CREATE TABLE threads (id TEXT, rollout_path TEXT, source TEXT, cwd TEXT, title TEXT, name TEXT, git_branch TEXT, updated_at INTEGER)")
    rows = [
        (CODEX_RICH, str(cs / f"rollout-2026-12-04T10-00-00-{CODEX_RICH}.jsonl"), "vscode", "/work/codex", "实现 spec 里的功能", "", None, 1),
        (CODEX_LEGACY, str(cs / f"rollout-2026-12-04T11-00-00-{CODEX_LEGACY}.jsonl"), "cli", "", "", "旧版对话\n第二行", None, 2),
        (CODEX_ARCHIVED, str(cs / f"rollout-2026-12-01T08-00-00-{CODEX_ARCHIVED}.jsonl"), "exec", "/work/old", "", "", None, 3),
        (CODEX_SUB, str(cs / f"rollout-2026-12-04T12-00-00-{CODEX_SUB}.jsonl"), '{"subagent": {}}', "", "", "", None, 4),
        (CODEX_BEAT, str(cs / f"rollout-2026-12-04T13-00-00-{CODEX_BEAT}.jsonl"), "vscode", "", "", "", None, 5),
        ("11111111-bbbb-7000-8000-00000000dead", str(cs / "rollout-missing.jsonl"), "vscode", "", "", "", None, 6),
    ]
    con.executemany("INSERT INTO threads VALUES (?,?,?,?,?,?,?,?)", rows)
    con.commit()
    con.close()

    ag = h / ".gemini/antigravity"
    t = lambda cid: ag / "brain" / cid / ".system_generated/logs/transcript.jsonl"
    files.append(jl(t("conv-rich"), [
        {"source": "USER_EXPLICIT", "type": "USER_INPUT", "created_at": "2026-12-04T14:00:00Z", "content":
            "<USER_REQUEST>\n帮我把 README 翻译成英文\n</USER_REQUEST>\n<ADDITIONAL_METADATA>cursor</ADDITIONAL_METADATA>"},
        {"source": "SYSTEM_SDK", "type": "SYSTEM_MESSAGE", "created_at": "2026-12-04T14:00:01Z", "content": "sys"},
        {"source": "MODEL", "type": "PLANNER_RESPONSE", "created_at": "2026-12-04T14:00:02Z", "tool_calls": [
            {"name": "read_file", "args": {"Path": q("/work/ag/README.md")}},
            {"name": "update_steps", "args": {"steps": q([{"status": "in_progress", "title": "翻译"}, {"status": "pending", "title": "校对"}])}}]},
        {"source": "MODEL", "type": "GENERIC", "created_at": "2026-12-04T14:00:03Z", "content": "tool output"},
        {"source": "MODEL", "type": "PLANNER_RESPONSE", "created_at": "2026-12-04T14:00:04Z", "content": "开始写。", "tool_calls": [
            {"name": "write_file", "args": {"Path": q("/work/ag/README.en.md"), "Content": q("# Hello"), "Overwrite": "true"}},
            {"name": "edit_file", "args": {"Path": q("/work/ag/docs/a.md"), "Target": q("x"), "Replacement": q("y")}},
            {"name": "run_command", "args": {"CommandLine": q("npm   test\n -- --watch=false"), "toolSummary": q("Run tests")}},
            {"name": "custom_tool", "args": {"Foo": q("bar  baz")}},
            {"name": "no_args"}]},
        {"source": "USER_EXPLICIT", "type": "USER_INPUT", "created_at": "2026-12-04T14:01:00Z", "content": "[plan review] approved"},
        {"source": "USER_EXPLICIT", "type": "USER_INPUT", "created_at": "2026-12-04T14:01:05Z", "content": "<ADDITIONAL_METADATA>m</ADDITIONAL_METADATA>不用 USER_REQUEST 标签的输入"},
        {"source": "MODEL", "type": "PLANNER_RESPONSE", "created_at": "2026-12-04T14:01:09Z", "content": "好，翻译完了。"},
    ]))
    files.append(jl(t("conv-child"), [
        {"source": "USER_EXPLICIT", "type": "USER_INPUT", "created_at": "2026-12-04T14:05:00Z", "content": "<USER_REQUEST>子对话</USER_REQUEST>"},
    ]))
    files.append(jl(t("conv-notitle"), [
        {"source": "USER_EXPLICIT", "type": "USER_INPUT", "created_at": "2026-12-04T15:00:00Z", "content": "<USER_REQUEST>[cross-ai] 你正被 Claude 通过命令行调用</USER_REQUEST>"},
        {"source": "MODEL", "type": "PLANNER_RESPONSE", "created_at": "2026-12-04T15:00:02Z", "content": "OK"},
    ]))
    con = sqlite3.connect(str(ag / "conversation_summaries.db"))
    con.execute("CREATE TABLE conversation_summaries (conversation_id TEXT, title TEXT, workspace_uris TEXT, parent_conversation_id TEXT, nesting_depth INTEGER)")
    con.executemany("INSERT INTO conversation_summaries VALUES (?,?,?,?,?)", [
        ("conv-rich", "README Translation", '["file:///work/ag"]', "", 0),
        ("conv-child", "child", "", "conv-rich", 1),
    ])
    con.commit()
    con.close()
    return files


def build(h: Path, scenario: str):
    files = basic(h) if scenario == "basic" else basic(h) + rich(h)
    for i, f in enumerate(files):
        os.utime(f, (T0 + i * 60, T0 + i * 60))
    return files


def sync_env(h: Path):
    import re
    env = {k: v for k, v in os.environ.items() if not re.match(r"^(CLAUDE|CODEX_|CROSS_AI_|TZ$)", k)}
    env.update(HOME=str(h), CROSS_AI_HOME=str(h / ".cross-ai"), TZ="UTC")
    return env


def run_once(h: Path, sync=SYNC):
    # -I：和钩子一样用隔离模式跑，证明 ai_sync.py 自己能找到 skills/cross-ai/scripts 里的模块
    p = subprocess.run([sys.executable, "-I", str(sync), "once"], capture_output=True, text=True, env=sync_env(h), cwd=str(h), timeout=60)
    if p.returncode:
        raise RuntimeError(p.stderr)
    return p.stdout


# v0.2 起 sync 另写交接卡（cards/、HANDOFF.md），不属于 v0.1 的导出，golden 不比它们
NOT_V01 = ("cards/", "HANDOFF.md")


def snapshot(chats: Path):
    return {str(p.relative_to(chats)): p.read_bytes() for p in sorted(chats.rglob("*.md"))
            if not p.relative_to(chats).as_posix().startswith(NOT_V01)}


if __name__ == "__main__" and sys.argv[1:] == ["regen"]:
    import shutil
    import tempfile
    for scenario in ("basic", "rich"):
        with tempfile.TemporaryDirectory() as td:
            h = Path(td)
            build(h, scenario)
            run_once(h)
            out = GOLDEN / scenario
            shutil.rmtree(out, ignore_errors=True)
            for rel, data in snapshot(h / ".cross-ai" / "chats").items():
                (out / rel).parent.mkdir(parents=True, exist_ok=True)
                (out / rel).write_bytes(data)
            print(scenario, len(list(out.rglob("*.md"))), "files")
