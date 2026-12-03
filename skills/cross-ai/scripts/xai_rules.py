"""cross-ai rules：一份母本规则，同步成三家全局说明文件里的一段托管块。

    cross-ai rules status [--json]                    每家：没有文件 / 没有托管块 / 已同步 / 过时了 / 块被手改过
    cross-ai rules apply  [--dry-run] [--force] [--to claude,codex,agy]
    cross-ai rules init   [--from claude|codex|agy|路径] [--force]
    cross-ai rules remove [--dry-run] [--force] [--to …]

母本：$CROSS_AI_HOME/rules.md（默认 ~/.cross-ai/rules.md）。
目标：Claude ~/.claude/CLAUDE.md，Codex $CODEX_HOME/AGENTS.md，Antigravity ~/.gemini/config/AGENTS.md。

托管块夹在两行标记之间，块外的内容一个字都不动：

    <!-- cross-ai:rules begin (edit ~/.cross-ai/rules.md, not here) -->
    <!-- cross-ai:rules sha256=… -->      块里正文的哈希；对不上就是有人手改过块
    …母本内容…
    <!-- cross-ai:rules end -->

手改过的块 apply / remove 默认不覆盖（--force 才覆盖）。每次写之前把原文件备份成
<文件>.bak-cross-ai-<时间>（同一个文件只留最近 5 份 cross-ai 自己做的备份）。

母本里只给某几家看的段落，标记各占一行：
    <!-- only: claude,codex -->
    …
    <!-- /only -->
"""
import difflib
import glob
import hashlib
import json
import os
import re
import shutil
import sys
import time
from pathlib import Path

import xai_common as xc
from xai_common import T

VENDORS = ("claude", "codex", "agy")
NAMES = {"claude": "Claude", "codex": "Codex", "agy": "Antigravity"}
ALIASES = {"claude": "claude", "codex": "codex", "agy": "agy", "antigravity": "agy", "gemini": "agy"}

BEGIN_RE = re.compile(r"^<!-- cross-ai:rules begin\b[^\n]*-->[ \t\r]*$", re.M)
END_RE = re.compile(r"^<!-- cross-ai:rules end -->[ \t\r]*$", re.M)
HASH_RE = re.compile(r"^<!-- cross-ai:rules sha256=([0-9a-f]{8,64}) -->[ \t\r]*$")
MARKER_RE = re.compile(r"^\s*<!-- cross-ai:rules\b")
ONLY_RE = re.compile(r"^\s*<!--\s*only\s*:\s*(.*?)\s*-->\s*$", re.I)
ONLY_END_RE = re.compile(r"^\s*<!--\s*/\s*only\s*-->\s*$", re.I)
END_LINE = "<!-- cross-ai:rules end -->"
SIZE_WARN = 40 * 1024  # Antigravity 的规则（全部加起来）大约只有 2 万 token 的额度
KEEP_BACKUPS = 5

STATES = {  # 状态 → (中文, English, 下一步提示 中文, English)
    "no-file": ("没有这个文件", "no file", "apply 会新建", "apply creates it"),
    "not-installed": ("没装（目录不存在）", "not installed (no directory)", "", ""),
    "no-block": ("没有托管块", "no managed block", "cross-ai rules apply", "cross-ai rules apply"),
    "in-sync": ("已同步", "in sync", "", ""),
    "out-of-date": ("过时了", "out of date", "cross-ai rules apply", "cross-ai rules apply"),
    "hand-edited": ("块被手改过", "block edited by hand",
                    "先把改动抄回 rules.md，再 apply --force", "copy the edits into rules.md, then apply --force"),
    "broken": ("标记不完整", "broken markers", "手动修好或删掉 cross-ai:rules 那几行标记",
               "fix or delete the cross-ai:rules marker lines by hand"),
    "unknown": ("有托管块（还没有母本，没法比）", "has a block (no master to compare)", "cross-ai rules init", "cross-ai rules init"),
}


# ---------------------------------------------------------------- 路径

def master_path():
    return xc.data_dir() / "rules.md"


def target_path(vendor):
    if vendor == "claude":
        return xc.home() / ".claude" / "CLAUDE.md"
    if vendor == "codex":
        return xc.codex_home() / "AGENTS.md"
    return xc.home() / ".gemini" / "config" / "AGENTS.md"


