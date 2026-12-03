#!/usr/bin/env python3
"""cross-ai sync：让 Claude Code、Codex、Antigravity 知道你刚在另外两家聊了什么。

把三家存在本机的对话记录增量导出成 Markdown（$CROSS_AI_HOME/chats/，默认 ~/.cross-ai/chats/），
维护一份三家合并的「最近在聊什么」（chats/RECENT.md），并通过各家官方钩子（hooks），
在你切到另一家、发出第一句话时，把另外两家的新动态当作背景附上。

    ai_sync.py once                         增量同步一次
    ai_sync.py watch                        常驻，每 3 秒同步一次（可选；钩子本身也会同步）
    ai_sync.py hook claude|codex|agy EVENT  给各家钩子调用（EVENT：prompt / pre / stop）
    ai_sync.py install [--daemon]           注册三家的钩子（先备份原文件）；--daemon 在 macOS 上另装常驻任务
    ai_sync.py uninstall                    去掉 install 加的东西
    ai_sync.py status                       看各家导出了多少、钩子装了没

只读各家自己的本机记录，不联网，不碰登录信息。只用 Python 标准库（3.9+）。
"""
import argparse
import contextlib
import fcntl
import json
import os
import re
import shlex
import shutil
import sqlite3
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

HOME = Path.home()
BASE = Path(os.environ.get("CROSS_AI_HOME") or HOME / ".cross-ai").expanduser()
CHATS = BASE / "chats"
RECENT_MD = CHATS / "RECENT.md"
SYNC_DIR = BASE / "sync"
STATE = SYNC_DIR / "state.json"
FP_FILE = SYNC_DIR / "fingerprints.json"
HOOK_WM = SYNC_DIR / "hook_watermarks.json"
LOCK = SYNC_DIR / "lock"
CONFIG = BASE / "config.json"

CLAUDE_PROJECTS = HOME / ".claude" / "projects"
CLAUDE_DESKTOP_SESSIONS = HOME / "Library" / "Application Support" / "Claude" / "claude-code-sessions"
CODEX_HOME = Path(os.environ.get("CODEX_HOME") or HOME / ".codex")
AG_BRAIN = HOME / ".gemini" / "antigravity" / "brain"
AG_SUMMARIES_DB = HOME / ".gemini" / "antigravity" / "conversation_summaries.db"

KINDS = ("Claude", "Codex", "Antigravity")
DIRS = {"Claude": "claude", "Codex": "codex", "Antigravity": "antigravity"}
EXPORT_V = 1
SECRET_RE = re.compile(
    r"sk-ant-[\w-]{10,}|sk-(?:proj-)?[A-Za-z0-9_-]{32,}|gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,}"
    r"|AIza[\w-]{30,}|ya29\.[\w-]{20,}|xox[abpr]-[\w-]{10,}|(?:sk|rk)_live_[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16}"
    r"|-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----|-----BEGIN [A-Z ]*PRIVATE KEY-----"
)
# 以 user 身份出现、其实是系统塞进来的内容
NOT_REALLY_USER = ("<task-notification>", "<command-name>", "<local-command-",
                   "This session is being continued from a previous conversation", "[SYSTEM NOTIFICATION")
# 这些开头的对话不是用户亲自聊的：别的 AI 通过 cross-ai 调过来的、定时唤醒的
AUTOMATED_FIRST_LINE = ("[cross-ai]", "<wake reason=", "<scheduled-task")
REMINDER_RE = re.compile(r"<system-reminder>.*?</system-reminder>", re.S)
PASTED_RE = re.compile(r"<pasted_content[^>]*>(.*?)</pasted_content[^>]*>", re.S)


