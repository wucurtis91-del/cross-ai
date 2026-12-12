"""cross-ai 的额度模块：Claude、Codex、Antigravity 各剩多少额度、什么时候重置。

命令：
    cross-ai quota [--json] [--refresh] [--claude]   看三家剩余额度
    cross-ai statusline                              给 Claude Code 当状态栏命令：记下额度，再输出一行状态
    cross-ai statusline install | uninstall          装进 / 移出 ~/.claude/settings.json（改之前先备份）

额度从哪来（都不调用模型，不花额度）：
- Claude：Claude Code 刷新状态栏时把 rate_limits 交给状态栏命令（要先 statusline install）；
  其次是 CodexBar 菜单栏应用自己存的历史记录（只读文件）；quota --claude 时再让 CodexBar 命令行现读。
- Codex：最近约 30 个对话记录（rollout）里最新一条带 rate_limits 的 token_count 事件；CodexBar 的记录更新时用它。
- Antigravity：agy usage --output-format json。要起一个进程（几秒），所以只在 quota、quota --refresh
  和同步的后台循环里读，并且至少隔 10 分钟才再读一次。

缓存：$CROSS_AI_HOME/quota/<claude|codex|agy>.json
    {fetched_at, source, windows: [{name, remaining_percent, resets_at_iso, minutes?, group?}], plan?, tried_at?, error?}
    name：5h / weekly / 30d / daily / spend …；group：Antigravity 的模型分组（如 "Gemini Models"）。

给钩子用的（快：只读缓存文件，从不起进程，不抛异常）：
    snapshot(max_age=None)              -> {vendor: info}，vendor 是 claude / codex / agy，只含有缓存的几家
        info = {vendor, name, source, fetched_at, age(秒), plan, error, windows: [window], lowest: window | None}
        window 在缓存的字段之外多了 label（给人看的名字）和 reset_passed；已过重置时间的窗口
        remaining_percent 为兼容旧版按 100 算，reported_percent 保留旧读数。派单与推荐必须排除过期窗口。
    low_quota_note(host, threshold=None) -> str | None
        host 自己最紧的窗口剩余 ≤ 阈值（配置 quota_warn_percent，默认 15）时给一句提醒，
        带重置时间、另外两家剩多少、建议 cross-ai transfer --to <最宽裕的一家>；
        同一个窗口在同一次重置之前只提醒一次（记在 $CROSS_AI_HOME/quota/notified.json）。
        Antigravity 的额度按模型分组：只看配置 agy_quota_group（默认 "Gemini"，按组名包含它来认；
        设成空字符串就看全部）那一组，另外几组剩多少作为「换个模型」的选择一并提一句。
给后台循环和 quota --refresh 用的（可能起进程）：
    refresh(vendors=None, force=False, claude_cli=False) -> snapshot()
"""
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import xai_common as xc
import xai_transcripts as xt
from xai_common import MARK, T

VENDORS = ("claude", "codex", "agy")
NAMES = {"claude": "Claude", "codex": "Codex", "agy": "Antigravity"}
_ALIASES = {"claude": "claude", "codex": "codex", "agy": "agy", "antigravity": "agy", "gemini": "agy"}
AGY_TTL = 600  # agy usage 至少隔这么多秒才再起一次
DEFAULT_WARN = 15  # 剩余 ≤ 这个百分比就提醒（配置 quota_warn_percent）
DEFAULT_AGY_GROUP = "Gemini"  # 额度提醒看 Antigravity 的哪一组模型（配置 agy_quota_group）
ROLLOUT_SCAN = 30  # Codex：最多看最近这么多个对话记录
STATUSLINE_WRITE_EVERY = 60  # 额度没变时，状态栏最多每分钟写一次缓存
CHAIN_TIMEOUT = 10
CODEXBAR_DEFAULT = "/Applications/CodexBar.app/Contents/Helpers/CodexBarCLI"
CODEXBAR_PROVIDER = {"claude": "claude", "codex": "codex", "agy": "antigravity"}
OURS_RE = re.compile(r"cross[_-]ai(?:\.py)?['\"]?\s+statusline\b")
CHAIN_ENV = "CROSS_AI_STATUSLINE"  # 跑原来的状态栏命令时设上，防止它又调回来
_DELETE = object()

SOURCES = {"statusline": ("Claude Code 状态栏", "Claude Code status line"),
           "codexbar": ("CodexBar 的记录", "CodexBar history"),
           "codexbar-cli": ("CodexBar 命令行", "CodexBar CLI"),
           "codex-rollout": ("Codex 对话记录", "Codex session logs"),
           "agy-usage": ("agy usage", "agy usage")}
_WIN_LABELS = {"5h": ("5 小时", "5-hour"), "weekly": ("每周", "weekly"), "daily": ("每天", "daily"),
               "30d": ("30 天", "30-day"), "spend": ("花费上限", "spend limit")}
_WIN_SHORT = {"5h": "5h", "weekly": "7d", "daily": "1d", "30d": "30d", "spend": "$"}
_GROUP_LABELS = {"Gemini Models": ("Gemini 模型", "Gemini models"),
                 "Claude and GPT models": ("Claude/GPT 模型", "Claude/GPT models")}


def vendor_of(name):
    v = _ALIASES.get(str(name or "").strip().lower())
    if not v:
        raise ValueError(T(f"不认识的一家：{name}（可选 claude / codex / agy）", f"unknown app: {name} (use claude, codex or agy)"))
    return v


# ---------------------------------------------------------------- 时间

def _now():
    return datetime.now(timezone.utc)