def vendor_root(vendor):
    """这一家的配置目录；不存在就当没装，apply 不替它新建文件。"""
    return {"claude": xc.home() / ".claude", "codex": xc.codex_home(), "agy": xc.home() / ".gemini"}[vendor]


def show(path):
    """给人看的路径：家目录下的写成 ~/…"""
    p, h = str(path), str(xc.home())
    return "~" + p[len(h):] if p == h or p.startswith(h.rstrip(os.sep) + os.sep) else p


def parse_vendors(value):
    if not value:
        return list(VENDORS)
    out = []
    for raw in re.split(r"[,\s]+", value.strip().lower()):
        if not raw:
            continue
        if raw not in ALIASES:
            xc.die(T(f"不认识 {raw}。可选：claude、codex、agy。", f"Unknown target {raw}. Use claude, codex or agy."))
        if ALIASES[raw] not in out:
            out.append(ALIASES[raw])
    return [v for v in VENDORS if v in out]


# ---------------------------------------------------------------- 读写文件（保留原样：不改换行符，不怕非 UTF-8 字节）

def read_text(path):
    with open(path, encoding="utf-8", errors="surrogateescape", newline="") as f:
        return f.read()


def write_text(path, text):
    """原子写入；目标是符号链接时写到它指向的文件，链接本身不动；保留原文件权限。"""
    real = Path(os.path.realpath(path))
    real.parent.mkdir(parents=True, exist_ok=True)
    tmp = real.with_name(f".{real.name}.cross-ai-{os.getpid()}.tmp")
    try:
        with open(tmp, "w", encoding="utf-8", errors="surrogateescape", newline="") as f:
            f.write(text)
        if real.exists():
            shutil.copymode(real, tmp)
        os.replace(tmp, real)
    finally:
        if tmp.exists():
            tmp.unlink()


def backup(path):
    """把 path 复制成 path.bak-cross-ai-<时间>；返回备份路径（文件不存在返回 None）。只留最近 KEEP_BACKUPS 份。"""
    path = Path(path)
    if not path.exists():
        return None
    stem = f"{path.name}.bak-cross-ai-{time.strftime('%Y%m%d-%H%M%S')}"
    dst, n = path.with_name(stem), 1
    while dst.exists():
        dst, n = path.with_name(f"{stem}-{n}"), n + 1
    shutil.copy2(os.path.realpath(path), dst)
    olds = sorted(path.parent.glob(glob.escape(path.name) + ".bak-cross-ai-*"))
    for old in olds[:-KEEP_BACKUPS]:
        try:
            old.unlink()
        except OSError:
            pass
    return dst


# ---------------------------------------------------------------- 母本 → 各家正文

def _names_in(text):
    return [ALIASES.get(x, x) for x in re.split(r"[,\s]+", text.strip().lower()) if x]


def render(master, vendor):
    """母本 → 给某一家的正文：去掉不给它的 only 段落、only 标记行和混进来的托管块标记，去掉首尾空行，连续空行并成一个。"""
    out, only = [], None
    for line in master.replace("\r\n", "\n").split("\n"):
        m = ONLY_RE.match(line)
        if m:
            only = set(_names_in(m.group(1)))
        elif ONLY_END_RE.match(line):
            only = None
        elif MARKER_RE.match(line):
            continue
        elif only is None or vendor in only:
            out.append(line)
    # 去掉 only 段落后前后两段空行可能连在一起：多个空行并成一个
    return re.sub(r"\n{3,}", "\n\n", "\n".join(out)).strip("\n")


