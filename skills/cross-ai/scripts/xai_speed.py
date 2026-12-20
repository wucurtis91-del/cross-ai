"""输出速度（tok/s）：cross-ai 调别家时，边读对方的输出边计时。

口径照 Antigravity 的 agy-powertools 插件（resolveRequestSpeed），和 QuotaIsland 岛上显示的一致：
每次模型请求的「输出 token ÷ 出字时长」。知道流式时长（第一个字到最后一个字）、它不短于 0.5 秒、输出不少于
20 个 token、又不是「憋了半天最后一下吐出来」时用流式时长（不算等首字）；否则用整段时长。

- Claude（claude -p --output-format stream-json --verbose --include-partial-messages）：每次请求的开始
  （system/status requesting）、第一段内容、message_delta 里的输出 token、message_stop 都按收到那一行的时间算，
  是流式时长。
- Codex（codex exec --json）：只在整轮结束时给一次用量，没有首字时间，只能算整段：整轮时长减去跑命令、
  调工具的时间（含等首字，数会偏低）。
- Antigravity（agy --print）：调完读它自己的对话库（gen_metadata：首字、流式时长、输出 token），和插件同一份数据。

cross-ai 调 Claude（--no-session-persistence）、Codex（--ephemeral）时那家不落盘，QuotaIsland 读不到会话记录，
所以每次请求收完就把速度写进 <数据目录>/speed/<家>-<会话号>.json（只有计时和 token 数，没有对话内容），
QuotaIsland 读它显示在岛上。调用结束时 cross-ai 的结果行里也带上速度。只用 Python 标准库。
"""
import json
import os
import shutil
import sqlite3
import tempfile
import time
from pathlib import Path

import xai_common as xc

KEEP_SECONDS = 24 * 3600  # 速度记录留一天
MAX_SAMPLES = 200
MIN_MS = 50


def resolve(out, ttft_ms=None, streaming_ms=None, duration_ms=None, at=None):
    """一次请求的速度：{"at", "out", "tps", "streamed", "ms"}；算不出返回 None。"""
    try:
        out = int(out or 0)
    except (TypeError, ValueError):
        return None
    if out <= 0:
        return None

    def ok(v, positive=False):
        if v is None:
            return None
        try:
            v = float(v)
        except (TypeError, ValueError):
            return None
        return v if v == v and v != float("inf") and (v > 0 if positive else v >= 0) else None

    ttft, streaming, whole = ok(ttft_ms), ok(streaming_ms), ok(duration_ms, True)
    if whole is None and ttft is not None and streaming is not None:
        whole = ttft + streaming
    buffered = (streaming is not None and whole and streaming < 1500 and streaming / whole < 0.06 and out >= 500)
    streamed = (streaming or 0) >= 500 and out >= 20 and not buffered
    ms = streaming if streamed else whole
    if not ms or ms < MIN_MS:  # 不到 50 毫秒不是真的在出字（测试里的假命令行、读错的时间）
        return None
    return {"at": round(at if at is not None else time.time(), 3), "out": out,
            "tps": round(out * 1000 / ms, 1), "streamed": bool(streamed), "ms": round(ms)}


def summarize(samples, window=30):
    """{"latest", "streamed", "avg", "peak", "requests"}；一次都没有返回 None。"""
    recent = [s for s in (samples or [])][-window:]
    if not recent:
        return None
    big = [s for s in recent if s["out"] >= 20]
    last = big[-1] if big else recent[-1]
    tokens = sum(s["out"] for s in recent)
    ms = sum(s["ms"] for s in recent)
    peaks = [s["tps"] for s in recent if s["out"] >= 100 and s["ms"] >= 3000]
    return {"latest": last["tps"], "streamed": last["streamed"],
            "avg": round(tokens * 1000 / ms, 1) if ms > 0 else None,
            "peak": max(peaks) if peaks else None, "requests": len(recent)}


def fmt(tps):
    return str(int(round(tps))) if tps >= 100 else f"{tps:.1f}"