def parse_time(v):
    """ISO 字符串、epoch 秒（或毫秒）、Apple 参考时间秒 -> 带时区的 datetime。
    认不出、或者早于 2000 年（agy 用 0001 / 1970 年表示「还没用过」）返回 None。"""
    if v is None or isinstance(v, bool) or v == "":
        return None
    try:
        if isinstance(v, (int, float)):
            x = float(v)
            if x > 1e12:
                x /= 1000
            elif 1e8 < x < 1.5e9:  # Swift 默认的日期编码：2001-01-01 起的秒数
                x += 978307200
            elif x <= 1e8:
                return None
            t = datetime.fromtimestamp(x, timezone.utc)
        else:
            s = str(v).strip()
            if s.endswith(("Z", "z")):
                s = s[:-1] + "+00:00"
            m = re.match(r"^(.*T\d\d:\d\d:\d\d)\.(\d+)(.*)$", s)
            if m:  # Python 3.9/3.10 的 fromisoformat 只认 3 位或 6 位小数
                s = f"{m.group(1)}.{(m.group(2) + '000000')[:6]}{m.group(3)}"
            t = datetime.fromisoformat(s)
            if t.tzinfo is None:
                t = t.replace(tzinfo=timezone.utc)
    except (ValueError, OverflowError, OSError):
        return None
    return t if t.year >= 2000 else None


def iso(t):
    return t.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if t else None


def _when(value):
    """给人看的本地时间：今天的只写时分，别的天加月日。"""
    t = parse_time(value)
    if not t:
        return ""
    local = t.astimezone()
    return local.strftime("%H:%M") if local.date() == datetime.now().astimezone().date() else local.strftime("%m-%d %H:%M")


def _ago(seconds):
    if seconds is None:
        return ""
    s = max(0, int(seconds))
    if s < 60:
        return T("刚刚", "just now")
    if s < 3600:
        return T(f"{s // 60} 分钟前", f"{s // 60} min ago")
    if s < 86400:
        return T(f"{s // 3600} 小时前", f"{s // 3600} h ago")
    return T(f"{s // 86400} 天前", f"{s // 86400} d ago")


def _pct(x):
    return f"{float(x):.0f}%"


# ---------------------------------------------------------------- 窗口

def _name_for(minutes, fallback=""):
    try:
        m = int(minutes or 0)
    except (TypeError, ValueError):
        m = 0
    named = {300: "5h", 1440: "daily", 10080: "weekly", 43200: "30d"}.get(m)
    if named:
        return named
    if fallback:
        return str(fallback)
    if m:
        return f"{m // 60}h" if m % 60 == 0 else f"{m}m"
    return "?"


def _window(name, remaining, resets=None, minutes=None, group=None, **extra):
    w = {"name": name, "remaining_percent": round(max(0.0, min(100.0, float(remaining))), 1),
         "resets_at_iso": iso(resets) if resets else None}
    if minutes:
        w["minutes"] = int(minutes)
    if group:
        w["group"] = str(group)
    w.update({k: v for k, v in extra.items() if v is not None})
    return w


def window_label(w):
    name, dup = str(w.get("name") or "?"), ""
    if name.endswith("#2"):  # 同一家有两个同样长度的窗口（比如 CodexBar 给 Claude 的第三个窗口）
        name, dup = name[:-2], T("（另一个）", " (another)")
    zh, en = _WIN_LABELS.get(name, (name, name))
    zh, en = zh + dup, en + dup
    g = w.get("group")
    if g:
        gzh, gen = _GROUP_LABELS.get(g, (g, g))
        zh, en = f"{gzh} · {zh}", f"{gen} · {en}"
    return T(zh, en)


# ---------------------------------------------------------------- 缓存

def quota_dir():
    return xc.data_dir() / "quota"


def cache_path(vendor):
    return quota_dir() / f"{vendor}.json"


def read_cache(vendor):
    d = xc.read_json(cache_path(vendor))
    return d if isinstance(d, dict) else {}


def write_cache(vendor, rec):
    xc.write_json(cache_path(vendor), rec)


def _newer(a, b):
    """a 比 b 新（b 没有也算）。"""
    ta = parse_time((a or {}).get("fetched_at"))
    tb = parse_time((b or {}).get("fetched_at"))
    return ta is not None and (tb is None or ta > tb)


def snapshot(max_age=None):
    """读缓存（不起进程）。见模块说明。max_age：只要这么多秒以内读到的。"""
    out, now = {}, _now()
    for v in VENDORS:
        rec = read_cache(v)
        if not rec:
            continue
        t = parse_time(rec.get("fetched_at"))
        age = (now - t).total_seconds() if t else None
        if max_age is not None and (age is None or age < -60 or age > max_age):
            continue
        windows = []
        for w in rec.get("windows") or []:
            if not isinstance(w, dict):
                continue
            try:
                rem = float(w.get("remaining_percent"))
            except (TypeError, ValueError):
                continue
            w = dict(w)
            r = parse_time(w.get("resets_at_iso"))
            w["reset_passed"] = bool(r and r <= now)
            w["reported_percent"] = rem
            w["remaining_percent"] = 100.0 if w["reset_passed"] else rem
            w["label"] = window_label(w)
            windows.append(w)
        out[v] = {"vendor": v, "name": NAMES[v], "source": rec.get("source"), "fetched_at": rec.get("fetched_at"),
                  "age": round(age) if age is not None else None, "plan": rec.get("plan"), "error": rec.get("error"),
                  "windows": windows,
                  "lowest": min(windows, key=lambda w: w["remaining_percent"]) if windows else None}
    return out


# ---------------------------------------------------------------- Codex：对话记录里的 rate_limits