def master_problems(master):
    """母本里值得提醒的地方：only 标记没配对、写错家名、混进托管块标记、太长。"""
    probs, open_at = [], None
    for i, line in enumerate(master.replace("\r\n", "\n").split("\n"), 1):
        m = ONLY_RE.match(line)
        if m:
            if open_at:
                probs.append(T(f"第 {i} 行：上一个 only（第 {open_at} 行）还没写 <!-- /only --> 就开始了新的",
                               f"line {i}: new only section before the one on line {open_at} was closed"))
            open_at = i
            bad = [x for x in _names_in(m.group(1)) if x not in VENDORS]
            if bad:
                probs.append(T(f"第 {i} 行：only 里不认识 {'、'.join(bad)}（可选 claude、codex、agy）",
                               f"line {i}: unknown name(s) in only: {', '.join(bad)} (use claude, codex, agy)"))
        elif ONLY_END_RE.match(line):
            if not open_at:
                probs.append(T(f"第 {i} 行：多了一个 <!-- /only -->", f"line {i}: stray <!-- /only -->"))
            open_at = None
        elif MARKER_RE.match(line):
            probs.append(T(f"第 {i} 行：母本里有 cross-ai:rules 标记，同步时会去掉",
                           f"line {i}: cross-ai:rules marker inside the master is dropped"))
    if open_at:
        probs.append(T(f"第 {open_at} 行的 only 一直没有 <!-- /only -->，后面全文都只给这几家",
                       f"the only section on line {open_at} is never closed, so the rest of the file goes to those targets only"))
    size = len(master.encode("utf-8", "surrogateescape"))
    if size > SIZE_WARN:
        probs.append(T(f"母本有 {size / 1024:.1f} KB，超过 40 KB：Antigravity 的规则加起来大约只有 2 万 token，太长会被截掉",
                       f"the master is {size / 1024:.1f} KB (> 40 KB); Antigravity's rules budget is about 20k tokens in total"))
    return probs


# ---------------------------------------------------------------- 托管块

def digest(body):
    norm = body.replace("\r\n", "\n").strip("\n")
    return hashlib.sha256(norm.encode("utf-8", "surrogateescape")).hexdigest()[:16]


def begin_line():
    return f"<!-- cross-ai:rules begin (edit {show(master_path())}, not here) -->"


def block_text(body):
    lines = [begin_line(), f"<!-- cross-ai:rules sha256={digest(body)} -->"]
    if body:
        lines.append(body)
    lines.append(END_LINE)
    return "\n".join(lines)


def find_block(text):
    """找托管块：{start, end, text, recorded, body}；没有返回 None；标记不配对抛 ValueError。"""
    begins, ends = list(BEGIN_RE.finditer(text)), list(END_RE.finditer(text))
    if not begins and not ends:
        return None
    if len(begins) != 1 or len(ends) != 1 or ends[0].start() < begins[0].end():
        raise ValueError(T(f"找到 {len(begins)} 行 begin、{len(ends)} 行 end 标记，配不上对",
                           f"found {len(begins)} begin and {len(ends)} end marker line(s); they do not pair up"))
    b, e = begins[0], ends[0]
    inner = re.sub(r"\r?\n\Z", "", re.sub(r"\A\r?\n", "", text[b.end():e.start()]))
    first, _, rest = inner.partition("\n")
    m = HASH_RE.match(first)
    recorded, body = (m.group(1), rest) if m else (None, inner)
    return {"start": b.start(), "end": e.end(), "text": text[b.start():e.end()].replace("\r\n", "\n").rstrip("\r"),
            "recorded": recorded, "body": body}


def with_block(text, body):
    """把托管块放进 text：已有就原地替换，没有就加在末尾（前面空一行）。"""
    new = block_text(body)
    blk = find_block(text)
    if blk:
        return text[:blk["start"]] + new + text[blk["end"]:]
    if not text:
        return new + "\n"
    return text + ("" if text.endswith("\n") else "\n") + "\n" + new + "\n"


def without_block(text):
    """去掉托管块，连同 apply 加在它前面的空行。没有块就原样返回。"""
    blk = find_block(text)
    if not blk:
        return text
    before, after = text[:blk["start"]], text[blk["end"]:]
    after = after[2:] if after.startswith("\r\n") else after[1:] if after.startswith("\n") else after
    if not after:
        if before.endswith("\r\n\r\n"):
            before = before[:-2]
        elif before.endswith("\n\n"):
            before = before[:-1]
        if not before.strip():
            before = ""
    return before + after


def inspect(vendor, master=None):
    """某一家目标文件的状态。master 是母本全文（没有母本传 None）。"""
    path = target_path(vendor)
    info = {"vendor": vendor, "name": NAMES[vendor], "path": str(path), "exists": path.exists(),
            "installed": vendor_root(vendor).is_dir()}
    if not path.exists():
        info["state"] = "no-file" if info["installed"] else "not-installed"
        return info
    try:
        blk = find_block(read_text(path))
    except (ValueError, OSError) as e:
        info.update(state="broken", detail=str(e))
        return info
    if blk is None:
        info["state"] = "no-block"
    elif blk["recorded"] != digest(blk["body"]):
        info["state"] = "hand-edited"
    elif master is None:
        info["state"] = "unknown"
    else:
        info["state"] = "in-sync" if blk["text"] == block_text(render(master, vendor)) else "out-of-date"
    return info


