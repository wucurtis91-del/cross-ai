"""交接卡（handoff card）：从 xai_transcripts 的 session 里按规则摘出「这段对话要干什么、做到哪了」，
给另一家接手时看。只按规则摘取，不调模型，不联网。

    build_card(session, transcript=None) -> card      transcript：完整记录的路径（默认 session["path"]）
    render_card(card, lang=None, limit=1500) -> str   Markdown，不超过 limit 个字符；lang 为 zh / en，默认跟界面语言

card = {kind, id, title, cwd, branch, updated, goal, latest_ask, status, files, files_more, commands, todos,
        transcript, resume, automated}
    goal：第一句像样的用户发言（≤200 字）；latest_ask：最后一句用户发言（和 goal 是同一句时为空）；
    status：助手最后一段文字（≤600 字）；files：改过的文件（去重，在 cwd 里的写相对路径，最多 15 个，
    files_more 是没列出来的个数）；commands：最后 5 条命令；todos：最后一份待办清单里没做完的
    [{text, status}]；updated：最后活动时间（UTC）。卡片是纯 JSON，可以存盘再渲染。
"""
import os
import re
from datetime import datetime, timezone

import xai_common as xc
import xai_transcripts as xt

CARD_LIMIT = 1500
# cross-ai transfer 合成会话时，最后一条助手消息里交接卡前面的那句说明；之后给这段会话生成卡片时，从这句起的内容不算「进展」
CARD_NOTE = ("（交接摘要：cross-ai 按 {kind} 的原记录自动整理，不是原话。）",
             "(Handoff summary, compiled by cross-ai from the {kind} transcript; not a verbatim message.)")
CARD_NOTE_RE = re.compile(r"\s*(?:（交接摘要：cross-ai |\(Handoff summary, compiled by cross-ai )[\s\S]*$")
# transfer 把工具调用压成的一行摘要（「[工具] …」），以及它的转交说明最后一句的结尾（xai_transfer.transfer_note）
TOOL_LABEL = ("[工具]", "[tool]")
TOOL_LINE_RE = re.compile(r"^\[(?:工具|tool)\] .*(?:\n|$)", re.M)
CODEX_IMPORT_MARKER = "<EXTERNAL SESSION IMPORTED>"  # Codex 导入别家对话后写的一条助手消息
NOTE_END_RE = re.compile(r"(?:用户会接着往下聊。|段对话。|continue from here\.|were left out\.)$")
GOAL_MAX, ASK_MAX, STATUS_MAX, TITLE_MAX = 200, 300, 600, 80
FILES_MAX, COMMANDS_MAX, COMMAND_LEN, TODOS_MAX, TODO_LEN, PATH_SHOW = 15, 5, 200, 10, 120, 90
# 第一句是这些（寒暄、催促）时，目标往后找
TRIVIAL = {"hi", "hello", "hey", "yo", "ok", "okay", "yes", "no", "continue", "go", "go on", "thanks", "thank you",
           "你好", "您好", "在吗", "在不在", "继续", "继续吧", "好", "好的", "嗯", "是", "对", "谢谢", "开始", "开始吧"}

# 渲染时放不下就一级一级缩：进展、目标、要求的字数，文件 / 命令 / 待办的条数，每条命令的字数
_LEVELS = (
    {"status": 600, "goal": 200, "ask": 300, "files": 15, "cmds": 5, "cmd": 200, "todos": 10},
    {"status": 400, "goal": 200, "ask": 200, "files": 10, "cmds": 3, "cmd": 120, "todos": 6},
    {"status": 250, "goal": 150, "ask": 150, "files": 6, "cmds": 2, "cmd": 80, "todos": 4},
    {"status": 150, "goal": 100, "ask": 100, "files": 3, "cmds": 1, "cmd": 60, "todos": 2},
    {"status": 80, "goal": 80, "ask": 60, "files": 0, "cmds": 0, "cmd": 0, "todos": 0},
)

_LABELS = {
    "head": ("交接卡", "Handoff card"),
    "updated": ("最后活动", "Last active"),
    "cwd": ("工作区", "Workspace"),
    "branch": ("分支", "branch"),
    "goal": ("目标", "Goal"),
    "ask": ("最近的要求", "Latest ask"),
    "status": ("进展", "Where it stands"),
    "files": ("改过的文件", "Files touched"),
    "more": ("另有 {n} 个", "{n} more"),
    "cmds": ("最近跑的命令", "Recent commands"),
    "todos": ("没做完的待办", "Open todos"),
    "in_progress": ("进行中", "in progress"),
    "pending": ("待办", "todo"),
    "transcript": ("完整记录", "Full transcript"),
    "resume": ("接着聊", "Resume"),
}


