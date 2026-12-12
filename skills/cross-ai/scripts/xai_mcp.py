"""cross-ai mcp：看三家各配了哪些 MCP 服务器，缺的用各家官方命令补上。

    cross-ai mcp status [--json]
    cross-ai mcp sync [--apply] [--include-env] [--only NAME …] [--to claude,codex,agy]

读（只读，不改任何配置文件）：
- Claude：用户级配置 ~/.claude.json 顶层的 mcpServers；
- Codex：`codex mcp list --json`，不行再用 tomllib 读 $CODEX_HOME/config.toml；
- Antigravity：~/.gemini/config/mcp_config.json 的 mcpServers；没有这个文件再看 `agy mcp list`
  （那只是一张表，参数里有空格就拆不准，所以只用来显示，不拿来当同步的来源）。
写：只用各家官方命令——`claude mcp add-json -s user`、`codex mcp add`、`agy mcp add`。
sync 默认是预演：只打印要跑的命令（环境变量和 header 的值打码），加 --apply 才真的跑。

- 某家已经有同名的就不动；配置和别家不一样只提示；
- 各家自带的（Codex 插件目录、.app 包里的）和 config.json 里 mcp_ignore 列出的名字不管；
- 带明文环境变量 / header 值（或网址带查询参数、参数里像是密钥：--api-key=…、--header 'Authorization: …'、
  TOKEN=…、网址路径里长得像令牌的一段）的默认跳过，加 --include-env 才同步，值照样不打印；
- 官方命令表达不了的（设了 cwd、Codex 的自定义 header、Antigravity 的 ${变量}、旧的 SSE 传输等）跳过并说明原因。
"""
import json
import re
import shlex
import sys
import unicodedata

import xai_common as xc
from xai_common import T

try:
    import tomllib
except ImportError:  # Python 3.10 及以下
    tomllib = None

VENDORS = ("claude", "codex", "agy")
NAMES = {"claude": "Claude", "codex": "Codex", "agy": "Antigravity"}
ALIASES = {"claude": "claude", "codex": "codex", "agy": "agy", "antigravity": "agy", "gemini": "agy"}
BUNDLED_MARKERS = ("/.codex/plugins/", ".app/Contents/")  # Codex 插件、ChatGPT / Codex 桌面版自带的
PLACEHOLDER_RE = re.compile(r"\$\{[A-Za-z_][A-Za-z0-9_]*(?::-[^}]*)?\}")
BEARER_RE = re.compile(r"^Bearer\s+\$\{([A-Za-z_][A-Za-z0-9_]*)\}$")
MASK = "***"
# 参数里的密钥：这些选项后面的值（--api-key X、--api-key=X、-H 'Authorization: …'），名字像密钥的 KEY=值，
# Authorization / Bearer 后面的部分，网址路径里长得像令牌的一段
SECRET_FLAG_RE = re.compile(r"^--?(?:header|headers|token|access[-_]?token|auth|auth[-_]?token|authorization|bearer|"
                            r"api[-_]?key|apikey|key|secret|client[-_]?secret|password|passwd|pass|pat|cookie|credentials?)$",
                            re.I)
SECRET_NAME_RE = re.compile(r"(token|secret|passw(or)?d|passwd|api[-_]?key|apikey|auth|credential|cookie|private[-_]?key)", re.I)
AUTH_RE = re.compile(r"^((?:proxy-)?authorization\s*:\s*|cookie\s*:\s*|x-[\w-]*(?:key|token)\s*:\s*)(?:(bearer|basic|token)\s+)?(.+)$",
                     re.I)
HEADER_RE = re.compile(r"^([A-Za-z0-9][\w-]*\s*:\s*)(?:(bearer|basic|token)\s+)?(.+)$", re.I)
BEARER_ANY_RE = re.compile(r"^(bearer|basic)\s+(\S.*)$", re.I)
TOKENISH_RE = re.compile(r"^(?=[A-Za-z0-9_-]*\d)(?=[A-Za-z0-9_-]*[A-Za-z])[A-Za-z0-9_-]{24,}$")


# ---------------------------------------------------------------- 统一的服务器记录