def _codex_windows(rl, t):
    windows = []
    for key in ("primary", "secondary"):
        w = rl.get(key)
        if not isinstance(w, dict) or w.get("used_percent") is None:
            continue
        resets = w.get("resets_at")
        if resets is None and w.get("resets_in_seconds") is not None:  # 旧版 Codex
            resets = t.timestamp() + float(w["resets_in_seconds"])
        windows.append(_window(_name_for(w.get("window_minutes"), key), 100 - float(w["used_percent"]),
                               parse_time(resets), w.get("window_minutes")))
    return windows


def codex_from_rollouts(limit=ROLLOUT_SCAN):
    """最近 limit 个 rollout 里最新一条带 rate_limits 的 token_count 事件；没有返回 None。只读文件。"""
    files = []
    for p in xt.codex_rollouts():  # 归档的和压缩过的（.zst）旧记录不看
        if p.suffix != ".jsonl" or "archived_sessions" in p.parts:
            continue
        try:
            files.append((p.stat().st_mtime, str(p)))
        except OSError:
            pass
    files.sort(reverse=True)
    best = {}  # "codex" / "any" -> (time, rate_limits)
    for mtime, p in files[:limit]:
        if "codex" in best and best["codex"][0].timestamp() > mtime + 5:
            break  # 更早改过的文件里不会有更新的事件
        try:
            fh = open(p, encoding="utf-8", errors="ignore")
        except OSError:
            continue
        with fh:
            for line in fh:
                if '"token_count"' not in line or '"rate_limits"' not in line:
                    continue
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                pl = d.get("payload") if isinstance(d, dict) else None
                rl = pl.get("rate_limits") if isinstance(pl, dict) else None
                if not isinstance(rl, dict) or pl.get("type") != "token_count":
                    continue
                t = parse_time(d.get("timestamp")) or datetime.fromtimestamp(mtime, timezone.utc)
                for k in (("codex", "any") if rl.get("limit_id") in (None, "codex") else ("any",)):
                    if k not in best or t >= best[k][0]:
                        best[k] = (t, rl)
    t, rl = best.get("codex") or best.get("any") or (None, None)
    windows = _codex_windows(rl, t) if rl else []
    if not windows:
        return None
    rec = {"fetched_at": iso(t), "source": "codex-rollout", "windows": windows}
    if rl.get("plan_type"):
        rec["plan"] = str(rl["plan_type"])
    return rec


# ---------------------------------------------------------------- Antigravity：agy usage

def _agy_window_from_label(label):
    s = str(label or "").lower()
    if "five hour" in s or "5h" in s or "5-hour" in s or "5 hour" in s:
        return "5h", 300
    if "week" in s:
        return "weekly", 10080
    if "daily" in s or "day" in s:
        return "daily", 1440
    return str(label or "?"), None


def parse_agy_usage(text):
    """agy usage 的输出（--output-format json，或旧版的制表符分隔文字）-> 窗口列表；认不出返回 []。"""
    windows = []
    try:
        d = json.loads(text)
    except (TypeError, ValueError):
        d = None
    if isinstance(d, dict):
        groups = ((d.get("command") or {}).get("data") or {}).get("groups")
        for g in groups if isinstance(groups, list) else []:
            if not isinstance(g, dict):
                continue
            for b in g.get("buckets") or []:
                if not isinstance(b, dict) or b.get("remaining_fraction") is None:
                    continue
                win = str(b.get("window") or "")
                name, minutes = {"5h": ("5h", 300), "weekly": ("weekly", 10080)}.get(win) or \
                    _agy_window_from_label(b.get("name") or win)
                windows.append(_window(name, float(b["remaining_fraction"]) * 100, parse_time(b.get("reset_time")),
                                       minutes, g.get("name")))
        if windows:
            return windows
        text = d.get("response") or ""
    for line in str(text or "").splitlines():
        cols = line.split("\t")
        if len(cols) != 4:
            continue
        group, label, pct, reset = cols
        m = re.match(r"\s*([\d.]+)\s*%", pct)
        if not m:
            continue
        name, minutes = _agy_window_from_label(label)
        windows.append(_window(name, float(m.group(1)), parse_time(reset.strip()), minutes, group.strip() or None))
    return windows


def agy_from_usage(timeout=60):
    """起一次 agy usage（不调用模型）。返回 (rec, 出错说明)。"""
    exe = xc.find_bin("agy")
    if not exe:
        return None, T("没装 Antigravity CLI（agy）。", "The Antigravity CLI (agy) is not installed.")
    t0, err = _now(), ""
    for cmd in ([exe, "usage", "--output-format", "json"], [exe, "usage"]):  # 后一个给不认 JSON 输出的旧版
        p = xc.run(cmd, "", xc.child_env(), str(xc.home()), timeout)
        if p is None:
            return None, T(f"agy usage 超过 {timeout} 秒没返回。", f"agy usage did not answer within {timeout} s.")
        if p.returncode == 0:
            windows = parse_agy_usage(p.stdout)
            if windows:
                return {"fetched_at": iso(t0), "source": "agy-usage", "windows": windows}, ""
        err = xc.tail(p.stderr or p.stdout, 300) or T("agy usage 没给出额度。", "agy usage returned no quota.")
    if re.search(r"log ?in|auth|sign", err, re.I):
        err += T("\n→ 在终端运行一次 agy，按提示登录。", "\n→ Run agy once in a terminal and sign in.")
    return None, err


# ---------------------------------------------------------------- CodexBar（可选）

def codexbar_cli():
    """CodexBar 命令行的位置；装在别处时用环境变量 CROSS_AI_CODEXBAR 指定。"""
    return Path(os.environ.get("CROSS_AI_CODEXBAR") or CODEXBAR_DEFAULT)


CODEXBAR_CLI = codexbar_cli()


def codexbar_history_dir():
    return xc.home() / "Library" / "Application Support" / "com.steipete.codexbar" / "history"


