"""cross-ai transfer：把一段对话整段转到另一家，在那边接着聊。

    cross-ai transfer --to codex|claude|agy [--from claude|codex|agy] [--session ID|路径] [--cwd DIR]
                      [--dry-run] [--confirm-cost]

- Claude Code → Codex：Codex 官方 app-server 的「导入 Claude Code 对话」（externalAgentConfig/import，SESSIONS）。
  记录里有疑似密钥时，先做一份隐去了密钥的副本（临时放进 ~/.claude/projects），导入副本，导入完就删掉。
- Codex / Antigravity → Claude Code：照 Claude Code 自己的记录格式，在 ~/.claude/projects/<项目文件夹>/<新 ID>.jsonl
  写一段新会话，用 claude --resume 接着聊。工具调用压成一行摘要写进助手的话里，不伪造工具调用。
- Antigravity → Codex：先合成同样的 Claude Code 记录，临时放进 ~/.claude/projects（Codex 只认那里的会话），
  走 Codex 的官方导入，导入完就删掉。
- Claude Code / Codex → Antigravity：Antigravity 没有导入接口。用一次 agy --print 开个新对话，让它读完存好的记录、
  只回 OK，之后用 agy --conversation <ID> 接着聊。这一步花 Antigravity 额度，要加 --confirm-cost。

三家的 skill 文件夹大多是分开的：这段对话用到的 skill 里，目标那家没装或内容不同的，交接卡里会注明（给出 SKILL.md 的位置），
转完也告诉用户，并给出 cross-ai skills sync 的命令（Claude Code → Codex 是原样导入，没有交接卡，只靠这条提示）。

不调用任何模型，除了用户加了 --confirm-cost 的那一次 agy --print。只用 Python 标准库（3.9+）。
"""
import contextlib
import hashlib
import json
import math
import os
import queue
import re
import shutil
import subprocess
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

import xai_cards as xcards
import xai_common as xc
import xai_skills as xs
import xai_transcripts as xt
from xai_common import MARK, T, die, note

VERSION = xc.VERSION
VENDORS = {"claude": "Claude", "codex": "Codex", "agy": "Antigravity"}  # 命令行里的名字 -> xai_transcripts 的 kind
ALIASES = {"claude": "claude", "codex": "codex", "agy": "agy", "antigravity": "agy", "gemini": "agy"}
APPS = {"claude": "Claude Code", "codex": "Codex", "agy": "Antigravity"}
TOOL_MAX = 200  # 每条工具摘要最多这么多字
CAP_BYTES = 400_000  # 合成的记录最多这么大（先丢最早的工具摘要，再丢最早的回合）
LINE_OVERHEAD = 500  # 估算：一行 Claude 记录除正文以外的 JSON 字节数（user 约 350、assistant 约 550，另加 cwd 长度）
SYNTHETIC_MODEL = "<synthetic>"  # Claude Code 自己写「不是模型生成的助手消息」时用的 model 名
FALLBACK_CLAUDE_VERSION = "2.1.0"
AGY_BASE_TOKENS = xc.COST_BASE["agy"]  # Antigravity 每次启动光系统提示就约 3 万 token
AGY_TIMEOUT = 600
KEEP_SEEDS = 20  # DATA/transfers 里最多留几份给 Antigravity 读的记录


# ---------------------------------------------------------------- Claude Code 的项目文件夹名

def claude_project_dir(cwd):
    """cwd 对应的项目文件夹：已有的优先（真实路径和原样路径各算一次），都没有就用真实路径算出的新文件夹。
    文件夹名的算法在 xai_transcripts.claude_project_dirname。"""
    existing = xt.claude_project_dirs(cwd)
    return existing[0] if existing else xt.claude_projects() / xt.claude_project_dirname(os.path.realpath(str(cwd)))


# ---------------------------------------------------------------- 找来源会话

def vendor(name):
    v = ALIASES.get(str(name or "").strip().lower())
    if not v:
        die(T(f"不认识 {name}。可选：codex、claude、agy（antigravity）。",
              f"Unknown vendor {name}. Choose codex, claude or agy (antigravity)."))
    return v


def _vendor_of_path(p):
    """从记录文件的位置猜是哪一家的；猜不出返回 None。"""
    real = os.path.realpath(str(p))

    def under(root):
        root = os.path.realpath(str(root))
        return real == root or real.startswith(root + os.sep)
    if under(xc.home() / ".claude" / "projects"):
        return "claude"
    if under(xc.codex_home()) or p.name.startswith("rollout-"):
        return "codex"
    if under(xc.home() / ".gemini") or p.name == "transcript.jsonl":
        return "agy"
    return "claude" if p.suffix == ".jsonl" else None  # v0.1 兼容：随便放哪儿的 .jsonl 当 Claude 记录


