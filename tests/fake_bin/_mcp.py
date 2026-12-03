"""假 claude / codex / agy 的 mcp 子命令（_common.record 里转过来）。配置存在临时 HOME 里，add 会真的写进去，
测试可以「同步以后再看一遍」。输出格式照真命令行来。

    claude mcp add-json -s user NAME JSON     写进 ~/.claude.json 的 mcpServers
    claude mcp list                           每行一个名字
    codex mcp list --json                     $CODEX_HOME/fake_mcp.json（真 codex 的 JSON 格式）
    codex mcp add NAME [--env K=V]… (--url URL [--bearer-token-env-var V] | -- CMD ARGS…)
    agy mcp list                              ~/.gemini/config/mcp_config.json 打印成表
    agy mcp add [--env K=V]… [--header "K: V"]… NAME CMD_OR_URL [ARGS…]   选项必须在名字前面

FAKE_MCP_FAIL=名字：add 这个名字时失败，stderr 里带上收到的全部参数（测试看 cross-ai 有没有把值打码）。
FAKE_CODEX_MCP_BROKEN=1：codex mcp list 失败。
"""
import json
import os
import sys


def _load(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def _save(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)


def _bad(msg):
    print(msg, file=sys.stderr)
    sys.exit(2)


def _maybe_fail(name, argv):
    if name and name == os.environ.get("FAKE_MCP_FAIL"):
        print("fake add failed; argv=" + " ".join(argv), file=sys.stderr)
        sys.exit(1)


def claude(a):
    path = os.path.join(os.path.expanduser("~"), ".claude.json")
    if a[:1] == ["list"]:
        for name in (_load(path, {}).get("mcpServers") or {}):
            print(f"{name}: (fake) - ✓ Connected")
        sys.exit(0)
    if a[:1] == ["add-json"]:
        rest, scope = a[1:], "local"
        if "-s" in rest:
            i = rest.index("-s")
            scope = rest[i + 1]
            del rest[i:i + 2]
        if scope != "user" or len(rest) != 2:
            _bad(f"fake claude: unexpected add-json args {a}")
        name, cfg = rest[0], json.loads(rest[1])
        _maybe_fail(name, a)
        data = _load(path, {})
        data.setdefault("mcpServers", {})[name] = cfg
        _save(path, data)
        print(f"Added {cfg.get('type', 'stdio')} MCP server {name} to user config")
        sys.exit(0)
    _bad(f"fake claude: unknown mcp args {a}")


def codex(a):
    store = os.path.join(os.environ.get("CODEX_HOME") or os.path.expanduser("~/.codex"), "fake_mcp.json")
    if a[:1] == ["list"]:
        if os.environ.get("FAKE_CODEX_MCP_BROKEN"):
            print("fake codex: config error", file=sys.stderr)
            sys.exit(1)
        if "--json" not in a:
            _bad("fake codex: only mcp list --json is faked")
        print(json.dumps(_load(store, [])))
        sys.exit(0)
    if a[:1] == ["add"]:
        rest, cmd = a[1:], []
        if "--" in rest:
            i = rest.index("--")
            rest, cmd = rest[:i], rest[i + 1:]
        name, env, url, bearer, it = None, {}, None, None, iter(rest)
        for x in it:
            if x == "--env":
                k, _, v = next(it).partition("=")
                env[k] = v
            elif x == "--url":
                url = next(it)
            elif x == "--bearer-token-env-var":
                bearer = next(it)
            elif x.startswith("-") or name:
                _bad(f"fake codex: unexpected {x}")
            else:
                name = x
        _maybe_fail(name, a)
        if bool(url) == bool(cmd):
            _bad("fake codex: need exactly one of --url or -- COMMAND")
        if url:
            transport = {"type": "streamable_http", "url": url, "bearer_token_env_var": bearer, "http_headers": None,
                         "env_http_headers": None, "http_headers_helper": None}
        else:
            transport = {"type": "stdio", "command": cmd[0], "args": cmd[1:], "env": env or None, "env_vars": [], "cwd": None}
        rows = [r for r in _load(store, []) if r.get("name") != name]
        rows.append({"name": name, "enabled": True, "disabled_reason": None, "transport": transport,
                     "startup_timeout_sec": None, "tool_timeout_sec": None, "auth_status": "unsupported"})
        _save(store, rows)
        print(f"Added global MCP server '{name}'.")
        sys.exit(0)
    _bad(f"fake codex: unknown mcp args {a}")


def agy(a):
    path = os.path.join(os.path.expanduser("~"), ".gemini", "config", "mcp_config.json")
    if a[:1] == ["list"]:
        print("NAME  TYPE   STATUS   COMMAND/URL")
        for name, c in (_load(path, {}).get("mcpServers") or {}).items():
            typ = "stdio" if c.get("command") else "http"
            target = " ".join([c["command"], *c.get("args", [])]) if c.get("command") else c.get("url", "")
            print(f"{name}  {typ}  {'disabled' if c.get('disabled') else 'enabled'}  {target}")
        sys.exit(0)
    if a[:1] == ["add"]:
        rest, env, headers = list(a[1:]), {}, {}
        while rest and rest[0].startswith("-") and rest[0] != "--":
            flag = rest.pop(0)
            if flag in ("--env", "-e"):
                k, _, v = rest.pop(0).partition("=")
                env[k] = v
            elif flag in ("--header", "-H"):
                k, _, v = rest.pop(0).partition(":")
                headers[k.strip()] = v.strip()
            elif flag in ("--type", "-t"):
                rest.pop(0)
            else:
                _bad(f"fake agy: unknown flag {flag}")
        if not rest:
            _bad("fake agy: missing name")
        name = rest.pop(0)
        if rest and rest[0].startswith("-") and rest[0] != "--":
            _bad(f"fake agy: flag {rest[0]} after the name is rejected")
        if rest and rest[0] == "--":
            rest.pop(0)
        if not rest:
            _bad("fake agy: missing command or url")
        _maybe_fail(name, a)
        entry = {"url": rest[0]} if rest[0].startswith(("http://", "https://")) else {"command": rest[0], "args": rest[1:]}
        if env:
            entry["env"] = env
        if headers:
            entry["headers"] = headers
        data = _load(path, {})
        data.setdefault("mcpServers", {})[name] = entry
        _save(path, data)
        print(f"Added MCP server {name}")
        sys.exit(0)
    _bad(f"fake agy: unknown mcp args {a}")


def handle(bin_name, argv):
    """argv 以 "mcp" 开头。处理完直接退出。"""
    {"claude": claude, "codex": codex, "agy": agy}[bin_name](argv[1:])