def load_master():
    p = master_path()
    return read_text(p) if p.is_file() else None


# ---------------------------------------------------------------- 输出小工具

def _state_text(state):
    zh, en, _, _ = STATES[state]
    return T(zh, en)


def _hint(state):
    _, _, zh, en = STATES[state]
    return T(zh, en) if zh else ""


def _row(info, text):
    return f"{info['name']:<12} {show(info['path']):<34} {text}"


def _kb(n):
    return f"{n / 1024:.1f} KB"


def _diff(old, new, limit=40):
    lines = list(difflib.unified_diff(old.split("\n") if old else [], new.split("\n") if new else [],
                                      lineterm="", n=1))[2:]
    if len(lines) > limit:
        lines = lines[:limit] + [T(f"  …（还有 {len(lines) - limit} 行）", f"  … ({len(lines) - limit} more lines)")]
    return "\n".join("    " + x for x in lines)


# ---------------------------------------------------------------- 命令

def cmd_status(args):
    master = load_master()
    infos = [inspect(v, master) for v in VENDORS]
    probs = master_problems(master) if master is not None else []
    if getattr(args, "json", False):
        size = len(master.encode("utf-8", "surrogateescape")) if master is not None else 0
        print(json.dumps({"master": {"path": str(master_path()), "exists": master is not None, "bytes": size,
                                     "warnings": probs}, "targets": infos}, ensure_ascii=False, indent=1))
        return
    if master is None:
        print(T(f"母本：{show(master_path())}（还没有 → cross-ai rules init）",
                f"Master: {show(master_path())} (missing → cross-ai rules init)"))
    else:
        print(T(f"母本：{show(master_path())}（{_kb(len(master.encode('utf-8', 'surrogateescape')))}）",
                f"Master: {show(master_path())} ({_kb(len(master.encode('utf-8', 'surrogateescape')))})"))
    for p in probs:
        print(f"⚠ {p}")
    for info in infos:
        hint = "cross-ai rules init" if master is None and info["state"] in ("no-file", "no-block") else _hint(info["state"])
        detail = T("：", ": ") + info["detail"] if info.get("detail") else ""
        print(_row(info, _state_text(info["state"]) + detail + (f" → {hint}" if hint else "")))


def _new_text(vendor, master):
    """(旧全文, 新全文, 旧块正文)；文件不存在时旧全文为 None。"""
    path = target_path(vendor)
    old = read_text(path) if path.exists() else None
    blk = find_block(old) if old else None
    return old, with_block(old or "", render(master, vendor)), (blk["body"] if blk else "")


def cmd_apply(args):
    master = load_master()
    if master is None:
        xc.die(T(f"还没有母本 {show(master_path())}。先 cross-ai rules init（可以 --from claude 从现有的说明文件生成）。",
                 f"No master at {show(master_path())}. Run cross-ai rules init first (--from claude seeds it from an existing file)."))
    for p in master_problems(master):
        print(f"⚠ {p}")
    bad = 0
    for v in parse_vendors(args.to):
        info = inspect(v, master)
        state = info["state"]
        if state == "not-installed":
            print(_row(info, T("没装（目录不存在），跳过", "not installed (no directory), skipped")))
            continue
        if state == "broken":
            bad += 1
            print(_row(info, T(f"标记不完整，没动：{info['detail']} → {_hint(state)}",
                               f"broken markers, left alone: {info['detail']} → {_hint(state)}")))
            continue
        if state == "hand-edited" and not args.force:
            bad += 1
            print(_row(info, T(f"块被手改过，没动 → {_hint(state)}", f"block edited by hand, left alone → {_hint(state)}")))
            continue
        if state == "in-sync":
            print(_row(info, T("已同步，不用改", "in sync, nothing to do")))
            continue
        old, new, old_body = _new_text(v, master)
        action = {"no-file": T("新建文件，写入托管块", "create the file with the managed block"),
                  "no-block": T("在文件末尾加托管块", "append the managed block"),
                  }.get(state, T("更新托管块", "update the managed block"))
        if args.dry_run:
            print(_row(info, T(f"会{action}", f"would {action}")))
            diff = _diff(old_body, render(master, v))
            if diff:
                print(diff)
            continue
        try:
            bak = backup(target_path(v))
            write_text(target_path(v), new)
        except OSError as e:
            bad += 1
            print(_row(info, T(f"写不了：{e}", f"cannot write: {e}")))
            continue
        tail = T(f"（备份：{show(bak)}）", f" (backup: {show(bak)})") if bak else ""
        print(_row(info, T(f"已{action}", f"done: {action}") + tail))
    if args.dry_run:
        print(T("这是预演，什么都没改。", "Dry run: nothing was changed."))
    if bad:
        sys.exit(1)