def resolve_source(ref, frm, to, cwd):
    """返回 (来源, listing)。ref 是 --session 的值，frm 是 --from（可能为 None）。"""
    others = [v for v in VENDORS if v != to]
    if ref:
        p = Path(ref).expanduser()
        if ("/" in ref or ref.endswith((".jsonl", ".zst"))) and p.is_file():
            v = frm or _vendor_of_path(p)
            if not v:
                die(T("看不出这个文件是哪一家的记录，加 --from claude|codex|agy。",
                      "Cannot tell which app this transcript belongs to; add --from claude|codex|agy."))
            return v, xt.find_session(VENDORS[v], str(p))
        hits = [(v, s) for v in ([frm] if frm else others) for s in [xt.find_session(VENDORS[v], ref)] if s]
        if len(hits) > 1:
            die(T(f"{ref} 在 {'、'.join(APPS[v] for v, _ in hits)} 里都对得上，加 --from 说明是哪一家的。",
                  f"{ref} matches sessions in {', '.join(APPS[v] for v, _ in hits)}; add --from."))
        if not hits:
            where = APPS[frm] if frm else T("、", ", ").join(APPS[v] for v in others)
            die(T(f"在 {where} 里找不到会话 {ref}（要会话 ID、唯一的开头几位，或记录文件路径）。",
                  f"No session {ref} found in {where} (give a session ID, a unique prefix, or a transcript path)."))
        return hits[0]
    if frm:
        s = current(frm, cwd)
        if not s:
            die(T(f"找不到 {APPS[frm]} 的对话，用 --session 指定。", f"No {APPS[frm]} conversation found; pass --session."))
        return frm, s
    # 没说从哪来：取另外两家里「当前」那段最新的
    cands = [(v, current(v, cwd)) for v in others]
    cands = [(v, s) for v, s in cands if s]
    if not cands:
        die(T("不知道要转哪一段对话：用 --from 说明从哪一家转，或用 --session 给会话 ID。",
              "Not sure which conversation to transfer: pass --from, or --session with a session ID."))
    return max(cands, key=lambda c: c[1]["mtime"])


_PARSED = {}


def parse(kind, listing):
    """xai_transcripts.parse_session，同一个文件只解析一次（大的 Claude 记录要一两秒）。"""
    key = (kind, listing["path"], listing.get("mtime"))
    if key not in _PARSED:
        _PARSED[key] = xt.parse_session(kind, listing)
    return _PARSED[key]


def _interactive(kind, listing):
    """是用户亲自聊的（不是定时任务、不是别的 AI 通过 cross-ai 调的），并且有用户说的话。"""
    try:
        s = parse(kind, listing)
    except (OSError, RuntimeError):
        return False
    return not s["automated"] and any(t["role"] == "user" and t["text"].strip() for t in s["turns"])


def current(v, cwd, scan=10):
    """这一家「当前」的对话：xai_transcripts.current_session（Claude / Codex 按会话环境变量和工作目录找，
    Antigravity 取最新）；找不到或那段不是用户亲自聊的，就取最近 scan 段里最新的一段用户亲自聊的。"""
    kind = VENDORS[v]
    s = xt.current_session(kind, cwd)
    if s and _interactive(kind, s):
        return s
    s = next((x for x in xt.list_sessions(kind)[:scan] if _interactive(kind, x)), None)
    if s and v != "agy":
        note(T(f"没找到当前目录对应的 {APPS[v]} 对话，用最近的一段：{_summary_line(parse(kind, s))}",
               f"No {APPS[v]} conversation for this directory; using the most recent one: {_summary_line(parse(kind, s))}"))
    return s


def target_cwd(value, session):
    if value:
        cwd = str(Path(value).expanduser().resolve())
        if not Path(cwd).is_dir():
            die(T(f"工作目录不存在：{cwd}", f"Directory does not exist: {cwd}"))
        return cwd
    c = session.get("cwd") or ""
    if c and Path(c).expanduser().is_dir():
        return str(Path(c).expanduser().absolute())
    if c:
        note(T(f"原会话的工作目录 {c} 在这台电脑上不存在，改用当前目录。",
               f"The original working directory {c} does not exist here; using the current directory."))
    return os.getcwd()


# ---------------------------------------------------------------- 把会话压成一问一答

def _cut(s, n):
    s = re.sub(r"\s+", " ", str(s or "")).strip()
    return s if len(s) <= n else s[: n - 1] + "…"


def _blob(item):
    return "\n".join(p for p in [item["text"]] + item["tools"] if p)


def _size(item):
    return len(item["text"].encode("utf-8")) + sum(len(t.encode("utf-8")) + 1 for t in item["tools"]) + LINE_OVERHEAD


def items_of(session):
    """session 的回合 -> [{role, ts, text, tools: [一行摘要]}]，去掉系统以用户身份塞进来的和没内容的。"""
    label = T(*xcards.TOOL_LABEL)
    en = xc.lang() == "en"
    key = "summary_en" if en else "summary"
    out = []
    for t in session["turns"]:
        text = (t.get("text") or "").strip()
        if t["role"] == "user" and not xt.is_real_user(text):
            continue
        tools = [_cut(f"{label} {tl.get(key) or tl['summary']}", TOOL_MAX) for tl in t.get("tools") or [] if tl.get("summary")]
        if en:  # 解析时写进正文的标记（[已隐去]、[粘贴内容] 等）是固定的中文，英文模式下换成英文的
            text = xc.en_marks(text)
            tools = [xc.en_marks(x) for x in tools]
        if text or tools:
            out.append({"role": t["role"], "ts": t.get("ts") or "", "text": text, "tools": tools})
    return out


def fit(items, budget):
    """总大小超过 budget 时先丢最早的工具摘要，再丢最早的回合（至少留最后一个，太长就只留它的结尾）。
    原地修改，返回 (丢掉的工具摘要数, 丢掉的回合数)。"""
    total = sum(_size(it) for it in items)
    tools_dropped = turns_dropped = 0
    for it in items:
        while it["tools"] and total > budget:
            total -= len(it["tools"].pop(0).encode("utf-8")) + 1
            tools_dropped += 1
        if total <= budget:
            break
    items[:] = [it for it in items if it["text"] or it["tools"]]
    total = sum(_size(it) for it in items)
    while len(items) > 1 and total > budget:
        total -= _size(items.pop(0))
        turns_dropped += 1
    if items and total > budget:
        it = items[0]
        keep = max(1000, budget - LINE_OVERHEAD - sum(len(t.encode("utf-8")) + 1 for t in it["tools"]))
        raw = it["text"].encode("utf-8")
        if len(raw) > keep:
            it["text"] = T("…（前面太长，省略了）\n", "… (earlier part omitted)\n") + raw[-keep:].decode("utf-8", "ignore")
    return tools_dropped, turns_dropped