def codexbar_from_history(vendor):
    """CodexBar 菜单栏应用自己记下的历史（macOS，只读文件，不起进程）。格式不认识就返回 None。"""
    d = xc.read_json(codexbar_history_dir() / f"{CODEXBAR_PROVIDER[vendor]}.json")
    if not isinstance(d, dict):
        return None
    accounts = d.get("accounts") if isinstance(d.get("accounts"), dict) else {}
    key = d.get("preferredAccountKey")
    series = accounts.get(key) if key in accounts else (next(iter(accounts.values())) if len(accounts) == 1 else None)
    if not isinstance(series, list) or not series:
        series = d.get("unscoped")
    if not isinstance(series, list):
        return None
    windows, latest = [], None
    for s in series:
        if not isinstance(s, dict):
            continue
        entries = [(parse_time(e.get("capturedAt")), e) for e in s.get("entries") or []
                   if isinstance(e, dict) and isinstance(e.get("usedPercent"), (int, float))]
        entries = [x for x in entries if x[0]]
        if not entries:
            continue
        cap, e = max(entries, key=lambda x: x[0])
        windows.append(_window(_name_for(s.get("windowMinutes"), s.get("name")), 100 - float(e["usedPercent"]),
                               parse_time(e.get("resetsAt")), s.get("windowMinutes")))
        latest = cap if latest is None or cap > latest else latest
    if not windows:
        return None
    return {"fetched_at": iso(latest), "source": "codexbar", "windows": windows}


def parse_codexbar_json(text, provider):
    """CodexBar 命令行 usage --format json 的输出 -> rec；认不出返回 None。"""
    try:
        d = json.loads(text)
    except (TypeError, ValueError):
        start = min([i for i in (str(text or "").find("["), str(text or "").find("{")) if i >= 0] or [-1])
        try:
            d = json.loads(text[start:]) if start >= 0 else None
        except ValueError:
            d = None
    for it in d if isinstance(d, list) else [d]:
        if not isinstance(it, dict) or (it.get("provider") and it.get("provider") != provider):
            continue
        u = it.get("usage") if isinstance(it.get("usage"), dict) else {}
        windows, seen = [], set()
        for key in ("primary", "secondary", "tertiary"):
            w = u.get(key)
            if not isinstance(w, dict) or not isinstance(w.get("usedPercent"), (int, float)):
                continue
            name = _name_for(w.get("windowMinutes"), key)
            name = name + "#2" if name in seen else name
            seen.add(name)
            windows.append(_window(name, 100 - float(w["usedPercent"]), parse_time(w.get("resetsAt")), w.get("windowMinutes")))
        if windows:
            return {"fetched_at": iso(parse_time(u.get("updatedAt")) or _now()), "source": "codexbar-cli", "windows": windows}
    return None


def codexbar_from_cli(vendor, timeout=90):
    """让 CodexBar 命令行现读（会起进程，慢）。返回 (rec, 出错说明)。"""
    exe = codexbar_cli()
    if not exe.exists():
        return None, T("没装 CodexBar（macOS：brew install --cask codexbar）。",
                       "CodexBar is not installed (macOS: brew install --cask codexbar).")
    provider = CODEXBAR_PROVIDER[vendor]
    cmd = [str(exe), "usage", "--provider", provider, "--format", "json", "--no-color"]
    if provider in ("codex", "claude"):
        cmd += ["--source", "cli"]
    p = xc.run(cmd, "", xc.child_env(), str(xc.home()), timeout)
    if p is None:
        return None, T("CodexBar 超时没返回。", "CodexBar timed out.")
    rec = parse_codexbar_json(p.stdout, provider)
    if rec:
        return rec, ""
    return None, xc.tail(p.stderr or p.stdout, 300) or T("CodexBar 没给出额度。", "CodexBar returned no quota.")


# ---------------------------------------------------------------- Claude：状态栏交来的 rate_limits

_CLAUDE_KEYS = {"five_hour": ("5h", 300), "seven_day": ("weekly", 10080), "spend_limit": ("spend", None)}


def claude_from_statusline(data):
    rl = data.get("rate_limits") if isinstance(data, dict) else None
    if not isinstance(rl, dict):
        return None
    windows = []
    for key, w in rl.items():
        if not isinstance(w, dict) or not isinstance(w.get("used_percentage"), (int, float)):
            continue
        name, minutes = _CLAUDE_KEYS.get(key, (key, None))
        windows.append(_window(name, 100 - float(w["used_percentage"]), parse_time(w.get("resets_at")), minutes,
                               period=w.get("period") if isinstance(w.get("period"), str) else None))
    return {"fetched_at": iso(_now()), "source": "statusline", "windows": windows} if windows else None


# ---------------------------------------------------------------- refresh

def _refresh_claude(force, claude_cli):
    cache, err = read_cache("claude"), ""
    cands = [codexbar_from_history("claude")]
    if claude_cli:
        rec, err = codexbar_from_cli("claude")
        cands.append(rec)
    best = cache if cache.get("windows") else None
    for rec in cands:
        if rec and _newer(rec, best):
            best = rec
    if best is not None and best is not cache:
        write_cache("claude", best)
    return err


def _refresh_codex(force, claude_cli):
    cache = read_cache("codex")
    best = cache if cache.get("windows") else None
    for rec in (codex_from_rollouts(), codexbar_from_history("codex")):
        if rec and _newer(rec, best):
            best = rec
    if best is not None and best is not cache:
        write_cache("codex", best)
    return ""