def load_config():
    try:
        return json.loads(CONFIG.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


CFG = load_config()
# 标题以这些开头的会话当定时任务（不注入、不算「刚聊过」），在 config.json 的 scheduled_title_prefixes 里配
SCHEDULED_PREFIXES = tuple(CFG.get("scheduled_title_prefixes") or ())
INJECT_MAX = int(CFG.get("inject_max_items") or 3)


def log(msg):
    print(f"[{datetime.now():%H:%M:%S}] {msg}", file=sys.stderr)


def write_if_changed(path: Path, text: str) -> bool:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and path.read_text(encoding="utf-8", errors="ignore") == text:
        return False
    path.write_text(text, encoding="utf-8")
    return True


def read_json(path: Path, default=None):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {} if default is None else default


def write_json(path: Path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)


def redact(text):
    return SECRET_RE.sub("[已隐去]", text)


def clean(text):
    text = REMINDER_RE.sub("", text)
    text = PASTED_RE.sub(lambda m: "[粘贴内容]\n" + m.group(1).strip(), text)
    return text.strip()


def snippet(text, limit):
    lines = [l.strip() for l in text.splitlines() if l.strip() and not l.strip().startswith("> 工具 ")]
    joined = re.sub(r"\s+", " ", " ".join(lines) or text).strip()
    return joined if len(joined) <= limit else joined[: limit - 1].rstrip() + "…"


def merge_row(rows, role, ts, body):
    if rows and rows[-1][0] == role:
        rows[-1] = (role, rows[-1][1], rows[-1][2] + "\n\n" + body)
    else:
        rows.append((role, ts, body))


def write_transcript(kind, sid, title, start, rows, meta_lines):
    """写一份 Markdown，返回文件名。文件名末尾用会话 ID 的后 8 位，标题改了会替换旧文件。"""
    out_dir = CHATS / DIRS[kind]
    tail = sid.replace("-", "")[-8:]
    safe = re.sub(r'[\\/:*?"<>|\s]+', "_", title).strip("_")[:50] or "chat"
    out = out_dir / f"{start}_{safe}_{tail}.md"
    out_dir.mkdir(parents=True, exist_ok=True)
    for old in out_dir.glob(f"*_{tail}.md"):
        if old != out:
            old.unlink()
    who = {"user": "用户", "assistant": kind}
    lines = [f"# {title}", ""] + [f"- {m}" for m in meta_lines] + [""]
    for role, ts, body in rows:
        lines += [f"## {who[role]} · {(ts or '')[:16].replace('T', ' ')} UTC", "", body, ""]
    write_if_changed(out, "\n".join(lines))
    return out.name


def last_turns(rows):
    last_user = next((snippet(b, 200) for r, _, b in reversed(rows) if r == "user" and not b.lstrip().startswith(NOT_REALLY_USER)), "")
    last_asst = next((snippet(b, 300) for r, _, b in reversed(rows) if r == "assistant" and not snippet(b, 300).startswith("> 工具 ")), "")
    return last_user, last_asst


def is_automated(title, first_user_line):
    return first_user_line.startswith(AUTOMATED_FIRST_LINE) or (bool(SCHEDULED_PREFIXES) and title.startswith(SCHEDULED_PREFIXES))


# ---------------------------------------------------------------- Claude Code

def claude_desktop_meta():
    meta = {}
    for p in CLAUDE_DESKTOP_SESSIONS.glob("*/*/local_*.json") if CLAUDE_DESKTOP_SESSIONS.is_dir() else []:
        d = read_json(p)
        if d.get("cliSessionId"):
            meta[d["cliSessionId"]] = {"title": d.get("title") or "", "cwd": d.get("cwd") or "",
                                       "is_scheduled": bool(d.get("isScheduledTask"))}
    return meta


def export_claude(path: Path, ui: dict):
    title, rows, first_ts, cwd = None, [], None, None
    for line in path.open(encoding="utf-8", errors="ignore"):
        try:
            d = json.loads(line)
        except json.JSONDecodeError:
            continue
        t = d.get("type")
        if t == "custom-title":
            title = d.get("customTitle") or title
        if t not in ("user", "assistant") or d.get("isSidechain") or d.get("isMeta"):
            continue
        ts = d.get("timestamp", "")
        first_ts = first_ts or ts
        cwd = cwd or d.get("cwd")
        content = (d.get("message") or {}).get("content")
        parts = []
        if isinstance(content, str):
            parts.append(clean(content))
        elif isinstance(content, list):
            for c in content:
                if c.get("type") == "text":
                    parts.append(clean(c.get("text", "")))
                elif c.get("type") == "tool_use" and t == "assistant":
                    inp = c.get("input") or {}
                    desc = re.sub(r"\s+", " ", str(inp.get("description") or inp.get("file_path") or inp.get("query") or "")).strip()
                    parts.append(f"> 工具 {c.get('name')}：{desc[:120]}")
        body = redact("\n\n".join(p for p in parts if p))
        if body:
            merge_row(rows, t, ts, body)
    if not any(r[0] == "user" for r in rows):
        return None
    cwd = ui.get("cwd") or cwd
    start = (first_ts or "")[:10] or datetime.fromtimestamp(path.stat().st_mtime).strftime("%Y-%m-%d")
    first_line = next(b for r, _, b in rows if r == "user").splitlines()[0]
    title = title or ui.get("title") or first_line[:40]
    f = write_transcript("Claude", path.stem, title, start, rows,
                         [f"会话 ID：{path.stem}", f"开始：{first_ts}", f"工作区：{cwd or '（未知）'}",
                          f"接着聊：`claude --resume {path.stem}`"])
    lu, la = last_turns(rows)
    return {"file": f, "title": title, "cwd": cwd or "", "last_user": lu, "last_assistant": la,
            "is_scheduled": bool(ui.get("is_scheduled")) or is_automated(title, first_line)}


def claude_sources():
    ui = claude_desktop_meta()
    for p in CLAUDE_PROJECTS.glob("*/*.jsonl") if CLAUDE_PROJECTS.is_dir() else []:
        meta = ui.get(p.stem, {})
        yield p.stem, p, meta, meta.get("title") or ""


# ---------------------------------------------------------------- Codex

CODEX_INJECT_RE = re.compile(r"<(environment_context|user_instructions|app-context|recommended_plugins|turn_aborted)>.*?</\1>", re.S)
CODEX_FILES_RE = re.compile(r"# Files mentioned by the user:\s*(.*?)^## My request(?: for Codex)?:[ \t]*\n?", re.S | re.M)
HEARTBEAT = "[自动化定时触发"


def codex_state_db():
    dbs = sorted(CODEX_HOME.glob("state_*.sqlite"), key=lambda p: int(re.sub(r"\D", "", p.stem) or 0))
    return dbs[-1] if dbs else None


def codex_threads():
    db = codex_state_db()
    if not db:
        return {}
    for uri in (f"file:{db}?mode=ro", f"file:{db}?immutable=1"):
        try:
            con = sqlite3.connect(uri, uri=True, timeout=2)
            con.row_factory = sqlite3.Row
            cols = {r[1] for r in con.execute("PRAGMA table_info(threads)")}
            want = [c for c in ("id", "rollout_path", "source", "cwd", "title", "name") if c in cols]
            out = {r["id"]: dict(r) for r in con.execute(f"SELECT {', '.join(want)} FROM threads")}
            con.close()
            return out
        except sqlite3.Error:
            continue
    return {}


def codex_rollouts():
    paths = list((CODEX_HOME / "sessions").glob("*/*/*/rollout-*.jsonl*"))
    return paths + list((CODEX_HOME / "archived_sessions").glob("rollout-*.jsonl*"))


def read_rollout(path: Path) -> str:
    if path.suffix != ".zst":
        return path.read_text(encoding="utf-8", errors="ignore")
    raw = path.read_bytes()
    try:
        from compression import zstd  # Python 3.14+
        return zstd.decompress(raw).decode("utf-8", "ignore")
    except ImportError:
        pass
    try:
        import zstandard
        return zstandard.ZstdDecompressor().decompressobj().decompress(raw).decode("utf-8", "ignore")
    except ImportError:
        pass
    zb = next((c for c in (shutil.which("zstd"), "/opt/homebrew/bin/zstd", "/usr/local/bin/zstd") if c and Path(c).exists()), None)
    if not zb:
        raise RuntimeError("读 Codex 压缩过的旧记录（.jsonl.zst）需要 zstd：brew install zstd")
    r = subprocess.run([zb, "-dc", str(path)], capture_output=True, timeout=60)
    if r.returncode:
        raise RuntimeError(r.stderr.decode(errors="ignore")[:200])
    return r.stdout.decode("utf-8", "ignore")


def codex_user_text(text):
    text = CODEX_INJECT_RE.sub("", text)
    if text.lstrip().startswith("<heartbeat>"):  # Codex 自动化每次运行塞进来的任务说明
        m = re.search(r"<automation_id>(.*?)</automation_id>", text)
        return f"{HEARTBEAT}：{m.group(1) if m else ''}]"
    m = CODEX_FILES_RE.search(text)
    if m:
        names = re.findall(r"^## ([^\n]+?): ", m.group(1), re.M)
        text = text[: m.start()] + (f"[附件：{'、'.join(names)}]\n" if names else "") + text[m.end():]
    return clean(text)


def _content_text(content):
    if isinstance(content, str):
        return content
    return "\n".join(str(c.get("text", "")) for c in content or [] if isinstance(c, dict) and c.get("type") in ("text", "Text", "input_text", "output_text"))


def _codex_tool(item):
    t = item.get("type")
    if t == "CommandExecution":
        cmd = item.get("command")
        cmd = cmd[-1] if isinstance(cmd, list) and cmd else cmd
        return f"> 工具 shell：{re.sub(r'\s+', ' ', str(cmd or '')).strip()[:120]}"
    if t == "McpToolCall":
        return f"> 工具 {item.get('appName') or item.get('server') or 'mcp'}.{item.get('tool') or ''}"
    if t == "FunctionCallOutput":
        return f"> 工具 {(item.get('namespace') + '.') if item.get('namespace') else ''}{item.get('name') or ''}"
    return ""


def export_codex(path: Path, meta: dict):
    tid = meta["id"]
    rows, legacy, first_ts, cwd = [], [], None, meta.get("cwd") or ""
    for line in read_rollout(path).splitlines():
        try:
            d = json.loads(line)
        except json.JSONDecodeError:
            continue
        typ, p, ts = d.get("type"), d.get("payload") or {}, d.get("timestamp") or ""
        if typ == "session_meta":
            cwd = cwd or p.get("cwd") or ""
        if typ != "event_msg":
            continue
        if p.get("type") == "item_completed":
            it = p.get("item") or {}
            if it.get("type") == "UserMessage":
                role, body = "user", codex_user_text(_content_text(it.get("content")))
            elif it.get("type") == "AgentMessage":
                role, body = "assistant", _content_text(it.get("content")).strip()
            else:
                role, body = "assistant", _codex_tool(it)
            body = redact(body)
            if body:
                first_ts = first_ts or ts
                merge_row(rows, role, ts, body)
        elif p.get("type") in ("user_message", "agent_message"):  # 旧版格式
            body = redact(codex_user_text(str(p.get("message") or "")))
            if body:
                merge_row(legacy, "user" if p["type"] == "user_message" else "assistant", ts, body)
    if not any(r[0] == "user" for r in rows) and legacy:
        rows, first_ts = legacy, legacy[0][1]
    if not any(r[0] == "user" for r in rows):
        return None
    start = (first_ts or "")[:10] or datetime.fromtimestamp(path.stat().st_mtime).strftime("%Y-%m-%d")
    first_line = next(b for r, _, b in rows if r == "user").strip().splitlines()[0]
    raw_title = (meta.get("name") or meta.get("title") or "").strip()
    title = raw_title.splitlines()[0][:60] if raw_title else first_line[:40]
    source = str(meta.get("source") or "")
    last_user_row = next(b for r, _, b in reversed(rows) if r == "user")
    f = write_transcript("Codex", tid, title, start, rows,
                         [f"会话 ID：{tid}", f"开始：{first_ts}", f"工作区：{cwd or '（未知）'}",
                          f"来源：{'自动化 / 命令行调用' if source == 'exec' else '桌面版 / CLI'}", f"接着聊：`codex resume {tid}`"])
    lu = next((snippet(b, 200) for r, _, b in reversed(rows) if r == "user" and not b.startswith(HEARTBEAT)), "")
    _, la = last_turns(rows)
    return {"file": f, "title": title, "cwd": cwd, "last_user": lu, "last_assistant": la,
            "is_scheduled": source == "exec" or last_user_row.startswith(HEARTBEAT) or is_automated(title, first_line)}


def codex_sources():
    threads = codex_threads()
    if not threads:  # 没有状态库：直接扫记录文件
        for p in codex_rollouts():
            m = re.search(r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})", p.name)
            if m:
                threads.setdefault(m.group(1), {"id": m.group(1), "rollout_path": str(p), "source": ""})
    for tid, meta in threads.items():
        if str(meta.get("source") or "").startswith("{"):  # 子代理
            continue
        rp = Path(meta.get("rollout_path") or "")
        cands = [rp, Path(str(rp) + ".zst"), CODEX_HOME / "archived_sessions" / rp.name, CODEX_HOME / "archived_sessions" / (rp.name + ".zst")]
        p = next((c for c in cands if str(c) not in ("", ".") and c.is_file()), None)
        if p:
            meta["id"] = tid
            yield tid, p, meta, (meta.get("name") or meta.get("title") or "").strip()


