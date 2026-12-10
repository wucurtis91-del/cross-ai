"""把 Claude Code、Codex、Antigravity 存在本机的对话记录读成同一种结构。三家记录格式只在这里解析。

    list_sessions(kind)             -> [listing]    新的在前
    find_session(kind, id_or_path)  -> listing | None   会话 ID（可以只给开头几位，唯一即可）或记录文件路径
    current_session(host, cwd=None) -> listing | None   当前这段对话（见函数说明）
    parse_session(kind, src)        -> session      src：listing、记录文件路径或会话 ID
    merge_turns(turns)              -> turns        把相邻同角色的回合合并（要严格一问一答时用）
    transcript_rows(turns)          -> [(role, ts, markdown)]  sync 导出 Markdown 用的行

kind 写 "Claude" / "Codex" / "Antigravity"，也接受 claude / codex / agy / antigravity。

listing = {kind, id, path, mtime, size, title, meta}
    title 是不用解析记录就知道的标题（桌面版元数据 / 状态库），可能是空字符串；meta 是各家的原始元数据。
session = {kind, id, path, mtime, title, cwd, branch, start, end, automated, resume, meta, turns, started}
    start / end：第一个 / 最后一个回合的时间（ISO 字符串，可能为空）；automated：定时任务或别的 AI
    通过 cross-ai 调过来的，不是用户亲自聊的；resume：接着聊的命令（Antigravity 为 None）；
    started：False 表示这段对话还没开始（刚打开、一句话都没说的 Codex 对话只有 session_meta 这类设置记录），
    这时 turns 为空不是解析出了问题。
    标题和正文一样隐去了密钥。
turn = {role: "user" | "assistant", ts, text, tools: [tool]}
    按记录里的先后顺序；相邻的回合可能同一角色，助手回合可能只有工具没有文字。text 已隐去密钥。
tool = {name, summary, summary_en, paths: [..], command: str | None, todos: [{text, status}] | None, shown: bool}
    summary：一行说明（如「Bash：List files」，导出的 Markdown 用它）；summary_en：同一句的英文写法（「Bash: List files」，
    英文模式下 transfer 用）；paths：这次调用写入 / 修改的文件（只读的不算）；
    command：执行的命令行；todos：这次调用给出的完整待办清单，status 统一为 pending / in_progress / completed；
    todo_ops（可能没有）：Claude 桌面版对上一份清单的增量更新（见 plan_ops / apply_todo_ops），或者 {"finish": True}（没卡住的 wrap_up）；
    shown：v0.1 的 Markdown 导出里有没有这一行（没有的只用来提取路径和待办，导出时不显示）；
    skills（可能是空的）：这次调用用到的 skill [{name, path, via}]——via 是 tool（Claude 的 Skill 工具，path 为空）、
    typed（用户输入的 /skill 命令，path 为空；也可能是别的自定义命令，交接卡只收找得到的）或 read（读了某个
    …/<名字>/SKILL.md，三家都这样用 skill，path 是那个文件；交接卡只收在三家 skill 文件夹里的）。

只读各家自己的本机记录，不联网。只用 Python 标准库（3.9+）。
"""
import contextlib
import json
import math
import os
import re
import shlex
import sqlite3
import subprocess
from pathlib import Path
from urllib.parse import unquote, urlparse

import xai_common as xc

KINDS = ("Claude", "Codex", "Antigravity")
_KIND_ALIASES = {"claude": "Claude", "codex": "Codex", "agy": "Antigravity", "antigravity": "Antigravity", "gemini": "Antigravity"}

# 以 user 身份出现、其实是系统塞进来的内容
NOT_REALLY_USER = ("<task-notification>", "<command-name>", "<local-command-",
                   "This session is being continued from a previous conversation", "[SYSTEM NOTIFICATION")
# 第一句以这些开头的对话不是用户亲自聊的：别的 AI 通过 cross-ai 调过来的、定时唤醒的
AUTOMATED_FIRST_LINE = ("[cross-ai]", "<wake reason=", "<scheduled-task", "（给 Antigravity：")
# 但 cross-ai transfer 转过来、用户要接着聊的对话算用户自己的
TRANSFER_NOTE_RE = re.compile(r"^\[cross-ai\] (?:从 \S+ 转来的对话|Transferred from )")
SLASH_CMD_RE = re.compile(r"^/[\w-]+\s+")
REMINDER_RE = re.compile(r"<system-reminder>.*?</system-reminder>", re.S)
PASTED_RE = re.compile(r"<pasted_content[^>]*>(.*?)</pasted_content[^>]*>", re.S)
TOOL_PREFIX = "> 工具 "
# 读 skill 说明的痕迹：路径里的 …/<名字>/SKILL.md（Codex、Antigravity 都是这样读 skill 的，Claude 有时也是）
# 路径要从一个词的开头算起：网址、相对路径里的 …/SKILL.md 不算（那多半是在查别人的 skill，不是在用）
SKILL_MD_RE = re.compile(r"(?<![\w.:/\\$~-])(?:~|\$HOME|[A-Za-z]:)?[\\/][^\s\"'`<>|;,(){}\[\]]*?[\\/]([A-Za-z0-9][\w.:-]{0,80})[\\/]SKILL(?:\.en)?\.md\b")
VERSION_DIR_RE = re.compile(r"^v?\d+\.\d+")  # 插件根目录就是 skill 时，SKILL.md 在版本号文件夹里
COMMAND_NAME_RE = re.compile(r"<command-name>\s*([A-Za-z0-9][\w.:-]{0,80})\s*</command-name>")  # 用户输入的 /skill（不带斜杠的才是 skill）
SUMMARY_MAX = 160
COMMAND_MAX = 4000


def kind_of(name):
    k = _KIND_ALIASES.get(str(name).strip().lower())
    if not k:
        raise ValueError(xc.T(f"不认识的类型：{name}（可选 Claude / Codex / Antigravity）",
                              f"unknown kind: {name} (use Claude, Codex or Antigravity)"))
    return k


# ---------------------------------------------------------------- 通用小工具

