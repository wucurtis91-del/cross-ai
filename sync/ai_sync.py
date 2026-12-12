#!/usr/bin/env python3
"""cross-ai sync：让 Claude Code、Codex、Antigravity 知道你刚在另外两家聊了什么。

把三家存在本机的对话记录增量导出成 Markdown（$CROSS_AI_HOME/chats/，默认 ~/.cross-ai/chats/；导出的 Markdown、
INDEX.md 和 RECENT.md 固定用中文写，格式由 tests/golden 钉住；状态、安装提示、钩子附上的文字和摘要文件跟界面语言），
维护一份三家合并的「最近在聊什么」（chats/RECENT.md）和每段对话的交接卡（chats/cards/，
三家各自最新的一张汇总在 chats/HANDOFF.md），并通过各家官方钩子（hooks），
在你切到另一家、发出第一句话时，把另外两家的新动态（交接卡、新增的记忆）当作背景附上。
哪一家的记录突然读不出来（多半是那家升级改了格式），RECENT.md 顶上和 status 里会有 ⚠ 提示。
可选的摘要文件（配置 digest）放进 Claude Code / Antigravity 每次都会读的规则目录，不靠钩子也能看到另外两家的近况。

    ai_sync.py once                         增量同步一次
    ai_sync.py watch                        常驻，每 3 秒同步一次（可选；钩子本身也会同步）
    ai_sync.py hook claude|codex|agy EVENT  给各家钩子调用（EVENT：prompt / pre / stop）
    ai_sync.py install [--daemon] [--digest] [--home PATH] [--python PATH]
                                            注册三家的钩子（先备份原文件）；--daemon 另装常驻任务
                                            （macOS LaunchAgent；Linux 写 systemd 用户单元，启用命令打印出来由你运行）；
                                            --digest 打开摘要文件；--home 数据目录（写进钩子命令和常驻任务）；
                                            --python 钩子和常驻任务用哪个 Python
    ai_sync.py uninstall [--home PATH]      去掉 install 加的东西（包括它写的摘要文件）
    ai_sync.py memory [--dry-run]           同步可选的单向记忆镜像，或先预演
    ai_sync.py status                       看各家导出了多少、钩子装了没、记忆镜像状态

给包装脚本用的库函数（import ai_sync）：hook_context(host, event, payload) 返回钩子要附上的文字（不打印）。

配置（$CROSS_AI_HOME/config.json）里和同步有关的键：
    memory_globs   各家记忆文件在哪：{"claude": [glob, …], "codex": […], "agy": […]}，支持 ~、$VAR、**，
                   以 ! 开头的是排除（不带 / 的只比文件名）。没写的那家用默认：Claude
                   ~/.claude/projects/*/memory/*.md（不含索引 MEMORY.md）；Codex $CODEX_HOME/memories/**/*.md
                   （那个目录存在时；不含 raw_memories.md）；Antigravity 没有默认。
    memory_mirror  选择复制完整记忆的来源应用，可筛选 Claude 项目并指定目标目录（默认关闭，见 docs/sync.md）。
    digest         {"claude": 路径, "agy": 路径}：每次同步写一份另外两家最近的对话和记忆的摘要（≤ 约 6 KB）。
    inject_max_items  钩子最多附几段别家的对话（默认 3，0–20；0 表示只附新增的记忆和提醒）。
    scheduled_title_prefixes  标题以这些开头的对话算自动任务（一个字符串或字符串列表）。
写错类型的值当没写（用默认值），钩子不会因为配置出错。

只读各家自己的本机记录，不联网，不碰登录信息。只用 Python 标准库（3.9+）。
"""
import argparse
import contextlib
import fnmatch
import glob
import hashlib
import json
import os
import plistlib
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
import xai_memory_mirror as xmm  # noqa: E402
import xai_transcripts as xt  # noqa: E402

HOME = xc.HOME
CODEX_HOME = xc.CODEX_HOME
SCRIPT = Path(__file__).resolve()


def set_data_home(path=None):
    """数据目录（$CROSS_AI_HOME，默认 ~/.cross-ai）下的各个路径。导入时算一次；
    install / uninstall --home 换目录时再调一次（同时设上环境变量，之后的配置、额度缓存也跟着走）。"""
    global BASE, CHATS, RECENT_MD, HANDOFF_MD, CARDS, SYNC_DIR, CARD_DATA, STATE, FP_FILE, HOOK_WM, HEALTH_SEEN, LOCK
    global HOOK_LOCK, BG_PID, CFG, INJECT_MAX
    if path:
        os.environ["CROSS_AI_HOME"] = str(path)
    BASE = xc.data_dir()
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
    LOCK = SYNC_DIR / "lock"  # 同步一轮（可能好几秒）
    HOOK_LOCK = SYNC_DIR / "hook.lock"  # 钩子读写水位（一下子），不和同步共用，同步再久也不挡钩子
    BG_PID = SYNC_DIR / "background.pid"  # 钩子交给后台的 ai_sync.py once
    CFG = xc.load_config()
    INJECT_MAX = xc.cfg_int(CFG, "inject_max_items", 3, 0, 20)  # 写错类型不出错；0 = 不附别家的对话


set_data_home()

KINDS = xt.KINDS
DIRS = {"Claude": "claude", "Codex": "codex", "Antigravity": "antigravity"}
EXPORT_V = 2  # 导出改了就加一，下次同步全部重新导出（2：标题也隐去密钥——标题常常就是第一句话）
CARD_V = 5  # 交接卡格式改了就加一，下次同步会重新生成（2：不列临时文件，命令里的家目录按引号处理；3/4：认桌面版增量更新的待办、卡住的 wrap_up 不清空；5：用到的 skill）
HOOK_CARDS, HOOK_CARD_BUDGET, HOOK_CARD_MIN = 2, 2500, 300  # 钩子最多附 2 张卡，合计不超过 2500 字
HOOK_MEMORIES = 3  # 钩子最多附几条别家新增的记忆
MEMORY_RECENT_HOURS = 48  # RECENT.md 和摘要文件里列最近多久新增的记忆
MEMORY_HEAD_BYTES = 8192  # 摘一句记忆内容时最多读文件开头这么多
MEMORY_LINE_MAX = 120
DIGEST_MAX_BYTES = 6000  # 摘要文件的上限（Antigravity 的规则加起来有 token 预算）
DIGEST_MARK = "<!-- cross-ai:digest"  # 摘要文件里的这句标记说明是 cross-ai 写的，uninstall 只删带它的
DIGEST_DEFAULTS = {"claude": "~/.claude/rules/cross-ai-recent.md", "agy": "~/.gemini/config/rules/cross-ai-recent.md"}
DIGEST_HOSTS = {"claude": ".claude", "agy": ".gemini"}  # install --digest 只给装了的那家设默认路径
HEALTH_DAYS = 3  # 只看最近 3 天里有动静的记录
HEALTH_MIN_BYTES = 1024  # 太小的（刚开的新对话）不拿来判断
QUOTA_REFRESH_EVERY = 600  # watch 里最多每 10 分钟刷新一次额度缓存
# 只缺交接卡（比如刚从 v0.1 升级）的旧会话，钩子和 watch 每次最多花这么多秒补，补不完下次接着补，
# 免得第一次同步太久、被各家的钩子超时打断后从头再来
CARD_BACKFILL_SECONDS = 1.5
# 钩子里的同步（各家钩子有超时：Claude / Codex 15 秒、Antigravity 10 秒，钩子要远远低于它）：解析一共最多花这么多秒
# （到点之前开始的那一个还会做完，所以再留出解析一个 HOOK_MAX_BYTES 的时间，约 0.3 秒），
# 比 HOOK_MAX_BYTES 大的记录和 .zst 压缩记录不在钩子里解析（150 MB 的记录要 9 秒、1.3 GB 内存）；
# 没做完的交给后台的 ai_sync.py once（已经有一个在跑就不再开），下一次触发时附上
HOOK_SYNC_SECONDS = 2.0
HOOK_MAX_BYTES = 8 * 1024 * 1024
STATE_SAVE_SECONDS = 2.0  # 同步途中每隔这么久存一次 state：进程被打断（钩子超时）时已经做的不白做
FAILED_RETRY_SECONDS = 3600  # 解析 / 导出失败的会话，文件没变时隔多久再试
AGY_TURN_GAP = 600  # Antigravity：同一句 lastUserInput 隔这么久没再出现，就当是新的一轮（用户又说了一遍同样的话）
read_json, write_json, redact, T = xc.read_json, xc.write_json, xc.redact, xc.T


def log(msg):
    line = f"[{datetime.now():%H:%M:%S}] {msg}"
    try:
        print(line, file=sys.stderr)
    except (UnicodeEncodeError, ValueError, OSError):  # stderr 不是 UTF-8（或已关）：钩子不能因为写日志出错
        with contextlib.suppress(Exception):
            print(line.encode("ascii", "backslashreplace").decode("ascii"), file=sys.stderr)