def _refresh_agy(force, claude_cli):
    cache = read_cache("agy")
    last = parse_time(cache.get("tried_at") or cache.get("fetched_at"))
    if not force and last and (_now() - last).total_seconds() < AGY_TTL:
        return ""
    with xc.locked(quota_dir() / ".agy.lock") as ok:
        if not ok:  # 别的进程正在读
            return ""
        tried = iso(_now())
        rec, err = agy_from_usage()
        if not rec:
            cb = codexbar_from_history("agy")
            rec = dict(cb, error=err) if cb and _newer(cb, cache if cache.get("windows") else None) else None
        rec = dict(rec or {k: v for k, v in cache.items() if k != "error"}, tried_at=tried)
        if err:
            rec["error"] = rec.get("error") or err
        write_cache("agy", rec)
        return err


_REFRESHERS = {"claude": _refresh_claude, "codex": _refresh_codex, "agy": _refresh_agy}


def refresh(vendors=None, force=False, claude_cli=False):
    """重新读各家额度、写缓存，返回 snapshot()。不抛异常。
    Codex 只读文件，每次都重读；Antigravity 要起 agy usage，force=False 时 10 分钟内不重复起；
    Claude 读 CodexBar 的记录，claude_cli=True 时再让 CodexBar 命令行现读。"""
    errors, targets = {}, []
    if isinstance(vendors, str):
        vendors = vendors.split(",")
    for name in vendors or VENDORS:
        v = _ALIASES.get(str(name).strip().lower())  # 不认识的名字跳过
        if v and v not in targets:
            targets.append(v)
    for v in targets:
        try:
            err = _REFRESHERS[v](force, claude_cli)
        except Exception as e:  # 一家读坏了不影响另外两家
            err = f"{type(e).__name__}: {e}"
        if err:
            errors[v] = err
    snap = snapshot()
    for v, err in errors.items():
        snap.setdefault(v, {"vendor": v, "name": NAMES[v], "source": None, "fetched_at": None, "age": None,
                            "plan": None, "windows": [], "lowest": None})["error"] = err
    return snap


# ---------------------------------------------------------------- 额度紧张的提醒

def warn_threshold():
    try:
        return float(xc.load_config().get("quota_warn_percent", DEFAULT_WARN))
    except (TypeError, ValueError):
        return float(DEFAULT_WARN)


def confirmed_lowest(snap, vendor, *, group_only=False):
    """Return headroom only if every relevant window has a current observation."""
    info = snap.get(vendor) or {}
    windows = info.get("windows") or []
    if vendor == "agy" and group_only:
        windows, _ = group_split(windows, agy_quota_group())
    if (not windows or info.get("error") or
            any(w.get("reset_passed") or not 0 <= w["remaining_percent"] <= 100 for w in windows)):
        return None
    return min(windows, key=lambda w: w["remaining_percent"])


def best_vendor(snap, exclude=()):
    """最紧的窗口也最宽裕的一家：(vendor, 剩余百分比)；没有数据返回 None。"""
    cands = [(v, info["lowest"]["remaining_percent"]) for v, info in snap.items()
             if v in VENDORS and v not in exclude and confirmed_lowest(snap, v)]
    return max(cands, key=lambda x: x[1]) if cands else None


def agy_quota_group():
    """额度提醒看 Antigravity 哪一组模型（配置 agy_quota_group，默认 Gemini；空字符串 / null 表示全部一起看）。"""
    g = xc.load_config().get("agy_quota_group", DEFAULT_AGY_GROUP)
    return str(g).strip() if g else ""


def group_split(windows, group):
    """按模型分组拆开 Antigravity 的窗口：(组名包含 group 的窗口, {其余各组的组名: 该组最紧的窗口})。
    group 为空、或者没有一个窗口对得上（组名改了）时，所有窗口都算要看的，其余为空。"""
    windows = [w for w in windows or [] if isinstance(w, dict)]
    g = str(group or "").strip().lower()
    mine = [w for w in windows if g and g in str(w.get("group") or "").lower()]
    if not mine:
        return windows, {}
    others = {}
    for w in windows:
        if g in str(w.get("group") or "").lower():
            continue
        name = str(w.get("group") or "")
        if name not in others or w["remaining_percent"] < others[name]["remaining_percent"]:
            others[name] = w
    return mine, others


def judged_lowest(snap, v):
    """提醒时拿来判断的那个窗口：一般是这家最紧的窗口；Antigravity 只在 agy_quota_group 那组里找。"""
    info = snap.get(v) or {}
    if v != "agy":
        return info.get("lowest")
    mine, _ = group_split(info.get("windows"), agy_quota_group())
    return min(mine, key=lambda w: w["remaining_percent"]) if mine else None


def _group_alternatives(snap, thr):
    """Antigravity 里别的模型组还剩多少（换个模型接着用），一句话；没有别的组返回 ("", "")。"""
    _, others = group_split((snap.get("agy") or {}).get("windows"), agy_quota_group())
    zh, en = [], []
    for name, w in others.items():
        if any(win.get("group", "") == name and win.get("reset_passed")
               for win in snap["agy"]["windows"]):
            continue
        gzh, gen = _GROUP_LABELS.get(name, (name or "?", name or "?"))
        pct = _pct(w["remaining_percent"])
        roomy = w["remaining_percent"] > thr
        zh.append(f"agy 里的 {gzh}还剩 {pct}" + ("，可以换用" if roomy else ""))
        en.append(f"in agy, {gen} still have {pct} left" + (" (switching models is an option)" if roomy else ""))
    if not zh:
        return "", ""
    en = "; ".join(en)
    return "；".join(zh) + "。", f" {en[0].upper()}{en[1:]}."