def clean(text):
    text = REMINDER_RE.sub("", text or "")
    text = PASTED_RE.sub(lambda m: "[粘贴内容]\n" + m.group(1).strip(), text)
    return text.strip()


def _squash(s):
    """空白（含换行）压成一个空格。"""
    return re.sub(r"\s+", " ", str(s or "")).strip()


def _one_line(s, limit):
    """先隐去密钥再截短：截短后的半个密钥匹配不上，会漏出去。"""
    s = _squash(xc.redact(str(s or "")))
    return s if len(s) <= limit else s[: limit - 1] + "…"


def _head(s, n=120):
    """工具说明里的一小段：先隐去密钥，再压空白、截短。"""
    return _squash(xc.redact(str(s or "")))[:n]


def _title(raw):
    """各家元数据里的标题：隐去密钥（标题常常就是第一句话），去掉落单的代理字符。"""
    return xc.redact(str(raw or "")).strip()


def skill_refs(*texts):
    """文字（命令行、文件路径、工具参数）里读过的 SKILL.md -> [{name, path}]，按名字去重。"""
    out = {}
    for text in texts:
        if not isinstance(text, str) or "SKILL" not in text:
            continue
        for m in SKILL_MD_RE.finditer(text):
            path, name = m.group(0), m.group(1)
            if path.startswith("$HOME"):
                path = str(xc.home()) + path[5:]
            elif path.startswith("~"):
                path = str(xc.home()) + path[1:]
            if VERSION_DIR_RE.match(name):  # …/<插件名>/<版本号>/SKILL.md：名字取上一级
                parts = re.split(r"[\\/]", path)
                name = parts[-3] if len(parts) >= 3 else name
            out.setdefault(name, {"name": name, "path": path, "via": "read"})
    return list(out.values())


def _tool(name, summary, paths=(), command=None, todos=None, shown=True, skills=()):
    """summary 可以是 (中文, English) 两种写法；只给一句时，英文写法把开头的「名字：」换成「名字: 」。"""
    if isinstance(summary, tuple):
        summary, summary_en = summary
    else:
        head = f"{name}："
        summary_en = f"{name}: {summary[len(head):]}" if summary.startswith(head) else summary
    return {"name": str(name), "summary": xc.redact(summary), "summary_en": xc.redact(summary_en),
            "paths": [str(p) for p in paths if p],
            "command": xc.redact(command)[:COMMAND_MAX] if command else None, "todos": todos, "shown": shown,
            "skills": [dict(s) for s in skills if s.get("name")]}


def _turn(role, ts, text="", tools=None):
    return {"role": role, "ts": ts or "", "text": text, "tools": tools or []}


_STATUS = {"completed": "completed", "complete": "completed", "done": "completed", "finished": "completed",
           "success": "completed", "succeeded": "completed", "in_progress": "in_progress", "in-progress": "in_progress",
           "inprogress": "in_progress", "active": "in_progress", "running": "in_progress", "doing": "in_progress"}


def todos_from(items):
    """各家的待办 / 计划列表 -> [{text, status}]；不是列表返回 None。"""
    if not isinstance(items, list):
        return None
    out = []
    for it in items:
        if isinstance(it, str):
            text, status = it, "pending"
        elif isinstance(it, dict):
            text = next((it[k] for k in ("content", "step", "title", "text", "description", "subject") if it.get(k)), "")
            status = it.get("status")
            if status is None and "completed" in it:
                status = "completed" if it.get("completed") else "pending"
        else:
            continue
        text = xc.redact(re.sub(r"\s+", " ", str(text)).strip())
        if text:
            out.append({"text": text, "status": _STATUS.get(str(status or "").strip().lower(), "pending")})
    return out


def _step_numbers(v):
    """列表里的步骤号（整数，或者能取整的有限小数）；别的（布尔、字符串、inf / nan）不管。"""
    if not isinstance(v, list):
        return []
    return [int(x) for x in v if isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)]


def plan_ops(inp):
    """Claude 桌面版 update_plan 的增量写法 -> {advance?, done?, start?}（步骤号从 1 开始）；不是增量返回 None。"""
    ops = {}
    if inp.get("advance") is True:
        ops["advance"] = True
    done = _step_numbers(inp.get("done"))
    if done:
        ops["done"] = done
    start = _step_numbers([inp.get("start")])
    if start:
        ops["start"] = start[0]
    return ops or None


def apply_todo_ops(todos, ops):
    """把增量更新套到上一份清单上，返回新清单（不改原来的）。
    advance：进行中的那步做完，下一个没开始的开始；done / start：按步骤号。
    finish（桌面版没卡住的 wrap_up）不在这里套：它不改清单本身，见 xai_cards.build_card。"""
    if not todos or not ops:
        return todos
    out = [dict(t) for t in todos]
    if ops.get("advance"):
        cur = next((i for i, t in enumerate(out) if t["status"] == "in_progress"), None)
        if cur is not None:
            out[cur]["status"] = "completed"
        nxt = next((i for i, t in enumerate(out) if t["status"] == "pending" and (cur is None or i > cur)), None)
        if nxt is None:
            nxt = next((i for i, t in enumerate(out) if t["status"] == "pending"), None)
        if nxt is not None:
            out[nxt]["status"] = "in_progress"
    for n in ops.get("done") or []:
        if 1 <= n <= len(out):
            out[n - 1]["status"] = "completed"
    n = ops.get("start")
    if n and 1 <= n <= len(out):
        out[n - 1]["status"] = "in_progress"
    return out


def _todo_summary(name, todos):
    """(中文, English) 两种写法。"""
    left = [t["text"] for t in todos if t["status"] != "completed"]
    zh = f"{name}：{len(todos)} 项" + (f"，未完成：{'；'.join(left)}" if left else "，全部完成")
    en = f"{name}: {len(todos)} items" + (f", open: {'; '.join(left)}" if left else ", all done")
    return _one_line(zh, SUMMARY_MAX), _one_line(en, SUMMARY_MAX)


