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
import xai_common as xc  # noqa: E402
import xai_transcripts as xt  # noqa: E402

HOME = xc.HOME
BASE = xc.DATA
CHATS = BASE / "chats"
RECENT_MD = CHATS / "RECENT.md"
SYNC_DIR = BASE / "sync"
STATE = SYNC_DIR / "state.json"
FP_FILE = SYNC_DIR / "fingerprints.json"
HOOK_WM = SYNC_DIR / "hook_watermarks.json"
LOCK = SYNC_DIR / "lock"
CODEX_HOME = xc.CODEX_HOME

KINDS = xt.KINDS
DIRS = {"Claude": "claude", "Codex": "codex", "Antigravity": "antigravity"}
EXPORT_V = 1
CFG = xc.load_config()
INJECT_MAX = int(CFG.get("inject_max_items") or 3)
read_json, write_json, redact = xc.read_json, xc.write_json, xc.redact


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


def last_turns(rows):
    last_user = next((snippet(b, 200) for r, _, b in reversed(rows) if r == "user" and xt.is_real_user(b)), "")
    last_asst = next((snippet(b, 300) for r, _, b in reversed(rows) if r == "assistant" and not snippet(b, 300).startswith(xt.TOOL_PREFIX.strip() + " ")), "")
    return last_user, last_asst


# ---------------------------------------------------------------- 导出（解析在 xai_transcripts 里）

def export(kind, src):
    """把一段会话导出成 Markdown，返回写进 state 的信息；没有用户发言的返回 None。"""
    s = xt.parse_session(kind, src)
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
    return {"file": f, "title": s["title"], "cwd": cwd, "last_user": lu, "last_assistant": la,
            "is_scheduled": s["automated"]}


# ---------------------------------------------------------------- 同步

def sync_kind(kind, state):
    seen = state.setdefault(kind, {})
    changed = 0
    for src in xt.list_sessions(kind):
        sid, title = src["id"], src["title"]
        cur = seen.get(sid, {})
        if (cur.get("mtime") == src["mtime"] and cur.get("size") == src["size"] and cur.get("v") == EXPORT_V
                and cur.get("src_title", title) == title and (CHATS / DIRS[kind] / cur.get("file", "?")).exists()):
            continue
        try:
            info = export(kind, src)
        except Exception as e:  # 一个会话坏了不影响别的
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
    n, size, mt = 0, 0, 0.0
    for p in xt.source_files():
        with contextlib.suppress(OSError):
            st = p.stat()
            n, size, mt = n + 1, size + st.st_size, max(mt, st.st_mtime)
    return [n, size, round(mt, 6)]


def locked(wait=0.0):
    return xc.locked(LOCK, wait)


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