def _note_text(v, low, snap, thr):
    pct, when = _pct(low["remaining_percent"]), _when(low.get("resets_at_iso"))
    zh = f"{MARK} 额度提醒：{NAMES[v]} 的「{low['label']}」额度只剩 {pct}" + (f"（{when} 重置）" if when else "") + "。"
    en = f"{MARK} Quota: {NAMES[v]}'s {low['label']} limit is down to {pct}" + (f" (resets {when})" if when else "") + "."
    if v == "agy":
        azh, aen = _group_alternatives(snap, thr)
        zh, en = zh + azh, en + aen
    others = [(o, window["remaining_percent"]) for o in VENDORS
              if o != v and (window := confirmed_lowest(snap, o, group_only=True))]
    if others:
        zh += "其他家：" + "，".join(f"{NAMES[o]} 剩 {_pct(p)}" for o, p in others) + "。"
        en += " Others: " + ", ".join(f"{NAMES[o]} {_pct(p)} left" for o, p in others) + "."
        best = max(others, key=lambda x: x[1])
        if best[1] > thr:
            zh += f"要换一家接着做，可以建议用户运行 cross-ai transfer --to {best[0]}。"
            en += f" To continue elsewhere, suggest: cross-ai transfer --to {best[0]}."
        else:
            zh += "另外几家也不宽裕。"
            en += " The others are low too."
    else:
        zh += "另外两家的额度用 cross-ai quota 看。"
        en += " Check the others with: cross-ai quota."
    return T(zh, en)


def low_quota_note(host, threshold=None):
    """host 自己最紧的窗口剩余 ≤ 阈值时返回一句提醒，否则 None。只读缓存，不起进程，出错也只返回 None。"""
    try:
        v = vendor_of(host)
        snap = snapshot()
        low = judged_lowest(snap, v)
        thr = warn_threshold() if threshold is None else float(threshold)
        if not low or low["remaining_percent"] > thr:
            return None
        key = f"{low.get('group') or ''}|{low['name']}"
        stamp = low.get("resets_at_iso") or ("day:" + datetime.now().strftime("%Y-%m-%d"))
        path = quota_dir() / "notified.json"
        with xc.locked(quota_dir() / ".notified.lock", wait=0.5) as ok:
            if not ok:
                return None
            state = xc.read_json(path)
            state = state if isinstance(state, dict) else {}
            mine = state.get(v) if isinstance(state.get(v), dict) else {}
            if mine.get(key) == stamp:
                return None
            mine[key] = stamp
            state[v] = mine
            xc.write_json(path, state)
        return _note_text(v, low, snap, thr)
    except Exception:
        return None


# ---------------------------------------------------------------- quota 命令

_HINTS = {
    "claude": ("还没有数据。运行 cross-ai statusline install，之后 Claude Code 刷新状态栏时会顺手把额度交给 cross-ai；"
               "或者在 Claude Code 里输入 /usage。装了 CodexBar 的话，加 --claude 让它现读。",
               "No data yet. Run cross-ai statusline install so Claude Code hands its limits to cross-ai whenever it "
               "refreshes the status line; or type /usage in Claude Code. With CodexBar installed, add --claude."),
    "codex": ("还没有数据：Codex 的对话记录里还没有额度信息（用 Codex 聊一句之后就有）；也可以在 Codex 里输入 /status。",
              "No data yet: no rate limits in the Codex session logs (they appear after one Codex turn); "
              "or type /status in Codex."),
    "agy": ("还没有数据。", "No data yet."),
}


def _window_line(w, thr):
    pct, label = _pct(w["remaining_percent"]), w["label"]
    when = _when(w.get("resets_at_iso"))
    if w.get("reset_passed"):
        return T(f"{label} 已过预计重置时间（{when}），余量待刷新",
                 f"{label} passed the scheduled reset ({when}). Awaiting a fresh reading.")
    if when:
        line = T(f"{label}：剩 {pct}，{when} 重置", f"{label}: {pct} left, resets {when}")
    elif w["remaining_percent"] >= 100:
        line = T(f"{label}：剩 {pct}（还没用过）", f"{label}: {pct} left (unused)")
    else:
        line = T(f"{label}：剩 {pct}", f"{label}: {pct} left")
    return line + (" ⚠" if w["remaining_percent"] <= thr else "")


def render(snap):
    thr, lines = warn_threshold(), []
    for v in VENDORS:
        info = snap.get(v) or {}
        bits = [b for b in (T(*SOURCES[info["source"]]) if info.get("source") in SOURCES else info.get("source"),
                            _ago(info.get("age")), info.get("plan")) if b]
        lines.append(f"== {NAMES[v]}" + (T(f"（{' · '.join(bits)}）", f" ({' · '.join(bits)})") if bits else ""))
        for w in info.get("windows") or []:
            lines.append(_window_line(w, thr))
        if info.get("error"):
            lines.append(T("读取出错：", "Could not read: ") + str(info["error"]))
        if not info.get("windows"):
            lines.append(T(*_HINTS[v]))
        lines.append("")
    best = best_vendor(snap)
    if best and sum(1 for v in VENDORS if confirmed_lowest(snap, v)) >= 2:
        lines.append(T(f"最宽裕：{NAMES[best[0]]}（最紧的窗口也还剩 {_pct(best[1])}）。",
                       f"Most headroom: {NAMES[best[0]]} (its tightest window still has {_pct(best[1])})."))
    return "\n".join(lines).rstrip()


def cmd_quota(args):
    snap = refresh(force=args.refresh, claude_cli=args.claude)
    if args.json:
        print(json.dumps(snap, ensure_ascii=False, indent=1))
    else:
        print(render(snap))


# ---------------------------------------------------------------- statusline 命令

def record_statusline(data):
    """把状态栏 JSON 里的 rate_limits 记进缓存。额度没变时最多每分钟写一次。返回写了没有。"""
    rec = claude_from_statusline(data)
    if not rec:
        return False
    old = read_cache("claude")
    t_old = parse_time(old.get("fetched_at"))
    if (old.get("source") == "statusline" and old.get("windows") == rec["windows"] and t_old
            and (_now() - t_old).total_seconds() < STATUSLINE_WRITE_EVERY):
        return False
    write_cache("claude", rec)
    return True