def _paths_summary(name, paths):
    """(中文, English) 两种写法。"""
    return _one_line(f"{name}：{'、'.join(paths)}", SUMMARY_MAX), _one_line(f"{name}: {', '.join(paths)}", SUMMARY_MAX)


def patch_paths(patch):
    """apply_patch 补丁里改到的文件（*** Update/Add/Delete File: x、*** Move to: y）。"""
    out = []
    for m in re.finditer(r"^\*\*\* (?:(?:Update|Add|Delete) File|Move to): *(.+?)\s*$", str(patch or ""), re.M):
        if m.group(1) not in out:
            out.append(m.group(1))
    return out


def _shell_command(cmd):
    """["/bin/zsh", "-lc", "ls"] -> "ls"；别的列表用 shlex 拼起来。"""
    if isinstance(cmd, list):
        cmd = [str(c) for c in cmd]
        if len(cmd) >= 3 and cmd[-2] in ("-c", "-lc", "-ic", "/c"):
            return cmd[-1]
        return shlex.join(cmd) if cmd else None
    return str(cmd) if cmd else None


def is_real_user(text):
    """不是系统以用户身份塞进来的东西（/命令回显、任务通知、续接摘要……）。"""
    return not (text or "").lstrip().startswith(NOT_REALLY_USER)


def is_automated(title, first_line):
    """定时任务或别的 AI 调过来的（不是用户亲自聊的）。first_line：第一条用户消息的第一行。"""
    line = SLASH_CMD_RE.sub("", (first_line or "").strip())  # 「/plan [cross-ai] …」这类前面带斜杠命令的
    if TRANSFER_NOTE_RE.match(line):
        return False
    prefixes = tuple(xc.cfg_strings(xc.load_config(), "scheduled_title_prefixes"))  # 写成一个字符串也认
    return line.startswith(AUTOMATED_FIRST_LINE) or (bool(prefixes) and (title or "").startswith(prefixes))


def turn_markdown(turn):
    """一个回合在导出 Markdown 里的正文：文字在前，工具调用一行一个（shown 为 False 的不显示）。"""
    parts = [turn.get("text") or ""] + [TOOL_PREFIX + t["summary"] for t in turn.get("tools") or [] if t.get("shown", True)]
    return "\n\n".join(p for p in parts if p)


def transcript_rows(turns):
    """导出用的行 [(role, ts, markdown)]：跳过没内容的回合，相邻同角色的合并（时间取第一个）。"""
    rows = []
    for t in turns:
        body = turn_markdown(t)
        if not body:
            continue
        if rows and rows[-1][0] == t["role"]:
            rows[-1] = (t["role"], rows[-1][1], rows[-1][2] + "\n\n" + body)
        else:
            rows.append((t["role"], t["ts"], body))
    return rows


def merge_turns(turns):
    """相邻同角色的回合合并成一个：文字用空行连起来，工具列表接起来，时间取第一个。返回新列表。"""
    out = []
    for t in turns:
        if out and out[-1]["role"] == t["role"]:
            last = out[-1]
            last["text"] = "\n\n".join(x for x in (last["text"], t["text"]) if x)
            last["tools"] = last["tools"] + list(t["tools"])
        else:
            out.append(dict(t, tools=list(t["tools"])))
    return out


def _first_visible_ts(turns):
    return next((t["ts"] for t in turns if turn_markdown(t)), "")


def _sqlite_rows(db, table, wanted):
    """只读打开 sqlite，取 table 里 wanted 中实际存在的列。打不开返回 []。"""
    if not db or not Path(db).exists():
        return []
    for uri in (f"file:{db}?mode=ro", f"file:{db}?immutable=1"):
        try:
            con = sqlite3.connect(uri, uri=True, timeout=2)
            try:
                con.row_factory = sqlite3.Row
                cols = {r[1] for r in con.execute(f"PRAGMA table_info({table})")}
                want = [c for c in wanted if c in cols]
                if not want:
                    return []
                return [dict(r) for r in con.execute(f"SELECT {', '.join(want)} FROM {table}")]
            finally:
                con.close()
        except sqlite3.Error:
            continue
    return []


def _listing(kind, sid, path, title="", meta=None):
    path = Path(path)
    try:
        st = path.stat()
    except OSError:
        return None
    return {"kind": kind, "id": sid, "path": str(path), "mtime": st.st_mtime, "size": st.st_size,
            "title": title or "", "meta": meta or {}}


# ---------------------------------------------------------------- Claude Code

def claude_projects():
    return xc.home() / ".claude" / "projects"


def claude_desktop_sessions():
    return xc.home() / "Library" / "Application Support" / "Claude" / "claude-code-sessions"


def _js_string_hash(s):
    """Claude Code 的 h = (h << 5) - h + charCodeAt(i) | 0，按 UTF-16 码元算，结果是 32 位有符号整数。"""
    b, h = s.encode("utf-16-le", "surrogatepass"), 0
    for i in range(0, len(b), 2):
        h = (h * 31 + (b[i] | b[i + 1] << 8)) & 0xFFFFFFFF
    return h - (1 << 32) if h >= 1 << 31 else h


def _base36(n):
    digits, out = "0123456789abcdefghijklmnopqrstuvwxyz", ""
    while True:
        n, r = divmod(n, 36)
        out = digits[r] + out
        if not n:
            return out


def claude_project_dirname(cwd):
    """工作目录 -> Claude Code 的项目文件夹名，和 Claude Code 2.1 一致：每个不是 [A-Za-z0-9] 的 UTF-16 码元换成 '-'
    （所以 emoji 这类字符变两个 '-'）；超过 200 个字符时截到 200，再接 '-' 和 |hash(cwd)| 的 36 进制。"""
    cwd = str(cwd)
    name = "".join(c if c.isascii() and c.isalnum() else ("--" if ord(c) > 0xFFFF else "-") for c in cwd)
    if len(name) <= 200:
        return name
    return f"{name[:200]}-{_base36(abs(_js_string_hash(cwd)))}"