def _squash(s):
    return re.sub(r"\s+", " ", str(s or "")).strip()


def _cut(s, n):
    s = _squash(s)
    if n <= 0:
        return ""
    return s if len(s) <= n else s[: n - 1].rstrip() + "…"


def _tilde(p):
    """家目录换成 ~（卡片短一点，也不把用户名带出去）。"""
    p, h = str(p or ""), str(xc.home())
    return "~" + p[len(h):] if h not in ("", "/") and (p == h or p.startswith(h + "/")) else p


def _short_path(p, n=PATH_SHOW):
    """太长的路径只留开头和结尾。"""
    p = str(p)
    return p if len(p) <= n else p[: n // 3] + "…" + p[-(n - n // 3 - 1):]


def strip_transfer_note(text):
    """去掉 cross-ai transfer 加在第一句前面的「[cross-ai] 从 X 转来的对话（…）」说明。
    transfer 写的说明自成一段（后面空一行，或者整条消息就是它）：整段去掉；别的写法只去掉括号以前的部分。"""
    text = (text or "").strip()
    if not xt.TRANSFER_NOTE_RE.match(text):
        return text
    first, _, rest = text.partition("\n")
    if rest.startswith("\n") or (not rest and NOTE_END_RE.search(first)):
        return rest.strip()
    ends = [i for i in (first.find("）"), first.find(")")) if i >= 0]
    after = first[min(ends) + 1:] if ends else ""
    return (after + "\n" + rest).strip()


def card_note(kind):
    return xc.T(*CARD_NOTE).format(kind=kind)


def strip_card_note(text):
    """去掉 transfer 附在最后一条助手消息里的交接卡（从那句说明起）。"""
    return CARD_NOTE_RE.sub("", text or "").strip()


def reply_text(text):
    """助手说的话本身：去掉 transfer 合成的工具摘要行和附上的交接卡；Codex 导入对话时自己加的占位回复不算。"""
    text = strip_card_note(TOOL_LINE_RE.sub("", text or ""))
    return "" if text == CODEX_IMPORT_MARKER else text


def _user_texts(turns):
    """真正由用户说的话（去掉系统塞进来的、自动化心跳和 transfer 说明），按先后顺序。"""
    out = []
    for t in turns:
        text = (t.get("text") or "").strip()
        if t.get("role") != "user" or not text or not xt.is_real_user(text) or text.startswith(xt.HEARTBEAT):
            continue
        text = strip_transfer_note(text)
        if text:
            out.append(text)
    return out


def _is_trivial(text):
    return _squash(text).lower().strip(" .!?。！？~～") in TRIVIAL


def _home_to_tilde(text):
    h = str(xc.home())
    return str(text or "").replace(h + "/", "~/") if h not in ("", "/") else str(text or "")


def _rel(path, cwd):
    p = str(path)
    if cwd and os.path.isabs(p):
        c = str(cwd).rstrip("/")
        if c and p.startswith(c + "/"):
            return p[len(c) + 1:]
    return _tilde(p)


def _updated(session):
    end = str(session.get("end") or "")
    if len(end) >= 16 and end[4:5] == "-" and end[10:11] == "T":
        return end[:16].replace("T", " ") + " UTC"
    try:
        return datetime.fromtimestamp(float(session.get("mtime") or 0), timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    except (OverflowError, OSError, ValueError):
        return ""


def build_card(session, transcript=None):
    """session（xai_transcripts.parse_session 的结果）-> 交接卡 dict。只按规则摘取。"""
    turns = session.get("turns") or []
    cwd = session.get("cwd") or ""
    users = _user_texts(turns)
    gi = next((i for i, u in enumerate(users) if not _is_trivial(u)), 0)
    status = next((x for t in reversed(turns) if t.get("role") == "assistant"
                   for x in [reply_text(t.get("text"))] if x), "")
    files, commands, todos = {}, [], None
    for t in turns:
        for tool in t.get("tools") or []:
            for p in tool.get("paths") or []:
                r = _rel(p, cwd)
                files.pop(r, None)  # 最近改过的排到后面
                files[r] = True
            cmd = _cut(_home_to_tilde(tool.get("command")), COMMAND_LEN) if tool.get("command") else ""
            if cmd and (not commands or commands[-1] != cmd):
                commands.append(cmd)
            if tool.get("todos") is not None:
                todos = tool["todos"]
    files = list(files)
    open_todos = [{"text": _cut(x.get("text"), TODO_LEN), "status": x.get("status") or "pending"}
                  for x in todos or [] if x.get("status") != "completed"]
    return {
        "kind": session.get("kind") or "", "id": session.get("id") or "",
        "title": _cut(session.get("title"), TITLE_MAX), "cwd": cwd, "branch": "" if session.get("branch") == "HEAD" else session.get("branch") or "",
        "updated": _updated(session), "goal": _cut(users[gi], GOAL_MAX) if users else "",
        "latest_ask": _cut(users[-1], ASK_MAX) if len(users) - 1 > gi else "",
        "status": _cut(status, STATUS_MAX), "files": files[-FILES_MAX:], "files_more": max(0, len(files) - FILES_MAX),
        "commands": commands[-COMMANDS_MAX:], "todos": open_todos[:TODOS_MAX],
        "transcript": str(transcript or session.get("path") or ""), "resume": session.get("resume") or "",
        "automated": bool(session.get("automated")),
    }


def _code(s):
    return f"`` {s} ``" if "`" in s else f"`{s}`"


def _render(card, lang, lv):
    en = lang == "en"
    L = {k: v[1 if en else 0] for k, v in _LABELS.items()}
    sep, semi, colon = (", ", "; ", ": ") if en else ("、", "；", "：")
    paren = (lambda x: f" ({x})") if en else (lambda x: f"（{x}）")
    title = card.get("title") or card.get("id") or ""
    out = [f"## {L['head']} · {card.get('kind') or '?'}" + (f" · {title}" if title else "")]
    if card.get("updated"):
        out.append(f"- {L['updated']}{colon}{card['updated']}")
    if card.get("cwd"):
        out.append(f"- {L['cwd']}{colon}{_tilde(card['cwd'])}" + (f" · {L['branch']} {card['branch']}" if card.get("branch") else ""))
    for key, field in (("goal", "goal"), ("ask", "latest_ask"), ("status", "status")):
        val = _cut(card.get(field), lv[key])
        if val:
            out.append(f"- {L[key]}{colon}{val}")
    files = list(card.get("files") or [])
    if files and lv["files"]:
        shown = [_short_path(f) for f in files[-lv["files"]:]]
        more = len(files) - len(shown) + int(card.get("files_more") or 0)
        out.append(f"- {L['files']}{colon}{sep.join(shown)}" + (paren(L["more"].format(n=more)) if more else ""))
    cmds = [_cut(c, lv["cmd"]) for c in (card.get("commands") or [])][-lv["cmds"]:] if lv["cmds"] else []
    if cmds:
        out.append(f"- {L['cmds']}{colon}" + semi.join(_code(c) for c in cmds))
    todos = (card.get("todos") or [])[: lv["todos"]]
    if todos:
        out.append(f"- {L['todos']}{colon}" + semi.join(
            f"[{L['in_progress'] if t.get('status') == 'in_progress' else L['pending']}] {t.get('text')}" for t in todos))
    if card.get("transcript"):
        out.append(f"- {L['transcript']}{colon}{_tilde(card['transcript'])}")
    if card.get("resume"):
        out.append(f"- {L['resume']}{colon}{_code(card['resume'])}")
    return "\n".join(out)


def render_card(card, lang=None, limit=CARD_LIMIT):
    """交接卡 -> Markdown（一个 ## 小节）。超过 limit 个字符时依次少放内容，最后硬截断。"""
    lang = "en" if str(lang or xc.lang()).lower().startswith("en") else "zh"
    text = ""
    for lv in _LEVELS:
        text = _render(card, lang, lv)
        if len(text) <= limit:
            return text
    return text[: max(0, limit - 1)] + "…"


def card_for(kind, src, transcript=None):
    """读一段会话并生成交接卡（src：listing、记录文件路径或会话 ID）。"""
    return build_card(xt.parse_session(kind, src), transcript)