def cmd_remove(args):
    bad = 0
    for v in parse_vendors(args.to):
        info = inspect(v)
        state = info["state"]
        if state in ("no-file", "not-installed", "no-block"):
            print(_row(info, T("没有托管块", "no managed block")))
            continue
        if state == "broken":
            bad += 1
            print(_row(info, T(f"标记不完整，没动：{info['detail']}", f"broken markers, left alone: {info['detail']}")))
            continue
        if state == "hand-edited" and not args.force:
            bad += 1
            print(_row(info, T("块被手改过，没动 → 确认不要这些改动就加 --force",
                               "block edited by hand, left alone → add --force if the edits can go")))
            continue
        path = target_path(v)
        new = without_block(read_text(path))
        if args.dry_run:
            print(_row(info, T("会去掉托管块" + ("，文件只剩空白，会删掉文件" if not new.strip() else ""),
                               "would remove the managed block" + (" and the then-empty file" if not new.strip() else ""))))
            continue
        try:
            bak = backup(path)
            if new.strip():
                write_text(path, new)
                done = T("已去掉托管块", "managed block removed")
            else:
                os.unlink(path)
                done = T("已去掉托管块；文件只剩空白，已删掉", "managed block removed; the file was otherwise empty and is deleted")
        except OSError as e:
            bad += 1
            print(_row(info, T(f"写不了：{e}", f"cannot write: {e}")))
            continue
        print(_row(info, done + (T(f"（备份：{show(bak)}）", f" (backup: {show(bak)})") if bak else "")))
    if args.dry_run:
        print(T("这是预演，什么都没改。", "Dry run: nothing was changed."))
    if bad:
        sys.exit(1)


def _template():
    return T(
        "<!-- cross-ai 母本规则：cross-ai rules apply 会把这里的内容同步到 Claude Code、Codex、Antigravity 的全局说明里。 -->\n"
        "<!-- 只给某几家的段落：单独一行写 only 标记，结尾单独一行写 /only，例如下面这段只给 Codex。 -->\n"
        "\n"
        "<!-- only: codex -->\n"
        "<!-- （这里写只给 Codex 的规则） -->\n"
        "<!-- /only -->\n",
        "<!-- cross-ai master rules: cross-ai rules apply copies this into the global instructions of Claude Code, Codex and Antigravity. -->\n"
        "<!-- Target-only sections: an only marker on its own line, closed by /only, e.g. this one is for Codex only. -->\n"
        "\n"
        "<!-- only: codex -->\n"
        "<!-- (rules for Codex only) -->\n"
        "<!-- /only -->\n")


