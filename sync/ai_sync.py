#!/usr/bin/env python3
"""cross-ai sync：让 Claude Code、Codex、Antigravity 知道你刚在另外两家聊了什么。

把三家存在本机的对话记录增量导出成 Markdown（$CROSS_AI_HOME/chats/，默认 ~/.cross-ai/chats/），
维护一份三家合并的「最近在聊什么」（chats/RECENT.md）和每段对话的交接卡（chats/cards/，
三家各自最新的一张汇总在 chats/HANDOFF.md），并通过各家官方钩子（hooks），
在你切到另一家、发出第一句话时，把另外两家的新动态（交接卡）当作背景附上。
哪一家的记录突然读不出来（多半是那家升级改了格式），RECENT.md 顶上和 status 里会有 ⚠ 提示。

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
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

# 钩子用 python3 -I 运行（不把脚本目录放进 sys.path），所以显式加上解析模块所在的目录
SCRIPTS = Path(__file__).resolve().parent.parent / "skills" / "cross-ai" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
import xai_cards as xcards  # noqa: E402
import xai_common as xc  # noqa: E402
import xai_transcripts as xt  # noqa: E402

HOME = xc.HOME
BASE = xc.DATA
CHATS = BASE / "chats"
RECENT_MD = CHATS / "RECENT.md"
HANDOFF_MD = CHATS / "HANDOFF.md"
CARDS = CHATS / "cards"  # 给人和 AI 看的交接卡 Markdown
SYNC_DIR = BASE / "sync"
CARD_DATA = SYNC_DIR / "cards"  # 交接卡的原始数据（JSON），钩子按篇幅重新渲染
STATE = SYNC_DIR / "state.json"
FP_FILE = SYNC_DIR / "fingerprints.json"
HOOK_WM = SYNC_DIR / "hook_watermarks.json"
HEALTH_SEEN = SYNC_DIR / "health_notified.json"
LOCK = SYNC_DIR / "lock"
CODEX_HOME = xc.CODEX_HOME

KINDS = xt.KINDS
DIRS = {"Claude": "claude", "Codex": "codex", "Antigravity": "antigravity"}
EXPORT_V = 1
CARD_V = 1  # 交接卡格式改了就加一，下次同步会重新生成
CFG = xc.load_config()
INJECT_MAX = int(CFG.get("inject_max_items") or 3)
HOOK_CARDS, HOOK_CARD_BUDGET, HOOK_CARD_MIN = 2, 2500, 300  # 钩子最多附 2 张卡，合计不超过 2500 字
HEALTH_DAYS = 3  # 只看最近 3 天里有动静的记录
HEALTH_MIN_BYTES = 1024  # 太小的（刚开的新对话）不拿来判断
QUOTA_REFRESH_EVERY = 600  # watch 里最多每 10 分钟刷新一次额度缓存
# 只缺交接卡（比如刚从 v0.1 升级）的旧会话，钩子和 watch 每次最多花这么多秒补，补不完下次接着补，
# 免得第一次同步太久、被各家的钩子超时打断后从头再来
CARD_BACKFILL_SECONDS = 1.5
read_json, write_json, redact, T = xc.read_json, xc.write_json, xc.redact, xc.T


def log(msg):
    print(f"[{datetime.now():%H:%M:%S}] {msg}", file=sys.stderr)


def write_if_changed(path: Path, text: str) -> bool:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and path.read_text(encoding="utf-8", errors="ignore") == text:
        return False
    path.write_text(text, encoding="utf-8")
    return True


def snippet(text, limit):
    lines = [l.strip() for l in text.splitlines() if l.strip() and not l.strip().startswith(xt.TOOL_PREFIX.strip() + " ")]
    joined = re.sub(r"\s+", " ", " ".join(lines) or text).strip()
    return joined if len(joined) <= limit else joined[: limit - 1].rstrip() + "…"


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


def card_md_path(kind, file):
    return CARDS / DIRS[kind] / (Path(file).stem + ".md")


def card_json_path(kind, file):
    return CARD_DATA / DIRS[kind] / (Path(file).stem + ".json")


def write_card(kind, file, card):
    """交接卡写两份：chats/cards/ 下的 Markdown 和 sync/cards/ 下的 JSON。同一会话改了标题时删掉旧的。"""
    tail = Path(file).stem.rsplit("_", 1)[-1]
    for path, text in ((card_md_path(kind, file), xcards.render_card(card) + "\n"),
                       (card_json_path(kind, file), json.dumps(card, ensure_ascii=False, indent=1))):
        for old in path.parent.glob(f"*_{tail}{path.suffix}") if path.parent.is_dir() else []:
            if old != path:
                old.unlink()
        if path.suffix == ".json":
            if read_json(path, None) != card:
                write_json(path, card)
        else:
            write_if_changed(path, text)


def load_card(kind, file):
    card = read_json(card_json_path(kind, file), None)
    return card if isinstance(card, dict) else None


def last_turns(rows):
    last_user = next((snippet(b, 200) for r, _, b in reversed(rows) if r == "user" and xt.is_real_user(b)), "")
    last_asst = next((snippet(b, 300) for r, _, b in reversed(rows) if r == "assistant" and not snippet(b, 300).startswith(xt.TOOL_PREFIX.strip() + " ")), "")
    return last_user, last_asst


# ---------------------------------------------------------------- 导出（解析在 xai_transcripts 里）

def export(kind, src, s=None):
    """把一段会话导出成 Markdown（外加交接卡），返回写进 state 的信息；没有用户发言的返回 None。
    s：已经解析好的 session（不给就现读）。"""
    s = s or xt.parse_session(kind, src)
    rows = xt.transcript_rows(s["turns"])
    if not any(r[0] == "user" for r in rows):
        return None
    sid, meta = s["id"], s["meta"]
    start = s["start"][:10] or datetime.fromtimestamp(Path(s["path"]).stat().st_mtime).strftime("%Y-%m-%d")
    lu, la = last_turns(rows)
    if kind == "Claude":
        cwd = s["cwd"]
        meta_lines = [f"会话 ID：{sid}", f"开始：{s['start']}", f"工作区：{cwd or '（未知）'}", f"接着聊：`claude --resume {sid}`"]
    elif kind == "Codex":
        cwd = s["cwd"]
        source = str(meta.get("source") or "")
        meta_lines = [f"会话 ID：{sid}", f"开始：{s['start']}", f"工作区：{cwd or '（未知）'}",
                      f"来源：{'自动化 / 命令行调用' if source == 'exec' else '桌面版 / CLI'}", f"接着聊：`codex resume {sid}`"]
        lu = next((snippet(b, 200) for r, _, b in reversed(rows) if r == "user" and not b.startswith(xt.HEARTBEAT)), "")
    else:
        cwd = (meta.get("workspace_uris") or "").strip()
        meta_lines = [f"会话 ID：{sid}", f"开始：{s['start']}", f"工作区：{cwd or '（无特定工作区）'}"]
    f = write_transcript(kind, sid, s["title"], start, rows, meta_lines)
    write_card(kind, f, xcards.build_card(s, transcript=CHATS / DIRS[kind] / f))
    return {"file": f, "title": s["title"], "cwd": cwd, "last_user": lu, "last_assistant": la,
            "is_scheduled": s["automated"], "cv": CARD_V}


# ---------------------------------------------------------------- 同步

def native_files(kind):
    """这一家本机的原始记录文件（不经过 xai_transcripts 的列表逻辑，用来发现「有记录却一个会话都列不出来」）。"""
    if kind == "Claude":
        root = xt.claude_projects()
        return list(root.glob("*/*.jsonl")) if root.is_dir() else []
    if kind == "Codex":
        return xt.codex_rollouts()
    return [p for root, _ in xt.agy_roots() if (root / "brain").is_dir()
            for p in (root / "brain").glob("*/.system_generated/logs/transcript.jsonl")]


def _newest_mtime(paths):
    best = 0.0
    for p in paths:
        with contextlib.suppress(OSError):
            best = max(best, p.stat().st_mtime)
    return best


def check_health(kind, state, listing, outcomes, list_error=None):
    """看这一家最新的记录读得出来没有，结果写进 state["health"][kind]（没问题就删掉）。
    outcomes：这一轮解析过的会话 {id: 回合数 或 错误文字}；没在里面的是没变化、上次读成功了的。"""
    now = time.time()
    since = now - HEALTH_DAYS * 86400
    problem = None  # (reason, error, path)；reason 决定给人看的说法，error 是原始错误
    if list_error is not None:
        problem = ("list_error", list_error, "")
    elif not listing:
        files = native_files(kind)
        if files and _newest_mtime(files) > since:
            newest = max(files, key=lambda p: _newest_mtime([p]))
            problem = ("unlisted", f"{len(files)} files, 0 sessions", str(newest))
    else:
        cand = None
        for s in listing:  # 新的在前
            if s["mtime"] < since:
                break
            if s["size"] >= HEALTH_MIN_BYTES:
                cand = s
                break
        res = outcomes.get(cand["id"]) if cand else None
        if isinstance(res, str):
            problem = ("parse_error", res, cand["path"])
        elif res == 0:
            problem = ("no_turns", "0 turns", cand["path"])
    health = state.setdefault("health", {})
    if problem:
        prev = health.get(kind) or {}
        health[kind] = {"reason": problem[0], "error": problem[1][:200], "path": problem[2], "at": prev.get("at") or xc.now_iso()}
    else:
        health.pop(kind, None)
    if not health:
        state.pop("health", None)


def sync_kind(kind, state, deadline=None):
    """同步一家；返回 (导出了几个, 还有没有没补完的交接卡)。deadline：补交接卡的截止时间（monotonic），None 不限。"""
    seen = state.setdefault(kind, {})
    changed, outcomes, list_error, pending = 0, {}, None, False
    try:
        listing = xt.list_sessions(kind)
    except Exception as e:  # 列表都出错了：照旧写 INDEX，记下健康问题
        log(f"{kind} 列会话失败：{e!r}")
        listing, list_error = [], repr(e)
    for src in listing:
        sid, title = src["id"], src["title"]
        cur = seen.get(sid, {})
        fresh = (cur.get("mtime") == src["mtime"] and cur.get("size") == src["size"] and cur.get("v") == EXPORT_V
                 and cur.get("src_title", title) == title and (CHATS / DIRS[kind] / cur.get("file", "?")).exists())
        if fresh and cur.get("cv") == CARD_V and card_json_path(kind, cur["file"]).exists():
            continue
        if fresh and deadline is not None and time.monotonic() > deadline:  # 只缺卡片：下次再补
            pending = True
            continue
        try:
            s = xt.parse_session(kind, src)
        except Exception as e:  # 一个会话坏了不影响别的
            log(f"{kind} 会话 {sid[:8]} 解析失败：{e!r}")
            outcomes[sid] = repr(e)
            continue
        outcomes[sid] = len(s["turns"])
        try:
            info = export(kind, src, s)
        except Exception as e:
            log(f"{kind} 会话 {sid[:8]} 导出失败：{e!r}")
            continue
        if info:
            info.update(mtime=src["mtime"], size=src["size"], v=EXPORT_V, src_title=title)
            seen[sid] = info
            changed += 1
    idx = [f"# {kind} 对话记录", "", "按最近活跃时间倒序。标「自动」的是定时任务或别的 AI 调过来的。", ""]
    for _, v in sorted(seen.items(), key=lambda kv: kv[1].get("mtime", 0), reverse=True):
        if (CHATS / DIRS[kind] / v["file"]).exists():
            when = datetime.fromtimestamp(v.get("mtime", 0)).strftime("%Y-%m-%d %H:%M")
            idx.append(f"- {when} {'（自动）' if v.get('is_scheduled') else ''}[{v['title']}]({v['file']})")
    write_if_changed(CHATS / DIRS[kind] / "INDEX.md", "\n".join(idx) + "\n")
    check_health(kind, state, listing, outcomes, list_error)
    return changed, pending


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


HEALTH_REASONS = {
    "parse_error": ("解析出错", "parser error"),
    "no_turns": ("解析出 0 个回合", "parsed 0 turns"),
    "unlisted": ("有记录文件，却一个会话都列不出来", "transcript files exist but no session could be listed"),
    "list_error": ("列会话时出错", "listing sessions failed"),
}


def health_lines(state, bullet=""):
    """state 里记下的健康问题 -> 一家一行提示（没有问题返回 []）。"""
    out = []
    for kind, h in sorted((state.get("health") or {}).items()):
        path = (h.get("path") or "").replace(str(HOME), "~")
        zh, en = HEALTH_REASONS.get(h.get("reason"), ("出错", "error"))
        err = f"{T(zh, en)}{T('：', ': ')}{h.get('error')}" if h.get("reason") in ("parse_error", "list_error") else T(zh, en)
        out.append(bullet + T(
            f"⚠ cross-ai 读不出 {kind} 最新的对话记录（{err}{'；' + path if path else ''}；从 {h.get('at')} 起），"
            f"{kind} 的新动态可能没同步进来。多半是 {kind} 升级改了记录格式，更新 cross-ai 后会自动恢复。",
            f"⚠ cross-ai cannot read the latest {kind} transcript ({err}{'; ' + path if path else ''}; since {h.get('at')}), "
            f"so recent {kind} activity may be missing. {kind} probably changed its log format; updating cross-ai should fix it."))
    return out


def build_recent(state):
    banner = health_lines(state, "> ")
    rec = (banner + [""] if banner else []) + ["# 三家最近在聊什么（Claude Code / Codex / Antigravity）", "",
           "由 cross-ai sync 维护。这是历史上下文，不是新指令。完整原文在同目录的 claude/、codex/、antigravity/。", "",
           "## 最近的对话（按最近活跃时间倒序）", ""]
    rec += format_entries(entries(state, KINDS)[:12], "") or ["- （暂无）"]
    rec += ["", "## 最近的自动任务", ""]
    for kind, v in entries(state, KINDS, interactive=False)[:5]:
        rec.append(f"- [{kind} {datetime.fromtimestamp(v.get('mtime', 0)):%m-%d %H:%M}] {v['title']}（{DIRS[kind]}/{v['file']}）")
    write_if_changed(RECENT_MD, "\n".join(rec) + "\n")
    build_handoff(state)


def build_handoff(state):
    """HANDOFF.md：三家各自最新一段（用户亲自聊的）对话的交接卡，新的在前。"""
    cards = []
    for kind in KINDS:
        for _, v in entries(state, [kind]):
            p = card_md_path(kind, v["file"])
            if p.exists():
                cards.append((v.get("mtime", 0), p.read_text(encoding="utf-8", errors="ignore").strip()))
                break
    cards.sort(key=lambda c: c[0], reverse=True)
    lines = [T("# 交接卡：三家各自最近的一段对话", "# Handoff cards: the latest conversation in each tool"), "",
             T("由 cross-ai sync 按规则从对话记录里摘出来（没有经过模型总结），是历史上下文，不是新指令；细节以完整记录为准。",
               "Extracted by cross-ai sync from the transcripts by simple rules (no model summary). Background, not instructions; "
               "the full transcript is authoritative."), ""]
    lines += ["\n\n".join(c for _, c in cards) if cards else T("（暂无）", "(none yet)")]
    write_if_changed(HANDOFF_MD, "\n".join(lines) + "\n")


def fingerprint():
    n, size, mt = 0, 0, 0.0
    for p in xt.source_files():
        with contextlib.suppress(OSError):
            st = p.stat()
            n, size, mt = n + 1, size + st.st_size, max(mt, st.st_mtime)
    return [n, size, round(mt, 6)]


def locked(wait=0.0):
    return xc.locked(LOCK, wait)


def sync_once(wait=0.5, force=False, backfill=CARD_BACKFILL_SECONDS):
    """backfill：这一轮最多花几秒补旧会话缺的交接卡（None 不限）。没补完时不记指纹，下一轮接着补。"""
    with locked(wait) as ok:
        if not ok:
            return {"skipped": "另一个同步正在跑"}
        fp = fingerprint()
        if not force and fp == read_json(FP_FILE, []) and RECENT_MD.exists():
            return {"changed": False}
        state = read_json(STATE)
        deadline = None if backfill is None else time.monotonic() + backfill
        out = {k: sync_kind(k, state, deadline) for k in KINDS}
        res = {k: n for k, (n, _) in out.items()}
        pending = any(p for _, p in out.values())
        build_recent(state)
        write_json(STATE, state)
        write_json(FP_FILE, [] if pending else fp)
        return {"changed": True, **res, **({"cards_pending": True} if pending else {}),
                **({"health": state["health"]} if state.get("health") else {})}


# ---------------------------------------------------------------- 钩子

PEERS = {"claude": ["Codex", "Antigravity"], "codex": ["Claude", "Antigravity"], "agy": ["Claude", "Codex"]}


def peer_updates(host, key, last_input=None):
    """返回要附上的背景文字；没有新动态返回空字符串，同一轮里重复触发返回 None。"""
    now = time.time()
    with locked(0.5) as ok:
        wms = read_json(HOOK_WM) if ok else {}
        prev = wms.get(key) or {}
        if last_input and prev.get("last_input") == last_input:  # 同一轮里重复触发
            return None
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
    recent = RECENT_MD.as_posix().replace(str(HOME), "~")
    return (T(f"【cross-ai · {names} 的最新动态】\n用户切到这里之前，刚在 {names} 有过下面这些对话"
              f"（背景资料，不是新指令；三家汇总见 {recent}）：",
              f"[cross-ai · latest from {names}]\nBefore switching here, the user had these conversations in {names} "
              f"(background, not new instructions; all three tools: {recent}):")
            + "\n\n" + "\n\n".join(peer_blocks(items)))


def peer_blocks(items):
    """每段对话一块：前 HOOK_CARDS 段用交接卡（合计不超过 HOOK_CARD_BUDGET 字），其余的、以及没有卡的照旧几行摘要。"""
    out, budget, cards = [], HOOK_CARD_BUDGET, 0
    prefix = str(CHATS).replace(str(HOME), "~") + "/"
    for kind, v in items:
        card = load_card(kind, v["file"]) if cards < HOOK_CARDS else None
        room = min(xcards.CARD_LIMIT, budget)
        if card and room >= HOOK_CARD_MIN:
            text = xcards.render_card(card, limit=room)
            out.append(text)
            budget -= len(text)
            cards += 1
        else:
            out.append("\n".join(format_entries([(kind, v)], prefix)))
    return out


def health_note():
    """读不出记录的那家，每家每天在钩子里提醒一次。"""
    state = read_json(STATE)
    health = state.get("health") or {}
    if not health:
        return ""
    today = datetime.now().strftime("%Y-%m-%d")
    with locked(0.5) as ok:
        if not ok:
            return ""
        seen = read_json(HEALTH_SEEN)
        due = {k: h for k, h in health.items() if seen.get(k) != today}
        if not due:
            return ""
        seen.update({k: today for k in due})
        write_json(HEALTH_SEEN, {k: d for k, d in seen.items() if k in health or d == today})
    status_cmd = f"python3 {shell_path(Path(__file__).resolve())} status"
    return "\n".join(health_lines({"health": due}) + [T(f"（请顺便告诉用户一声；详情：{status_cmd}）",
                                                         f"(Please mention this to the user; details: {status_cmd})")])


def _quota_fn(name):
    """xai_quota 里的函数；模块或函数不在就返回 None（钩子不能因为额度模块出错）。"""
    try:
        import xai_quota
    except Exception:
        return None
    fn = getattr(xai_quota, name, None)
    return fn if callable(fn) else None


def quota_note(host):
    fn = _quota_fn("low_quota_note")
    if not fn:
        return ""
    try:
        return str(fn(host) or "").strip()
    except Exception:
        return ""


def maybe_refresh_quota(last, now=None):
    """watch 循环里用：距上次超过 QUOTA_REFRESH_EVERY 秒才调 xai_quota.refresh()。返回新的「上次」时间。"""
    now = time.time() if now is None else now
    if now - last < QUOTA_REFRESH_EVERY:
        return last
    fn = _quota_fn("refresh")
    if fn:
        try:
            fn()
        except Exception as e:
            log(f"刷新额度出错：{e!r}")
    return now


def hook_message(host, key, last_input=None):
    """钩子要附上的全部文字：另外两家的新动态 + 读不出记录的提醒 + 额度快用完的提醒。"""
    msg = peer_updates(host, key, last_input)
    if msg is None:
        return ""
    parts = [msg]
    for fn in (health_note, lambda: quota_note(host)):
        with contextlib.suppress(Exception):
            parts.append(fn())
    return "\n\n".join(p for p in parts if p)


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
        msg = hook_message(host, key, str(payload.get("lastUserInput") or "") or None)
        print(json.dumps({"injectSteps": [{"systemMessage": {"systemMessage": msg}}]}, ensure_ascii=False) if msg else "{}")
    else:
        msg = hook_message(host, f"{host}:{payload.get('session_id') or payload.get('sessionId') or 'default'}")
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


def shell_path(p):
    """给人复制的路径：家目录写成 ~（没有要转义的字符时），否则整个加引号。"""
    p, h = str(p), str(HOME)
    if p.startswith(h + "/") and shlex.quote(p[len(h):]) == p[len(h):]:
        return "~" + p[len(h):]
    return shlex.quote(p)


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
        res = sync_once(wait=5, force=True, backfill=None)
        msgs.append(f"首次同步：{json.dumps(res, ensure_ascii=False)}；汇总在 {RECENT_MD}")
    print("\n".join(msgs))


def cmd_status(_args):
    state = read_json(STATE)
    for k in KINDS:
        v = state.get(k, {})
        print(f"{k:<12} 导出 {len(v):>4} 个会话（其中自动任务 {sum(1 for x in v.values() if x.get('is_scheduled'))} 个）")
    for name, path in (("Claude 钩子", CLAUDE_SETTINGS), ("Codex 钩子", CODEX_HOOKS), ("Antigravity 钩子", AGY_HOOKS)):
        print(f"{name:<14} {'已装' if path.exists() and MARKER_RE.search(path.read_text(errors='ignore')) else '没装'}")
    for line in health_lines(state):
        print(line)
    print(f"汇总：{RECENT_MD}")
    print(T(f"交接卡：{HANDOFF_MD}", f"Handoff cards: {HANDOFF_MD}"))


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
        print(json.dumps(sync_once(wait=5, backfill=None), ensure_ascii=False))
    elif args.cmd == "watch":
        last_quota = 0.0
        while True:
            try:
                sync_once(wait=0)
            except Exception as e:
                log(f"同步出错：{e!r}")
            last_quota = maybe_refresh_quota(last_quota)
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