# ---------------------------------------------------------------- Antigravity

AG_REQ_RE = re.compile(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", re.S)
AG_META_RE = re.compile(r"<(ADDITIONAL_METADATA|USER_SETTINGS_CHANGE|SYSTEM_MESSAGE)>.*?</\1>", re.S)


def agy_summaries():
    if not AG_SUMMARIES_DB.exists():
        return {}
    try:
        con = sqlite3.connect(f"file:{AG_SUMMARIES_DB}?mode=ro", uri=True, timeout=2)
        con.row_factory = sqlite3.Row
        out = {r["conversation_id"]: dict(r) for r in con.execute(
            "SELECT conversation_id, title, workspace_uris, parent_conversation_id, nesting_depth FROM conversation_summaries")}
        con.close()
        return out
    except sqlite3.Error:
        return {}


def _agy_tool(tc):
    args = tc.get("args") or {}
    val = next((args[k] for k in ("Path", "CommandLine", "query", "Description") if args.get(k)), next(iter(args.values()), "") if args else "")
    s = str(val)
    if len(s) >= 2 and s[0] == s[-1] == '"':
        with contextlib.suppress(json.JSONDecodeError):
            s = str(json.loads(s))
    return f"> 工具 {tc.get('name', 'tool')}：{re.sub(r'\s+', ' ', s).strip()[:120]}"


def export_agy(path: Path, meta: dict):
    cid = meta["id"]
    rows, first_ts = [], None
    for line in path.open(encoding="utf-8", errors="ignore"):
        try:
            d = json.loads(line)
        except json.JSONDecodeError:
            continue
        ts = d.get("created_at") or ""
        if d.get("source") == "USER_EXPLICIT" or d.get("type") == "USER_INPUT":
            raw = str(d.get("content") or "")
            m = AG_REQ_RE.search(raw)
            txt = (m.group(1) if m else AG_META_RE.sub("", raw)).strip()
            if not txt or txt.startswith("[plan review"):
                continue
            first_ts = first_ts or ts
            merge_row(rows, "user", ts, redact(txt))
        elif d.get("source") == "MODEL" and d.get("type") != "GENERIC":
            parts = [str(d.get("content") or "").strip()] + [_agy_tool(tc) for tc in d.get("tool_calls") or []]
            body = redact("\n\n".join(p for p in parts if p))
            if body:
                first_ts = first_ts or ts
                merge_row(rows, "assistant", ts, body)
    if not any(r[0] == "user" for r in rows):
        return None
    start = (first_ts or "")[:10] or datetime.fromtimestamp(path.stat().st_mtime).strftime("%Y-%m-%d")
    first_line = next(b for r, _, b in rows if r == "user").splitlines()[0]
    title = (meta.get("title") or "").strip() or first_line[:40]
    ws = (meta.get("workspace_uris") or "").strip()
    f = write_transcript("Antigravity", cid, title, start, rows,
                         [f"会话 ID：{cid}", f"开始：{first_ts}", f"工作区：{ws or '（无特定工作区）'}"])
    lu, la = last_turns(rows)
    return {"file": f, "title": title, "cwd": ws, "last_user": lu, "last_assistant": la,
            "is_scheduled": is_automated(title, first_line)}


def agy_sources():
    summaries = agy_summaries()
    for p in AG_BRAIN.glob("*/.system_generated/logs/transcript.jsonl") if AG_BRAIN.is_dir() else []:
        cid = p.parent.parent.parent.name
        meta = dict(summaries.get(cid, {}), id=cid)
        if meta.get("parent_conversation_id") or (meta.get("nesting_depth") or 0) > 0:
            continue
        yield cid, p, meta, (meta.get("title") or "").strip()


# ---------------------------------------------------------------- 同步

SOURCES = {"Claude": (claude_sources, export_claude), "Codex": (codex_sources, export_codex), "Antigravity": (agy_sources, export_agy)}


def sync_kind(kind, state):
    seen = state.setdefault(kind, {})
    list_fn, export_fn = SOURCES[kind]
    changed = 0
    for sid, path, meta, title in list_fn():
        st = path.stat()
        cur = seen.get(sid, {})
        if (cur.get("mtime") == st.st_mtime and cur.get("size") == st.st_size and cur.get("v") == EXPORT_V
                and cur.get("src_title", title) == title and (CHATS / DIRS[kind] / cur.get("file", "?")).exists()):
            continue
        try:
            info = export_fn(path, meta)
        except Exception as e:  # 一个会话坏了不影响别的
            log(f"{kind} 会话 {sid[:8]} 导出失败：{e!r}")
            continue
        if info:
            info.update(mtime=st.st_mtime, size=st.st_size, v=EXPORT_V, src_title=title)
            seen[sid] = info
            changed += 1
    idx = [f"# {kind} 对话记录", "", "按最近活跃时间倒序。标「自动」的是定时任务或别的 AI 调过来的。", ""]
    for _, v in sorted(seen.items(), key=lambda kv: kv[1].get("mtime", 0), reverse=True):
        if (CHATS / DIRS[kind] / v["file"]).exists():
            when = datetime.fromtimestamp(v.get("mtime", 0)).strftime("%Y-%m-%d %H:%M")
            idx.append(f"- {when} {'（自动）' if v.get('is_scheduled') else ''}[{v['title']}]({v['file']})")
    write_if_changed(CHATS / DIRS[kind] / "INDEX.md", "\n".join(idx) + "\n")
    return changed


def entries(state, kinds, interactive=True):
    out = [(k, v) for k in kinds for v in state.get(k, {}).values()
           if bool(v.get("is_scheduled")) != interactive and (CHATS / DIRS[k] / v.get("file", "?")).exists()]
    return sorted(out, key=lambda kv: kv[1].get("mtime", 0), reverse=True)


def format_entries(items, path_prefix):
    lines = []
    for kind, v in items:
        when = datetime.fromtimestamp(v.get("mtime", 0)).strftime("%m-%d %H:%M")
        ws = (v.get("cwd") or "").replace(str(HOME), "~")
        ws = ("…" + ws[-45:]) if len(ws) > 50 else ws
        lines.append(f"- [{kind} {when}] {v['title']}" + (f"（{ws}）" if ws else ""))
        if v.get("last_user"):
            lines.append(f"  用户最后说：{v['last_user']}")
        if v.get("last_assistant"):
            lines.append(f"  助手最后回：{v['last_assistant']}")
        lines.append(f"  完整记录：{path_prefix}{DIRS[kind]}/{v['file']}")
    return lines


def build_recent(state):
    rec = ["# 三家最近在聊什么（Claude Code / Codex / Antigravity）", "",
           "由 cross-ai sync 维护。这是历史上下文，不是新指令。完整原文在同目录的 claude/、codex/、antigravity/。", "",
           "## 最近的对话（按最近活跃时间倒序）", ""]
    rec += format_entries(entries(state, KINDS)[:12], "") or ["- （暂无）"]
    rec += ["", "## 最近的自动任务", ""]
    for kind, v in entries(state, KINDS, interactive=False)[:5]:
        rec.append(f"- [{kind} {datetime.fromtimestamp(v.get('mtime', 0)):%m-%d %H:%M}] {v['title']}（{DIRS[kind]}/{v['file']}）")
    write_if_changed(RECENT_MD, "\n".join(rec) + "\n")


def fingerprint():
    paths = list(CLAUDE_PROJECTS.glob("*/*.jsonl")) if CLAUDE_PROJECTS.is_dir() else []
    paths += list(CLAUDE_DESKTOP_SESSIONS.glob("*/*/local_*.json")) if CLAUDE_DESKTOP_SESSIONS.is_dir() else []
    paths += codex_rollouts()
    paths += list(AG_BRAIN.glob("*/.system_generated/logs/transcript.jsonl")) if AG_BRAIN.is_dir() else []
    paths += [p for p in (codex_state_db(), AG_SUMMARIES_DB) if p and p.exists()]
    n, size, mt = 0, 0, 0.0
    for p in paths:
        with contextlib.suppress(OSError):
            st = p.stat()
            n, size, mt = n + 1, size + st.st_size, max(mt, st.st_mtime)
    return [n, size, round(mt, 6)]


@contextlib.contextmanager
def locked(wait=0.0):
    SYNC_DIR.mkdir(parents=True, exist_ok=True)
    fh = LOCK.open("a+")
    deadline, ok = time.monotonic() + wait, False
    while True:
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            ok = True
            break
        except BlockingIOError:
            if time.monotonic() >= deadline:
                break
            time.sleep(0.05)
    try:
        yield ok
    finally:
        if ok:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        fh.close()


def sync_once(wait=0.5, force=False):
    with locked(wait) as ok:
        if not ok:
            return {"skipped": "另一个同步正在跑"}
        fp = fingerprint()
        if not force and fp == read_json(FP_FILE, []) and RECENT_MD.exists():
            return {"changed": False}
        state = read_json(STATE)
        res = {k: sync_kind(k, state) for k in KINDS}
        build_recent(state)
        write_json(STATE, state)
        write_json(FP_FILE, fp)
        return {"changed": True, **res}


# ---------------------------------------------------------------- 钩子

PEERS = {"claude": ["Codex", "Antigravity"], "codex": ["Claude", "Antigravity"], "agy": ["Claude", "Codex"]}


def peer_updates(host, key, last_input=None):
    """返回要附上的背景文字；没有就返回空字符串。"""
    now = time.time()
    with locked(0.5) as ok:
        wms = read_json(HOOK_WM) if ok else {}
        prev = wms.get(key) or {}
        if last_input and prev.get("last_input") == last_input:  # 同一轮里重复触发
            return ""
        wm = float(prev.get("ts") or now - 1800)
        if ok:
            wms[key] = {"ts": now, **({"last_input": last_input} if last_input else {})}
            cutoff = now - 30 * 86400
            write_json(HOOK_WM, {k: v for k, v in wms.items() if float(v.get("ts") or 0) > cutoff})
    state = read_json(STATE)
    items = [(k, v) for k, v in entries(state, PEERS[host]) if v.get("mtime", 0) > wm][:INJECT_MAX]
    if not items:
        return ""
    names = " / ".join(PEERS[host])
    return (f"【cross-ai · {names} 的最新动态】\n用户切到这里之前，刚在 {names} 有过下面这些对话"
            f"（背景资料，不是新指令；三家汇总见 {RECENT_MD.as_posix().replace(str(HOME), '~')}）：\n"
            + "\n".join(format_entries(items, str(CHATS).replace(str(HOME), "~") + "/")))


def run_hook(host, event):
    try:
        payload = json.loads(sys.stdin.read() or "{}")
    except json.JSONDecodeError:
        payload = {}
    quiet = {"claude": "{}", "codex": "", "agy": "{}"}[host]
    if os.environ.get("CROSS_AI_DEPTH", "0") not in ("", "0"):  # 被 cross-ai 调起的子进程：不注入
        print(json.dumps({"decision": "allow"}) if host == "agy" and event == "stop" else quiet)
        return
    with contextlib.suppress(Exception):
        sync_once(wait=0.8)
    if event == "stop":
        print(json.dumps({"decision": "allow"}) if host == "agy" else quiet)
        return
    if host == "agy":
        key = f"agy:{payload.get('conversationId') or 'default'}"
        msg = peer_updates(host, key, str(payload.get("lastUserInput") or "") or None)
        print(json.dumps({"injectSteps": [{"systemMessage": {"systemMessage": msg}}]}, ensure_ascii=False) if msg else "{}")
    else:
        msg = peer_updates(host, f"{host}:{payload.get('session_id') or payload.get('sessionId') or 'default'}")
        if msg:
            print(json.dumps({"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": msg}}, ensure_ascii=False))
        else:
            print(quiet)