def compact_line(data):
    """没有原来的状态栏命令时输出的一行：模型 · 上下文 · Claude 各窗口 · 另外两家剩多少。"""
    thr, parts = warn_threshold(), []
    model = data.get("model") if isinstance(data.get("model"), dict) else {}
    if model.get("display_name") or model.get("id"):
        parts.append(str(model.get("display_name") or model.get("id")))
    ctx = (data.get("context_window") or {}).get("used_percentage") if isinstance(data.get("context_window"), dict) else None
    if isinstance(ctx, (int, float)):
        parts.append(T(f"上下文 {ctx:.0f}%", f"ctx {ctx:.0f}%"))
    snap = snapshot()
    live = claude_from_statusline(data)
    if live:
        claude = [dict(w, reset_passed=bool((r := parse_time(w.get("resets_at_iso"))) and r <= _now()))
                  for w in live["windows"]]
    else:
        claude = (snap.get("claude") or {}).get("windows") or []
    for w in claude:
        short = _WIN_SHORT.get(w["name"].replace("#2", ""), w["name"])
        if w.get("reset_passed"):
            parts.append(T(f"{short} 待刷新", f"{short} awaiting data"))
            continue
        p = _pct(w["remaining_percent"]) + (" ⚠" if w["remaining_percent"] <= thr else "")
        parts.append(T(f"{short} 剩 {p}", f"{short} {p} left"))
    for v in ("codex", "agy"):
        low = confirmed_lowest(snap, v)
        if not low and (snap.get(v) or {}).get("windows"):
            parts.append(T(f"{NAMES[v]} 待刷新", f"{NAMES[v]} awaiting data"))
        if low:
            p = _pct(low["remaining_percent"]) + (" ⚠" if low["remaining_percent"] <= thr else "")
            parts.append(T(f"{NAMES[v]} 剩 {p}", f"{NAMES[v]} {p}"))
    return " · ".join(parts) or "cross-ai"


def run_chain(chain, raw):
    """用同一份输入跑用户原来的状态栏命令，返回它的输出；失败返回 None。"""
    sh = os.environ.get("SHELL")
    cmd = [sh, "-c", chain] if sh and os.name != "nt" else chain
    try:
        p = subprocess.run(cmd, shell=isinstance(cmd, str), input=raw, capture_output=True, text=True,
                           timeout=CHAIN_TIMEOUT, env=dict(os.environ, **{CHAIN_ENV: "1"}))
    except (subprocess.TimeoutExpired, OSError):
        return None
    if p.returncode != 0 and not (p.stdout or "").strip():
        return None
    return p.stdout


def claude_settings_path():
    p = xc.home() / ".claude" / "settings.json"
    return p.resolve() if p.is_symlink() else p  # 是链接就改它指向的文件，链接本身留着


def statusline_home():
    """状态栏要写到哪个数据目录：环境变量 CROSS_AI_HOME，没设就看同步钩子用的（ai_sync.py install --home 写进钩子命令的）。
    和默认的 ~/.cross-ai 一样就返回 None（命令里不用写）。"""
    home = os.environ.get("CROSS_AI_HOME") or xc.hook_home()
    if not home:
        return None
    home = os.path.abspath(os.path.expanduser(home))
    return None if os.path.realpath(home) == os.path.realpath(xc.home() / ".cross-ai") else home


def statusline_command(home=None):
    """home：数据目录（和同步钩子同一个；钩子读 <home>/quota/claude.json），写成 /usr/bin/env CROSS_AI_HOME=… 放在最前面。"""
    script = Path(__file__).resolve().parent / "cross_ai.py"
    cmd = f"{shlex.quote(sys.executable)} -I {shlex.quote(str(script))} statusline"
    if home:
        env = "/usr/bin/env" if os.name != "nt" else "env"
        return f"{env} {shlex.quote('CROSS_AI_HOME=' + str(home))} {cmd}"
    return cmd


def is_ours(sl):
    return isinstance(sl, dict) and bool(OURS_RE.search(str(sl.get("command") or "")))


def _read_strict(path, what):
    if not path.exists():
        return {}
    try:
        d = json.loads(path.read_text(encoding="utf-8") or "{}")
    except (OSError, ValueError):
        d = None
    if not isinstance(d, dict):
        xc.die(T(f"{what} {path} 不是合法的 JSON 对象，先手动修好再试。", f"{what} {path} is not a valid JSON object; fix it first."))
    return d


def _save_config(updates):
    cfg = _read_strict(xc.config_path(), T("配置文件", "Config file"))
    for k, v in updates.items():
        if v is _DELETE:
            cfg.pop(k, None)
        else:
            cfg[k] = v
    xc.write_json(xc.config_path(), cfg)


def _backup(path):
    if not path.exists():
        return None
    stem, n = path.name + f".bak-cross-ai-{datetime.now():%Y%m%d%H%M%S}", 0
    b = path.with_name(stem)
    while b.exists():  # 同一秒里装了又卸：不覆盖前一份备份
        n += 1
        b = path.with_name(f"{stem}-{n}")
    shutil.copy2(path, b)
    return b