def footer_text(summary):
    """结果行里的一段，比如「43.1 tok/s」「平均 40.2 tok/s（含等首字）」。"""
    if not summary:
        return ""
    if summary["requests"] > 1 and summary.get("avg"):
        s = xc.T(f"平均 {fmt(summary['avg'])} tok/s", f"avg {fmt(summary['avg'])} tok/s")
    else:
        s = f"{fmt(summary['latest'])} tok/s"
    if not summary["streamed"]:
        s += xc.T("（含等首字）", " (incl. wait for first token)")
    return s


def speed_dir():
    return xc.data_dir() / "speed"


class Recorder:
    """一次调用的速度：收集每次请求，知道会话号后每收完一次就写一份记录给 QuotaIsland。"""

    def __init__(self, agent, write=True):
        self.agent, self.session, self.samples, self.write_files = agent, None, [], write
        self._pruned = False

    def add(self, sample):
        if not sample:
            return
        self.samples.append(sample)
        del self.samples[:-MAX_SAMPLES]
        self.flush()

    def flush(self):
        if not (self.write_files and self.session and self.samples):
            return
        name = "".join(c for c in f"{self.agent}-{self.session}" if c.isalnum() or c in "-_.")[:120]
        if not name:
            return
        d = speed_dir()
        try:
            d.mkdir(parents=True, exist_ok=True)
            tmp = d / f".{name}.{os.getpid()}.tmp"
            tmp.write_text(json.dumps({"v": 1, "agent": self.agent, "session": self.session,
                                       "updated": round(time.time(), 3), "samples": self.samples},
                                      ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, d / f"{name}.json")
        except OSError:
            return
        if not self._pruned:
            self._pruned = True
            prune(d)

    def summary(self):
        return summarize(self.samples)


def prune(d=None, now=None):
    """删掉一天前的速度记录。"""
    d = d or speed_dir()
    now = now or time.time()
    try:
        for p in d.iterdir():
            if p.suffix in (".json", ".tmp") and now - p.stat().st_mtime > KEEP_SECONDS:
                p.unlink()
    except OSError:
        pass


class ClaudeStream:
    """读 claude -p --output-format stream-json --verbose --include-partial-messages 的每一行。"""

    def __init__(self, recorder):
        self.rec = recorder
        self.result = None
        self._sent = self._first = None
        self._out = 0

    def feed(self, line, t):
        try:
            d = json.loads(line)
        except (ValueError, TypeError):
            return
        if not isinstance(d, dict):
            return
        kind = d.get("type")
        if kind == "result":
            self.result = d
            return
        if d.get("session_id") and not self.rec.session:
            self.rec.session = str(d["session_id"])
        if kind == "system" and d.get("subtype") == "status" and d.get("status") == "requesting":
            self._sent, self._first, self._out = t, None, 0
            return
        if kind != "stream_event" or d.get("parent_tool_use_id"):
            return
        ev = d.get("event") or {}
        et = ev.get("type")
        if et == "message_start":
            if self._sent is None:
                self._sent = t
            self._first, self._out = None, 0
        elif et in ("content_block_start", "content_block_delta"):
            if self._first is None:
                self._first = t
        elif et == "message_delta":
            self._out = xc.as_int((ev.get("usage") or {}).get("output_tokens")) or self._out
        elif et == "message_stop":
            sent, first = self._sent, self._first
            if sent is not None:
                ttft = (first - sent) * 1000 if first is not None else None
                streaming = (t - first) * 1000 if first is not None else None
                self.rec.add(resolve(self._out, ttft, streaming, (t - sent) * 1000, at=t))
            self._sent = self._first = None
            self._out = 0


class CodexStream:
    """读 codex exec --json 的每一行。只有整轮的用量，扣掉跑命令、调工具的时间算整段速度。"""

    TOOL_ITEMS = ("command_execution", "mcp_tool_call", "web_search", "file_change", "collab_tool_call")

    def __init__(self, recorder):
        self.rec = recorder
        self.usage = None
        self.items = []
        self._start = None
        self._tool_ms = 0.0
        self._open = {}

    def feed(self, line, t):
        try:
            d = json.loads(line)
        except (ValueError, TypeError):
            return
        if not isinstance(d, dict):
            return
        kind = d.get("type")
        if kind == "thread.started" and d.get("thread_id"):
            self.rec.session = str(d["thread_id"])
        elif kind == "turn.started":
            self._start, self._tool_ms, self._open = t, 0.0, {}
        elif kind in ("item.started", "item.completed"):
            item = d.get("item") or {}
            if kind == "item.completed":
                self.items.append(item)
            if item.get("type") in self.TOOL_ITEMS and item.get("id"):
                if kind == "item.started":
                    self._open[item["id"]] = t
                elif item["id"] in self._open:
                    self._tool_ms += (t - self._open.pop(item["id"])) * 1000
        elif kind == "turn.completed":
            self.usage = d.get("usage") or {}
            if self._start is not None:
                ms = (t - self._start) * 1000 - self._tool_ms
                self.rec.add(resolve(self.usage.get("output_tokens"), duration_ms=ms, at=t))
            self._start = None


# ---------------------------------------------------------------- Antigravity 对话库

def _varint(b, i):
    r = s = 0
    while i < len(b) and s < 64:
        c = b[i]
        i += 1
        r |= (c & 0x7F) << s
        if not c & 0x80:
            return r, i
        s += 7
    raise ValueError("bad varint")


def _fields(b):
    out, i = {}, 0
    while i < len(b):
        key, i = _varint(b, i)
        field, wire = key >> 3, key & 7
        if wire == 0:
            v, i = _varint(b, i)
        elif wire == 2:
            n, i = _varint(b, i)
            if n > len(b) - i:
                raise ValueError("bad length")
            v, i = bytes(b[i:i + n]), i + n
        elif wire == 1:
            v, i = None, i + 8
        elif wire == 5:
            v, i = None, i + 4
        else:
            raise ValueError("bad wire type")
        out.setdefault(field, []).append(v)
    return out


def _nested(f, n):
    v = f.get(n)
    return _fields(v[0]) if v and isinstance(v[0], bytes) else {}


def _duration_ms(f, n):
    d = _nested(f, n)
    if not d:
        return None
    return (d.get(1, [0])[0] or 0) * 1000 + (d.get(2, [0])[0] or 0) / 1e6


def agy_generation(blob):
    """gen_metadata 的一行 → (输出 token, 首字毫秒, 流式毫秒)；字段号同 agy-powertools 的 decodeGeneration。"""
    chat = _nested(_fields(blob), 1)
    usage = _nested(chat, 4)
    return (usage.get(3, [0])[0] or 0), _duration_ms(chat, 11), _duration_ms(chat, 12)


def agy_db(conversation):
    if not conversation:
        return None
    for d in (".gemini/antigravity-cli/conversations", ".gemini/antigravity/conversations"):
        p = xc.home() / d / f"{conversation}.db"
        if p.exists():
            return p
    return None


def agy_rows(path, after=-1):
    """对话库里 idx > after 的生成 [(idx, blob)]。正在用的库只读打不开，复制一份再读（不碰原文件）。"""
    if not path:
        return []
    with tempfile.TemporaryDirectory(prefix="cross-ai-speed-") as td:
        copy = Path(td) / "c.db"
        try:
            shutil.copyfile(path, copy)
            wal = Path(str(path) + "-wal")
            if wal.exists():
                shutil.copyfile(wal, str(copy) + "-wal")
            con = sqlite3.connect(str(copy))
            try:
                return con.execute("SELECT idx, data FROM gen_metadata WHERE idx > ? ORDER BY idx", (after,)).fetchall()
            finally:
                con.close()
        except (OSError, sqlite3.Error):
            return []


def agy_last_index(conversation):
    rows = agy_rows(agy_db(conversation))
    return rows[-1][0] if rows else -1


def agy_summary(conversation, after=-1):
    """这次调用（idx > after 的生成）的速度汇总；读不到返回 None。"""
    samples = []
    for _, blob in agy_rows(agy_db(conversation), after):
        try:
            out, ttft, streaming = agy_generation(blob)
        except (ValueError, IndexError, TypeError):
            continue
        s = resolve(out, ttft, streaming)
        if s:
            samples.append(s)
    return summarize(samples)