def cmd_init(args):
    master = master_path()
    if master.exists() and not args.force:
        xc.die(T(f"已经有母本 {show(master)}。要重新生成加 --force（会先备份）。",
                 f"{show(master)} already exists. Add --force to regenerate it (a backup is made first)."))
    src, vendor, path = args.frm, None, None
    if not src:
        text = _template()
    else:
        vendor = ALIASES.get(src.strip().lower())
        path = target_path(vendor) if vendor else Path(src).expanduser()
        if not path.is_file():
            xc.die(T(f"找不到 {show(path)}。", f"{show(path)} not found."))
        try:
            outside = without_block(read_text(path)).replace("\r\n", "\n").strip("\n")
        except ValueError as e:
            xc.die(T(f"{show(path)}：{e}，先手动修好。", f"{show(path)}: {e}; fix it by hand first."))
        if not outside.strip():
            xc.die(T(f"{show(path)} 里托管块外面没有内容。", f"{show(path)} has no content outside the managed block."))
        if vendor:
            others = ",".join(x for x in VENDORS if x != vendor)
            text = f"<!-- only: {others} -->\n{outside}\n<!-- /only -->\n"
        else:
            text = outside + "\n"
    try:
        bak = backup(master)
        write_text(master, text)
    except OSError as e:
        xc.die(T(f"写不了 {show(master)}：{e}", f"cannot write {show(master)}: {e}"))
    size = _kb(len(text.encode("utf-8", "surrogateescape")))
    if not src:
        print(T(f"已新建母本 {show(master)}。把三家都要遵守的规则写进去，然后 cross-ai rules apply --dry-run 看看会改什么。",
                f"Created {show(master)}. Write the rules all three should follow, then run cross-ai rules apply --dry-run."))
    else:
        print(T(f"已从 {show(path)} 生成母本 {show(master)}（{size}）。", f"Seeded {show(master)} from {show(path)} ({size})."))
        if vendor:
            print(T(f"这些内容本来就在 {NAMES[vendor]} 的说明文件里，所以先用 <!-- only: {others} --> 包起来，只发给另外两家，"
                    f"免得 {NAMES[vendor]} 读到两份。\n想改成全由母本管：删掉 {show(path)} 里托管块外的这些内容，再删掉 rules.md 里 only 那两行。",
                    f"This text already lives in {NAMES[vendor]}'s file, so it is wrapped in <!-- only: {others} --> to reach only the "
                    f"other two and {NAMES[vendor]} does not read it twice.\nTo let the master own it: delete it from {show(path)} "
                    f"(outside the block) and remove the two only lines in rules.md."))
        print(T("下一步：cross-ai rules apply --dry-run 看看会改什么。", "Next: cross-ai rules apply --dry-run to preview the changes."))
    if bak:
        print(T(f"旧母本备份在 {show(bak)}。", f"The old master was backed up to {show(bak)}."))
    for p in master_problems(text):
        print(f"⚠ {p}")


def register(sub):
    p = sub.add_parser("rules", help=T("一份母本规则同步到三家的全局说明（CLAUDE.md / AGENTS.md）",
                                       "Sync one master rules file into each tool's global instructions"))
    rs = p.add_subparsers(dest="rules_cmd", required=True)
    s = rs.add_parser("status", help=T("每家的说明文件和母本是否一致", "is each target in sync with the master"))
    s.add_argument("--json", action="store_true", help=T("输出 JSON", "print JSON"))
    s.set_defaults(func=cmd_status)
    s = rs.add_parser("apply", help=T("把母本写进各家的托管块（写之前备份）", "write the master into each managed block (with backups)"))
    s.add_argument("--dry-run", action="store_true", help=T("只看会改什么，不写", "preview only"))
    s.add_argument("--force", action="store_true", help=T("块被手改过也覆盖", "overwrite blocks edited by hand"))
    s.add_argument("--to", help=T("只同步这几家，逗号分隔：claude,codex,agy", "only these targets, comma separated"))
    s.set_defaults(func=cmd_apply)
    s = rs.add_parser("init", help=T("生成母本（可以从现有的说明文件生成）", "create the master, optionally from an existing file"))
    s.add_argument("--from", dest="frm", metavar="claude|codex|agy|PATH",
                   help=T("从这家的说明文件（托管块以外的内容）或这个文件生成", "seed from this tool's file (outside the block) or a path"))
    s.add_argument("--force", action="store_true", help=T("已有母本也重新生成（先备份）", "replace an existing master (backed up)"))
    s.set_defaults(func=cmd_init)
    s = rs.add_parser("remove", help=T("从各家说明文件里去掉托管块", "remove the managed block from each target"))
    s.add_argument("--dry-run", action="store_true", help=T("只看会改什么，不写", "preview only"))
    s.add_argument("--force", action="store_true", help=T("块被手改过也去掉", "remove blocks edited by hand too"))
    s.add_argument("--to", help=T("只处理这几家，逗号分隔", "only these targets, comma separated"))
    s.set_defaults(func=cmd_remove)