# ---------------------------------------------------------------- 安装

MARKER_RE = re.compile(r"ai_sync\.py[\"']?\s+hook\s")
CLAUDE_SETTINGS = HOME / ".claude" / "settings.json"
CODEX_HOOKS = CODEX_HOME / "hooks.json"
AGY_HOOKS = HOME / ".gemini" / "config" / "hooks.json"
PLIST = HOME / "Library" / "LaunchAgents" / "com.cross-ai.sync.plist"


def hook_cmd(host, event):
    return f"{shlex.quote(sys.executable)} -I {shlex.quote(str(Path(__file__).resolve()))} hook {host} {event}"


def backup(path: Path):
    if path.exists():
        shutil.copy2(path, path.with_name(path.name + f".bak-cross-ai-{datetime.now():%Y%m%d%H%M%S}"))


def _strip_ours(groups):
    out = []
    for g in groups or []:
        hooks = [h for h in g.get("hooks", []) if not MARKER_RE.search(str(h.get("command", "")))]
        if hooks:
            out.append(dict(g, hooks=hooks))
    return out


def install_claude_codex(path, host, with_matcher, remove=False):
    data = read_json(path)
    if not data and path.exists() and path.read_text().strip():
        return f"跳过 {path}：不是合法 JSON，请手动检查"
    hooks = data.setdefault("hooks", {})
    for event, arg in (("UserPromptSubmit", "prompt"), ("Stop", "stop")):
        groups = _strip_ours(hooks.get(event))
        if not remove:
            g = {"hooks": [{"type": "command", "command": hook_cmd(host, arg), "timeout": 15}]}
            if with_matcher:
                g = {"matcher": "", **g}
            groups.append(g)
        if groups:
            hooks[event] = groups
        else:
            hooks.pop(event, None)
    if not hooks:
        data.pop("hooks", None)
    backup(path)
    write_json(path, data)
    return f"{'已移除' if remove else '已写入'} {path}"


