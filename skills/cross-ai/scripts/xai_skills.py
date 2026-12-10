"""cross-ai skills：三家各有各的 skill 文件夹时（大多数人都是这样），看哪些 skill 只有一家有、内容对不上，
按需补齐；ask / review / transfer / 交接卡用来查「对方有没有这个 skill」的工具也在这里。

    cross-ai skills status [--all] [--json]
    cross-ai skills sync   [--only a,b] [--to claude,codex,agy] [--from claude|codex|agy] [--link|--copy] [--force] [--apply]

三家放个人 skill 的地方（每个 skill 一个文件夹，里面有 SKILL.md）：
    Claude Code  ~/.claude/skills/<名字>/
    Codex        $CODEX_HOME/skills/<名字>/          （.system/ 里是 Codex 自带的，不管）
    Antigravity  ~/.gemini/config/skills/<名字>/    （~/.gemini/antigravity/builtin/skills 是自带的，不管）
SKILL.md 开头要有 YAML frontmatter，写 name 和 description；Codex 和 Antigravity 会丢掉没有的。

不要求三家共用一个文件夹。sync 默认只打印要做什么，--apply 才动手：
- 缺的复制一份（--link 改成建链接：原件一改三家一起变；用户已经靠链接共用这个 skill 时——原件本身是链接，或者另一家
  链到了它——默认也建链接指过去，--copy 才复制）。副本里放一个 .cross-ai-skill.json，记下从哪来、
  复制时的内容哈希；原件之后改了，下次 sync 更新副本；副本被手改过就不覆盖（--force 才覆盖）。
- 几家都有同名 skill 但内容不同：不动，说明情况；--from 指定以哪家为准、再加 --force 才覆盖，
  被换下来的先移到 $CROSS_AI_HOME/backups/skills/（每个 skill 每家留最近 5 份）。
- 本来就是同一个文件夹（链接到同一处）的算「共用」，不用做什么。
- 插件带的、各家自带的不列、不同步；cross-ai 自己由 install.sh 装。配置项 skills_ignore（名字或通配符）跳过的也不管。

只用 Python 标准库（3.9+）。不调用任何模型。
"""
import fnmatch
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
APPS = {"claude": "Claude Code", "codex": "Codex", "agy": "Antigravity"}
ALIASES = {"claude": "claude", "codex": "codex", "agy": "agy", "antigravity": "agy", "gemini": "agy"}
MARKER = ".cross-ai-skill.json"  # cross-ai 复制出来的副本里放的说明文件
SKIP = ("__pycache__", ".DS_Store", ".git", MARKER)  # 算哈希、复制时都不算的
SELF = "cross-ai"
NAME_RE = re.compile(r"^[A-Za-z0-9][\w.-]{0,80}$")
COPY_MAX_BYTES = 50 * 1024 * 1024  # 超过这么大（或这么多文件）的 skill 不复制，除非 --force
COPY_MAX_FILES = 3000
HASH_FILE_MAX = 4 * 1024 * 1024  # 单个文件超过这么大时只读开头和结尾算哈希
HASH_MAX_FILES = 20000
KEEP_BACKUPS = 5
PLUGIN_WALK_MAX = 20000  # 在插件目录里按名字找 skill 时最多看这么多个文件夹
FM_RE = re.compile(r"\A﻿?---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|\Z)", re.S)
MCP_TOOL_RE = re.compile(r"\bmcp__([A-Za-z0-9-]+(?:_[A-Za-z0-9-]+)*?)__\w")
# 交接时「点名要用某个 skill」的写法：/名字、$名字、名字 skill、skill 名字、「名字」这个技能……（{n} 换成名字）
# 名字前后只看 ASCII 边界：中文里名字前后常常直接挨着汉字（「用jiujiastudy技能」）
MENTION_TMPL = (r"(?<![A-Za-z0-9_./$-])[/$]{n}(?![A-Za-z0-9_/-])"
                r"|(?<![A-Za-z0-9_/-]){n}[」”\"'`]?\s*(?:的|这个|那个|这套)?\s*(?:skills?(?![A-Za-z])|技能)"
                r"|(?:skills?|技能)\s*[：:]?\s*[「“\"'`]?{n}(?![A-Za-z0-9_/-])")


# ---------------------------------------------------------------- 路径

def vendor_root(vendor):
    """这一家的配置目录；不存在就当没装。"""
    return {"claude": xc.home() / ".claude", "codex": xc.codex_home(), "agy": xc.home() / ".gemini"}[vendor]


def installed(vendor):
    return vendor_root(vendor).is_dir()


def skills_dir(vendor):
    """这一家的个人 skill 文件夹（cross-ai 只往这里放东西）。"""
    return {"claude": xc.home() / ".claude" / "skills", "codex": xc.codex_home() / "skills",
            "agy": xc.home() / ".gemini" / "config" / "skills"}[vendor]