def claude_project_dirs(cwd):
    """cwd 对应的已有项目文件夹（可能没有），真实路径算出来的在前。超过 200 个字符的名字，
    算出来的那个不在时再按前 200 个字符找（别的版本的 Claude Code 哈希可能不同）。"""
    root, out = claude_projects(), []
    for c in dict.fromkeys([os.path.realpath(str(cwd)), str(cwd)]):
        name = claude_project_dirname(c)
        cand = [root / name]
        if len(name) > 200 and not cand[0].is_dir():
            cand = sorted(root.glob(glob_escape(name[:200]) + "-*")) if root.is_dir() else []
        out += [d for d in cand if d.is_dir() and d not in out]
    return out


def glob_escape(s):
    return re.sub(r"([*?\[])", r"[\1]", s)


def claude_desktop_meta():
    meta, root = {}, claude_desktop_sessions()
    for p in root.glob("*/*/local_*.json") if root.is_dir() else []:
        d = xc.read_json(p)
        if isinstance(d, dict) and d.get("cliSessionId"):
            meta[d["cliSessionId"]] = {"title": _title(d.get("title")), "cwd": d.get("cwd") or "",
                                       "is_scheduled": bool(d.get("isScheduledTask"))}
    return meta


TRANSIENT_SUFFIX = ".cross-ai-transient"


def transient_marker(path):
    """cross-ai transfer 临时放进 ~/.claude/projects 给 Codex 导入的记录，旁边有这个标记文件（导入完连同标记一起删掉）。"""
    path = Path(path)
    return path.with_name("." + path.stem + TRANSIENT_SUFFIX)


def is_transient(path):
    """临时记录（有标记），或者文件已经不在了：同步不该把它当成用户的对话导出。"""
    return transient_marker(path).exists() or not Path(path).exists()


def _list_claude():
    ui, root = claude_desktop_meta(), claude_projects()
    for p in root.glob("*/*.jsonl") if root.is_dir() else []:
        if transient_marker(p).exists():
            continue
        meta = ui.get(p.stem, {})
        s = _listing("Claude", p.stem, p, meta.get("title") or "", meta)
        if s:
            yield s


CLAUDE_EDIT_TOOLS = {"Edit": "file_path", "Write": "file_path", "MultiEdit": "file_path", "NotebookEdit": "notebook_path"}
CLAUDE_SHELL_TOOLS = ("Bash", "PowerShell")


def _claude_tool(c):
    name = c.get("name")
    inp = c.get("input") if isinstance(c.get("input"), dict) else {}
    desc = _head(inp.get("description") or inp.get("file_path") or inp.get("query") or "")
    if name == "Skill" and isinstance(inp.get("skill"), str) and inp["skill"].strip():
        skills = [{"name": inp["skill"].strip().lstrip("/"), "path": "", "via": "tool"}]
        desc = desc or _head(skills[0]["name"])
    else:  # 直接读某个 skill 的说明（Read 或 cat）也算用了它
        skills = skill_refs(inp.get("file_path"), inp.get("command") if name in CLAUDE_SHELL_TOOLS else None)
    key = CLAUDE_EDIT_TOOLS.get(name)
    paths = [inp.get(key)] if key and isinstance(inp.get(key), str) else []
    command = inp.get("command") if name in CLAUDE_SHELL_TOOLS and isinstance(inp.get("command"), str) else None
    todos, ops = None, None
    lname = str(name).lower()
    if name == "TodoWrite":
        todos = todos_from(inp.get("todos"))
    elif lname.endswith("update_plan"):
        todos = todos_from(next((inp[k] for k in ("items", "plan", "todos") if isinstance(inp.get(k), list)), None))
        if todos is None:  # 桌面版只发增量：{"advance": true} / {"done": [2], "start": 4}
            ops = plan_ops(inp)
    elif lname.endswith("ccd_turn__wrap_up") and inp.get("blocked") is not True:
        # 桌面版正常收尾：这一回合结束时界面上把清单打勾，清单本身不变（下一回合还能接着 advance）；
        # 卡住等用户回答（blocked）的收尾什么都不算
        ops = {"finish": True}
    t = _tool(name, f"{name}：{desc}", paths, command, todos, skills=skills)
    if ops:
        t["todo_ops"] = ops
    return t


def _typed_skills(text):
    """用户在 Claude Code 里输入的 /skill：记录里是 <command-name>名字</command-name>（内置命令带斜杠，skill 不带）。
    记成一个不显示、没有摘要的工具，只给交接卡认「用到的 skill」。"""
    names = [n for n in COMMAND_NAME_RE.findall(text or "") if n]
    return [_tool("Skill", "", shown=False, skills=[{"name": n, "path": "", "via": "typed"}]) for n in dict.fromkeys(names)]


def _claude_segments(content, role):
    """一条消息的内容块 -> [(文字列表, 工具列表)]。工具调用之后又出现文字时另起一段，保持先后顺序。"""
    if isinstance(content, str):
        return [([clean(content)], _typed_skills(content) if role == "user" else [])]
    segs, texts, tools = [], [], []
    for c in content if isinstance(content, list) else []:
        if not isinstance(c, dict):
            continue
        if c.get("type") == "text":
            if tools:
                segs.append((texts, tools))
                texts, tools = [], []
            texts.append(clean(c.get("text") or ""))
            if role == "user":
                tools += _typed_skills(c.get("text"))
        elif c.get("type") == "tool_use" and role == "assistant":
            tools.append(_claude_tool(c))
    return segs + [(texts, tools)]