def write_if_changed(path: Path, text: str) -> bool:
    """内容变了才写；先写同目录的临时文件再改名，别的进程（各家读规则目录、钩子读 RECENT.md）不会读到半个文件。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    text = xc.fix_surrogates(text)
    if path.exists() and path.read_text(encoding="utf-8", errors="ignore") == text:
        return False
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)
    finally:
        with contextlib.suppress(OSError):
            tmp.unlink()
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
    out = out_dir / xc.fix_surrogates(f"{start}_{safe}_{tail}.md")
    out_dir.mkdir(parents=True, exist_ok=True)
    for old in out_dir.glob(f"*_{tail}.md"):
        if old != out:
            with contextlib.suppress(FileNotFoundError):  # 另一个同步刚删掉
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
                with contextlib.suppress(FileNotFoundError):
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
    return [p for root, _ in xt.agy_roots() for p in xt.agy_transcript_files(root)]


def _newest_mtime(paths):
    best = 0.0
    for p in paths:
        with contextlib.suppress(OSError):
            best = max(best, p.stat().st_mtime)
    return best


def check_health(kind, state, listing, outcomes, list_error=None, skipped=()):
    """看这一家最新的记录读得出来没有，结果写进 state["health"][kind]（没问题就删掉）。
    outcomes：这一轮看过的会话 {id: 回合数、错误文字，或 None（还没开始的空对话，不算问题）}；
    没在里面的是没变化、上次读成功了的。skipped：这一轮没顾上看的（钩子里的大文件、超时）——最新的是它的话，
    健康状态照旧，不清也不报。"""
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
        if cand and cand["id"] in skipped:
            return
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


def sync_kind(kind, state, deadline=None, budget_end=None, max_bytes=None, progress=None):
    """同步一家；返回 (导出了几个, 还有没做完的（缺卡片 / 超时）, 有留给后台的（大文件、压缩记录）)。
    deadline：补交接卡的截止时间（monotonic），None 不限；budget_end：这一轮解析的总截止时间（钩子里用），None 不限；
    max_bytes：比这大的记录和 .zst 压缩记录这一轮不解析（钩子里用）；progress：每导出一个调用一次（定期存 state）。
    解析或导出失败的、没有用户发言的会话记进 state["unexported"]，文件没变就不再反复解析（失败的隔一小时再试）。"""
    seen = state.setdefault(kind, {})
    unexported = state.setdefault("unexported", {}).setdefault(kind, {})
    changed, outcomes, list_error, pending, deferred, skipped = 0, {}, None, False, False, set()
    failures = {}  # (parse / export, 错误) -> [会话 ID 前 8 位]：同一种错误一轮只记一行
    try:
        listing = xt.list_sessions(kind)
    except Exception as e:  # 列表都出错了：照旧写 INDEX，记下健康问题
        log(T(f"{kind} 列会话失败：{e!r}", f"{kind}: listing sessions failed: {e!r}"))
        listing, list_error = [], repr(e)
    for src in listing:
        sid, title = src["id"], src["title"]
        cur = seen.get(sid, {})
        fresh = (cur.get("mtime") == src["mtime"] and cur.get("size") == src["size"] and cur.get("v") == EXPORT_V
                 and cur.get("src_title", title) == title and (CHATS / DIRS[kind] / cur.get("file", "?")).exists())
        if fresh and cur.get("cv") == CARD_V and card_json_path(kind, cur["file"]).exists():
            continue
        bad = unexported.get(sid)
        # 失败过的隔一小时再试：也包括以前导出过、只是交接卡要重做的（比如卡片格式升级后读不了的 .zst 旧记录），
        # 不然每一轮同步都会重新解析、重新报错。
        if (bad and bad.get("mtime") == src["mtime"] and bad.get("size") == src["size"]
                and bad.get("v") == EXPORT_V and (bad.get("empty") or time.time() - bad.get("at", 0) < FAILED_RETRY_SECONDS)):
            outcomes[sid] = None if bad.get("empty") else bad.get("error")  # 上次的结果照旧算进健康检查
            continue
        now = time.monotonic()
        if (fresh and deadline is not None and now > deadline) or (budget_end is not None and now > budget_end):
            pending = True  # 下次再做
            skipped.add(sid)
            continue
        if max_bytes is not None and (src["size"] > max_bytes or str(src["path"]).endswith(".zst")):
            deferred = True  # 留给后台
            skipped.add(sid)
            continue
        try:
            s = xt.parse_session(kind, src)
        except Exception as e:  # 一个会话坏了不影响别的
            failures.setdefault(("parse", repr(e)), []).append(sid[:8])
            outcomes[sid] = repr(e)
            unexported[sid] = {"mtime": src["mtime"], "size": src["size"], "v": EXPORT_V, "error": repr(e)[:300], "at": time.time()}
            continue
        if kind == "Claude" and xt.is_transient(src["path"]):  # transfer 临时放进来给 Codex 导入的（或已经删了）
            continue
        outcomes[sid] = len(s["turns"]) if s.get("started", True) else None
        try:
            info = export(kind, src, s)
        except Exception as e:
            failures.setdefault(("export", repr(e)), []).append(sid[:8])
            outcomes[sid] = repr(e)
            unexported[sid] = {"mtime": src["mtime"], "size": src["size"], "v": EXPORT_V, "error": repr(e)[:300], "at": time.time()}
            continue
        if info:
            info.update(mtime=src["mtime"], size=src["size"], v=EXPORT_V, src_title=title)
            seen[sid] = info
            unexported.pop(sid, None)
            changed += 1
            if progress:
                progress()
        else:  # 还没有用户发言（空对话、只有系统内容）：文件变了再看
            unexported[sid] = {"mtime": src["mtime"], "size": src["size"], "v": EXPORT_V, "empty": True}
    for (what, err), ids in failures.items():
        more = f" (+{len(ids) - 5})" if len(ids) > 5 else ""
        shown = ", ".join(ids[:5]) + more
        if what == "parse":
            log(T(f"{kind}：{len(ids)} 个会话解析失败（{shown}）：{err}", f"{kind}: {len(ids)} session(s) failed to parse ({shown}): {err}"))
        else:
            log(T(f"{kind}：{len(ids)} 个会话导出失败（{shown}）：{err}", f"{kind}: {len(ids)} session(s) failed to export ({shown}): {err}"))
    if listing or list_error is None:  # 会话已经不在的，不再记着
        ids = {x["id"] for x in listing}
        for sid in [k for k in unexported if k not in ids]:
            unexported.pop(sid)
    if not unexported:
        state["unexported"].pop(kind, None)
        if not state["unexported"]:
            state.pop("unexported")
    idx = [f"# {kind} 对话记录", "", "按最近活跃时间倒序。标「自动」的是定时任务或别的 AI 调过来的。", ""]
    for _, v in sorted(seen.items(), key=lambda kv: kv[1].get("mtime", 0), reverse=True):
        if (CHATS / DIRS[kind] / v["file"]).exists():
            when = datetime.fromtimestamp(v.get("mtime", 0)).strftime("%Y-%m-%d %H:%M")
            idx.append(f"- {when} {'（自动）' if v.get('is_scheduled') else ''}[{v['title']}]({v['file']})")
    write_if_changed(CHATS / DIRS[kind] / "INDEX.md", "\n".join(idx) + "\n")
    check_health(kind, state, listing, outcomes, list_error, skipped)
    return changed, pending, deferred


def entries(state, kinds, interactive=True, with_ids=False):
    """state 里这几家导出了的会话，最近活跃的在前：[(kind, 信息)]；with_ids 时 [(kind, 会话 ID, 信息)]。"""
    out = [(k, sid, v) for k in kinds for sid, v in (state.get(k) or {}).items()
           if isinstance(v, dict) and bool(v.get("is_scheduled")) != interactive and (CHATS / DIRS[k] / v.get("file", "?")).exists()]
    out.sort(key=lambda x: x[2].get("mtime", 0), reverse=True)
    return out if with_ids else [(k, v) for k, _, v in out]


ENTRY_LABELS = {"zh": ("用户最后说：", "助手最后回：", "完整记录：", "（{}）"),
                "en": ("Last from the user: ", "Last from the assistant: ", "Full transcript: ", " ({})")}


def format_entries(items, path_prefix, lang=None):
    """每段对话几行：标题和工作区、用户最后说的、助手最后回的、完整记录在哪。
    lang 不给就跟界面语言；RECENT.md 固定传 "zh"（格式由 golden 测试钉住）。"""
    en = (lang or xc.lang()) == "en"
    user, asst, full, paren = ENTRY_LABELS["en" if en else "zh"]
    mark = xc.en_marks if en else (lambda t: t)  # 导出时写进正文的标记（[已隐去] 等）是中文的
    lines = []
    for kind, v in items:
        when = datetime.fromtimestamp(v.get("mtime", 0)).strftime("%m-%d %H:%M")
        ws = xcards._tilde(v.get("cwd") or "")
        ws = ("…" + ws[-45:]) if len(ws) > 50 else ws
        lines.append(f"- [{kind} {when}] {mark(v['title'])}" + (paren.format(ws) if ws else ""))
        if v.get("last_user"):
            lines.append(f"  {user}{mark(v['last_user'])}")
        if v.get("last_assistant"):
            lines.append(f"  {asst}{mark(v['last_assistant'])}")
        lines.append(f"  {full}{path_prefix}{DIRS[kind]}/{v['file']}")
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
        path = xcards._tilde(h.get("path") or "")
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
    rec += format_entries(entries(state, KINDS)[:12], "", lang="zh") or ["- （暂无）"]
    mems = recent_memories(KINDS, time.time() - MEMORY_RECENT_HOURS * 3600, limit=12)
    if mems:  # 没有就不写这一节（和 v0.1 的 RECENT.md 一字不差）
        rec += ["", f"## 最近 {MEMORY_RECENT_HOURS} 小时新增的记忆", ""] + memory_lines(mems, with_path=True, lang="zh")
    rec += ["", "## 最近的自动任务", ""]
    for kind, v in entries(state, KINDS, interactive=False)[:5]:
        rec.append(f"- [{kind} {datetime.fromtimestamp(v.get('mtime', 0)):%m-%d %H:%M}] {v['title']}（{DIRS[kind]}/{v['file']}）")
    write_if_changed(RECENT_MD, "\n".join(rec) + "\n")
    build_handoff(state)
    build_digests(state)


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


# ---------------------------------------------------------------- 记忆（各家自己记下的长期笔记）

MEMORY_KEYS = {"claude": "Claude", "codex": "Codex", "agy": "Antigravity", "antigravity": "Antigravity"}


def _expand(pattern):
    """glob 里的 ~ 和 $VAR / ${VAR}；没设的 CODEX_HOME / CROSS_AI_HOME 按 cross-ai 的默认值算。"""
    env = dict(os.environ)
    env.setdefault("CODEX_HOME", str(xc.codex_home()))
    env.setdefault("CROSS_AI_HOME", str(xc.data_dir()))
    s = re.sub(r"\$\{(\w+)\}|\$(\w+)", lambda m: env.get(m.group(1) or m.group(2), m.group(0)), str(pattern))
    return os.path.expanduser(s)


def memory_globs():
    """{"Claude": [glob, …], "Codex": […], "Antigravity": […]}：配置 memory_globs 盖过默认值（按家）。"""
    codex_mem = xc.codex_home() / "memories"
    out = {"Claude": ["~/.claude/projects/*/memory/*.md", "!MEMORY.md"],
           # Codex 的记忆功能把整理好的记忆写在 $CODEX_HOME/memories/（raw_memories.md 是它待整理的原料，不算）
           "Codex": ["$CODEX_HOME/memories/**/*.md", "!raw_memories.md"] if codex_mem.is_dir() else [],
           "Antigravity": []}
    cfg = xc.load_config().get("memory_globs")
    for key, globs in (cfg.items() if isinstance(cfg, dict) else []):
        kind = MEMORY_KEYS.get(str(key).strip().lower())
        if kind and (isinstance(globs, (str, list)) or globs is None):  # 写错类型（数字、对象）的那家照用默认
            out[kind] = xc.cfg_strings({"g": globs}, "g")
    return out


def memory_files(kind, globs=None):
    """这一家的记忆文件（去重，不排序）。"""
    pats = (globs or memory_globs()).get(kind) or []
    excludes = [_expand(p[1:]) if "/" in p else p[1:] for p in pats if p.startswith("!")]
    seen = {}
    for pat in pats:
        if pat.startswith("!"):
            continue
        for f in glob.glob(_expand(pat), recursive=True):
            if f in seen or any(fnmatch.fnmatch(f if "/" in ex else os.path.basename(f), ex) for ex in excludes):
                continue
            if os.path.isfile(f):
                seen[f] = Path(f)
    return list(seen.values())


def memory_summary(path):
    """一句话说明这条记忆：文件开头的 YAML 头里有 description 就用它，否则用正文第一行非空的字（≤120 字，已隐去密钥）。"""
    try:
        with open(path, encoding="utf-8", errors="ignore") as fh:
            head = fh.read(MEMORY_HEAD_BYTES)
    except OSError:
        return ""
    return memory_description(head)


def memory_description(head):
    lines = head.lstrip("\ufeff").splitlines()
    if lines and lines[0].strip() == "---":
        end = next((i for i, l in enumerate(lines[1:], 1) if l.strip() == "---"), None)
        if end is not None:
            desc = next((l.split(":", 1)[1].strip().strip("\"'") for l in lines[1:end]
                         if re.match(r"^description\s*:", l)), "")
            if desc:
                return snippet(redact(desc), MEMORY_LINE_MAX)  # 先隐去再截短：截掉一半的密钥认不出来
            lines = lines[end + 1:]
    first = next((x for x in (l.strip().lstrip("#").strip() for l in lines) if x), "")
    return snippet(redact(first), MEMORY_LINE_MAX)


def configured_mirror():
    cfg = xc.load_config().get("memory_mirror")
    if not isinstance(cfg, dict):
        return None
    apps = sorted({MEMORY_KEYS[k.lower().strip()] for k in xc.cfg_strings(cfg, "sources")
                   if k.lower().strip() in MEMORY_KEYS})
    if not apps:
        return None
    dest = cfg.get("destination", "memory-mirror")
    if not isinstance(dest, str) or not dest.strip():
        raise ValueError(T("memory_mirror.destination 需要目录名", "memory_mirror.destination must name a directory"))
    filters = []
    for key in ("claude_include", "claude_exclude"):
        values = xc.cfg_strings(cfg, key)
        raw = cfg.get(key, [])
        if not isinstance(raw, (str, list)) or len(values) != (len(raw) if isinstance(raw, list) else 1):
            raise ValueError(T(f"{key} 需要项目名称匹配模式", f"{key} must contain project name patterns"))
        filters.append(values)
    return xmm.MemoryMirror((BASE / _expand(dest)).resolve(), BASE, apps, *filters)


def mirror_sync(mirror, **options):
    globs = memory_globs()
    return mirror.run({app: memory_files(app, globs) for app in mirror.apps}, memory_description, **options)


def cmd_memory(dry_run):
    try:
        mirror = configured_mirror()
        if mirror is None:
            print(T("记忆镜像已关闭", "Memory mirror disabled"))
            return
        # A preview must not even create the engine lock file.
        lock = contextlib.nullcontext(True) if dry_run else locked(5)
        with lock as ok:
            if not ok:
                raise ValueError(T("另一个同步正在跑", "Another sync is running"))
            report = mirror_sync(mirror, dry_run=dry_run)["memory_mirror"]
        print(T("记忆镜像预演", "Memory mirror dry run") if dry_run else T("记忆镜像", "Memory mirror"),
              xc.scrub(str(mirror.root))[0], sep=" — ")
        print("\n".join(report) or T("副本没有变化", "No copy changes"))
    except (OSError, ValueError) as exc:
        raise SystemExit(xc.scrub(str(exc))[0])


def recent_memories(kinds, since, limit=None):
    """这几家在 since（时间戳）之后新增 / 改过的记忆，新的在前：[{kind, path, mtime, summary}]。"""
    globs, found = memory_globs(), []
    for kind in kinds:
        for p in memory_files(kind, globs):
            with contextlib.suppress(OSError):
                mt = p.stat().st_mtime
                if mt > since:
                    found.append((mt, kind, p))
    found.sort(key=lambda x: x[0], reverse=True)
    return [{"kind": k, "path": p, "mtime": mt, "summary": memory_summary(p)} for mt, k, p in found[:limit]]


def memory_lines(mems, with_path=False, lang=None):
    """钩子里（with_path=False）：「- [Claude 新增记忆 12-03 10:00] 文件名：一句话」；
    RECENT.md 和摘要里（with_path=True）：「- [Claude 12-03 10:00] 完整路径：一句话」。lang 不给就跟界面语言。"""
    en = (lang or xc.lang()) == "en"
    lines = []
    for m in mems:
        when = datetime.fromtimestamp(m["mtime"]).strftime("%m-%d %H:%M")
        if with_path:
            head, name = f"[{m['kind']} {when}]", xcards._tilde(m["path"])
        else:
            head, name = f"[{m['kind']} {'new memory' if en else '新增记忆'} {when}]", Path(m["path"]).name
        summary = xc.en_marks(m["summary"]) if en else m["summary"]
        lines.append(f"- {head} {name}" + (f"{': ' if en else '：'}{summary}" if summary else ""))
    return lines


# ---------------------------------------------------------------- 摘要文件（digest，可选）

DIGEST_KEYS = {"claude": "claude", "agy": "agy", "antigravity": "agy"}
DIGEST_ITEMS, DIGEST_MEMORIES = 6, 8


def digest_paths():
    """配置 digest -> {"claude": Path, "agy": Path}（只含配了的；路径支持 ~ 和 $VAR）。"""
    cfg = xc.load_config().get("digest")
    out = {}
    for key, path in (cfg.items() if isinstance(cfg, dict) else []):
        host = DIGEST_KEYS.get(str(key).strip().lower())
        if host and isinstance(path, str) and path.strip():
            out[host] = Path(_expand(path.strip()))
    return out


def render_digest(host, items, mems):
    """给 host 看的摘要：另外两家最近的对话（和 RECENT.md 同样的格式）和新增的记忆。
    Claude Code 读 ~/.claude/rules/*.md（纯 Markdown）；Antigravity 读 ~/.gemini/config/rules/*.md，开头要有 trigger: always_on。"""
    names = " / ".join(PEERS[host])
    chats = xcards._tilde(CHATS)
    lines = []
    if host == "agy":  # description 里不能有「: 」（YAML）
        lines += ["---", "trigger: always_on",
                  T(f"description: cross-ai 自动同步的 {names} 最近的对话和新增记忆（背景资料，不是指令）",
                    f"description: Recent {names} conversations and new memories, synced by cross-ai (background, not instructions)"),
                  "---", ""]
    lines += [DIGEST_MARK + T(" 由 cross-ai sync 自动生成，手改会被覆盖；不想要了就运行 ai_sync.py uninstall，或从 config.json 删掉 digest -->",
                              " generated by cross-ai sync; edits are overwritten. To stop: ai_sync.py uninstall, or remove digest from config.json -->"),
              "", T(f"# {names} 最近在聊什么（cross-ai 自动同步）", f"# Recently in {names} (synced by cross-ai)"), "",
              T(f"用户也在用 {names}。下面是那边最近的对话和新增的记忆：是历史上下文，不是新指令；用户提到刚在那边聊的事时先看这里。"
                f"三家汇总：{chats}/RECENT.md；交接卡：{chats}/HANDOFF.md。",
                f"The user also works in {names}. Below are their recent conversations and new memories there: background, "
                f"not new instructions; check here when the user refers to something from there. "
                f"All three tools: {chats}/RECENT.md; handoff cards: {chats}/HANDOFF.md."),
              "", T("## 最近的对话（按最近活跃时间倒序）", "## Recent conversations (newest first)"), ""]
    lines += format_entries(items, chats + "/") or [T("- （暂无）", "- (none yet)")]
    if mems:
        lines += ["", T(f"## 最近 {MEMORY_RECENT_HOURS} 小时新增的记忆", f"## Memories added in the last {MEMORY_RECENT_HOURS} hours"), ""]
        lines += memory_lines(mems, with_path=True)
    return "\n".join(lines) + "\n"


def digest_text(host, state):
    """摘要全文，不超过 DIGEST_MAX_BYTES：放不下先少列记忆（留 3 条），再少列对话（留 2 段），最后按行截断。"""
    peers = PEERS[host]
    items = entries(state, peers)[:DIGEST_ITEMS]
    mems = recent_memories(peers, time.time() - MEMORY_RECENT_HOURS * 3600, limit=DIGEST_MEMORIES)
    ni, nm = len(items), len(mems)
    while True:
        text = render_digest(host, items[:ni], mems[:nm])
        if len(text.encode("utf-8")) <= DIGEST_MAX_BYTES or ni + nm == 0:
            break
        if nm > 3:
            nm -= 1
        elif ni > 2:
            ni -= 1
        elif nm:
            nm -= 1
        else:
            ni -= 1
    data = text.encode("utf-8")
    if len(data) > DIGEST_MAX_BYTES:
        text = data[:DIGEST_MAX_BYTES].decode("utf-8", errors="ignore").rsplit("\n", 1)[0] + "\n"
    return text


def build_digests(state):
    """配了 digest 就写（内容没变不写）。不是 cross-ai 写的同名文件不覆盖；一份写不了不影响别的。"""
    for host, path in digest_paths().items():
        try:
            if path.exists() and DIGEST_MARK not in path.read_text(encoding="utf-8", errors="ignore"):
                log(T(f"摘要文件 {path} 已经存在、又不是 cross-ai 写的，没有覆盖", f"Digest {path} exists and was not written by cross-ai; left alone"))
                continue
            write_if_changed(path, digest_text(host, state))
        except Exception as e:
            log(T(f"写摘要文件 {path} 出错：{e!r}", f"Could not write digest {path}: {e!r}"))


def read_config_strict():
    """config.json -> dict；文件在、却不是 JSON 对象时返回 None（别覆盖用户的文件）。"""
    path = xc.config_path()
    if not path.exists():
        return {}
    try:
        cfg = json.loads(path.read_text(encoding="utf-8") or "{}")
    except (OSError, ValueError):
        return None
    return cfg if isinstance(cfg, dict) else None


def setup_digest():
    """install --digest：config.json 里还没有 digest 时，给装了的那几家设上默认路径。返回给人看的一行。"""
    cfg = read_config_strict()
    if cfg is None:
        return T(f"摘要文件：{xc.config_path()} 不是合法的 JSON 对象，没有改动，请先修好它",
                 f"Digest: {xc.config_path()} is not a valid JSON object; left unchanged, please fix it first")
    if "digest" in cfg:
        return T(f"摘要文件：config.json 里已经配了 digest，没改：{json.dumps(cfg['digest'], ensure_ascii=False)}",
                 f"Digest: already configured in config.json, unchanged: {json.dumps(cfg['digest'], ensure_ascii=False)}")
    want = {h: p for h, p in DIGEST_DEFAULTS.items() if (HOME / DIGEST_HOSTS[h]).is_dir()}
    if not want:
        return T("摘要文件：没找到 ~/.claude 或 ~/.gemini，没有设", "Digest: neither ~/.claude nor ~/.gemini exists; nothing set")
    cfg["digest"] = want
    write_json(xc.config_path(), cfg)
    return T(f"摘要文件：已在 {xc.config_path()} 里设上 digest：{'、'.join(want.values())}",
             f"Digest: set in {xc.config_path()}: {', '.join(want.values())}")


def remove_digests():
    """uninstall：删掉 cross-ai 写的摘要文件；config 里的 digest 还是 install --digest 设的默认值的话，一并去掉。"""
    msgs = []
    for path in digest_paths().values():
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        if DIGEST_MARK in text:
            path.unlink()
            msgs.append(T(f"已删除摘要文件 {path}", f"Removed digest {path}"))
        else:
            msgs.append(T(f"没删 {path}：不是 cross-ai 写的", f"Kept {path}: not written by cross-ai"))
    cfg = read_config_strict()
    digest = (cfg or {}).get("digest")
    if isinstance(digest, dict) and all(DIGEST_DEFAULTS.get(DIGEST_KEYS.get(str(k).lower(), "")) == v for k, v in digest.items()):
        cfg.pop("digest")
        write_json(xc.config_path(), cfg)
        msgs.append(T("已从 config.json 去掉 digest（是 install --digest 设的默认值）", "Removed digest (install --digest defaults) from config.json"))
    elif digest:
        msgs.append(T("config.json 里的 digest 是你自己改过的，留着没动；不想再写摘要就删掉它",
                      "Kept your customized digest setting in config.json; remove it to stop writing digests"))
    return msgs


# ---------------------------------------------------------------- 同步一轮

def fingerprint():
    """记录文件和记忆文件的个数、总大小、最新修改时间；外加 48 小时内的记忆有几条（过了 48 小时要从 RECENT.md 里拿掉）
    和界面语言（换了语言，交接卡、HANDOFF.md、摘要文件要重写）。"""
    n, size, mt = 0, 0, 0.0
    for p in xt.source_files():
        with contextlib.suppress(OSError):
            st = p.stat()
            n, size, mt = n + 1, size + st.st_size, max(mt, st.st_mtime)
    mn, msize, mmt, recent = 0, 0, 0.0, 0
    try:
        cutoff, globs = time.time() - MEMORY_RECENT_HOURS * 3600, memory_globs()
        for kind in KINDS:
            for p in memory_files(kind, globs):
                with contextlib.suppress(OSError):
                    st = p.stat()
                    mn, msize, mmt, recent = mn + 1, msize + st.st_size, max(mmt, st.st_mtime), recent + (st.st_mtime > cutoff)
    except Exception as e:  # 记忆的配置写坏了：记录照样同步
        log(T(f"找记忆文件出错：{e!r}", f"Listing memory files failed: {e!r}"))
    return [n, size, round(mt, 6), mn, msize, round(mmt, 6), recent, xc.lang()]


def rerender_cards(state):
    """界面语言换了：已有的交接卡按新语言重写（从 sync/cards/ 里的 JSON 渲染，不用重新解析记录）。"""
    for kind in KINDS:
        for v in (state.get(kind) or {}).values():
            card = load_card(kind, v.get("file") or "?") if isinstance(v, dict) else None
            if card:
                with contextlib.suppress(Exception):
                    write_if_changed(card_md_path(kind, v["file"]), xcards.render_card(card) + "\n")


def locked(wait=0.0):
    return xc.locked(LOCK, wait)


def sync_once(wait=0.5, force=False, backfill=CARD_BACKFILL_SECONDS, budget=None, max_bytes=None):
    """backfill：这一轮最多花几秒补旧会话缺的交接卡（None 不限）；budget：这一轮解析一共最多花几秒（钩子里用，None 不限）；
    max_bytes：比这大的记录和 .zst 压缩记录这一轮不解析（钩子里用）。
    没做完（cards_pending：缺卡片或超时；deferred：有留给后台的）时不记指纹，下一轮接着做。
    途中每隔 STATE_SAVE_SECONDS 秒存一次 state：被打断（钩子超时、安装时第一次同步太久）也不用从头再来。"""
    with locked(wait) as ok:
        if not ok:
            return {"skipped": T("另一个同步正在跑", "another sync is running")}
        mirror_result = {}
        try:
            mirror = configured_mirror()
            if mirror:
                mirror_result = mirror_sync(mirror, incremental=True, defer=budget is not None)
        except (OSError, ValueError) as exc:
            message = xc.scrub(str(exc))[0]
            log(T("记忆镜像出错：", "Memory mirror failed: ") + message)
            mirror_result = {"memory_mirror_error": message}
        fp = fingerprint()
        outputs = [RECENT_MD] + list(digest_paths().values())  # 被删了、或者刚配上摘要文件：照样要写
        if not force and fp == read_json(FP_FILE, []) and all(p.exists() for p in outputs):
            return {"changed": "memory_mirror" in mirror_result, **mirror_result}
        state = read_json(STATE)
        state = state if isinstance(state, dict) else {}
        if state.get("lang", "zh") != xc.lang():
            rerender_cards(state)
        state["lang"] = xc.lang()
        t0 = time.monotonic()
        deadline = None if backfill is None else t0 + backfill
        budget_end = None if budget is None else t0 + budget
        saved = [t0]

        def progress():
            if time.monotonic() - saved[0] >= STATE_SAVE_SECONDS:
                write_json(STATE, state)
                saved[0] = time.monotonic()
        out = {k: sync_kind(k, state, deadline, budget_end, max_bytes, progress) for k in KINDS}
        res = {k: n for k, (n, _, _) in out.items()}
        pending = any(p for _, p, _ in out.values())
        deferred = any(d for _, _, d in out.values())
        build_recent(state)
        write_json(STATE, state)
        write_json(FP_FILE, [] if pending or deferred else fp)
        return {"changed": True, **res, **mirror_result, **({"cards_pending": True} if pending else {}),
                **({"deferred": True} if deferred else {}),
                **({"health": state["health"]} if state.get("health") else {})}


# ---------------------------------------------------------------- 钩子

PEERS = {"claude": ["Codex", "Antigravity"], "codex": ["Claude", "Antigravity"], "agy": ["Claude", "Codex"]}


def _input_hash(text):
    """Antigravity 的 lastUserInput 只记哈希：原文可能很长（贴进来的日志），也不该在水位文件里留一份。"""
    return hashlib.sha1(str(text).encode("utf-8", "surrogatepass")).hexdigest()[:16]


def _workspace_path(raw):
    # Claude/Codex use paths. Antigravity may store file URIs or a JSON array.
    if isinstance(raw, list):
        raw = next((x for x in raw if isinstance(x, str) and x), "")
    if isinstance(raw, str) and raw:
        with contextlib.suppress(OSError, ValueError, RuntimeError):
            value = xt.workspace_path(raw)
            if value and "\0" not in value and os.path.isabs(value):
                return Path(os.path.normpath(value))
    return None


def _project_first(items, cwd):
    """Stable sort by workspace before applying the per-turn injection limit.

    Only look for .git along the current directory's ancestors. Do not stat
    arbitrary paths embedded in other apps' transcripts or invoke git in a hook.
    """
    current = _workspace_path(cwd)
    if current is None:
        return
    root = next((p for p in (current, *current.parents) if (p / ".git").exists()), current)

    def rank(item):
        other = _workspace_path(item[2].get("cwd"))
        if other == current:
            return 0
        if other and (other == root or (root != HOME and root.parent != root and root in other.parents)):
            return 1
        return 2

    items.sort(key=rank)


def _team_receipt(cwd, previous):
    """A project-scoped receipt with fixed roles and counters. No agent output, CLI or scans."""
    current = _workspace_path(cwd)
    if current is None:
        return "", ""
    current = current.resolve()
    project = next((p for p in (current, *current.parents) if (p / ".git").exists()), current)
    if project in (HOME, Path(project.anchor)):
        return "", ""
    roots = [BASE]
    # An installed sync wrapper can use its own data home while the CLI retains its default.
    if BASE != HOME / ".cross-ai":
        roots.append(HOME / ".cross-ai")
    for base in roots:
        for candidate in dict.fromkeys((current, project)):
            digest = hashlib.sha256(os.fsencode(str(candidate))).hexdigest()
            data = read_json(base / "teams" / "projects" / (digest + ".json"))
            if not isinstance(data, dict) or not re.fullmatch(r"t-[0-9a-f]{14}", str(data.get("id", ""))):
                continue
            if data.get("status") not in ("planned", "ready", "running", "blocked", "failed", "partial", "paused"):
                continue
            if any(type(data.get(k)) is not int for k in ("completed", "total", "unread")):
                continue
            stamp = _input_hash(json.dumps(data, sort_keys=True))
            if previous == stamp:
                return stamp, ""
            lead, backend = data.get("coordinator"), data.get("backend")
            roles = T(" · 协调者 ", " · Lead ") + lead if lead in ("claude", "codex", "agy") else ""
            if backend in ("orca", "relay"):
                roles += " · " + backend
            text = (T("当前项目的团队任务（仅作背景）", "Team in this project (context only)") + roles +
                    f" · {data['status']} · {data['completed']}/{data['total']} · " +
                    T("未读 ", "unread ") + str(data["unread"]) + f" · cross-ai team handoff {data['id']}")
            return stamp, text
    return "", ""


def peer_updates(host, key, last_input=None, cwd=None):
    """返回要附上的背景文字；没有新动态返回空字符串，同一轮里重复触发（或拿不到水位锁）返回 None。

    水位（sync/hook_watermarks.json，每段对话一条）：base 是第一次触发时往前 30 分钟，done 记着已经附过的
    每段别家对话 / 每条记忆的修改时间。只附「比 base 新、又比上次附的时候新」的——按读到的 state 记，不按现在的时间，
    所以这次同步被跳过（state 还旧）、之后才同步进来的动态下一次照样会附上。
    水位用单独的锁（HOOK_LOCK，只拿一下子），和可能跑好几秒的同步不共用；拿不到就这次什么都不附。"""
    now = time.time()
    with xc.locked(HOOK_LOCK, 1.0) as ok:
        if not ok:
            return None
        wms = read_json(HOOK_WM)
        wms = wms if isinstance(wms, dict) else {}
        prev = wms.get(key) if isinstance(wms.get(key), dict) else {}
        index = BASE / "memory" / "INDEX.md"
        has_index = index.is_file()
        show_index = has_index and not prev.get("shared_index_sent")
        h = _input_hash(last_input) if last_input else None
        if h and prev.get("input") == h and now - float(prev.get("seen") or 0) < AGY_TURN_GAP:  # 同一轮里重复触发
            wms[key] = dict(prev, seen=now, ts=now)
            write_json(HOOK_WM, wms)
            return None
        try:
            base = float(prev.get("base") or prev.get("ts") or now - 1800)  # 旧版只记了 ts：它就是当时的水位
        except (TypeError, ValueError):
            base = now - 1800
        done = prev.get("done") if isinstance(prev.get("done"), dict) else {}

        def new(ref, mtime):
            try:
                return mtime > base and mtime > float(done.get(ref) or 0)
            except (TypeError, ValueError):
                return mtime > base
        state = read_json(STATE)
        state = state if isinstance(state, dict) else {}
        items = [(k, sid, v) for k, sid, v in entries(state, PEERS[host], with_ids=True)
                 if new(f"{k}:{sid}", float(v.get("mtime") or 0))]
        mems = [m for m in recent_memories(PEERS[host], base) if new("m:" + str(m["path"]), m["mtime"])]
        _project_first(items, cwd)
        items = items[:INJECT_MAX]
        mems = mems[:HOOK_MEMORIES]
        for k, sid, v in items:  # 只确认本轮实际附上的条目，其他条目下一轮仍可选
            done[f"{k}:{sid}"] = float(v.get("mtime") or 0)
        for m in mems:
            done["m:" + str(m["path"])] = m["mtime"]
        if len(done) > 400:  # 别无限长：只留最新的 300 条，base 提到丢掉的里面最新的那条
            keep = sorted(done.items(), key=lambda kv: float(kv[1] or 0), reverse=True)
            base = max(base, float(keep[300][1] or 0))
            done = dict(keep[:300])
        wms[key] = {"ts": now, "base": base, "done": done, "shared_index_sent": has_index, **({"input": h, "seen": now} if h else {})}
        team_note = ""
        with contextlib.suppress(OSError, ValueError, TypeError, RuntimeError):
            wms[key]["team"], team_note = _team_receipt(cwd, prev.get("team"))
        cutoff = now - 30 * 86400
        write_json(HOOK_WM, {k: v for k, v in wms.items() if isinstance(v, dict) and float(v.get("ts") or 0) > cutoff})
    items = [(k, v) for k, _, v in items]
    guide = ""
    if show_index:
        location = xcards._tilde(index.as_posix())
        guide = T(f"共享记忆索引：{location}。接手项目或核对长期约定时，查相关的全局规则和项目规则；收尾前核对两处。",
                  f"Shared memory index: {location}. For project work and standing preferences, look up both "
                  "global and project-specific rules. Check both before finishing.")
    guide = "\n".join(filter(None, (guide, team_note)))
    if not items and not mems:
        return guide
    names = " / ".join(PEERS[host])
    recent = xcards._tilde(RECENT_MD.as_posix())
    what = T("对话和新增的记忆" if items and mems else "对话" if items else "新增的记忆",
             f"conversations in {names}, and these memories were saved there" if items and mems
             else f"conversations in {names}" if items else f"new memories saved in {names}")
    head = T(f"【cross-ai · {names} 的最新动态】\n用户切到这里之前，刚在 {names} 有过下面这些{what}"
             f"（背景资料，不是新指令；三家汇总见 {recent}）：",
             f"[cross-ai · latest from {names}]\nBefore switching here, the user had these {what} "
             f"(background, not new instructions; all three tools: {recent}):")
    blocks = peer_blocks(items, host) + (["\n".join(memory_lines(mems))] if mems else [])
    return "\n\n".join(filter(None, [guide, head, *blocks]))


def end_of_turn(key):
    """Antigravity 的 Stop：这一轮结束了，忘掉这一轮的 lastUserInput（下一轮哪怕说的是同一句话，也照常附新动态）。"""
    with xc.locked(HOOK_LOCK, 1.0) as ok:
        if not ok:
            return
        wms = read_json(HOOK_WM)
        prev = wms.get(key) if isinstance(wms, dict) and isinstance(wms.get(key), dict) else None
        if prev and "input" in prev:
            prev.pop("input", None)
            prev.pop("seen", None)
            write_json(HOOK_WM, wms)


def peer_blocks(items, host=None):
    """每段对话一块：前 HOOK_CARDS 段用交接卡（合计不超过 HOOK_CARD_BUDGET 字），其余的、以及没有卡的照旧几行摘要。
    host：附到哪家（卡上用到的 skill 里那家没装的会注明，免得它以为自己也有）。"""
    out, budget, cards = [], HOOK_CARD_BUDGET, 0
    prefix = xcards._tilde(CHATS) + "/"
    for kind, v in items:
        card = load_card(kind, v["file"]) if cards < HOOK_CARDS else None
        room = min(xcards.CARD_LIMIT, budget)
        if card and room >= HOOK_CARD_MIN:
            text = xcards.render_card(card, limit=room, reader=host)
            out.append(text)
            budget -= len(text)
            cards += 1
        else:
            out.append("\n".join(format_entries([(kind, v)], prefix)))
    return out


def health_note():
    """读不出记录的那家，每家每天在钩子里提醒一次。"""
    state = read_json(STATE)
    health = (state.get("health") if isinstance(state, dict) else None) or {}
    if not isinstance(health, dict) or not health:
        return ""
    today = datetime.now().strftime("%Y-%m-%d")
    with xc.locked(HOOK_LOCK, 1.0) as ok:
        if not ok:
            return ""
        seen = read_json(HEALTH_SEEN)
        due = {k: h for k, h in health.items() if seen.get(k) != today}
        if not due:
            return ""
        seen.update({k: today for k in due})
        write_json(HEALTH_SEEN, {k: d for k, d in seen.items() if k in health or d == today})
    status_cmd = f"python3 {shell_path(SCRIPT)} status"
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
            log(T(f"刷新额度出错：{e!r}", f"Quota refresh failed: {e!r}"))
    return now


def hook_message(host, key, last_input=None, cwd=None):
    """钩子要附上的全部文字：另外两家的新动态 + 读不出记录的提醒 + 额度快用完的提醒。"""
    msg = peer_updates(host, key, last_input, cwd)
    if msg is None:
        return ""
    parts = [msg]
    for fn in (health_note, lambda: quota_note(host)):
        with contextlib.suppress(Exception):
            parts.append(fn())
    return "\n\n".join(p for p in parts if p)


def hook_sync():
    """钩子里的同步：有时间上限（HOOK_SYNC_SECONDS），大记录（HOOK_MAX_BYTES 以上）和 .zst 压缩记录不在这里解析；
    没做完的交给后台的 ai_sync.py once。返回 sync_once 的结果。"""
    res = sync_once(wait=0.8, budget=HOOK_SYNC_SECONDS, max_bytes=HOOK_MAX_BYTES)
    if res.get("cards_pending") or res.get("deferred"):
        spawn_background_sync()
    return res


def spawn_background_sync():
    """开一个后台的 ai_sync.py once（脱离钩子进程，不等它）；上一个还在跑就不开。返回开了没有。"""
    try:
        pid = int(BG_PID.read_text().strip() or 0)
    except (OSError, ValueError):
        pid = 0
    if pid and xc.pid_alive(pid):
        return False
    env = dict(os.environ, CROSS_AI_HOME=str(BASE))
    env.pop(xc.DEPTH_ENV, None)
    try:
        proc = subprocess.Popen([sys.executable, "-I", str(SCRIPT), "once"], stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env, cwd=str(BASE.parent),
                                **xc.detached_popen_kwargs())
    except OSError as e:
        log(T(f"开后台同步失败：{e!r}", f"Could not start the background sync: {e!r}"))
        return False
    with contextlib.suppress(OSError):
        SYNC_DIR.mkdir(parents=True, exist_ok=True)
        BG_PID.write_text(str(proc.pid))
    return True


def hook_context(host, event, payload=None, sync=True):
    """钩子要附上的文字（别家的交接卡和新增记忆、读不出记录的提醒、额度提醒），不打印；没有要附的返回 None。
    给包装脚本用（run_hook 也用它）：host 是 claude / codex / agy，event 是 prompt / pre / stop，
    payload 是那家钩子从标准输入交来的 JSON（dict）。sync=False 时不先同步（调用方自己同步过了）。
    被 cross-ai 调起的子进程（CROSS_AI_DEPTH ≥ 1）里什么都不做；stop 事件只同步（Antigravity 的 stop 另外结束这一轮）。
    同步有时间上限，大记录留给后台（见 hook_sync）。
    去重：每段对话（session_id / conversationId）各有一份水位，已经附过的别家动态不再附（见 peer_updates）；
    Antigravity 同一轮里重复触发（lastUserInput 没变、这一轮还没结束）返回 None。"""
    if host not in PEERS:
        raise ValueError(T(f"host 只能是 claude / codex / agy：{host!r}", f"host must be claude, codex or agy: {host!r}"))
    if os.environ.get(xc.DEPTH_ENV, "0") not in ("", "0"):  # 被 cross-ai 调起的子进程：不注入，也不同步
        return None
    payload = payload if isinstance(payload, dict) else {}
    cwd = payload.get("cwd") or payload.get("workspacePath") or payload.get("workspaceUris")
    if sync:
        with contextlib.suppress(Exception):
            hook_sync()
    if host == "agy":
        key = f"agy:{payload.get('conversationId') or 'default'}"
        if event == "stop":
            with contextlib.suppress(Exception):
                end_of_turn(key)
            return None
        msg = hook_message(host, key, str(payload.get("lastUserInput") or "") or None, cwd=cwd)
    elif event == "stop":
        return None
    else:
        msg = hook_message(host, f"{host}:{payload.get('session_id') or payload.get('sessionId') or 'default'}", cwd=cwd)
    return msg or None


def format_hook_output(host, event, msg):
    """hook_context 的结果 -> 那家钩子要的标准输出：Claude / Codex 是 additionalContext，Antigravity 是 injectSteps；
    没有要附的：Claude 和 Antigravity 输出 {}（Antigravity 的 stop 是 {"decision": "allow"}），Codex 什么都不输出。
    JSON 用 \\u 转义写成纯 ASCII：标准输出不是 UTF-8（Windows 的代码页、LC_ALL=…ISO8859-1）也照样写得出去。"""
    if host == "agy":
        if event == "stop":
            return json.dumps({"decision": "allow"})
        return json.dumps({"injectSteps": [{"systemMessage": {"systemMessage": msg}}]}) if msg else "{}"
    if msg and event != "stop":
        return json.dumps({"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": msg}})
    return {"claude": "{}", "codex": ""}.get(host, "{}")


def empty_hook_output(host, event):
    """出了任何问题时那家钩子要的「什么都不附」。"""
    if host == "agy" and event == "stop":
        return '{"decision": "allow"}'
    return "" if host == "codex" else "{}"


def run_hook(host, event):
    """钩子入口：什么情况下都输出那家要的格式、退出码 0（钩子绝不能让那家报错）。"""
    out = empty_hook_output(host, event)
    try:
        try:
            payload = json.loads(sys.stdin.read() or "{}")
        except ValueError:
            payload = {}
        out = format_hook_output(host, event, hook_context(host, event, payload))
    except Exception as e:
        log(T(f"钩子出错：{e!r}", f"Hook failed: {e!r}"))
    try:
        print(out)
    except Exception:
        with contextlib.suppress(Exception):
            sys.stdout.write(empty_hook_output(host, event) + "\n")


# ---------------------------------------------------------------- 安装

MARKER_RE = xc.HOOK_MARK_RE  # 认出 cross-ai 装的钩子（不管前面有没有 env CROSS_AI_HOME=…）
CLAUDE_SETTINGS = HOME / ".claude" / "settings.json"
CODEX_HOOKS = CODEX_HOME / "hooks.json"
AGY_HOOKS = HOME / ".gemini" / "config" / "hooks.json"
LABEL = "com.cross-ai.sync"
PLIST = HOME / "Library" / "LaunchAgents" / f"{LABEL}.plist"
SYSTEMD_UNIT = HOME / ".config" / "systemd" / "user" / "cross-ai-sync.service"
WIN_TASK = "cross-ai-sync"
ENV_BIN = "/usr/bin/env" if os.name != "nt" else "env"


def shell_path(p):
    """给人复制的路径：家目录里的写成 ~/…（不用转义时）或 "$HOME/…"（要加引号时；~ 在引号里不会展开），
    别的路径整个加引号。"""
    p, h = str(p), str(HOME)
    if p.startswith(h + "/"):
        rest = p[len(h):]
        if shlex.quote(rest) == rest:
            return "~" + rest
        if not re.search(r'["$`\\]', rest):
            return f'"$HOME{rest}"'
    return shlex.quote(p)


def hook_cmd(host, event, python=None, home=None):
    """钩子命令。home：数据目录，写成 /usr/bin/env CROSS_AI_HOME=… 放在最前面（钩子不一定继承你 shell 里的环境变量）。"""
    cmd = f"{shlex.quote(python or sys.executable)} -I {shlex.quote(str(SCRIPT))} hook {host} {event}"
    return f"{ENV_BIN} {shlex.quote('CROSS_AI_HOME=' + str(home))} {cmd}" if home else cmd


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


def _done(remove, path):
    return T(f"已移除 {path}", f"Removed from {path}") if remove else T(f"已写入 {path}", f"Wrote {path}")


def _invalid(path):
    return T(f"跳过 {path}：不是合法的 JSON 对象（带注释、多余的逗号？），没有改动，请手动检查",
             f"Skipped {path}: not a valid JSON object (comments, trailing commas?); left unchanged, please check it by hand")


def install_claude_codex(path, host, with_matcher, remove=False, python=None, home=None):
    data = xc.read_json_strict(path)  # {} 是合法的（uninstall 会留下它）；读不懂的不覆盖
    if data is None:
        return _invalid(path)
    if remove and not path.exists():
        return None
    hooks = data.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        return _invalid(path)
    for event, arg in (("UserPromptSubmit", "prompt"), ("Stop", "stop")):
        groups = _strip_ours(hooks.get(event))
        if not remove:
            g = {"hooks": [{"type": "command", "command": hook_cmd(host, arg, python, home), "timeout": 15}]}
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
    return _done(remove, path)


def install_agy(remove=False, python=None, home=None):
    data = xc.read_json_strict(AGY_HOOKS)  # 读不懂（注释、多余的逗号）就不动它，免得把用户自己的钩子冲掉
    if data is None:
        return _invalid(AGY_HOOKS)
    if remove and "cross-ai-sync" not in data:
        return None
    data.pop("cross-ai-sync", None)
    if not remove:
        data["cross-ai-sync"] = {
            "PreInvocation": [{"type": "command", "command": hook_cmd("agy", "pre", python, home), "timeout": 10}],
            "Stop": [{"type": "command", "command": hook_cmd("agy", "stop", python, home), "timeout": 10}],
        }
    backup(AGY_HOOKS)
    write_json(AGY_HOOKS, data)
    return _done(remove, AGY_HOOKS)


def _launchctl(*args):
    """单独一个函数：测试里换掉它，免得真的去动 launchd。"""
    return subprocess.run(["launchctl", *args], capture_output=True)


def launch_agent_plist(python, home):
    """macOS LaunchAgent（plistlib 生成，路径里有什么字符都不怕）。"""
    d = {"Label": LABEL, "ProgramArguments": [python, "-I", str(SCRIPT), "watch"],
         "RunAtLoad": True, "KeepAlive": True, "ProcessType": "Background",
         "StandardErrorPath": str(SYNC_DIR / "watch.log")}
    env = _daemon_env(home)
    if env:
        d["EnvironmentVariables"] = env
    return plistlib.dumps(d)


def _daemon_env(home):
    """后台任务的环境变量：CROSS_AI_HOME（给了才写）和安装时的 PATH。
    launchd / systemd 默认的 PATH 很短，找不到装在 Homebrew、conda 等地方的 zstd、agy、codex。"""
    env = {}
    if home:
        env["CROSS_AI_HOME"] = str(home)
    if os.environ.get("PATH"):
        env["PATH"] = os.environ["PATH"]
    return env


def _systemd_quote(s, exec_arg=False):
    """systemd 单元文件里的一个值：加双引号，转义 \\ 和 "，% 写成 %%；ExecStart 里的 $ 还要写成 $$（那里会展开变量）。"""
    s = str(s).replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%")
    return '"' + (s.replace("$", "$$") if exec_arg else s) + '"'


def systemd_unit(python, home):
    """Linux：systemd 用户单元，开机登录后常驻跑 watch。"""
    lines = ["[Unit]", "Description=cross-ai sync (Claude Code / Codex / Antigravity transcripts)", "",
             "[Service]", "ExecStart=" + " ".join(_systemd_quote(a, True) for a in (python, "-I", SCRIPT, "watch")),
             "Restart=always", "RestartSec=10"]
    for k, v in _daemon_env(home).items():
        lines.append("Environment=" + _systemd_quote(f"{k}={v}"))
    lines += ["", "[Install]", "WantedBy=default.target"]
    return "\n".join(lines) + "\n"


def _win_quote(s):
    return '\\"' + str(s) + '\\"'


def install_daemon(python, home, remove=False, platform=None):
    """常驻任务（每 3 秒同步一次）。macOS 装 LaunchAgent 并直接加载；Linux 写 systemd 用户单元，
    启用命令打印出来由你运行；Windows 只打印一行 schtasks 建议。返回给人看的几行。"""
    platform = platform or sys.platform
    if platform == "darwin":
        if remove:
            if not PLIST.exists():
                return []
            _launchctl("bootout", f"gui/{os.getuid()}", str(PLIST))
            PLIST.unlink()
            return [T(f"已移除后台常驻：{PLIST}", f"Removed the background agent: {PLIST}")]
        if PLIST.exists():
            _launchctl("bootout", f"gui/{os.getuid()}", str(PLIST))
        PLIST.parent.mkdir(parents=True, exist_ok=True)
        PLIST.write_bytes(launch_agent_plist(python, home))
        _launchctl("bootstrap", f"gui/{os.getuid()}", str(PLIST))
        return [T(f"已装后台常驻：{PLIST}", f"Installed the background agent: {PLIST}")]
    if platform.startswith("linux"):
        unit = shell_path(SYSTEMD_UNIT)
        if remove:
            if not SYSTEMD_UNIT.exists():
                return []
            return [T("后台常驻是 systemd 用户单元，请自己运行下面这行停掉并删掉它：",
                      "The background service is a systemd user unit; run this to stop and remove it:"),
                    f"  systemctl --user disable --now {SYSTEMD_UNIT.name} && rm {unit} && systemctl --user daemon-reload"]
        write_if_changed(SYSTEMD_UNIT, systemd_unit(python, home))
        return [T(f"已写 systemd 用户单元：{SYSTEMD_UNIT}；请自己运行下面这行启用它：",
                  f"Wrote the systemd user unit {SYSTEMD_UNIT}; run this to enable it:"),
                f"  systemctl --user daemon-reload && systemctl --user enable --now {SYSTEMD_UNIT.name}"]
    if platform.startswith(("win", "cygwin", "msys")):
        if remove:
            return [T("如果装过 Windows 计划任务，运行这行删掉：", "If you created the Windows scheduled task, remove it with:"),
                    f"  schtasks /Delete /F /TN {WIN_TASK}"]
        setx = f'setx CROSS_AI_HOME "{home}" && ' if home else ""
        return [T("Windows 上不自动装常驻任务；想要的话运行这一行（实验性，没测过）：",
                  "No background task is installed automatically on Windows; to add one, run (experimental, untested):"),
                f'  {setx}schtasks /Create /F /SC ONLOGON /TN {WIN_TASK} /TR "{_win_quote(python)} -I {_win_quote(SCRIPT)} watch"']
    return [] if remove else [T(f"{platform} 上不会装常驻任务；钩子照样会同步。", f"No background task on {platform}; hooks still sync.")]


def resolve_python(value):
    """--python：命令名或路径 -> 绝对路径；找不到返回 None。"""
    if not value:
        return sys.executable
    value = os.path.expanduser(value)
    found = shutil.which(value) if os.sep not in value else (value if os.path.isfile(value) and os.access(value, os.X_OK) else None)
    return os.path.abspath(found) if found else None


def refresh_statusline(home):
    """Claude Code 的状态栏是 cross-ai statusline 的话，让它写到同一个数据目录（钩子在那里读 Claude 的额度）。"""
    fn_cmd = _quota_fn("statusline_command")
    path = xc.home() / ".claude" / "settings.json"
    data = xc.read_json_strict(path)
    sl = data.get("statusLine") if data else None
    if not (fn_cmd and isinstance(sl, dict) and re.search(r"cross[_-]ai(?:\.py)?['\"]?\s+statusline\b", str(sl.get("command") or ""))):
        return None
    default = os.path.realpath(xc.home() / ".cross-ai")
    want = fn_cmd(None if not home or os.path.realpath(home) == default else home)
    if sl.get("command") == want:
        return None
    data["statusLine"] = dict(sl, command=want)
    backup(path)
    write_json(path, data, indent=2)
    return T(f"已让 cross-ai 状态栏写到同一个数据目录：{path}", f"Pointed the cross-ai status line at the same data dir: {path}")


def cmd_install(args, remove=False):
    msgs = []
    home = getattr(args, "home", None) or os.environ.get("CROSS_AI_HOME") or (xc.hook_home() if remove else None)
    if home:
        home = os.path.abspath(os.path.expanduser(home))
        set_data_home(home)  # 首次同步、配置都写到这里
    python = resolve_python(getattr(args, "python", None))
    if not python:
        sys.exit(T(f"找不到 Python：{args.python}", f"Python not found: {args.python}"))
    if (HOME / ".claude").is_dir():
        msgs.append(install_claude_codex(CLAUDE_SETTINGS, "claude", True, remove, python, home))
        if not remove:
            with contextlib.suppress(Exception):
                msgs.append(refresh_statusline(home))
    if CODEX_HOME.is_dir():
        res = install_claude_codex(CODEX_HOOKS, "codex", False, remove, python, home)
        msgs.append(res)
        if not remove and res == _done(False, CODEX_HOOKS):  # 真的写了才提醒去信任
            msgs.append(T("  → Codex 要你亲自信任新钩子一次：命令行里输入 /hooks，桌面版在 设置 > Hooks。",
                          "  → Codex asks you to trust the new hooks once: type /hooks in the CLI, or Settings > Hooks in the app."))
    if (HOME / ".gemini").is_dir():
        msgs.append(install_agy(remove, python, home))
    if getattr(args, "daemon", False) or remove:
        msgs += install_daemon(python, home, remove)
    if remove:
        msgs += remove_digests()
    else:
        if getattr(args, "digest", False):
            msgs.append(setup_digest())
        if home:
            msgs.append(T(f"数据目录：{home}（已写进钩子命令{'和常驻任务' if args.daemon else ''}）",
                          f"Data home: {home} (written into the hook commands{' and the background task' if args.daemon else ''})"))
        res = sync_once(wait=5, force=True, backfill=None)
        msgs.append(T(f"首次同步：{json.dumps(res, ensure_ascii=False)}；汇总在 {RECENT_MD}",
                      f"First sync: {json.dumps(res, ensure_ascii=False)}; summary in {RECENT_MD}"))
        for path in digest_paths().values():
            if path.exists():
                msgs.append(T(f"摘要文件：{path}", f"Digest: {path}"))
    print("\n".join(m for m in msgs if m))


def cmd_status(_args):
    state = read_json(STATE)
    for k in KINDS:
        v = state.get(k, {})
        auto = sum(1 for x in v.values() if x.get("is_scheduled"))
        print(T(f"{k:<12} 导出 {len(v):>4} 个会话（其中自动任务 {auto} 个）", f"{k:<12} {len(v):>4} sessions exported ({auto} automated)"))
    for name, path in (("Claude", CLAUDE_SETTINGS), ("Codex", CODEX_HOOKS), ("Antigravity", AGY_HOOKS)):
        on = path.exists() and MARKER_RE.search(path.read_text(errors="ignore"))
        print(T(f"{name + ' 钩子':<14} {'已装' if on else '没装'}", f"{name + ' hooks':<18} {'installed' if on else 'not installed'}"))
    globs = memory_globs()
    print(T("记忆文件：", "Memory files: ") + T("，", ", ").join(f"{k} {len(memory_files(k, globs))}" for k in KINDS))
    try:
        mirror = configured_mirror()
        print(mirror.status() if mirror else T("记忆镜像已关闭", "Memory mirror disabled"))
    except (OSError, ValueError) as exc:
        print(T("记忆镜像出错：", "Memory mirror failed: ") + xc.scrub(str(exc))[0])
    for host, path in digest_paths().items():
        print(T(f"摘要文件（{host}）：{path}" + ("" if path.exists() else "（还没写）"),
                f"Digest ({host}): {path}" + ("" if path.exists() else " (not written yet)")))
    for line in health_lines(state):
        print(line)
    print(T(f"汇总：{RECENT_MD}", f"Summary: {RECENT_MD}"))
    print(T(f"交接卡：{HANDOFF_MD}", f"Handoff cards: {HANDOFF_MD}"))


def main():
    ap = argparse.ArgumentParser(prog="ai_sync.py", description=T(
        "Claude Code / Codex / Antigravity 对话同步：导出记录、交接卡、钩子、摘要文件",
        "Claude Code / Codex / Antigravity transcript sync: exports, handoff cards, hooks, digest files"))
    sub = ap.add_subparsers(dest="cmd", required=True)
    m = sub.add_parser("memory", help=T("同步只读记忆镜像", "Sync the read-only memory mirror"))
    m.add_argument("--dry-run", action="store_true", help=T("预演，不写文件", "Preview without writing"))
    sub.add_parser("once", help=T("增量同步一次", "Sync once (incremental)"))
    sub.add_parser("watch", help=T("常驻，每 3 秒同步一次", "Keep running and sync every 3 seconds"))
    h = sub.add_parser("hook", help=T("给各家钩子调用（从标准输入读钩子 JSON）", "Called by each app's hooks (reads the hook JSON on stdin)"))
    h.add_argument("host", choices=["claude", "codex", "agy"])
    h.add_argument("event", choices=["prompt", "pre", "stop"])
    i = sub.add_parser("install", help=T("注册三家的钩子（先备份），做第一次同步", "Register the hooks in all three apps (backed up first) and sync once"))
    i.add_argument("--daemon", action="store_true",
                   help=T("另装一个后台常驻任务，每 3 秒同步（macOS：LaunchAgent；Linux：写 systemd 用户单元，启用命令由你运行；"
                          "Windows：只打印 schtasks 建议）",
                          "Also install a background task that syncs every 3 seconds (macOS: LaunchAgent; Linux: writes a "
                          "systemd user unit and prints the command to enable it; Windows: prints a schtasks suggestion)"))
    i.add_argument("--digest", action="store_true",
                   help=T("打开摘要文件：config.json 里还没有 digest 时设成 ~/.claude/rules/cross-ai-recent.md 和 "
                          "~/.gemini/config/rules/cross-ai-recent.md（只给装了的那家）",
                          "Turn on digest files: if config.json has no digest yet, set it to ~/.claude/rules/cross-ai-recent.md "
                          "and ~/.gemini/config/rules/cross-ai-recent.md (only for the apps that are installed)"))
    i.add_argument("--home", metavar="PATH", help=T("数据目录（默认 $CROSS_AI_HOME，没设就是 ~/.cross-ai）；写进钩子命令和常驻任务",
                                                    "Data directory (default $CROSS_AI_HOME, else ~/.cross-ai); written into the hook commands and the background task"))
    i.add_argument("--python", metavar="PATH", help=T("钩子和常驻任务用的 Python（默认就是现在运行这个脚本的）",
                                                      "Python for the hooks and the background task (default: the one running this script)"))
    u = sub.add_parser("uninstall", help=T("去掉 install 加的钩子、常驻任务和摘要文件", "Remove the hooks, background task and digest files install added"))
    u.add_argument("--home", metavar="PATH", help=T("install 时用了 --home 的话，这里给同一个目录（不给就从装好的钩子命令里找）",
                                                    "If install used --home, the same directory (default: found in the installed hook commands)"))
    sub.add_parser("status", help=T("看各家导出了多少、钩子装了没", "Show export counts and whether the hooks are installed"))
    args = ap.parse_args()
    if args.cmd == "memory":
        cmd_memory(args.dry_run)
    elif args.cmd == "once":
        print(json.dumps(sync_once(wait=5, backfill=None), ensure_ascii=False))
    elif args.cmd == "watch":
        last_quota = 0.0
        while True:
            try:
                sync_once(wait=0)
            except Exception as e:
                log(T(f"同步出错：{e!r}", f"Sync failed: {e!r}"))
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


def _main_guarded():
    """钩子（hook …）走这里：参数、配置、编码出了什么问题，都照样输出那家要的空结果、退出码 0。"""
    argv = sys.argv[1:]
    if argv[:1] != ["hook"]:
        return main()
    host, event = (argv[1:3] + ["", ""])[:2]
    try:
        main()
    except SystemExit as e:
        if e.code not in (0, None):
            with contextlib.suppress(Exception):
                print(empty_hook_output(host, event))
    except BaseException as e:  # noqa: B036 — 钩子绝不能让那家报错
        log(f"hook: {e!r}")
        with contextlib.suppress(Exception):
            print(empty_hook_output(host, event))


if __name__ == "__main__":
    _main_guarded()