def merge(items):
    """相邻同角色的合并（严格一问一答）。返回 [{role, ts, text}]。"""
    out = []
    for it in items:
        body = _blob(it)
        if out and out[-1]["role"] == it["role"]:
            out[-1]["text"] += "\n\n" + body
        else:
            out.append({"role": it["role"], "ts": it["ts"], "text": body})
    return out


def _local_date(ts):
    dt = _parse_ts(ts)
    return (dt or datetime.now(timezone.utc)).astimezone().strftime("%Y-%m-%d")


def note_head(session):
    """转交说明的开头一句。sync 靠「[cross-ai] 从 X 转来的对话」认出这是用户自己的对话（X 不能带空格）。"""
    src, sid = session["kind"], session["id"]
    title = _cut(xc.redact(session.get("title")), 60)
    date = _local_date(session.get("start") or session.get("end"))
    if xc.lang() == "en":
        return f"{MARK} Transferred from {src} ({date}, original session {sid}" + (f", \"{title}\"" if title else "") + ")."
    return f"{MARK} 从 {src} 转来的对话（{date}，原会话 {sid}" + (f"，「{title}」" if title else "") + "）。"


def transfer_note(session, tools_dropped=0, turns_dropped=0):
    s = note_head(session) + T("下面是原来的记录：工具调用只留了一行摘要，最后一条是交接摘要。用户会接着往下聊。",
                               " The original transcript follows: tool calls are kept as one-line summaries, and the last "
                               "message is a handoff summary. The user will continue from here.")
    if tools_dropped or turns_dropped:
        s += T(f"为了控制大小，省略了最早的 {tools_dropped} 条工具摘要和最早的 {turns_dropped} 段对话。",
               f" To keep it small, the earliest {tools_dropped} tool summaries and {turns_dropped} turns were left out.")
    return s


# ---------------------------------------------------------------- 交接摘要

def handoff_card(session, target=None):
    """交接卡：和 sync 写进 chats/cards/、钩子附上的是同一份（xai_cards）；给了 target（转到哪家），
    卡上用到的 skill 里那家没装或内容不同的会注明。万一出错不挡住转交，只留一行出处。"""
    try:
        text = xcards.render_card(xcards.build_card(session), reader=target, compare=True).strip()
        if text:
            return text
    except Exception as e:
        note(T(f"交接卡生成出错，只附出处：{e!r}", f"Handoff card failed; adding only the source: {e!r}"))
    return T(f"## 交接卡 · {session['kind']}\n- 完整记录：{session.get('path') or session['id']}",
             f"## Handoff card · {session['kind']}\n- Full transcript: {session.get('path') or session['id']}")


def card_message(session, card):
    """合成会话最后一条助手消息里的交接卡：前面一句说明它不是原话（xai_cards 认得这句，之后生成卡片时去掉）。"""
    return f"{xcards.card_note(session['kind'])}\n\n{card}"


# ---------------------------------------------------------------- 时间

def _parse_ts(ts):
    """各家记录里的时间（ISO 字符串或 epoch 秒 / 毫秒）-> 带时区的 datetime；看不懂返回 None。"""
    s = str(ts or "").strip()
    if not s:
        return None
    if re.fullmatch(r"\d{9,13}(\.\d+)?", s):
        v = float(s)
        return datetime.fromtimestamp(v / 1000 if v > 1e11 else v, timezone.utc)
    m = re.match(r"^(\d{4}-\d\d-\d\d)[T ](\d\d:\d\d(?::\d\d)?)(?:[.,](\d+))?\s*(Z|[+-]\d\d:?\d\d)?$", s, re.I)
    if not m:
        return None
    date, clock, frac, tz = m.groups()
    clock = clock if clock.count(":") == 2 else clock + ":00"
    tz = "+00:00" if not tz or tz.upper() == "Z" else (tz if ":" in tz else tz[:3] + ":" + tz[3:])
    try:
        return datetime.fromisoformat(f"{date}T{clock}.{(frac or '0')[:6].ljust(6, '0')}{tz}")
    except ValueError:
        return None