def builtin_dirs(vendor):
    """各家自带的 skill（只读，不列、不同步，只在按名字找的时候用）。"""
    return {"claude": [], "codex": [xc.codex_home() / "skills" / ".system"],
            "agy": [xc.home() / ".gemini" / "antigravity" / "builtin" / "skills"]}[vendor]


def plugin_dirs(vendor):
    return {"claude": [xc.home() / ".claude" / "plugins"], "codex": [xc.codex_home() / "plugins"],
            "agy": [xc.home() / ".gemini" / "config" / "plugins"]}[vendor]


def show(path):
    """给人看的路径：家目录下的写成 ~/…"""
    p, h = str(path), str(xc.home()).rstrip(os.sep)
    return "~" + p[len(h):] if p == h or p.startswith(h + os.sep) else p


def parse_vendors(value):
    if not value:
        return list(VENDORS)
    out = []
    for raw in re.split(r"[,\s]+", value.strip().lower()):
        if not raw:
            continue
        if raw not in ALIASES:
            xc.die(T(f"不认识 {raw}。可选：claude、codex、agy。", f"Unknown app {raw}. Use claude, codex or agy."))
        if ALIASES[raw] not in out:
            out.append(ALIASES[raw])
    return [v for v in VENDORS if v in out]


# ---------------------------------------------------------------- 读 skill

def _entry(vendor, path, kind="user"):
    path = Path(path)
    md = path / "SKILL.md"
    try:
        if not md.is_file():
            return None
    except OSError:
        return None
    return {"name": path.name, "vendor": vendor, "path": str(path), "real": os.path.realpath(path),
            "link": path.is_symlink(), "skill_md": str(md), "kind": kind}


def list_skills(vendor):
    """{名字: entry}：这一家个人 skill 文件夹里每个带 SKILL.md 的子文件夹（含指向别处的链接）。"""
    d = skills_dir(vendor)
    try:
        names = sorted(os.listdir(d))
    except OSError:
        return {}
    out = {}
    for n in names:
        if n.startswith(".") or not NAME_RE.match(n):
            continue
        e = _entry(vendor, d / n)
        if e:
            out[n] = e
    return out


def read_marker(entry):
    """cross-ai 复制出来的副本里的说明（不是副本返回 None）。"""
    m = xc.read_json(Path(entry["path"]) / MARKER, None)
    return m if isinstance(m, dict) and m.get("by") == "cross-ai" else None


_HASHES = {}


def tree_hash(path):
    """{hash, files, bytes}：文件夹里每个文件的相对路径和内容（链接只算它指向哪）。按真实路径缓存（一次运行内）。"""
    real = os.path.realpath(path)
    if real in _HASHES:
        return _HASHES[real]
    h, files, size = hashlib.sha256(), 0, 0
    for root, dirs, fs in os.walk(real):
        links = [d for d in dirs if os.path.islink(os.path.join(root, d))]
        dirs[:] = sorted(d for d in dirs if d not in SKIP and d not in links)
        for f in sorted(fs + links):
            if f in SKIP:
                continue
            p = os.path.join(root, f)
            rel = os.path.relpath(p, real).replace(os.sep, "/")
            h.update(rel.encode("utf-8", "surrogateescape") + b"\0")
            if os.path.islink(p):
                h.update(b"L" + os.readlink(p).encode("utf-8", "surrogateescape") + b"\0")
                continue
            try:
                st = os.stat(p)
                with open(p, "rb") as fh:
                    if st.st_size <= HASH_FILE_MAX:
                        h.update(fh.read())
                    else:
                        h.update(fh.read(65536))
                        fh.seek(-65536, os.SEEK_END)
                        h.update(fh.read(65536) + str(st.st_size).encode())
            except OSError:
                continue
            files += 1
            size += st.st_size
            if files >= HASH_MAX_FILES:
                break
        if files >= HASH_MAX_FILES:
            break
    _HASHES[real] = res = {"hash": h.hexdigest()[:16], "files": files, "bytes": size}
    return res


def forget_hash(path):
    _HASHES.pop(os.path.realpath(path), None)


def frontmatter(md_path):
    """SKILL.md 开头 frontmatter 里的 name / description（没有就是空的）。"""
    try:
        with open(md_path, encoding="utf-8", errors="replace") as f:
            text = f.read(20000)
    except OSError:
        return {}
    m = FM_RE.match(text)
    out = {}
    for line in (m.group(1).splitlines() if m else []):
        mm = re.match(r"^(name|description)\s*:\s*(.*)$", line)
        if mm and mm.group(1) not in out:
            out[mm.group(1)] = mm.group(2).strip().strip("\"'")
    return out