def _parse_claude(path, meta):
    title, turns, first_ts, last_ts, cwd, branch = None, [], "", "", None, ""
    with open(path, encoding="utf-8", errors="ignore") as fh:
        for line in fh:
            try:
                d = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(d, dict):
                continue
            t = d.get("type")
            if t == "custom-title":
                title = _title(d.get("customTitle")) or title
            if t not in ("user", "assistant") or d.get("isSidechain") or d.get("isMeta"):
                continue
            ts = d.get("timestamp") or ""
            first_ts = first_ts or ts
            last_ts = ts or last_ts
            cwd = cwd or d.get("cwd")
            branch = d.get("gitBranch") or branch
            content = (d.get("message") or {}).get("content") if isinstance(d.get("message"), dict) else None
            for texts, tools in _claude_segments(content, t):
                text = xc.redact("\n\n".join(p for p in texts if p))
                if text or tools:
                    turns.append(_turn(t, ts, text, tools))
    rows = transcript_rows(turns)
    first_user = next((b for r, _, b in rows if r == "user"), "")
    first_line = first_user.splitlines()[0] if first_user else ""
    title = title or _title(meta.get("title")) or first_line[:40]
    sid = Path(path).stem
    return {"id": sid, "title": title, "cwd": meta.get("cwd") or cwd or "", "branch": branch, "start": first_ts,
            "end": last_ts, "automated": bool(meta.get("is_scheduled")) or is_automated(title, first_line),
            "resume": f"claude --resume {sid}", "turns": turns}


# ---------------------------------------------------------------- Codex

CODEX_INJECT_RE = re.compile(r"<(environment_context|user_instructions|app-context|recommended_plugins|turn_aborted)>.*?</\1>", re.S)
CODEX_FILES_RE = re.compile(r"# Files mentioned by the user:\s*(.*?)^## My request(?: for Codex)?:[ \t]*\n?", re.S | re.M)
HEARTBEAT = "[自动化定时触发"
# 对话开始之前就有的记录：新开一个对话、还没说话时 rollout 里只有这些
CODEX_SETUP_TYPES = ("session_meta", "realtime_item")
CODEX_SETUP_EVENTS = ("thread_settings_applied", "session_configured")
UUID_RE = re.compile(r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})")


def codex_state_db():
    dbs = sorted(xc.codex_home().glob("state_*.sqlite"), key=lambda p: int(re.sub(r"\D", "", p.stem) or 0))
    return dbs[-1] if dbs else None


def codex_threads():
    rows = _sqlite_rows(codex_state_db(), "threads", ("id", "rollout_path", "source", "cwd", "title", "name",
                                                      "git_branch", "updated_at", "archived"))
    return {r["id"]: r for r in rows if r.get("id")}


def codex_rollouts():
    ch = xc.codex_home()
    return list((ch / "sessions").glob("*/*/*/rollout-*.jsonl*")) + list((ch / "archived_sessions").glob("rollout-*.jsonl*"))


def read_rollout(path) -> str:
    path = Path(path)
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
    zb = xc.find_bin("zstd")  # PATH，再找 ~/.local/bin、/opt/homebrew/bin、/usr/local/bin
    if not zb:
        raise RuntimeError(xc.T("读 Codex 压缩过的旧记录（.jsonl.zst）需要 zstd：brew install zstd",
                                "reading compressed Codex logs (.jsonl.zst) needs zstd: brew install zstd"))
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


def _codex_item_tool(item):
    """event_msg/item_completed 里的工具类条目。"""
    t = item.get("type")
    if t == "CommandExecution":
        cmd = item.get("command")
        last = cmd[-1] if isinstance(cmd, list) and cmd else cmd
        command = _shell_command(cmd)
        return _tool("shell", "shell：" + _head(last), command=command, skills=skill_refs(command))
    if t == "McpToolCall":
        name = f"{item.get('appName') or item.get('server') or 'mcp'}.{item.get('tool') or ''}"
        return _tool(name, name)
    if t == "FunctionCallOutput":
        name = f"{(item.get('namespace') + '.') if item.get('namespace') else ''}{item.get('name') or ''}"
        return _tool(name, name)
    if t == "FileChange":
        ch = item.get("changes")
        if isinstance(ch, dict):
            paths = list(ch) + [v.get("move_path") for v in ch.values() if isinstance(v, dict) and v.get("move_path")]
        else:
            paths = [c.get("path") for c in ch or [] if isinstance(c, dict) and c.get("path")]
        paths = list(dict.fromkeys(str(p) for p in paths if p))
        return _tool("apply_patch", _paths_summary("apply_patch", paths), paths, shown=False) if paths else None
    if t in ("TodoList", "PlanUpdate", "UpdatePlan"):
        todos = todos_from(item.get("items") if isinstance(item.get("items"), list) else item.get("plan"))
        return _tool("update_plan", _todo_summary("update_plan", todos), todos=todos, shown=False) if todos is not None else None
    return None


def _codex_call(p):
    """response_item 里的工具调用（旧版记录只有这些；新版的命令和改文件另有 item_completed 条目）。"""
    t, name = p.get("type"), str(p.get("name") or "")
    if t == "local_shell_call":
        cmd = _shell_command((p.get("action") or {}).get("command") if isinstance(p.get("action"), dict) else None)
        return _tool("shell", _one_line(f"shell：{cmd}", SUMMARY_MAX), command=cmd, shown=False,
                     skills=skill_refs(cmd)) if cmd else None
    if t == "custom_tool_call":
        if name == "apply_patch":
            paths = patch_paths(p.get("input"))
            return _tool("apply_patch", _paths_summary("apply_patch", paths), paths, shown=False) if paths else None
        refs = skill_refs(p.get("input"))  # 新版 Codex 的 exec（一段脚本里调 exec_command 读 SKILL.md）
        if refs:
            names = ", ".join(r["name"] for r in refs)
            return _tool(name or "exec", (f"{name or 'exec'}：读取 skill {names} 的说明", f"{name or 'exec'}: read the {names} skill"),
                         shown=False, skills=refs)
        return None
    if t != "function_call":
        return None
    try:
        args = json.loads(p.get("arguments") or "{}")
    except (TypeError, ValueError):
        args = {}
    if not isinstance(args, dict):
        args = {}
    if name == "update_plan":
        todos = todos_from(args.get("plan"))
        return _tool(name, _todo_summary(name, todos), todos=todos, shown=False) if todos is not None else None
    if name in ("shell", "container.exec", "exec_command", "shell_command", "local_shell"):
        cmd = _shell_command(args.get("command") or args.get("cmd"))
        return _tool("shell", _one_line(f"shell：{cmd}", SUMMARY_MAX), command=cmd, shown=False,
                     skills=skill_refs(cmd)) if cmd else None
    if name == "apply_patch":
        paths = patch_paths(args.get("input") or args.get("patch"))
        return _tool(name, _paths_summary(name, paths), paths, shown=False) if paths else None
    return None