def statusline_install():
    home = statusline_home()
    if home:  # 原来的状态栏命令（statusline_chain）也记进那个目录的配置：状态栏是在那边读配置的
        os.environ["CROSS_AI_HOME"] = home
    path = claude_settings_path()
    data = _read_strict(path, "Claude Code settings")
    cur = data.get("statusLine")
    if is_ours(cur):
        if cur.get("command") != statusline_command(home):
            new = dict(cur, command=statusline_command(home))
            data["statusLine"] = new
            bak = _backup(path)
            xc.write_json(path, data, indent=2)
            print(T(f"Claude Code 的状态栏已经是 cross-ai statusline；已更新命令（数据目录 {home or xc.data_dir()}）：{path}",
                    f"The Claude Code status line already runs cross-ai statusline; updated its command (data dir "
                    f"{home or xc.data_dir()}): {path}"))
            if bak:
                print(T(f"原文件备份在 {bak}", f"Backup: {bak}"))
            return
        print(T("Claude Code 的状态栏已经是 cross-ai statusline，不用再装。", "The Claude Code status line already runs cross-ai statusline."))
        return
    updates = {"statusline_prev": cur if cur else None}
    chain = cur.get("command") if isinstance(cur, dict) else None
    if isinstance(chain, str) and chain.strip():
        updates["statusline_chain"] = chain.strip()
    new = dict(cur) if isinstance(cur, dict) else {}
    new.update(type="command", command=statusline_command(home))
    data["statusLine"] = new
    _save_config(updates)  # 先记下原来的命令再改 settings：中途出错也找得回来
    bak = _backup(path)
    xc.write_json(path, data, indent=2)
    print(T(f"已把 Claude Code 的状态栏设成 cross-ai statusline：{path}", f"Claude Code status line set to cross-ai statusline: {path}"))
    if home:
        print(T(f"额度记在 {home}（和同步钩子同一个数据目录）", f"Limits are recorded in {home} (the same data dir as the sync hooks)"))
    if bak:
        print(T(f"原文件备份在 {bak}", f"Backup: {bak}"))
    if updates.get("statusline_chain"):
        print(T("原来的状态栏命令照常显示（记在 cross-ai 配置的 statusline_chain 里）。",
                "Your previous status line command still shows (saved as statusline_chain in the cross-ai config)."))
    print(T("Claude Code 命令行下次刷新状态栏时开始记录额度；撤销：cross-ai statusline uninstall",
            "Limits are recorded from the next status line refresh in the Claude Code CLI. Undo: cross-ai statusline uninstall"))


def statusline_uninstall():
    home = statusline_home()
    if home:  # install 把原来的命令记在这个目录的配置里
        os.environ["CROSS_AI_HOME"] = home
    path = claude_settings_path()
    data = _read_strict(path, "Claude Code settings")
    cur = data.get("statusLine")
    cfg = _read_strict(xc.config_path(), T("配置文件", "Config file"))
    if not is_ours(cur):
        print(T("Claude Code 现在的状态栏不是 cross-ai 装的，没有改动。", "The current Claude Code status line was not installed by cross-ai; nothing changed."))
        return
    if "statusline_prev" in cfg:
        prev = cfg["statusline_prev"]
    else:
        prev = {"type": "command", "command": cfg["statusline_chain"]} if cfg.get("statusline_chain") else None
    if isinstance(prev, dict) and prev:
        data["statusLine"] = prev
    else:
        data.pop("statusLine", None)
    bak = _backup(path)
    xc.write_json(path, data, indent=2)
    _save_config({"statusline_prev": _DELETE, "statusline_chain": _DELETE})
    print(T(f"已恢复 Claude Code 原来的状态栏设置：{path}", f"Restored the previous Claude Code status line: {path}"))
    if bak:
        print(T(f"改之前的文件备份在 {bak}", f"Backup: {bak}"))


def cmd_statusline(args):
    if args.action == "install":
        return statusline_install()
    if args.action == "uninstall":
        return statusline_uninstall()
    raw = "" if sys.stdin is None or sys.stdin.isatty() else sys.stdin.read()
    try:
        data = json.loads(raw) if raw.strip() else {}
    except ValueError:
        data = {}
    data = data if isinstance(data, dict) else {}
    try:
        record_statusline(data)
    except Exception:  # 状态栏不能因为缓存写不了就不显示
        pass
    chain = xc.load_config().get("statusline_chain")
    chain = chain.strip() if isinstance(chain, str) else ""  # 写错类型（对象、数字）当没配，不拿去当命令跑
    if chain and not os.environ.get(CHAIN_ENV) and not OURS_RE.search(chain):
        out = run_chain(chain, raw)
        if out is not None:
            sys.stdout.write(out)
            sys.stdout.flush()
            return
    try:
        line = compact_line(data)
    except Exception:
        line = "cross-ai"
    print(line, flush=True)


# ---------------------------------------------------------------- 注册命令

def register(sub):
    q = sub.add_parser("quota", help=T("看 Claude / Codex / Antigravity 的剩余额度", "Show remaining quota for Claude / Codex / Antigravity"))
    q.add_argument("--json", action="store_true", help=T("输出 JSON", "Print JSON"))
    q.add_argument("--refresh", action="store_true",
                   help=T("马上重新读（Antigravity 平时 10 分钟内只读一次）", "Re-read now (Antigravity is otherwise read at most every 10 min)"))
    q.add_argument("--claude", action="store_true",
                   help=T("另外让 CodexBar 命令行现读 Claude 额度（慢）", "Also ask the CodexBar CLI for Claude limits (slow)"))
    q.set_defaults(func=cmd_quota)
    s = sub.add_parser("statusline", help=T("给 Claude Code 当状态栏命令（顺手记下 Claude 额度）；install / uninstall 装进或移出",
                                            "Claude Code status line command that records Claude limits; install / uninstall"))
    s.add_argument("action", nargs="?", choices=["install", "uninstall"],
                   help=T("不写：从标准输入读状态栏 JSON；install / uninstall：改 ~/.claude/settings.json（先备份）",
                          "omit: read status line JSON from stdin; install / uninstall: edit ~/.claude/settings.json (backed up first)"))
    s.set_defaults(func=cmd_statusline)