def _fmt_ts(dt):
    dt = dt.astimezone(timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"


# ---------------------------------------------------------------- 合成 Claude Code 会话

def claude_version():
    """装了 claude 就用它的版本号（--version 不花额度），否则用一个 2.1 的版本号。"""
    exe = xc.find_bin("claude")
    if exe:
        p = xc.run([exe, "--version"], "", xc.child_env(), str(xc.home()), 15)
        m = re.match(r"\s*(\d+\.\d+\.\d+)", (p.stdout if p else "") or "")
        if m:
            return m.group(1)
    return FALLBACK_CLAUDE_VERSION


def conversation(session, card, budget=CAP_BYTES):
    """session -> (turns, 统计)。turns 严格一问一答、user 开头、assistant 结尾；
    第一条用户消息以转交说明开头，最后一条助手消息带交接摘要 card（单独一个 text 块）。"""
    items = items_of(session)
    reserved = len(card.encode("utf-8")) + len(transfer_note(session, 999, 999).encode("utf-8")) + 4 * LINE_OVERHEAD
    tools_dropped, turns_dropped = fit(items, budget - reserved)
    turns = merge(items)
    lead = transfer_note(session, tools_dropped, turns_dropped)
    if turns and turns[0]["role"] == "user":
        turns[0]["text"] = lead + "\n\n" + turns[0]["text"]
    else:
        turns.insert(0, {"role": "user", "ts": turns[0]["ts"] if turns else "", "text": lead})
    for t in turns:
        t["blocks"] = [t.pop("text")]
    if turns[-1]["role"] == "assistant":
        turns[-1]["blocks"].append(card)
    else:
        turns.append({"role": "assistant", "ts": "", "blocks": [card]})
    turns[-1]["ts"] = turns[-1]["ts"] or xc.now_iso()
    return turns, {"tools_dropped": tools_dropped, "turns_dropped": turns_dropped}


def _timeline(turns):
    """每个回合的时间：看不懂的沿用前一个（开头的用第一个看得懂的），都看不懂就用现在；不让时间倒着走。"""
    parsed = [_parse_ts(t["ts"]) for t in turns]
    prev = next((d for d in parsed if d), None) or datetime.now(timezone.utc)
    out = []
    for d in parsed:
        prev = max(prev, d) if d else prev
        out.append(prev)
    return out


def claude_lines(turns, sid, cwd, branch="", version=FALLBACK_CLAUDE_VERSION, title=""):
    """照 Claude Code 命令行自己写的 user / assistant 行，只留必要的字段。返回 dict 列表（一行一个）。
    助手消息的 model 用 Claude Code 自己的 "<synthetic>"：它照样发给模型，但不算用量、不触发换模型的处理。"""
    lines, parent = [], None
    for t, dt in zip(turns, _timeline(turns)):
        u = str(uuid.uuid4())
        row = {"parentUuid": parent, "isSidechain": False, "type": t["role"]}
        if t["role"] == "user":
            row["message"] = {"role": "user", "content": "\n\n".join(t["blocks"])}
        else:
            row["message"] = {"id": str(uuid.uuid4()), "type": "message", "role": "assistant", "model": SYNTHETIC_MODEL,
                              "content": [{"type": "text", "text": b} for b in t["blocks"] if b],
                              "stop_reason": "end_turn", "stop_sequence": None,
                              "usage": {"input_tokens": 0, "output_tokens": 0, "cache_creation_input_tokens": 0,
                                        "cache_read_input_tokens": 0}}
        row.update(uuid=u, timestamp=_fmt_ts(dt), userType="external", entrypoint="cli", cwd=cwd, sessionId=sid,
                   version=version)
        if branch:
            row["gitBranch"] = branch
        lines.append(row)
        parent = u
    if title:
        lines.append({"type": "custom-title", "customTitle": title, "sessionId": sid})
    return lines


def dump_jsonl(lines):
    return "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in lines)


def write_atomic(path, text):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)
    finally:
        with contextlib.suppress(OSError):
            tmp.unlink()


def synthesize(session, cwd, version=None, target=None):
    """-> (sid, jsonl 文本, 统计)。不写文件。大小按估算裁剪；估少了就按超出的量收紧再算一遍。
    target：转到哪家（交接卡里注明那家缺的 skill）。"""
    sid = str(uuid.uuid4())
    card = card_message(session, handoff_card(session, target))
    title = xc.redact(session.get("title")).strip()
    title = T(f"{_cut(title, 60)}（转自 {session['kind']}）", f"{_cut(title, 60)} (from {session['kind']})") if title else ""
    real = os.path.realpath(cwd)  # Claude Code 用的是 getcwd() 给的真实路径
    budget = CAP_BYTES
    for _ in range(4):
        turns, stats = conversation(session, card, budget)
        text = dump_jsonl(claude_lines(turns, sid, real, session.get("branch") or "", version or FALLBACK_CLAUDE_VERSION, title))
        over = len(text.encode("utf-8")) - CAP_BYTES
        if over <= 0:
            break
        budget -= over + 2000
    stats.update(turns=len(turns), user=sum(t["role"] == "user" for t in turns))
    return sid, text, stats


# ---------------------------------------------------------------- Codex app-server