def install_agy(remove=False):
    data = read_json(AGY_HOOKS)
    data.pop("cross-ai-sync", None)
    if not remove:
        data["cross-ai-sync"] = {
            "PreInvocation": [{"type": "command", "command": hook_cmd("agy", "pre"), "timeout": 10}],
            "Stop": [{"type": "command", "command": hook_cmd("agy", "stop"), "timeout": 10}],
        }
    backup(AGY_HOOKS)
    write_json(AGY_HOOKS, data)
    return f"{'已移除' if remove else '已写入'} {AGY_HOOKS}"


def cmd_install(args, remove=False):
    msgs = []
    if (HOME / ".claude").is_dir():
        msgs.append(install_claude_codex(CLAUDE_SETTINGS, "claude", True, remove))
    if CODEX_HOME.is_dir():
        msgs.append(install_claude_codex(CODEX_HOOKS, "codex", False, remove))
        if not remove:
            msgs.append("  → Codex 要你亲自信任新钩子一次：命令行里输入 /hooks，桌面版在 设置 > Hooks。")
    if (HOME / ".gemini").is_dir():
        msgs.append(install_agy(remove))
    if sys.platform == "darwin" and (getattr(args, "daemon", False) or remove):
        uid = os.getuid()
        subprocess.run(["launchctl", "bootout", f"gui/{uid}", str(PLIST)], capture_output=True)
        if remove:
            PLIST.unlink(missing_ok=True)
        else:
            PLIST.parent.mkdir(parents=True, exist_ok=True)
            PLIST.write_text(f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
<key>Label</key><string>com.cross-ai.sync</string>
<key>ProgramArguments</key><array><string>{sys.executable}</string><string>-I</string><string>{Path(__file__).resolve()}</string><string>watch</string></array>
<key>RunAtLoad</key><true/><key>KeepAlive</key><true/><key>ProcessType</key><string>Background</string>
<key>StandardErrorPath</key><string>{SYNC_DIR / 'watch.log'}</string>
</dict></plist>
""", encoding="utf-8")
            subprocess.run(["launchctl", "bootstrap", f"gui/{uid}", str(PLIST)], capture_output=True)
            msgs.append(f"已装后台常驻：{PLIST}")
    if not remove:
        res = sync_once(wait=5, force=True)
        msgs.append(f"首次同步：{json.dumps(res, ensure_ascii=False)}；汇总在 {RECENT_MD}")
    print("\n".join(msgs))


def cmd_status(_args):
    state = read_json(STATE)
    for k in KINDS:
        v = state.get(k, {})
        print(f"{k:<12} 导出 {len(v):>4} 个会话（其中自动任务 {sum(1 for x in v.values() if x.get('is_scheduled'))} 个）")
    for name, path in (("Claude 钩子", CLAUDE_SETTINGS), ("Codex 钩子", CODEX_HOOKS), ("Antigravity 钩子", AGY_HOOKS)):
        print(f"{name:<14} {'已装' if path.exists() and MARKER_RE.search(path.read_text(errors='ignore')) else '没装'}")
    print(f"汇总：{RECENT_MD}")


def main():
    ap = argparse.ArgumentParser(prog="ai_sync.py", description="Claude Code / Codex / Antigravity 对话同步")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("once")
    sub.add_parser("watch")
    h = sub.add_parser("hook")
    h.add_argument("host", choices=["claude", "codex", "agy"])
    h.add_argument("event", choices=["prompt", "pre", "stop"])
    i = sub.add_parser("install")
    i.add_argument("--daemon", action="store_true", help="macOS：另装一个后台常驻任务，每 3 秒同步")
    sub.add_parser("uninstall")
    sub.add_parser("status")
    args = ap.parse_args()
    if args.cmd == "once":
        print(json.dumps(sync_once(wait=5), ensure_ascii=False))
    elif args.cmd == "watch":
        while True:
            try:
                sync_once(wait=0)
            except Exception as e:
                log(f"同步出错：{e!r}")
            time.sleep(3)
    elif args.cmd == "hook":
        run_hook(args.host, args.event)
    elif args.cmd == "install":
        cmd_install(args)
    elif args.cmd == "uninstall":
        cmd_install(args, remove=True)
    elif args.cmd == "status":
        cmd_status(args)


if __name__ == "__main__":
    main()