def _rec(vendor, name, typ, command=None, args=None, env=None, env_vars=None, cwd=None, url=None, headers=None,
         enabled=True, variables=None, extra=None):
    return {"vendor": vendor, "name": str(name), "type": typ, "command": command,
            "args": [str(x) for x in (args or [])], "env": {str(k): _str(v) for k, v in (env or {}).items()},
            "env_vars": [str(x) for x in (env_vars or []) if x], "cwd": cwd or None, "url": url or None,
            "headers": {str(k): _str(v) for k, v in (headers or {}).items()}, "enabled": bool(enabled),
            "variables": variables or None, "extra": extra or [], "partial": False}


def _str(v):
    return "" if v is None else str(v)


def show(path):
    p, h = str(path), str(xc.home())
    return "~" + p[len(h):] if p.startswith(h.rstrip("/") + "/") else p


def _load_json(path):
    """(数据, 错误)。文件不存在：({}, None)。"""
    if not path.exists():
        return {}, None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        return {}, T(f"读不了 {show(path)}：{e}", f"cannot read {show(path)}: {e}")
    return (data if isinstance(data, dict) else {}), None


# ---------------------------------------------------------------- 读三家的配置

def read_claude():
    """Claude 用户级的 MCP 服务器：~/.claude.json 顶层 mcpServers。→ (servers, 来源, 错误)"""
    path = xc.home() / ".claude.json"
    data, err = _load_json(path)
    servers = {}
    for name, c in (data.get("mcpServers") or {}).items():
        if not isinstance(c, dict):
            continue
        typ = str(c.get("type") or ("stdio" if c.get("command") else "http")).lower()
        typ = {"streamable_http": "http", "streamable-http": "http"}.get(typ, typ)
        extra = sorted(set(c) - {"type", "command", "args", "env", "url", "headers", "cwd"})
        servers[name] = _rec("claude", name, typ, c.get("command"), c.get("args"), c.get("env"), cwd=c.get("cwd"),
                             url=c.get("url"), headers=c.get("headers"), extra=extra)
    return servers, show(path), err


def _codex_entry(name, t, enabled=True):
    """Codex 的一条（`codex mcp list --json` 里的 transport，或 config.toml 里的一节）→ 统一记录。"""
    typ = str(t.get("type") or ("streamable_http" if t.get("url") else "stdio")).lower()
    if typ != "stdio":
        headers = dict(t.get("http_headers") or {})
        for h, var in (t.get("env_http_headers") or {}).items():
            headers[h] = "${%s}" % var
        if t.get("bearer_token_env_var"):
            headers.setdefault("Authorization", "Bearer ${%s}" % t["bearer_token_env_var"])
        return _rec("codex", name, "http", url=t.get("url"), headers=headers, enabled=enabled)
    env_vars = [x if isinstance(x, str) else (x or {}).get("name") for x in t.get("env_vars") or []]
    return _rec("codex", name, "stdio", t.get("command"), t.get("args"), t.get("env"), env_vars, t.get("cwd"),
                enabled=enabled)