def mcp_servers_mentioned(md_path):
    """SKILL.md 里提到的 MCP 工具（mcp__<服务器>__<工具>）的服务器名：对方没配这个服务器，照着做也用不了。"""
    try:
        text = Path(md_path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    return sorted(set(MCP_TOOL_RE.findall(text)))


def ignored(name, cfg=None):
    pats = xc.cfg_strings(cfg if cfg is not None else xc.load_config(), "skills_ignore")
    return any(fnmatch.fnmatchcase(name, p) for p in pats)


# ---------------------------------------------------------------- 按名字找、问某家有没有

_FOUND = {}


def _walk_plugins(roots, base, plugin):
    """在插件目录里按名字找 SKILL.md：文件夹名是 base，或者（插件根目录就是 skill 时）上一级文件夹名是 base。"""
    hits, seen = [], 0
    for root in roots:
        if not root.is_dir():
            continue
        for cur, dirs, fs in os.walk(root):
            seen += 1
            if seen > PLUGIN_WALK_MAX:
                return hits
            dirs[:] = [d for d in dirs if not d.startswith(".") and d not in ("node_modules", "__pycache__")]
            if "SKILL.md" in fs:
                p = Path(cur)
                if base in (p.name, p.parent.name):
                    hits.append(p)
    if plugin:
        hits.sort(key=lambda p: f"{os.sep}{plugin}{os.sep}" not in str(p) + os.sep)
    return hits


def find(name, prefer=None, plugins=True):
    """按名字找 skill，返回 entry（多一个 kind：user / builtin / plugin），找不到返回 None。
    先找 prefer 那家的个人 skill，再找另外两家的，再找各家自带的，最后（plugins 为真时）找插件里的。
    名字可以写成「插件名:skill 名」（Claude 的插件 skill 这样叫）。"""
    name = (name or "").strip().lstrip("/$")
    key = (name, prefer, plugins, str(xc.home()), str(xc.codex_home()))
    if key in _FOUND:
        return _FOUND[key]
    plugin, _, base = name.rpartition(":")
    order = ([prefer] if prefer in VENDORS else []) + [v for v in VENDORS if v != prefer]
    found = None
    if NAME_RE.match(base):
        for v in order:
            found = _entry(v, skills_dir(v) / base)
            if found:
                break
        for v in order:
            if found:
                break
            for d in builtin_dirs(v):
                found = _entry(v, d / base, "builtin")
                if found:
                    break
        if not found and plugins:
            for v in order:
                hits = _walk_plugins(plugin_dirs(v), base, plugin)
                if hits:
                    found = _entry(v, hits[0], "plugin")
                    found["name"] = base
                    break
    _FOUND[key] = found
    return found


_KNOWN = {}


def is_skill_path(md_path):
    """这个 SKILL.md 是不是某家装着的 skill：在三家的个人 / 自带 / 插件 skill 文件夹里，或者就是那些文件夹里的链接
    指向的地方（比如共用的 ~/AI-Shared/skills/x）。文件得真的在。"""
    p = os.path.expanduser(str(md_path or ""))
    if not os.path.isabs(p) or not os.path.isfile(p):
        return False
    key = (str(xc.home()), str(xc.codex_home()))
    if key not in _KNOWN:
        roots, reals = set(), set()
        for v in VENDORS:
            for d in [skills_dir(v)] + builtin_dirs(v) + plugin_dirs(v):
                roots.update({os.path.abspath(d), os.path.realpath(d)})
            reals.update(e["real"] for e in list_skills(v).values())
        _KNOWN[key] = (roots, reals)
    roots, reals = _KNOWN[key]
    d = os.path.dirname(os.path.abspath(p))
    real = os.path.realpath(d)
    return real in reals or any(x.startswith(r + os.sep) for r in roots for x in (d, real))


def status_for(vendor, name, ref=None):
    """vendor 那家有没有叫 name 的 skill（只看它的个人 skill 文件夹和自带的）：
    'same'（有；给了 ref 时内容也一样）、'differs'（有，但和 ref 内容不同）、'missing'、'not-installed'。
    名字写成「插件:名字」的只看冒号后面那段。"""
    if not installed(vendor):
        return "not-installed"
    base = (name or "").strip().lstrip("/$").rpartition(":")[2]
    if not NAME_RE.match(base):
        return "missing"
    e = _entry(vendor, skills_dir(vendor) / base)
    for d in builtin_dirs(vendor):
        e = e or _entry(vendor, d / base, "builtin")
    if not e:
        return "missing"
    if ref and ref.get("path") and os.path.realpath(ref["path"]) != e["real"]:
        if tree_hash(ref["path"])["hash"] != tree_hash(e["path"])["hash"]:
            return "differs"
    return "same"


def known_names():
    """三家个人 skill 文件夹里所有 skill 的名字（自动认「点名要用的 skill」时用）。"""
    names = set()
    for v in VENDORS:
        names.update(list_skills(v))
    return names


def mentioned(text, names=None):
    """文字里明确点名要用的 skill（/名字、$名字、名字 skill、skill 名字、「名字」这个技能……），按出现先后。
    只认三家个人 skill 文件夹里有的名字；单纯提到一个词不算。"""
    text = text or ""
    if not text.strip():
        return []
    hits = []
    for n in names if names is not None else known_names():
        if len(n) < 2 or n.lower() not in text.lower():
            continue
        m = re.search(MENTION_TMPL.format(n=re.escape(n)), text, re.I)
        if m:
            hits.append((m.start(), n))
    return [n for _, n in sorted(hits)]


# ---------------------------------------------------------------- 三家对照

def survey():
    """(装了的几家, 行)。每行：{name, entries: {vendor: entry 或 None}, cells: {vendor: cell}}。
    entry 另带 hash / files / bytes / marker；cell = {state, group, shared, copy}：
    state：missing / not-installed / same / differs；group：内容相同的一组用同一个字母（A、B…）；
    shared：和另一家是同一个文件夹；copy：cross-ai 副本的状态（ok / outdated / edited / orphan），不是副本为 None。"""
    vendors = [v for v in VENDORS if installed(v)]
    by = {v: list_skills(v) for v in vendors}
    names = sorted(set().union(*[set(d) for d in by.values()])) if by else []
    rows = []
    for n in names:
        entries = {v: by[v].get(n) if v in by else None for v in VENDORS}
        letters = {}
        for v in VENDORS:
            e = entries[v]
            if not e:
                continue
            e.update(tree_hash(e["path"]))
            e["marker"] = read_marker(e)
            letters.setdefault(e["hash"], "ABCDEFGH"[len(letters)])
        cells = {}
        reals = [e["real"] for e in entries.values() if e]
        for v in VENDORS:
            e = entries[v]
            if v not in vendors:
                cells[v] = {"state": "not-installed"}
                continue
            if not e:
                cells[v] = {"state": "missing"}
                continue
            cells[v] = {"state": "same" if len(letters) == 1 else "differs", "group": letters[e["hash"]],
                        "shared": reals.count(e["real"]) > 1, "copy": _copy_state(e)}
        rows.append({"name": n, "entries": entries, "cells": cells})
    return vendors, rows


def _copy_state(e):
    m = e.get("marker")
    if not m:
        return None
    if m.get("copied_hash") and e["hash"] != m["copied_hash"]:
        return "edited"
    src = m.get("source_real") or m.get("source")
    if not src or not (Path(src) / "SKILL.md").is_file():
        return "orphan"
    return "ok" if tree_hash(src)["hash"] == m.get("source_hash") else "outdated"


def _row_ok(row, vendors):
    """三家（装了的）都有、内容一样、没有过时或改过的副本。"""
    return all(row["cells"][v]["state"] == "same" and row["cells"][v].get("copy") in (None, "ok") for v in vendors)


_CELL = {
    "missing": ("—", "—"), "not-installed": ("（没装）", "(n/a)"),
    "shared": ("共用", "shared"), "ok": ("副本", "copy"), "outdated": ("旧副本", "old copy"),
    "edited": ("改过的副本", "edited copy"), "orphan": ("副本（原件没了）", "copy (source gone)"),
}


def _cell_text(c):
    st = c["state"]
    if st in ("missing", "not-installed"):
        return T(*_CELL[st])
    s = "✓" if st == "same" else f"≠{c['group']}"
    extra = [T(*_CELL[c["copy"]])] if c.get("copy") else []
    if c.get("shared"):
        extra.append(T(*_CELL["shared"]))
    return s + (" " + " ".join(extra) if extra else "")


def _width(s):
    return sum(2 if ord(ch) > 0x2E7F else 1 for ch in s)


def _pad(s, n):
    return s + " " * max(1, n - _width(s))


def cmd_status(args):
    vendors, rows = survey()
    if args.json:
        out = []
        for r in rows:
            item = {"name": r["name"], "ok": _row_ok(r, vendors), "apps": {}}
            for v in VENDORS:
                c, e = dict(r["cells"][v]), r["entries"][v]
                if e:
                    c.update(path=e["path"], real=e["real"], hash=e["hash"], files=e["files"], bytes=e["bytes"])
                item["apps"][v] = c
            out.append(item)
        print(json.dumps({"apps": {v: {"installed": v in vendors, "dir": str(skills_dir(v))} for v in VENDORS},
                          "skills": out}, ensure_ascii=False, indent=1))
        return
    if not vendors:
        print(T("三家都没装（找不到 ~/.claude、$CODEX_HOME、~/.gemini）。", "None of the three apps is installed."))
        return
    for v in VENDORS:
        where = show(skills_dir(v)) if v in vendors else T("没装", "not installed")
        print(f"{NAMES[v]:<12} {where}")
    print()
    same = [r for r in rows if _row_ok(r, vendors)]
    show_rows = rows if args.all else [r for r in rows if not _row_ok(r, vendors)]
    if show_rows:
        w = max(12, max(_width(r["name"]) for r in show_rows) + 2)
        cols = {v: max(14, max(_width(_cell_text(r["cells"][v])) for r in show_rows) + 2) for v in VENDORS}
        print(_pad("skill", w) + "".join(_pad(NAMES[v], cols[v]) for v in VENDORS).rstrip())
        for r in show_rows:
            print(_pad(r["name"], w) + "".join(_pad(_cell_text(r["cells"][v]), cols[v]) for v in VENDORS).rstrip())
        print()
    partial = [r for r in rows if any(r["cells"][v]["state"] == "missing" for v in vendors)]
    differ = [r for r in rows if any(r["cells"][v]["state"] == "differs" for v in vendors)]
    stale = [r for r in rows if any(r["cells"][v].get("copy") in ("outdated", "edited", "orphan") for v in vendors)]
    print(T(f"共 {len(rows)} 个：{len(vendors)} 家都有、内容一样的 {len(same)} 个"
            + ("" if args.all or not same else "（--all 一起列出）")
            + f"；只有部分家有的 {len(partial)} 个；同名但内容不同的 {len(differ)} 个；要更新或被手改过的副本 {len(stale)} 个。",
            f"{len(rows)} skills: {len(same)} identical in all {len(vendors)} apps"
            + ("" if args.all or not same else " (--all lists them)")
            + f"; {len(partial)} only in some; {len(differ)} with the same name but different content; "
            f"{len(stale)} copies out of date or edited by hand."))
    if differ:
        print(T("≠A / ≠B：同名但内容不同，字母一样的内容一样。", "≠A / ≠B: same name, different content; the same letter means the same content."))
    if partial or stale:
        print(T("→ cross-ai skills sync 看怎么补齐（只打印，加 --apply 才动手）",
                "→ cross-ai skills sync shows how to fill the gaps (prints only; --apply makes the changes)"))
    if partial or differ:
        print(T("交接时对方没有的 skill：ask / review 加 --skill 名字，cross-ai 会把它的 SKILL.md 附过去。",
                "When handing work over, ask / review --skill NAME attaches that skill's SKILL.md for the other app."))


# ---------------------------------------------------------------- sync：计划

def _source_problems(e, force):
    """复制之前要说的：缺 frontmatter、太大。返回 [{kind, block, msg}]（block：不加 --force 就不做）。"""
    out = []
    fm = frontmatter(e["skill_md"])
    if not fm.get("name") or not fm.get("description"):
        miss = "、".join(k for k in ("name", "description") if not fm.get(k))
        miss_en = ", ".join(k for k in ("name", "description") if not fm.get(k))
        out.append(("frontmatter", T(f"SKILL.md 开头的 frontmatter 缺 {miss}，Codex 和 Antigravity 会不加载它（先补上；硬要复制加 --force）",
                            f"SKILL.md has no {miss_en} in its frontmatter, so Codex and Antigravity will not load it "
                            "(add it first, or --force to copy anyway)")))
    if e["bytes"] > COPY_MAX_BYTES or e["files"] > COPY_MAX_FILES:
        out.append(("size", T(f"太大（{e['files']} 个文件，{e['bytes'] / 1048576:.0f} MB），不复制（--link 建链接，或 --force）",
                            f"too big ({e['files']} files, {e['bytes'] / 1048576:.0f} MB) to copy (use --link, or --force)")))
    return [{"kind": k, "block": not force, "msg": m} for k, m in out]


def plan(only=None, to=None, frm=None, force=False, link=False, copy=False):
    """要做的事：[{name, vendor, act, src, dst, why, notes}]。act：copy / link / update / replace / skip / conflict。
    vendor 是目标那家；conflict 时 vendor 为 None。"""
    vendors, rows = survey()
    targets = [v for v in (to or VENDORS) if v in vendors]
    cfg = xc.load_config()
    acts = []
    names = {r["name"] for r in rows}
    for n in only or []:
        if n not in names:
            acts.append({"name": n, "vendor": None, "act": "skip", "why": T("三家的个人 skill 文件夹里都没有这个名字",
                                                                            "no app has a personal skill with this name")})
    for row in rows:
        n = row["name"]
        if only and n not in only:
            continue
        ents = {v: e for v, e in row["entries"].items() if e}
        need = [v for v in targets if v not in ents]
        if n == SELF:
            if need:
                acts.append({"name": n, "vendor": None, "act": "skip", "why": T(
                    "cross-ai 自己用 install.sh 装（它会链接给三家）", "install cross-ai itself with install.sh (it links all three)")})
            continue
        if ignored(n, cfg):
            if only:
                acts.append({"name": n, "vendor": None, "act": "skip", "why": T("在配置项 skills_ignore 里", "listed in skills_ignore")})
            continue
        if frm:
            src = ents.get(frm)
            if not src:
                if only:
                    acts.append({"name": n, "vendor": None, "act": "skip",
                                 "why": T(f"{NAMES[frm]} 没有这个 skill", f"{NAMES[frm]} does not have this skill")})
                continue
        else:
            origs = {v: e for v, e in ents.items() if not e.get("marker")}
            if not origs:
                if need or any(_copy_state(e) == "orphan" for e in ents.values()):
                    acts.append({"name": n, "vendor": None, "act": "skip",
                                 "why": T("只剩 cross-ai 的副本，原件不见了", "only cross-ai copies are left; the original is gone")})
                continue
            if len({e["hash"] for e in origs.values()}) > 1:
                groups = "；".join(f"{NAMES[v]} {_cell_text(row['cells'][v])}" for v in origs)
                groups_en = "; ".join(f"{NAMES[v]} {_cell_text(row['cells'][v])}" for v in origs)
                acts.append({"name": n, "vendor": None, "act": "conflict", "why": T(
                    f"几家各有一份、内容不同（{groups}）。要统一的话用 --from 指定以哪家为准，再加 --force",
                    f"several apps have their own, different copies ({groups_en}). To make them match, pick one with "
                    "--from and add --force")})
                continue
            src = next(origs[v] for v in VENDORS if v in origs)
        probs = _source_problems(src, force)
        mcp = mcp_servers_mentioned(src["skill_md"])
        # 用户已经靠链接共用这个 skill（原件本身是链接，或者别的家链到了它）：照样链过去，比复制一份会过时的副本好
        shared = src["link"] or any(e is not src and e["real"] == src["real"] for e in ents.values())
        mode = "copy" if copy else ("link" if link or shared else "copy")
        for v in targets:
            if v == src["vendor"]:
                continue
            e = ents.get(v)
            act, why = None, ""
            if e is None:
                act = mode
            elif e["real"] == src["real"] or (e["hash"] == src["hash"] and not (link and e.get("marker"))):
                continue
            elif e.get("marker"):
                if _copy_state(e) == "edited" and not force:
                    act, why = "skip", T("这份 cross-ai 副本被手改过，没动（--force 才覆盖，原来的会先备份）",
                                         "this cross-ai copy was edited by hand; left alone (--force overwrites it after a backup)")
                else:
                    act = "update"
            elif not (frm and force):
                where = T(f"（指向 {show(e['real'])} 的链接）", f" (a link to {show(e['real'])})") if e["link"] else ""
                act, why = "skip", T(f"{NAMES[v]} 有自己的同名 skill{where}，内容不同；要以 {NAMES[src['vendor']]} 的为准："
                                     f"--from {src['vendor']} --force（原来的会先备份）",
                                     f"{NAMES[v]} has its own skill with this name{where} and different content; to use "
                                     f"{NAMES[src['vendor']]}'s: --from {src['vendor']} --force (the old one is backed up first)")
            else:
                act = "replace"
            live = [p for p in probs if not (p["kind"] == "size" and mode == "link")]  # 建链接不怕大
            if act in ("copy", "link", "update", "replace"):
                blocking = [p["msg"] for p in live if p["block"]]
                if blocking:
                    act, why = "skip", blocking[0]
            notes = [p["msg"] for p in live if not p["block"]]
            if mcp and act != "skip":
                notes.append(T(f"SKILL.md 用到 MCP 服务器 {', '.join(mcp)}；{NAMES[v]} 没配的话那几步做不了（cross-ai mcp status 看）",
                               f"SKILL.md uses MCP server(s) {', '.join(mcp)}; without them {NAMES[v]} cannot do those steps "
                               "(see cross-ai mcp status)"))
            acts.append({"name": n, "vendor": v, "act": act, "why": why, "src": src, "dst": e, "notes": notes, "mode": mode})
    return acts


# ---------------------------------------------------------------- sync：动手

def _backup(path, vendor, name):
    """把 path（文件夹或链接）移进备份目录，返回新位置。每家每个 skill 只留最近 KEEP_BACKUPS 份。"""
    root = xc.data_dir() / "backups" / "skills" / vendor
    root.mkdir(parents=True, exist_ok=True)
    stem = f"{name}-{time.strftime('%Y%m%d-%H%M%S')}"
    dst, i = root / stem, 1
    while os.path.lexists(dst):
        dst, i = root / f"{stem}-{i}", i + 1
    shutil.move(str(path), str(dst))
    olds = sorted(p for p in root.iterdir() if re.fullmatch(re.escape(name) + r"-\d{8}-\d{6}(?:-\d+)?", p.name))
    for old in olds[:-KEEP_BACKUPS]:
        if old.is_dir() and not old.is_symlink():
            shutil.rmtree(old, ignore_errors=True)
        else:
            try:
                old.unlink()
            except OSError:
                pass
    return dst


def apply_one(a):
    """执行一条 copy / link / update / replace。返回 (成功, 说明)。"""
    src, v, name = a["src"], a["vendor"], a["name"]
    root = skills_dir(v)
    root.mkdir(parents=True, exist_ok=True)
    dst = root / name
    tmp = root / f".{name}.cross-ai-tmp-{os.getpid()}"
    try:
        if os.path.lexists(tmp):
            shutil.rmtree(tmp) if tmp.is_dir() and not tmp.is_symlink() else tmp.unlink()
        if a["mode"] == "link":
            os.symlink(src["real"], tmp, target_is_directory=True)
        else:
            shutil.copytree(src["real"], tmp, symlinks=True, ignore=shutil.ignore_patterns(*SKIP))
            forget_hash(tmp)
            xc.write_json(tmp / MARKER, {
                "by": "cross-ai", "version": xc.VERSION, "source": src["path"], "source_real": src["real"],
                "source_vendor": src["vendor"], "source_hash": src["hash"], "copied_hash": tree_hash(tmp)["hash"],
                "copied_at": xc.now_iso(),
                "note": "Copied by `cross-ai skills sync`. Edit the original instead; this copy is updated on the next sync.",
            })
            forget_hash(tmp)
        bak = _backup(dst, v, name) if os.path.lexists(dst) else None
        os.replace(tmp, dst)
        forget_hash(dst)
    except OSError as e:
        try:
            if os.path.lexists(tmp):
                shutil.rmtree(tmp) if tmp.is_dir() and not tmp.is_symlink() else tmp.unlink()
        except OSError:
            pass
        return False, T(f"没做成：{e}", f"failed: {e}")
    return True, (T(f"（原来的移到了 {show(bak)}）", f" (the old one moved to {show(bak)})") if bak else "")


_ACT = {  # (动作, 复制时的说法, 建链接时的说法)，中英各一
    "copy": (("复制", "copy"), ("建链接", "link")), "link": (("复制", "copy"), ("建链接", "link")),
    "update": (("更新副本", "update the copy"), ("副本换成链接", "replace the copy with a link")),
    "replace": (("替换成这份", "replace with"), ("替换成链接", "replace with a link")),
    "skip": (("跳过", "skip"),) * 2, "conflict": (("不一致", "conflict"),) * 2,
}


def _describe(a):
    src = a.get("src")
    zh, en = _ACT[a["act"]][1 if a.get("mode") == "link" else 0]
    if a["act"] in ("skip", "conflict"):
        return T(f"{zh}：{a['why']}", f"{en}: {a['why']}")
    if a.get("mode") == "link":
        return T(f"{zh} → {show(src['real'])}", f"{en} → {show(src['real'])}")
    size = f"{src['files']} " + T("个文件，", "files, ") + (f"{src['bytes'] / 1024:.0f} KB" if src["bytes"] < 1048576
                                                          else f"{src['bytes'] / 1048576:.1f} MB")
    return T(f"{zh}：{show(src['path'])}（{size}）", f"{en}: {show(src['path'])} ({size})")


def cmd_sync(args):
    only = [x for x in re.split(r"[,\s]+", args.only.strip()) if x] if args.only else None
    frm = parse_vendors(args.frm) if args.frm else [None]
    if len(frm) != 1:
        xc.die(T("--from 只能写一家。", "--from takes one app."))
    frm = frm[0]
    if args.link and args.copy:
        xc.die(T("--link 和 --copy 只能选一个。", "Use either --link or --copy, not both."))
    acts = plan(only, parse_vendors(args.to) if args.to else None, frm, args.force, args.link, args.copy)
    todo = [a for a in acts if a["act"] in ("copy", "link", "update", "replace")]
    if not acts:
        print(T("没有要做的：三家的个人 skill 已经对齐。", "Nothing to do: the three apps already have the same personal skills."))
        return
    w = max(12, max(_width(a["name"]) for a in acts) + 2)
    bad = 0
    for a in acts:
        who = f"→ {NAMES[a['vendor']]}" if a["vendor"] else ""
        line = _pad(a["name"], w) + _pad(who, 16)
        if a in todo and args.apply:
            ok, extra = apply_one(a)
            bad += not ok
            line += (T("已", "done: ") + _describe(a) + extra) if ok else extra
        else:
            line += _describe(a)
        print(line.rstrip())
        for n in a.get("notes") or []:
            print(" " * w + "  ⚠ " + n)
    if not args.apply:
        if todo:
            print(T(f"\n这是预演，什么都没改。确认后加 --apply 执行（{len(todo)} 项）。",
                    f"\nDry run: nothing was changed. Add --apply to make these {len(todo)} change(s)."))
        else:
            print(T("\n没有能自动做的；上面跳过的要你决定。", "\nNothing can be done automatically; the skipped items need your decision."))
    elif todo:
        print(T("\n新装的 skill 一般要开一段新对话才会出现（Antigravity 里也可以 /skills reload）。",
                "\nNewly added skills usually show up in a new conversation (in Antigravity, /skills reload also works)."))
    if bad:
        sys.exit(1)


# ---------------------------------------------------------------- 给交接用

def handoff_lines(used, target, lang=None):
    """一段对话用到的 skill（[{name, path}]）里，target 那家没有或内容不同的，写成给人 / 给对方看的几行。
    没有要说的返回 []。"""
    en = str(lang or xc.lang()).startswith("en")
    tr = (lambda zh, e: e) if en else (lambda zh, e: zh)
    missing, differs, fixed = [], [], []
    for s in used:
        e = find(s["name"], plugins=False)
        if not (e and e["kind"] == "user"):  # 原来那家自带的或插件里的：skills sync 装不过去
            fixed.append(s["name"])
        st = status_for(target, s["name"], {"path": str(Path(s["path"]).parent)} if s.get("path") else None)
        if st == "missing":
            missing.append(s)
        elif st == "differs":
            differs.append(s)
    if not missing and not differs:
        return []
    out = []

    def where(s):
        return f" ({show(s['path'])})" if en and s.get("path") else (f"（{show(s['path'])}）" if s.get("path") else "")
    sep = ", " if en else "、"
    if missing:
        out.append(tr(f"{APPS[target]} 没装这段对话用到的 skill：", f"{APPS[target]} does not have these skills used in the conversation: ")
                   + sep.join(s["name"] + where(s) for s in missing))
    if differs:
        out.append(tr(f"{APPS[target]} 也有这些 skill，但内容和原来那家的不一样：", f"{APPS[target]} has these skills, but with different "
                      "content from the original app's: ") + sep.join(s["name"] + where(s) for s in differs))
    names = ",".join(s["name"] for s in missing + differs if s["name"] not in fixed)
    if names:
        out.append(tr(f"要接着用，先读上面的 SKILL.md；或者装过去：cross-ai skills sync --only {names} --to {target}"
                      "（先看会做什么，确认后加 --apply）",
                      f"To keep using them, read the SKILL.md above first, or install them: cross-ai skills sync --only {names} "
                      f"--to {target} (preview first, then add --apply)"))
    elif any(s.get("path") for s in missing + differs):
        out.append(tr("要接着用，先读上面的 SKILL.md。", "To keep using them, read the SKILL.md above first."))
    left = [n for n in fixed if any(s["name"] == n for s in missing + differs)]
    if left:
        out.append(tr(f"{sep.join(left)} 是原来那家自带的或插件里的，skills sync 装不过去。",
                      f"{sep.join(left)} came with the original app or a plugin; skills sync cannot install them."))
    return out


def summary_line():
    """给 cross-ai check 的一行：几家的 skill 有多少对不上。"""
    vendors, rows = survey()
    if len(vendors) < 2:
        return None
    partial = sum(any(r["cells"][v]["state"] == "missing" for v in vendors) for r in rows)
    differ = sum(any(r["cells"][v]["state"] == "differs" for v in vendors) for r in rows)
    if not partial and not differ:
        return T(f"{len(vendors)} 家的个人 skill 一样（{len(rows)} 个）", f"the {len(vendors)} apps have the same personal skills ({len(rows)})")
    return T(f"{len(rows)} 个里 {partial} 个只有部分家有、{differ} 个内容不同 → cross-ai skills status",
             f"of {len(rows)}, {partial} only in some apps and {differ} differ → cross-ai skills status")


def register(sub):
    p = sub.add_parser("skills", help=T("三家的个人 skill 对照、补齐（不要求共用一个文件夹）",
                                        "Compare and fill in the three apps' personal skills (no shared folder needed)"))
    ss = p.add_subparsers(dest="skills_cmd", required=True)
    s = ss.add_parser("status", help=T("每个 skill 在三家有没有、内容一不一样", "which app has each skill, and whether they match"))
    s.add_argument("--all", action="store_true", help=T("三家都一样的也列出来", "also list skills that already match"))
    s.add_argument("--json", action="store_true", help=T("输出 JSON", "print JSON"))
    s.set_defaults(func=cmd_status)
    s = ss.add_parser("sync", help=T("把缺的 skill 复制（或链接）给另外几家；默认只打印，--apply 才动手",
                                     "copy (or link) missing skills to the other apps; prints only unless --apply"))
    s.add_argument("--only", help=T("只管这几个 skill，逗号分隔", "only these skills, comma separated"))
    s.add_argument("--to", help=T("只补给这几家，逗号分隔：claude,codex,agy", "only to these apps, comma separated"))
    s.add_argument("--from", dest="frm", help=T("以这家的为准（几家内容不同时要用它）", "use this app's version (needed when they differ)"))
    s.add_argument("--link", action="store_true", help=T("建链接而不是复制：原件一改几家一起变", "link instead of copying, so edits show up everywhere"))
    s.add_argument("--copy", action="store_true", help=T("原件是链接时也复制（默认照样建链接指过去）",
                                                         "copy even when the original is itself a link (default: link to the same place)"))
    s.add_argument("--force", action="store_true", help=T("覆盖手改过的副本、对方自己的同名 skill（要和 --from 一起用；原来的先备份）",
                                                          "overwrite edited copies and, with --from, the other app's own version (backed up first)"))
    s.add_argument("--apply", action="store_true", help=T("真的动手（不加只打印）", "make the changes (otherwise prints only)"))
    s.set_defaults(func=cmd_sync)