def _list_codex():
    threads = codex_threads()
    if not threads:  # 没有状态库：直接扫记录文件
        for p in codex_rollouts():
            m = UUID_RE.search(p.name)
            if m:
                threads.setdefault(m.group(1), {"id": m.group(1), "rollout_path": str(p), "source": ""})
    ch = xc.codex_home()
    for tid, meta in threads.items():
        if str(meta.get("source") or "").startswith("{"):  # 子代理
            continue
        rp = Path(meta.get("rollout_path") or "")
        cands = [rp, Path(str(rp) + ".zst"), ch / "archived_sessions" / rp.name, ch / "archived_sessions" / (rp.name + ".zst")]
        p = next((c for c in cands if str(c) not in ("", ".") and c.is_file()), None)
        if p:
            meta["id"] = tid
            s = _listing("Codex", tid, p, _title(meta.get("name") or meta.get("title")), meta)
            if s:
                yield s


def _parse_codex(path, meta):
    tid = meta.get("id") or _id_from_path("Codex", path)
    new, legacy, cwd, branch = [], [], meta.get("cwd") or "", meta.get("git_branch") or ""
    started = False  # 有没有设置之外的记录（刚打开、还没说话的对话只有 session_meta 和 thread_settings_applied 这类）
    # 只按 \n 分行：str.splitlines 还会在 U+2028 / U+2029 / U+0085 处断开，Codex（serde_json）写 JSON 时不转义它们
    for line in read_rollout(path).split("\n"):
        try:
            d = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(d, dict):
            continue
        typ, p, ts = d.get("type"), d.get("payload") or {}, d.get("timestamp") or ""
        if not isinstance(p, dict):
            continue
        if not (typ in CODEX_SETUP_TYPES or (typ == "event_msg" and p.get("type") in CODEX_SETUP_EVENTS)):
            started = True
        if typ == "session_meta":
            cwd = cwd or p.get("cwd") or ""
            git = p.get("git") if isinstance(p.get("git"), dict) else {}
            branch = branch or git.get("branch") or ""
        elif typ == "response_item":
            tool = _codex_call(p)
            if tool:
                legacy.append(_turn("assistant", ts, tools=[tool]))
                if tool["todos"] is not None:  # 新版记录里计划只出现在这里
                    new.append(_turn("assistant", ts, tools=[tool]))
        if typ != "event_msg":
            continue
        pt = p.get("type")
        if pt == "item_completed":
            it = p.get("item") if isinstance(p.get("item"), dict) else {}
            if it.get("type") == "UserMessage":
                text = xc.redact(codex_user_text(_content_text(it.get("content"))))
                if text:
                    new.append(_turn("user", ts, text))
            elif it.get("type") == "AgentMessage":
                text = xc.redact(_content_text(it.get("content")).strip())
                if text:
                    new.append(_turn("assistant", ts, text))
            else:
                tool = _codex_item_tool(it)
                if tool:
                    new.append(_turn("assistant", ts, tools=[tool]))
        elif pt in ("user_message", "agent_message"):  # 旧版格式
            text = xc.redact(codex_user_text(str(p.get("message") or "")))
            if text:
                legacy.append(_turn("user" if pt == "user_message" else "assistant", ts, text))
        elif pt == "plan_update":
            todos = todos_from(p.get("plan"))
            if todos is not None:
                tool = _tool("update_plan", _todo_summary("update_plan", todos), todos=todos, shown=False)
                new.append(_turn("assistant", ts, tools=[tool]))
                legacy.append(_turn("assistant", ts, tools=[dict(tool)]))
    has_user = any(t["role"] == "user" and t["text"] for t in new)
    turns = legacy if not has_user and any(turn_markdown(t) for t in legacy) else new
    rows = transcript_rows(turns)
    users = [b for r, _, b in rows if r == "user"]
    first_line = (users[0].strip().splitlines() or [""])[0] if users else ""
    raw_title = _title(meta.get("name") or meta.get("title"))
    title = raw_title.splitlines()[0][:60] if raw_title else first_line[:40]
    source = str(meta.get("source") or "")
    automated = source == "exec" or (bool(users) and users[-1].startswith(HEARTBEAT)) or is_automated(title, first_line)
    return {"id": tid, "title": title, "cwd": cwd, "branch": branch, "start": _first_visible_ts(turns),
            "end": turns[-1]["ts"] if turns else "", "automated": automated, "resume": f"codex resume {tid}",
            "turns": turns, "started": started}


def _rollout_cwd(path):
    """新记录第一行是 session_meta，里面有 cwd；只读开头几行。"""
    if str(path).endswith(".zst"):
        return ""
    with contextlib.suppress(OSError), open(path, encoding="utf-8", errors="ignore") as fh:
        for _, line in zip(range(5), fh):
            with contextlib.suppress(ValueError, AttributeError):
                d = json.loads(line)
                if d.get("type") == "session_meta":
                    return (d.get("payload") or {}).get("cwd") or ""
    return ""


# ---------------------------------------------------------------- Antigravity