def read_codex():
    """Codex：先问 `codex mcp list --json`（含插件带的服务器），不行再读 config.toml。"""
    exe = xc.find_bin("codex")
    err = None
    if exe:
        p = xc.run([exe, "mcp", "list", "--json"], "", xc.child_env(), str(xc.home()), 60)
        if p is not None and p.returncode == 0:
            try:
                rows = json.loads(p.stdout)
                return ({r["name"]: _codex_entry(r["name"], r.get("transport") or {}, r.get("enabled", True))
                         for r in rows if isinstance(r, dict) and r.get("name")}, "codex mcp list --json", None)
            except (ValueError, TypeError, AttributeError) as e:
                err = T(f"codex mcp list --json 的输出看不懂：{e}", f"cannot parse codex mcp list --json: {e}")
        else:
            why = xc.tail(xc.redact((p.stderr or p.stdout) if p else T("超时", "timed out")), 200)
            err = T(f"codex mcp list --json 失败：{why}", f"codex mcp list --json failed: {why}")
    cfg = xc.codex_home() / "config.toml"
    if not cfg.exists():
        return {}, show(cfg), err
    if tomllib is None:
        return {}, show(cfg), err or T("没装 codex 命令行，而 Python 3.11 以下没有 tomllib，读不了 config.toml",
                                       "codex CLI not found and tomllib needs Python 3.11+, so config.toml cannot be read")
    try:
        data = tomllib.loads(cfg.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        return {}, show(cfg), T(f"读不了 {show(cfg)}：{e}", f"cannot read {show(cfg)}: {e}")
    servers = {name: _codex_entry(name, c, c.get("enabled", True))
               for name, c in (data.get("mcp_servers") or {}).items() if isinstance(c, dict)}
    return servers, show(cfg), None


def read_agy():
    """Antigravity：~/.gemini/config/mcp_config.json；没有再看 `agy mcp list`（只能显示，不当来源）。"""
    path = xc.home() / ".gemini" / "config" / "mcp_config.json"
    if path.exists():
        data, err = _load_json(path)
        servers = {}
        for name, c in (data.get("mcpServers") or {}).items():
            if not isinstance(c, dict):
                continue
            url = c.get("url") or c.get("serverUrl") or c.get("httpUrl")
            servers[name] = _rec("agy", name, "stdio" if c.get("command") else "http", c.get("command"), c.get("args"),
                                 c.get("env"), cwd=c.get("cwd"), url=url, headers=c.get("headers"),
                                 enabled=not c.get("disabled"), variables=c.get("variables"))
        return servers, show(path), err
    exe = xc.find_bin("agy")
    if not exe:
        return {}, show(path), None
    p = xc.run([exe, "mcp", "list"], "", xc.child_env(), str(xc.home()), 60)
    if p is None or p.returncode != 0:
        return {}, "agy mcp list", T("agy mcp list 失败", "agy mcp list failed")
    servers = {}
    for line in p.stdout.splitlines():
        m = re.match(r"^(\S+)\s+(stdio|http)\s+(\S+)\s+(.*)$", line.strip())
        if not m or m.group(1) == "NAME":
            continue
        name, typ, status, rest = m.groups()
        parts = rest.split()
        rec = (_rec("agy", name, "http", url=rest.strip()) if typ == "http"
               else _rec("agy", name, "stdio", parts[0] if parts else None, parts[1:]))
        rec.update(enabled=status.lower() != "disabled", partial=True)
        servers[name] = rec
    return servers, "agy mcp list", None


def is_bundled(rec):
    """各家自带的服务器：在 Codex 插件目录或 .app 包里，或 Codex 转发的环境变量大半是 CODEX_*。"""
    blob = " ".join([rec.get("command") or "", rec.get("cwd") or "", *rec["args"]]).replace("\\", "/")
    if any(m in blob for m in BUNDLED_MARKERS):
        return True
    ev = rec["env_vars"]
    return bool(ev) and sum(1 for k in ev if k.startswith("CODEX_")) * 2 >= len(ev)


def _ignore_names():
    v = xc.load_config().get("mcp_ignore") or []
    return set(re.split(r"[,\s]+", v.strip()) if isinstance(v, str) else map(str, v)) - {""}


def collect():
    """三家的服务器放进一张表。→ {vendors: {v: {servers, source, error}}, servers: {名字: {v: 记录|None}}, ignored: {名字: 原因}}"""
    vendors = {}
    for v in VENDORS:
        try:
            servers, src, err = globals()["read_" + v]()
        except Exception as e:  # 一家读坏了不影响另外两家
            servers, src, err = {}, "?", repr(e)
        vendors[v] = {"servers": servers, "source": src, "error": err}
    ignore = _ignore_names()
    table, ignored = {}, {}
    for name in sorted(set().union(*(d["servers"] for d in vendors.values())), key=str.lower):
        cells = {v: vendors[v]["servers"].get(name) for v in VENDORS}
        if name in ignore:
            ignored[name] = "mcp_ignore"
        elif any(c and is_bundled(c) for c in cells.values()):
            ignored[name] = "bundled"
        else:
            table[name] = cells
    return {"vendors": vendors, "servers": table, "ignored": ignored}


# ---------------------------------------------------------------- 比较、判断

def signature(rec):
    """判断「是不是同一个服务器」用：传输方式 + 命令行（或网址）。"""
    if rec["type"] == "stdio":
        return ("stdio", " ".join([rec.get("command") or "", *rec["args"]]).strip())
    return (rec["type"], (rec.get("url") or "").rstrip("/"))


def reference(cells):
    """几家里最多的那种配置（一样多时按 Claude、Codex、Antigravity 的顺序）。"""
    sigs = [signature(cells[v]) for v in VENDORS if cells.get(v)]
    return max(sigs, key=lambda s: (sigs.count(s), -sigs.index(s))) if sigs else None


def _is_literal(value):
    rest = PLACEHOLDER_RE.sub("", str(value)).strip()
    return bool(rest) and rest.lower() != "bearer"


def _mask_url(url):
    """网址里的查询参数整段打码，路径里长得像令牌的段（≥ 24 个字母数字、字母和数字都有）也打码。→ (打码后, [原值])"""
    secrets = []
    base, q, query = str(url).partition("?")
    if q and query:
        secrets.append(query)
        query = MASK
    m = re.match(r"^([A-Za-z][\w+.-]*://[^/]*)(/.*)?$", base)
    if m and m.group(2):
        segs = m.group(2).split("/")
        for i, seg in enumerate(segs):
            if TOKENISH_RE.match(seg) and _is_literal(seg):
                secrets.append(seg)
                segs[i] = MASK
        base = m.group(1) + "/".join(segs)
    return base + (("?" + query) if q else ""), secrets


def _mask_value(v):
    """一个敏感值：header 形式（Name: value）留下名字，Bearer / Basic 留下这个词，其余打码。→ (打码后, 原值或 None)"""
    if not _is_literal(v):
        return v, None
    m = HEADER_RE.match(v.strip())
    if m:
        head, scheme, val = m.group(1), m.group(2), m.group(3)
        return (head + (scheme + " " if scheme else "") + MASK, val) if _is_literal(val) else (v, None)
    m = BEARER_ANY_RE.match(v.strip())
    if m:
        return (m.group(1) + " " + MASK, m.group(2)) if _is_literal(m.group(2)) else (v, None)
    return MASK, v


def mask_args(args):
    """命令行参数里可能是密钥的值打码。→ (打码后的参数列表, [原值])。
    认：密钥类选项（--api-key、--token、--header/-H、--password……）后面那个参数或 = 后面的部分；
    名字像密钥的 KEY=值；Authorization: / Bearer 开头的值；xai_common 认得的密钥格式；网址的查询参数和像令牌的路径段。"""
    out, secrets, take_next = [], [], False
    for a in args:
        a = str(a)
        if take_next:
            take_next = False
            shown, raw = _mask_value(a)
            out.append(shown)
            if raw:
                secrets.append(raw)
            continue
        flag, eq, val = a.partition("=")
        if a == "-H" or (a.startswith("-") and SECRET_FLAG_RE.match(flag)):  # -H：curl 式的 header（-h 常是 host，不算）
            if eq:
                shown, raw = _mask_value(val)
                out.append(flag + "=" + shown)
                if raw:
                    secrets.append(raw)
            else:
                out.append(a)
                take_next = True
            continue
        if eq and not a.startswith("-") and re.match(r"^[A-Za-z_][A-Za-z0-9_.-]*$", flag) and SECRET_NAME_RE.search(flag) \
                and _is_literal(val):
            out.append(flag + "=" + MASK)
            secrets.append(val)
            continue
        if AUTH_RE.match(a.strip()) or BEARER_ANY_RE.match(a.strip()):
            shown, raw = _mask_value(a)
            out.append(shown)
            if raw:
                secrets.append(raw)
            continue
        if re.match(r"^[A-Za-z][\w+.-]*://", a):
            shown, found = _mask_url(a)
            out.append(shown)
            secrets += found
            continue
        red = xc.redact(a)
        if red != a:
            secrets += xc.SECRET_RE.findall(a)
            red = red.replace(xc.REDACTED, MASK)
        out.append(red)
    return out, secrets


def literal_keys(rec):
    """带明文值的地方（只给名字，不给值）。"""
    keys = [f"env {k}" for k in rec["env"]]
    keys += [f"header {k}" for k, v in rec["headers"].items() if _is_literal(v)]
    if rec.get("url") and _mask_url(rec["url"])[1]:
        keys.append(T("网址里的查询参数或令牌", "URL query or token"))
    if mask_args(rec["args"])[1]:
        keys.append(T("参数里的密钥", "secret in args"))
    return keys


def _bearer_var(headers):
    """header 只有 Authorization: Bearer ${VAR} 时返回 VAR（Codex 能用 --bearer-token-env-var 表达）。"""
    if len(headers) != 1:
        return None
    (k, v), = headers.items()
    m = BEARER_RE.match(v.strip())
    return m.group(1) if k.lower() == "authorization" and m else None


def why_not(s, to, include_env=False):
    """不能用官方命令把 s 加到 to 的原因；能加返回 None。"""
    name, typ = s["name"], s["type"]
    if not name or name.startswith("-") or re.search(r"\s", name):
        return T("名字里有官方命令不接受的字符", "the name has characters the official command rejects")
    if typ not in ("stdio", "http", "sse") or (typ == "sse" and to != "claude"):
        return T(f"{NAMES[to]} 不支持 {typ} 传输（只支持 stdio 和 streamable HTTP）",
                 f"{NAMES[to]} does not support the {typ} transport (stdio and streamable HTTP only)")
    if typ == "stdio" and not s["command"]:
        return T("没有 command", "no command")
    if typ != "stdio" and not s["url"]:
        return T("没有 url", "no url")
    if s["cwd"] and s["cwd"] not in (".", "./"):
        return T("设了工作目录（cwd），官方 add 命令设不了", "it sets a working directory (cwd), which the add commands cannot set")
    if "headersHelper" in s["extra"]:
        return T("用 headersHelper 动态生成 header，别家没有对应的写法", "it uses headersHelper, which the others cannot express")
    if s.get("variables"):
        return T("用了 Antigravity 的 variables，别家没有对应的写法", "it uses Antigravity variables, which the others cannot express")
    lit = literal_keys(s)
    if lit and not include_env:
        return T(f"带明文值（{'、'.join(lit)}），加 --include-env 才同步", f"has literal values ({', '.join(lit)}); add --include-env")
    if to == "codex":
        if not re.match(r"^[A-Za-z0-9_-]+$", name):
            return T("Codex 的服务器名只能有字母、数字、- 和 _", "Codex server names allow only letters, digits, - and _")
        if typ != "stdio" and s["headers"] and _bearer_var(s["headers"]) is None:
            return T("codex mcp add 只能设「Bearer 令牌取自某个环境变量」，设不了别的 header",
                     "codex mcp add can only set a bearer token from an env var, not other headers")
        if any("${" in v for v in s["env"].values()):
            return T("环境变量的值里有 ${…}，Codex 不会展开", "env values contain ${…}, which Codex does not expand")
    if to == "agy" and any("${" in v for v in [*s["headers"].values(), *s["env"].values()]):
        return T("值里有 ${…}，agy mcp add 声明不了 variables，Antigravity 不会展开",
                 "values contain ${…}; agy mcp add cannot declare variables, so Antigravity would not expand them")
    return None


def build(to, s, mask=False):
    """把 s 加到 to 的官方命令（argv[0] 是命令名）。mask=True 时环境变量 / header 的明文值换成 ***（给人看的；
    只有 ${VAR} 引用的不是秘密，照样显示，用户好知道要设哪个环境变量）。"""
    val = (lambda v: MASK if _is_literal(v) else v) if mask else (lambda v: v)
    env = {k: val(v) for k, v in s["env"].items()}
    headers = {k: val(v) for k, v in s["headers"].items()}
    url = s["url"]
    if mask and url:
        url = _mask_url(url)[0]
    s = dict(s, args=mask_args(s["args"])[0]) if mask else s
    if to == "claude":
        cfg = {"type": s["type"]}
        if s["type"] == "stdio":
            cfg.update(command=s["command"], args=list(s["args"]))
            if env:
                cfg["env"] = env
        else:
            cfg["url"] = url
            if headers:
                cfg["headers"] = headers
        return ["claude", "mcp", "add-json", "-s", "user", s["name"], json.dumps(cfg, ensure_ascii=False)]
    if to == "codex":
        argv = ["codex", "mcp", "add", s["name"]]
        if s["type"] == "stdio":
            for k, v in env.items():
                argv += ["--env", f"{k}={v}"]
            return argv + ["--", s["command"], *s["args"]]
        var = _bearer_var(s["headers"])
        return argv + ["--url", url] + (["--bearer-token-env-var", var] if var else [])
    argv = ["agy", "mcp", "add"]  # agy：选项都要放在名字前面
    for k, v in env.items():
        argv += ["--env", f"{k}={v}"]
    for k, v in headers.items():
        argv += ["--header", f"{k}: {v}"]
    argv.append(s["name"])
    if s["type"] != "stdio":
        return argv + [url]
    return argv + (["--"] if s["command"].startswith("-") else []) + [s["command"], *s["args"]]


def plan(info, targets, only=None, include_env=False):
    """要做的事：[{to, name, from, type, skip, argv, shown, secrets}]。skip 是不做的原因（None 表示要做，这时才有
    argv：真正要跑的命令；shown：值打了码、给人看的；secrets：出错输出里要打码的值）。"""
    acts = []
    for to in targets:
        for name, cells in info["servers"].items():
            if only and name not in only:
                continue
            ref = reference(cells)
            have = cells[to]
            others = [cells[v] for v in VENDORS if v != to and cells[v]]
            if have:  # 已经有了就不动；它和多数不一样时提一句
                if signature(have) != ref:
                    o = next((c for c in others if signature(c) == ref), others[0])
                    acts.append({"to": to, "name": name, "from": o["vendor"], "type": have["type"],
                                 "skip": T(f"已经有同名的，和 {NAMES[o['vendor']]} 的配置不一样，不动",
                                           f"already there with a different config from {NAMES[o['vendor']]}; left alone")})
                continue
            usable = [c for c in others if c["enabled"] and not c["partial"]]
            if not usable:
                if others:
                    o = others[0]
                    why = (T(f"在 {NAMES[o['vendor']]} 里停用了", f"disabled in {NAMES[o['vendor']]}") if not o["enabled"]
                           else T("只从 agy mcp list 看到，信息不全", "only seen in agy mcp list, details incomplete"))
                    acts.append({"to": to, "name": name, "from": o["vendor"], "type": o["type"], "skip": why})
                continue
            src = next((c for c in usable if signature(c) == ref), usable[0])
            skip = why_not(src, to, include_env)
            act = {"to": to, "name": name, "from": src["vendor"], "type": src["type"], "skip": skip}
            if not skip:
                secrets = [*src["env"].values(), *src["headers"].values(), *mask_args(src["args"])[1]]
                if src["url"]:
                    secrets += _mask_url(src["url"])[1]
                act.update(argv=build(to, src), shown=build(to, src, mask=True), secrets=[x for x in secrets if len(x) >= 4])
            acts.append(act)
    return acts


# ---------------------------------------------------------------- 输出

def _width(s):
    return sum(2 if unicodedata.east_asian_width(ch) in "WF" else 1 for ch in s)


def _pad(s, n):
    return s + " " * max(0, n - _width(s))


def _cell(rec, ref):
    if rec is None:
        return "—"
    if not rec["enabled"]:
        return T("停用", "off")
    return "✓" if signature(rec) == ref else "≠"


def _public(rec):
    """给 --json 用：不含环境变量和 header 的值。"""
    if rec is None:
        return None
    url = rec["url"]
    return {"type": rec["type"], "command": rec["command"], "args": mask_args(rec["args"])[0], "cwd": rec["cwd"],
            "url": _mask_url(url)[0] if url else url,
            "env_keys": sorted(rec["env"]), "header_keys": sorted(rec["headers"]), "env_vars": rec["env_vars"],
            "enabled": rec["enabled"], "partial": rec["partial"], "literal": bool(literal_keys(rec))}


def _shown(argv):
    return xc.redact(shlex.join(argv))


def cmd_status(args):
    info = collect()
    if getattr(args, "json", False):
        out = {"sources": {v: {"source": d["source"], "error": d["error"]} for v, d in info["vendors"].items()},
               "servers": {n: {v: dict(_public(c), cell=_cell(c, reference(cells))) if c else None for v, c in cells.items()}
                           for n, cells in info["servers"].items()},
               "ignored": info["ignored"]}
        print(json.dumps(out, ensure_ascii=False, indent=1))
        return
    for v, d in info["vendors"].items():
        if d["error"]:
            print(f"⚠ {NAMES[v]}{T('：', ': ')}{d['error']}")
    rows = info["servers"]
    if not rows:
        print(T("三家都还没有自己配的 MCP 服务器（各家自带的不算）。", "No user-configured MCP servers in any of the three (bundled ones aside)."))
    else:
        starred = {n for n, cells in rows.items() if any(c and literal_keys(c) for c in cells.values())}
        labels = {n: n + (" *" if n in starred else "") for n in rows}
        w = max([_width(T("MCP 服务器", "MCP server"))] + [_width(x) for x in labels.values()]) + 2
        print(_pad(T("MCP 服务器", "MCP server"), w) + "".join(_pad(NAMES[v], 13) for v in VENDORS).rstrip())
        for n, cells in rows.items():
            ref = reference(cells)
            print(_pad(labels[n], w) + "".join(_pad(_cell(cells[v], ref), 13) for v in VENDORS).rstrip())
        print(T("✓ 有，和多数一致  ≠ 有，但配置不一样  停用 有但关着  — 没有",
                "✓ present, matches  ≠ present, different config  off disabled  — missing"))
        if starred:
            print(T("* 带明文环境变量 / header 值：同步要加 --include-env（值不会打印出来）",
                    "* has literal env / header values: sync needs --include-env (values are never printed)"))
        if any(not a["skip"] for a in plan(info, VENDORS, include_env=True)):
            print(T("补齐缺的：cross-ai mcp sync（先预演，确认后加 --apply）",
                    "Fill the gaps: cross-ai mcp sync (dry run first, then --apply)"))
    if info["ignored"]:
        print(T(f"不管（各家自带或 mcp_ignore）：{'、'.join(info['ignored'])}",
                f"Ignored (bundled or mcp_ignore): {', '.join(info['ignored'])}"))
    print(T("来源：", "Sources: ") + T("；", "; ").join(f"{NAMES[v]} {d['source']}" for v, d in info["vendors"].items()))


def _split_names(values):
    return {x for v in values or [] for x in re.split(r"[,\s]+", v) if x}


def parse_vendors(value):
    if not value:
        return list(VENDORS)
    out = set()
    for raw in re.split(r"[,\s]+", value.strip().lower()):
        if raw and raw not in ALIASES:
            xc.die(T(f"不认识 {raw}。可选：claude、codex、agy。", f"Unknown target {raw}. Use claude, codex or agy."))
        if raw:
            out.add(ALIASES[raw])
    return [v for v in VENDORS if v in out]


def cmd_sync(args):
    targets = parse_vendors(args.to)
    only = _split_names(args.only)
    info = collect()
    for v, d in info["vendors"].items():
        if d["error"]:
            print(f"⚠ {NAMES[v]}{T('：', ': ')}{d['error']}")
    for n in sorted(only - set(info["servers"])):
        why = T("（各家自带或在 mcp_ignore 里，不管）", " (bundled or in mcp_ignore)") if n in info["ignored"] else ""
        print(T(f"⚠ 三家里都没有叫 {n} 的服务器{why}", f"⚠ no server named {n} in any of the three{why}"))
    usable = []
    for v in targets:
        if not xc.find_bin(v):
            print(T(f"{NAMES[v]}：没装命令行，跳过（{xc.install_hint(v)}）", f"{NAMES[v]}: CLI not installed, skipped ({xc.install_hint(v)})"))
        elif info["vendors"][v]["error"]:  # 读不到它现有的配置，就不知道缺什么，别往里加（add 可能覆盖同名的）
            print(T(f"{NAMES[v]}：读不到现有配置，不往里加", f"{NAMES[v]}: current config unreadable, nothing added"))
        else:
            usable.append(v)
    acts = plan(info, usable, only, args.include_env)
    todo = [a for a in acts if not a["skip"]]
    skipped = [a for a in acts if a["skip"]]
    if todo:
        print(T(f"要补的（{len(todo)} 条）：", f"To add ({len(todo)}):"))
        for a in todo:
            print(T(f"  → {NAMES[a['to']]}  {a['name']}（来自 {NAMES[a['from']]}）", f"  → {NAMES[a['to']]}  {a['name']} (from {NAMES[a['from']]})"))
            print("    " + _shown(a["shown"]))
    if skipped:
        print(T(f"跳过的（{len(skipped)} 条）：", f"Skipped ({len(skipped)}):"))
        for a in skipped:
            print(f"  {NAMES[a['to']]}  {a['name']}{T('：', ': ')}{a['skip']}")
    if not todo:
        print(T("没有要补的。", "Nothing to add."))
        return
    if not args.apply:
        print(T("这是预演，什么都没改。确认无误后加 --apply 执行。", "Dry run: nothing was changed. Add --apply to run these commands."))
        return
    failed = 0
    env = xc.child_env()
    for a in todo:
        exe = xc.find_bin(a["to"])
        p = xc.run([exe, *a["argv"][1:]], "", env, str(xc.home()), 120)
        ok = p is not None and p.returncode == 0
        print(("✓ " if ok else "✗ ") + _shown(a["shown"]))
        if not ok:
            failed += 1
            msg = (p.stderr or p.stdout) if p else T("超时", "timed out")
            for secret in a["secrets"]:
                msg = msg.replace(secret, MASK)
            print("    " + xc.tail(xc.redact(msg), 400).replace("\n", "\n    "))
        xc.log_event({"ts": xc.now_iso(), "kind": "mcp-add", "to": a["to"], "name": a["name"], "from": a["from"], "ok": ok})
    print(T(f"完成 {len(todo) - failed} 条，失败 {failed} 条。", f"{len(todo) - failed} added, {failed} failed."))
    if any(a["type"] != "stdio" for a in todo):
        print(T("远程服务器要是需要 OAuth 登录，到那一家里再登录一次（如 claude mcp login 名字、codex mcp login 名字）。",
                "Remote servers that use OAuth need a login in each tool (e.g. claude mcp login NAME, codex mcp login NAME)."))
    if failed:
        sys.exit(1)


def cmd_serve(args):
    from xai_mcp_server import serve
    serve(args)


def register(sub):
    p = sub.add_parser("mcp", help=T("看三家的 MCP 服务器，缺的用官方命令补上", "Compare MCP servers across the three and fill gaps"))
    ms = p.add_subparsers(dest="mcp_cmd", required=True)
    server = ms.add_parser("serve", help=T("通过标准输入输出提供只读工具", "serve read-only tools over stdio"))
    server.add_argument("--from", dest="frm", choices=VENDORS,
                        help=T("无法自动识别时指定宿主", "host app when automatic detection is unavailable"))
    server.add_argument("--handoff-only", action="store_true",
                        help=T("只提供团队状态和收件箱", "offer only team_status and team_inbox"))
    server.set_defaults(func=cmd_serve)
    s = ms.add_parser("status", help=T("服务器 × 三家的对照表", "server × tool matrix"))
    s.add_argument("--json", action="store_true", help=T("输出 JSON（不含环境变量、header 的值和参数里的密钥）",
                                                         "print JSON (no env / header values or secrets in args)"))
    s.set_defaults(func=cmd_status)
    s = ms.add_parser("sync", help=T("把缺的补上（默认只预演）", "add missing servers (dry run by default)"))
    s.add_argument("--apply", action="store_true", help=T("真的执行（默认只打印命令）", "run the commands (default: print only)"))
    s.add_argument("--include-env", action="store_true",
                   help=T("带明文环境变量 / header 值的也同步（值不打印）", "also sync servers with literal env / header values (not printed)"))
    s.add_argument("--only", nargs="+", action="extend", metavar="NAME", help=T("只同步这些服务器", "only these servers"))
    s.add_argument("--to", help=T("只补到这几家，逗号分隔：claude,codex,agy", "only these targets, comma separated"))
    s.set_defaults(func=cmd_sync)