class AppServer:
    """codex app-server 的最小 JSON-RPC 客户端（每行一个 JSON）。"""

    def __init__(self, cwd):
        self.proc = subprocess.Popen([xc.need("codex"), "app-server"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.PIPE, text=True, cwd=cwd, env=xc.child_env())
        self.q, self.next_id = queue.Queue(), 1
        threading.Thread(target=self._read, daemon=True).start()
        self.stderr = []
        threading.Thread(target=lambda: self.stderr.extend(self.proc.stderr), daemon=True).start()

    def _read(self):
        for line in self.proc.stdout:
            line = line.strip()
            if line:
                try:
                    self.q.put(json.loads(line))
                except json.JSONDecodeError:
                    pass
        self.q.put(None)

    def send(self, msg):
        self.proc.stdin.write(json.dumps(msg) + "\n")
        self.proc.stdin.flush()

    def request(self, method, params, wait_for=None, timeout=120):
        rid = self.next_id
        self.next_id += 1
        self.send({"id": rid, "method": method, "params": params})
        got_response, deadline = False, time.time() + timeout
        while time.time() < deadline:
            try:
                msg = self.q.get(timeout=max(0.1, deadline - time.time()))
            except queue.Empty:
                break
            if msg is None:
                raise RuntimeError(T("codex app-server 意外退出：", "codex app-server exited: ") + xc.tail("".join(self.stderr), 500))
            if "method" in msg and "id" in msg:  # 服务器反过来请求我们（比如要审批）：一律不支持
                self.send({"id": msg["id"], "error": {"code": -32601, "message": "cross-ai does not handle this request"}})
                continue
            if msg.get("id") == rid:
                if "error" in msg:
                    err = msg["error"]
                    raise RuntimeError(f"{method} ({err.get('code')}): {err.get('message')}")
                got_response = True
                if not wait_for:
                    return msg.get("result")
            elif wait_for and msg.get("method") == wait_for:
                return msg.get("params")
            if got_response and not wait_for:
                return None
        raise TimeoutError(T(f"等 {wait_for or method} 超过 {timeout} 秒", f"waited over {timeout}s for {wait_for or method}"))

    def close(self):
        try:
            self.proc.stdin.close()
            self.proc.terminate()
            self.proc.wait(timeout=5)
        except Exception:
            self.proc.kill()


def _import_results(done, src):
    """import/completed 通知里这份记录的结果：(新对话 ID 或 None, 失败说明列表)。旧版 Codex 的通知里没有结果，返回 (None, [])。"""
    tid, fails = None, []
    items = done.get("itemTypeResults") if isinstance(done, dict) else None
    for it in items if isinstance(items, list) else []:
        if not isinstance(it, dict):
            continue
        for ok in it.get("successes") or []:
            if isinstance(ok, dict) and ok.get("target") and os.path.realpath(str(ok.get("source") or src)) == str(src):
                tid = str(ok["target"])
        fails += [bad for bad in it.get("failures") or [] if isinstance(bad, dict)]
    return tid, fails


def codex_import(src, cwd, title=None):
    """把一份 Claude Code 记录导入 Codex，返回新对话的 ID。Codex 只认它在 ~/.claude/projects 里找得到的会话
    （别处的文件会报 session_not_detected），所以 src 要放在那里。"""
    src = Path(src).resolve()
    ledger = xc.codex_home() / "external_agent_session_imports.json"

    def records():
        d = xc.read_json(ledger)
        recs = d.get("records") if isinstance(d, dict) else None
        return recs if isinstance(recs, list) else []
    before = len(records())
    sha = hashlib.sha256(src.read_bytes()).hexdigest()
    srv = AppServer(cwd)
    try:
        srv.request("initialize", {"clientInfo": {"name": "cross-ai", "title": "cross-ai", "version": VERSION},
                                   "capabilities": {"experimentalApi": False}}, timeout=60)
        srv.send({"method": "initialized", "params": {}})
        params = {"migrationItems": [{
            "itemType": "SESSIONS", "description": f"Transfer Claude session {src.name}", "cwd": None,
            "details": {"plugins": [], "sessions": [{"path": str(src), "cwd": cwd, "title": title}],
                        "mcpServers": [], "hooks": [], "subagents": [], "commands": []}}]}
        done = srv.request("externalAgentConfig/import", params, wait_for="externalAgentConfig/import/completed", timeout=180)
    except RuntimeError as e:
        if "-32601" in str(e):
            die(T("这个版本的 Codex 不支持导入 Claude 对话，先升级：npm i -g @openai/codex@latest",
                  "This Codex version cannot import Claude sessions; upgrade: npm i -g @openai/codex@latest"))
        die(T(f"导入失败：{e}", f"Import failed: {e}"))
    except TimeoutError as e:
        die(T(f"导入没在规定时间内完成：{e}", f"Import did not finish in time: {e}"))
    finally:
        srv.close()
    tid, fails = _import_results(done, src)
    if tid:
        return tid
    if fails:
        f = fails[0]
        why = f.get("message") or f.get("subErrorType") or json.dumps(f, ensure_ascii=False)[:300]
        if f.get("subErrorType") == "session_not_detected":
            why += T("\n→ Codex 只导入 ~/.claude/projects 里的 Claude Code 会话。", "\n→ Codex only imports Claude Code sessions under ~/.claude/projects.")
        die(T(f"Codex 没导入：{why}", f"Codex did not import it: {why}"))
    same = lambda r: os.path.realpath(str(r.get("source_path") or "")) == str(src)  # noqa: E731
    recs = [r for r in records()[before:] if same(r)] or [r for r in records() if same(r)]
    match = next((r for r in reversed(recs) if r.get("content_sha256") == sha), recs[-1] if recs else None)
    if not match or not match.get("imported_thread_id"):
        die(T("Codex 说导入完成了，但没记下新对话的 ID。看一下 Codex 的日志。",
              "Codex reported the import as done but recorded no thread ID; check Codex's logs."))
    return match["imported_thread_id"]


# ---------------------------------------------------------------- 各个方向

def _summary_line(session):
    users = sum(t["role"] == "user" for t in session["turns"])
    title = _cut(xc.redact(session.get("title")), 40)
    return T(f"{session['kind']} 会话 {session['id']}「{title}」，{len(session['turns'])} 段（用户 {users}）",
             f"{session['kind']} session {session['id']} \"{title}\", {len(session['turns'])} turns ({users} from the user)")


def skill_notes(session, to):
    """这段对话用到的 skill 里，目标那家没装或内容不同的：给用户看的几行（没有就是 []）。出错不挡转交。"""
    try:
        used = [s for s in xcards.build_card(session).get("skills") or [] if s.get("name")]
        return xs.handoff_lines(used, to)
    except Exception as e:  # 只是提示，不能因为它让转交失败
        note(T(f"没查成用到的 skill：{e!r}", f"Could not check the skills used: {e!r}"))
        return []


def _after_note(src):
    return T(f"转过去的是到现在为止的记录；之后在 {APPS[src]} 这边再聊的不会自动跟过去。",
             f"This copies the conversation so far; anything said later in {APPS[src]} will not follow.")


def _redact_json(v, ids=None):
    """JSON 值里所有字符串隐去密钥（键名不动）。ids：{旧会话 ID: 新会话 ID}，sessionId 字段照它换掉。"""
    if isinstance(v, str):
        return xc.redact(v)
    if isinstance(v, list):
        return [_redact_json(x, ids) for x in v]
    if isinstance(v, dict):
        return {k: (ids[x] if k == "sessionId" and ids and isinstance(x, str) and x in ids else _redact_json(x, ids))
                for k, x in v.items()}
    return v


def redacted_claude_copy(path, new_sid=None):
    """Claude Code 记录里有疑似密钥时，返回隐去了密钥的全文（逐行解析、只改字符串的值，格式照旧是 JSONL）；
    没有密钥返回 None（直接导入原文件）。解析不了的行原样隐去后保留。
    new_sid：副本用的新会话 ID（副本的文件名），记录里的 sessionId 一起换成它，和文件名对得上。"""
    raw = Path(path).read_text(encoding="utf-8", errors="replace")
    if not xc.SECRET_RE.search(raw):
        return None
    ids = {Path(path).stem: new_sid} if new_sid else None
    out = []
    for line in raw.split("\n"):
        if not line.strip():
            continue
        try:
            out.append(json.dumps(_redact_json(json.loads(line), ids), ensure_ascii=False, separators=(",", ":")))
        except ValueError:
            out.append(xc.redact(line))
    return "\n".join(out) + "\n"


@contextlib.contextmanager
def transient_claude_session(cwd, text, sid=None):
    """把一份 Claude Code 记录临时放进 ~/.claude/projects（Codex 只导入那里的会话），用完连同新建的空文件夹一起删掉。
    旁边先放一个标记文件、最后才删：同步（ai_sync）这段时间里看到这份记录也不会把它当成用户的对话导出。"""
    proj = claude_project_dir(cwd)
    made = [d for d in (proj, proj.parent, proj.parent.parent) if not d.exists()]  # 删的时候把新建的空文件夹也删掉
    f = proj / f"{sid or uuid.uuid4()}.jsonl"
    marker = xt.transient_marker(f)
    try:
        write_atomic(marker, "cross-ai transfer: temporary copy for the Codex import\n")
        write_atomic(f, text)
        yield f
    finally:
        for x in (f, marker):  # 先删记录，再删标记
            with contextlib.suppress(OSError):
                x.unlink()
        for d in made:
            with contextlib.suppress(OSError):
                d.rmdir()


def to_codex(src, listing, session, cwd, args):
    if src == "claude":
        path = Path(listing["path"]).resolve()
        if args.dry_run:
            print(T(f"（试运行）会把 {_summary_line(session)} 导入 Codex，工作目录 {cwd}。",
                    f"(dry run) Would import {_summary_line(session)} into Codex, working directory {cwd}."))
            return
        note(T(f"把 Claude 对话 {path.stem} 导入 Codex……", f"Importing Claude session {path.stem} into Codex…"))
        copy_sid = str(uuid.uuid4())
        clean = redacted_claude_copy(path, copy_sid)
        if clean is None:
            tid = codex_import(path, cwd)
        else:  # 有疑似密钥：导入隐去了密钥的副本（换了会话 ID，和原记录分开），原记录不动
            note(T("记录里有疑似密钥，导入的是隐去了密钥的副本。", "The transcript contains likely secrets; importing a redacted copy."))
            with transient_claude_session(cwd, clean, copy_sid) as f:
                tid = codex_import(f, cwd)
        source = str(path)
    else:  # Antigravity：先合成 Claude Code 格式，再走官方导入
        sid, text, stats = synthesize(session, cwd, target="codex")
        if args.dry_run:
            print(T(f"（试运行）会把 {_summary_line(session)} 合成为 Claude Code 格式的记录（{stats['turns']} 段，约 "
                    f"{len(text.encode()) // 1024} KB），再导入 Codex，工作目录 {cwd}。",
                    f"(dry run) Would convert {_summary_line(session)} to a Claude Code transcript ({stats['turns']} turns, "
                    f"~{len(text.encode()) // 1024} KB) and import it into Codex, working directory {cwd}."))
            return
        note(T(f"把 Antigravity 对话 {session['id']} 转成 Claude Code 格式，导入 Codex……",
               f"Converting Antigravity conversation {session['id']} and importing it into Codex…"))
        # Codex 只导入它在 ~/.claude/projects 里找得到的会话：临时放进去，导入完（成不成都）删掉
        with transient_claude_session(cwd, text, sid) as f:
            tid = codex_import(f, cwd)
        source = session["path"]
    xc.log_event({"ts": xc.now_iso(), "kind": "transfer", "from": src, "to": "codex", "source": source, "thread": tid})
    print(T(f"已导入 Codex，对话 ID：{tid}", f"Imported into Codex, thread ID: {tid}"))
    print(T("- Codex 桌面版：对话列表里会出现这段对话，点开接着聊。", "- Codex app: the conversation shows up in the list; open it to continue."))
    print(T(f"- 命令行：cd {xc.shell_path(cwd)} && codex resume {tid}", f"- Terminal: cd {xc.shell_path(cwd)} && codex resume {tid}"))
    print(_after_note(src))


def to_claude(src, listing, session, cwd, args):
    proj = claude_project_dir(cwd)
    if args.dry_run:
        _, text, stats = synthesize(session, cwd, target="claude")
        print(T(f"（试运行）会把 {_summary_line(session)} 写成新的 Claude Code 会话：\n  {proj}/<新 ID>.jsonl"
                f"（{stats['turns']} 段，约 {len(text.encode()) // 1024} KB）\n之后：cd {xc.shell_path(cwd)} && claude --resume <新 ID>",
                f"(dry run) Would write {_summary_line(session)} as a new Claude Code session:\n  {proj}/<new ID>.jsonl"
                f" ({stats['turns']} turns, ~{len(text.encode()) // 1024} KB)\nThen: cd {xc.shell_path(cwd)} && claude --resume <new ID>"))
        return
    sid, text, stats = synthesize(session, cwd, claude_version(), target="claude")
    path = proj / f"{sid}.jsonl"
    write_atomic(path, text)
    xc.log_event({"ts": xc.now_iso(), "kind": "transfer", "from": src, "to": "claude", "source": session["path"], "session": sid})
    print(T(f"已写成 Claude Code 会话：{sid}", f"Created Claude Code session: {sid}"))
    print(T(f"- 接着聊：cd {xc.shell_path(cwd)} && claude --resume {sid}", f"- Continue: cd {xc.shell_path(cwd)} && claude --resume {sid}"))
    print(T(f"- 记录文件：{path}", f"- Transcript: {path}"))
    if stats["tools_dropped"] or stats["turns_dropped"]:
        print(T(f"- 为了控制大小，省略了最早的 {stats['tools_dropped']} 条工具摘要和 {stats['turns_dropped']} 段对话。",
                f"- To keep it small, the earliest {stats['tools_dropped']} tool summaries and {stats['turns_dropped']} turns were left out."))
    print(T("工具调用只留了一行摘要；最后一条是交接摘要。Claude 桌面版的侧栏里不会出现它，用上面的命令打开。",
            "Tool calls are kept as one-line summaries; the last message is a handoff summary. "
            "It will not appear in the Claude desktop sidebar; open it with the command above."))
    print(_after_note(src))


def transcript_markdown(session):
    """给 Antigravity 读的完整记录（Markdown），和合成 Claude 会话用同样的大小限制。"""
    items = items_of(session)
    tools_dropped, turns_dropped = fit(items, CAP_BYTES)
    en = xc.lang() == "en"
    head = [f"# {xc.redact(session.get('title')) or session['id']}", "",
            (f"- Source: {session['kind']} session {session['id']}" if en else f"- 来源：{session['kind']} 会话 {session['id']}"),
            (f"- Working directory: {session.get('cwd') or '?'}" if en else f"- 工作目录：{session.get('cwd') or '?'}"),
            (f"- Time: {session.get('start')} – {session.get('end')}" if en else f"- 时间：{session.get('start')} – {session.get('end')}")]
    if tools_dropped or turns_dropped:
        head.append(f"- Left out to keep it small: the earliest {tools_dropped} tool summaries and {turns_dropped} turns" if en
                    else f"- 为了控制大小，省略了最早的 {tools_dropped} 条工具摘要和 {turns_dropped} 段对话")
    out = head
    names = {"user": "User" if en else "用户", "assistant": "Assistant" if en else "助手"}
    for t in merge(items):
        out += ["", f"## {names[t['role']]} · {t['ts']}", "", t["text"]]
    return "\n".join(out) + "\n", tools_dropped, turns_dropped


def estimate_tokens(text):
    ascii_n = sum(1 for c in text if ord(c) < 128)
    return math.ceil(ascii_n / 4 + (len(text) - ascii_n) * 0.8)


def _prune_seeds(root):
    dirs = sorted((d for d in root.iterdir() if d.is_dir()), key=lambda d: d.name) if root.is_dir() else []
    for old in dirs[:-KEEP_SEEDS]:
        shutil.rmtree(old, ignore_errors=True)


def to_agy(src, listing, session, cwd, args):
    md, _, _ = transcript_markdown(session)
    card = handoff_card(session, "agy")
    chars = len(md) + len(card)
    tokens = estimate_tokens(md + card)
    cost = T(f"约 {chars:,} 字，估计 {tokens:,} tokens，加上 Antigravity 启动约 {AGY_BASE_TOKENS:,}，合计约 {tokens + AGY_BASE_TOKENS:,} tokens",
             f"about {chars:,} characters, an estimated {tokens:,} tokens, plus ~{AGY_BASE_TOKENS:,} for Antigravity's start-up: "
             f"~{tokens + AGY_BASE_TOKENS:,} tokens in total")
    plan = T(f"会用一次 agy --print 在 Antigravity 里开一个新对话，让它读完 {_summary_line(session)} 的记录和交接摘要，只回 OK。",
             f"Would make one agy --print call that opens a new Antigravity conversation and has it read the transcript of "
             f"{_summary_line(session)} plus a handoff summary, replying only OK.")
    if args.dry_run:
        print(T("（试运行）", "(dry run) ") + plan)
        print(T(f"花费：{cost}（花的是 Antigravity 的额度）。", f"Cost: {cost} (Antigravity quota)."))
        return
    if not args.confirm_cost:
        print(plan)
        print(T(f"花费：{cost}（花的是 Antigravity 的额度）。", f"Cost: {cost} (Antigravity quota)."))
        die(T("Antigravity 没有导入接口，这一步要真的调用一次模型。先问用户，同意了再加 --confirm-cost 重跑。",
              "Antigravity has no import API, so this makes a real model call. Ask the user first, then rerun with --confirm-cost."))
    root = xc.data_dir() / "transfers"
    seed = root / f"{datetime.now().strftime('%Y%m%d-%H%M%S')}-{re.sub(r'[^A-Za-z0-9-]', '', session['id'])[:12]}"
    seed.mkdir(parents=True, exist_ok=True)
    (seed / "transcript.md").write_text(md, encoding="utf-8")
    (seed / "card.md").write_text(card + "\n", encoding="utf-8")
    _prune_seeds(root)
    prompt = (note_head(session) + "\n" + T(
        f"完整记录在 {seed / 'transcript.md'}，交接摘要在 {seed / 'card.md'}。先把这两个文件完整读完（长的话分段读），"
        "把它们当成这段对话前面的内容；不要改任何文件，也不要运行命令。读完只回复「OK」，不要别的文字。",
        f"The full transcript is in {seed / 'transcript.md'} and the handoff summary in {seed / 'card.md'}. Read both files "
        "completely (in parts if long) and treat them as the earlier part of this conversation; do not change any files or "
        "run commands. When done, reply only \"OK\"."))
    cmd = [xc.need("agy"), "--output-format", "json", f"--print-timeout={AGY_TIMEOUT}s", "--disable-slash-commands",
           "--add-dir", str(seed)]
    model = xc.load_config().get("agy_seed_model") or xc.default_model("agy")  # 没单独配就用 default_models 的
    if model:
        cmd += ["--model", str(model)]
    cmd.append("--print=" + prompt)  # 必须连着写、放最后：单独的 -p 会把下一个参数吞掉
    note(T(f"在 Antigravity 里开新对话并读入记录（{cost}）……", f"Opening an Antigravity conversation and loading the transcript ({cost})…"))
    p = xc.run(cmd, "", xc.child_env(), cwd, AGY_TIMEOUT + 30)
    if p is None:
        die(T(f"Antigravity 超过 {AGY_TIMEOUT} 秒没结束，已停止。", f"Antigravity did not finish within {AGY_TIMEOUT}s; stopped."), 1)
    try:
        d = json.loads(p.stdout)
    except (json.JSONDecodeError, TypeError):
        d = {}
    cid = d.get("conversation_id") if isinstance(d, dict) else None
    if not cid or d.get("status") not in (None, "SUCCESS"):
        die(T("Antigravity 没开成对话：", "Antigravity did not open a conversation: ")
            + (xc.tail(p.stderr or p.stdout, 800) or json.dumps(d, ensure_ascii=False)[:800]), 1)
    xc.log_event({"ts": xc.now_iso(), "kind": "transfer", "from": src, "to": "agy", "source": session["path"],
                  "conversation": cid, "est_tokens": tokens + AGY_BASE_TOKENS,
                  "tokens": xc.as_int((d.get("usage") or {}).get("total_tokens"))})
    print(T(f"已在 Antigravity 里开好对话：{cid}", f"Antigravity conversation ready: {cid}"))
    print(T(f"- 接着聊：cd {xc.shell_path(cwd)} && agy --conversation {cid}", f"- Continue: cd {xc.shell_path(cwd)} && agy --conversation {cid}"))
    print(T(f"- 原记录和交接摘要存在 {seed}", f"- Transcript and handoff summary saved in {seed}"))
    if (d.get("response") or "").strip().upper().rstrip(".。") != "OK":
        print(T("注意：它的回复不是单纯的 OK，打开对话看一眼它读完没有。", "Note: the reply was not just OK; open the conversation to check it read everything."))
    print(_after_note(src))


ROUTES = {("claude", "codex"): to_codex, ("agy", "codex"): to_codex, ("codex", "claude"): to_claude,
          ("agy", "claude"): to_claude, ("claude", "agy"): to_agy, ("codex", "agy"): to_agy}


def cmd_transfer(args):
    if int(os.environ.get(xc.DEPTH_ENV) or 0) >= 1:
        die(T("你本身就是被 cross-ai 调用的一方，不能转交对话。", "You were called through cross-ai; you cannot transfer conversations."))
    frm = vendor(args.frm) if args.frm else None
    host = xc.detect_host()
    to = vendor(args.to) if args.to else ("claude" if (frm or host) == "codex" else "codex")
    if frm == to:
        die(T(f"来源和目标都是 {APPS[to]}，不用转。", f"Source and target are both {APPS[to]}; nothing to do."))
    if not frm and host and host != to and not args.session:
        frm = host  # 在哪家里面跑，默认转的就是那家当前这段
    cwd0 = str(Path(args.cwd).expanduser().resolve()) if args.cwd else os.getcwd()
    src, listing = resolve_source(args.session, frm, to, cwd0)
    if src == to:
        die(T(f"这段就是 {APPS[to]} 的对话，不用转。", f"That is already a {APPS[to]} conversation."))
    if not listing:
        die(T(f"找不到 {APPS[src]} 会话 {args.session}。", f"No {APPS[src]} session {args.session}."))
    try:
        session = parse(VENDORS[src], listing)
    except (OSError, RuntimeError) as e:
        die(T(f"读不了这段对话：{e}", f"Cannot read that conversation: {e}"))
    if not any(t["role"] == "user" and t["text"].strip() for t in session["turns"]):
        die(T(f"{_summary_line(session)} 里没有用户说的话，不转。", f"{_summary_line(session)} has no user messages; nothing to transfer."))
    cwd = target_cwd(args.cwd, session)
    ROUTES[(src, to)](src, listing, session, cwd, args)
    lines = skill_notes(session, to)
    if lines:
        print("\n⚠ " + "\n  ".join(lines))


def register(sub):
    t = sub.add_parser("transfer", help=T("把一段对话整段转到另一家接着聊（Claude Code / Codex / Antigravity 之间）",
                                          "Move a whole conversation to another app and continue there"))
    t.add_argument("--to", help=T("转到哪家：codex、claude、agy（不写：Codex 里默认 claude，其他默认 codex）",
                                  "Target: codex, claude or agy (default: claude inside Codex, otherwise codex)"))
    t.add_argument("--from", dest="frm", help=T("从哪家转：claude、codex、agy（不写就看你在哪家里，或取另外两家最新的一段）",
                                                "Source: claude, codex or agy (default: the app you are in, or the newest of the others)"))
    t.add_argument("--session", help=T("会话 ID（可以只写开头几位）或记录文件路径（不写就用当前这段）",
                                       "Session ID (a unique prefix is fine) or transcript path (default: the current one)"))
    t.add_argument("--cwd", help=T("在哪个目录接着聊（默认原会话的工作目录，没有就用当前目录）",
                                   "Working directory to continue in (default: the original one, else the current directory)"))
    t.add_argument("--dry-run", action="store_true", help=T("只说会做什么，不写任何东西", "Only say what would happen; write nothing"))
    t.add_argument("--confirm-cost", action="store_true",
                   help=T("转到 Antigravity 要真的调用一次模型，确认花这份额度", "Allow the one paid model call needed to transfer to Antigravity"))
    t.set_defaults(func=cmd_transfer)