AG_REQ_RE = re.compile(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", re.S)
AG_META_RE = re.compile(r"<(ADDITIONAL_METADATA|USER_SETTINGS_CHANGE|SYSTEM_MESSAGE)>.*?</\1>", re.S)
AG_PATH_KEYS = ("Path", "TargetFile", "AbsolutePath", "FilePath", "File", "file_path", "path")
AG_WRITE_RE = re.compile(r"write|edit|replace|create|delete|remove|move|rename|patch", re.I)
AG_READONLY_RE = re.compile(r"^(read|view|list|get)_", re.I)
AG_TODO_KEYS = ("steps", "plan", "todos", "items", "tasks")


def agy_roots():
    """(目录, 来源)：IDE 版 ~/.gemini/antigravity 和命令行版 ~/.gemini/antigravity-cli，两者布局相同。"""
    g = xc.home() / ".gemini"
    return [(g / "antigravity", "ide"), (g / "antigravity-cli", "cli")]


def agy_summaries(root):
    rows = _sqlite_rows(Path(root) / "conversation_summaries.db", "conversation_summaries",
                        ("conversation_id", "title", "workspace_uris", "parent_conversation_id", "nesting_depth"))
    return {r["conversation_id"]: r for r in rows if r.get("conversation_id")}


AGY_LOGS = ".system_generated/logs"
AGY_TRANSCRIPT, AGY_TRANSCRIPT_FULL = "transcript.jsonl", "transcript_full.jsonl"


def _agy_transcripts(root):
    """每段对话一个记录文件：有 transcript_full.jsonl 用它，没有用 transcript.jsonl。
    transcript.jsonl 里超过约 4 KB 的正文只留头尾各约 2 KB，中间换成 <truncated N bytes>（那一行另有 truncated_fields）；
    transcript_full.jsonl 是同样的记录、不截断。"""
    brain = Path(root) / "brain"
    if not brain.is_dir():
        return []
    out = []
    for logs in brain.glob(f"*/{AGY_LOGS}"):
        full, short = logs / AGY_TRANSCRIPT_FULL, logs / AGY_TRANSCRIPT
        p = full if full.is_file() else short if short.is_file() else None
        if p:
            out.append(p)
    return out


def agy_transcript_files(root):
    """两种记录文件都算上（sync 判断有没有变化、健康检查用）。"""
    brain = Path(root) / "brain"
    if not brain.is_dir():
        return []
    return [p for name in (AGY_TRANSCRIPT, AGY_TRANSCRIPT_FULL) for p in brain.glob(f"*/{AGY_LOGS}/{name}")]


def agy_full_transcript(path):
    """给的是 transcript.jsonl、旁边又有不截断的 transcript_full.jsonl 时，读后者。"""
    path = Path(path)
    if path.name == AGY_TRANSCRIPT:
        full = path.with_name(AGY_TRANSCRIPT_FULL)
        if full.is_file():
            return full
    return path


def _list_agy():
    seen = {}
    for root, app in agy_roots():
        summaries = agy_summaries(root)
        for p in _agy_transcripts(root):
            cid = p.parent.parent.parent.name
            meta = dict(summaries.get(cid, {}), id=cid, app=app)
            if meta.get("parent_conversation_id") or (meta.get("nesting_depth") or 0) > 0:
                continue
            s = _listing("Antigravity", cid, p, _title(meta.get("title")), meta)
            if s and p.name == AGY_TRANSCRIPT_FULL:  # 两个文件哪个变了都算变了
                with contextlib.suppress(OSError):
                    st = p.with_name(AGY_TRANSCRIPT).stat()
                    s.update(mtime=max(s["mtime"], st.st_mtime), size=s["size"] + st.st_size)
            if s and (cid not in seen or s["mtime"] > seen[cid]["mtime"]):
                seen[cid] = s
    return list(seen.values())


def _dejson(v):
    """Antigravity 把每个工具参数都存成 JSON 编码过的字符串（'"a.py"'、'true'、'[...]'），解开。"""
    if isinstance(v, str):
        with contextlib.suppress(ValueError):
            return json.loads(v)
    return v


def _agy_tool(tc):
    args = tc.get("args") if isinstance(tc.get("args"), dict) else {}
    val = next((args[k] for k in ("Path", "CommandLine", "query", "Description") if args.get(k)), next(iter(args.values()), "") if args else "")
    s = str(val)
    if len(s) >= 2 and s[0] == s[-1] == '"':
        with contextlib.suppress(json.JSONDecodeError):
            s = str(json.loads(s))
    name = tc.get("name", "tool")
    a = {k: _dejson(v) for k, v in args.items()}
    paths, command, todos = [], None, None
    if AG_WRITE_RE.search(str(name)) and not AG_READONLY_RE.search(str(name)):
        paths = [a[k] for k in AG_PATH_KEYS if isinstance(a.get(k), str) and a.get(k)][:1]
    if isinstance(a.get("CommandLine"), str):
        command = a["CommandLine"]
    elif str(name) in ("run_command", "run_terminal_command", "execute_command") and isinstance(a.get("Command"), str):
        command = a["Command"]
    if re.search(r"todo|step|plan|task", str(name), re.I):
        todos = todos_from(next((a[k] for k in AG_TODO_KEYS if isinstance(a.get(k), list)), None))
    skills = skill_refs(*[v for v in a.values() if isinstance(v, str)])
    return _tool(name, f"{name}：" + _head(s), paths, command, todos, skills=skills)


def workspace_path(uris):
    """conversation_summaries 的 workspace_uris（JSON 数组或单个 URI）-> 第一个本地路径。"""
    uris = (uris or "").strip()
    if not uris:
        return ""
    try:
        lst = json.loads(uris)
    except ValueError:
        lst = [uris]
    first = next((u for u in (lst if isinstance(lst, list) else [lst]) if isinstance(u, str) and u), "")
    return unquote(urlparse(first).path) if first.startswith("file:") else first


def _parse_agy(path, meta):
    cid = meta.get("id") or Path(path).parent.parent.parent.name
    turns = []
    with open(agy_full_transcript(path), encoding="utf-8", errors="ignore") as fh:
        for line in fh:
            try:
                d = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(d, dict):
                continue
            ts = d.get("created_at") or ""
            if d.get("source") == "USER_EXPLICIT" or d.get("type") == "USER_INPUT":
                raw = str(d.get("content") or "")
                m = AG_REQ_RE.search(raw)
                txt = (m.group(1) if m else AG_META_RE.sub("", raw)).strip()
                if not txt or txt.startswith("[plan review"):
                    continue
                turns.append(_turn("user", ts, xc.redact(txt)))
            elif d.get("source") == "MODEL" and d.get("type") != "GENERIC":
                text = xc.redact(str(d.get("content") or "").strip())
                calls = d.get("tool_calls") if isinstance(d.get("tool_calls"), list) else []
                tools = [_agy_tool(tc) for tc in calls if isinstance(tc, dict)]
                if text or tools:
                    turns.append(_turn("assistant", ts, text, tools))
    rows = transcript_rows(turns)
    first_user = next((b for r, _, b in rows if r == "user"), "")
    first_line = first_user.splitlines()[0] if first_user else ""
    title = _title(meta.get("title")) or first_line[:40]
    return {"id": cid, "title": title, "cwd": workspace_path(meta.get("workspace_uris")), "branch": "",
            "start": _first_visible_ts(turns), "end": turns[-1]["ts"] if turns else "",
            "automated": is_automated(title, first_line), "resume": None, "turns": turns}


# ---------------------------------------------------------------- 对外接口

_LISTERS = {"Claude": _list_claude, "Codex": _list_codex, "Antigravity": _list_agy}
_PARSERS = {"Claude": _parse_claude, "Codex": _parse_codex, "Antigravity": _parse_agy}


def list_sessions(kind):
    """这一家本机所有（顶层、非子代理）会话的 listing，最近修改的在前。不解析记录内容。"""
    kind = kind_of(kind)
    return sorted(_LISTERS[kind](), key=lambda s: s["mtime"], reverse=True)


def source_files():
    """三家所有记录文件和元数据库（sync 用它们的大小和修改时间判断要不要重新同步）。"""
    paths = list(claude_projects().glob("*/*.jsonl")) if claude_projects().is_dir() else []
    desk = claude_desktop_sessions()
    paths += list(desk.glob("*/*/local_*.json")) if desk.is_dir() else []
    paths += codex_rollouts()
    dbs = [codex_state_db()]
    for root, _ in agy_roots():
        paths += agy_transcript_files(root)
        dbs.append(root / "conversation_summaries.db")
    for db in filter(None, dbs):
        paths += [p for p in (db, db.with_name(db.name + "-wal")) if p.exists()]
    return paths


def _id_from_path(kind, path):
    path = Path(path)
    if kind == "Codex":
        m = UUID_RE.search(path.name)
        return m.group(1) if m else path.stem.split(".")[0]
    if kind == "Antigravity" and path.name in (AGY_TRANSCRIPT, AGY_TRANSCRIPT_FULL) and len(path.parents) >= 3:
        return path.parents[2].name
    return path.stem


def find_session(kind, ref):
    """按会话 ID（完整，或唯一的开头几位）或记录文件路径找会话，返回 listing；找不到返回 None。"""
    kind = kind_of(kind)
    ref = str(ref or "").strip()
    if not ref:
        return None
    p = Path(ref).expanduser()
    if ("/" in ref or ref.endswith((".jsonl", ".zst"))) and p.is_file():
        real = os.path.realpath(p)
        same = {real, os.path.realpath(agy_full_transcript(p))} if kind == "Antigravity" else {real}
        for s in list_sessions(kind):
            if os.path.realpath(s["path"]) in same:
                return s
        return _listing(kind, _id_from_path(kind, p), p.resolve())
    sessions = list_sessions(kind)
    exact = [s for s in sessions if s["id"] == ref]
    if exact:
        return exact[0]
    if len(ref) >= 4:
        hits = [s for s in sessions if s["id"].startswith(ref)]
        if len(hits) == 1:
            return hits[0]
    return None


def current_session(host, cwd=None):
    """当前这段对话的 listing，找不到返回 None。
    Claude：环境变量 CLAUDE_CODE_SESSION_ID，否则 cwd 对应项目文件夹里最新的一段；
    Codex：环境变量 CODEX_THREAD_ID / CODEX_SESSION_ID，否则工作目录等于 cwd 的最新一段；
    Antigravity：最新的一段（IDE 版和命令行版一起比）。"""
    kind = kind_of(host)
    cwd = str(cwd or os.getcwd())
    cwds = {cwd, os.path.realpath(cwd)}
    if kind == "Claude":
        sid = os.environ.get("CLAUDE_CODE_SESSION_ID")
        s = find_session(kind, sid) if sid else None
        if s:
            return s
        files = [f for d in claude_project_dirs(cwd) for f in d.glob("*.jsonl")]
        files = sorted(files, key=lambda f: f.stat().st_mtime, reverse=True)
        return find_session(kind, str(files[0])) if files else None
    sessions = list_sessions(kind)
    if kind == "Codex":
        for var in ("CODEX_THREAD_ID", "CODEX_SESSION_ID"):
            s = find_session(kind, os.environ.get(var)) if os.environ.get(var) else None
            if s:
                return s
        for s in sessions[:200]:
            c = s["meta"].get("cwd") or _rollout_cwd(s["path"])
            if c and (c in cwds or os.path.realpath(c) in cwds):
                return s
        return None
    return sessions[0] if sessions else None


def parse_session(kind, src, meta=None):
    """读一段会话，返回 session（结构见模块说明）。src：listing、记录文件路径或会话 ID。
    读不了文件会抛 OSError / RuntimeError；记录里没有任何内容时 turns 为空列表。"""
    kind = kind_of(kind)
    if isinstance(src, dict):
        listing = src
    else:
        listing = find_session(kind, src)
        if not listing:
            raise FileNotFoundError(xc.T(f"找不到 {kind} 会话：{src}", f"no {kind} session: {src}"))
    meta = dict(listing.get("meta") or {}, **(meta or {}))
    meta.setdefault("id", listing.get("id"))
    path = Path(listing["path"])
    s = _PARSERS[kind](path, meta)
    try:
        mtime = path.stat().st_mtime
    except OSError:
        mtime = listing.get("mtime") or 0
    return {"kind": kind, "id": s["id"], "path": str(path), "mtime": mtime, "title": s["title"], "cwd": s["cwd"],
            "branch": s["branch"] or "", "start": s["start"] or "", "end": s["end"] or "",
            "automated": bool(s["automated"]), "resume": s["resume"], "meta": meta, "turns": s["turns"],
            "started": bool(s.get("started", True))}
