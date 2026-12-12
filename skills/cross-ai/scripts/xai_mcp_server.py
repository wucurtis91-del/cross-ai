"""Read-only stdio MCP tools, with per-request and handshake-based protocol versions."""
import asyncio
import json
import os
import re
import signal
import sys
import tempfile
from argparse import Namespace
from pathlib import Path

if __name__ == "__main__":  # Isolated worker (python -I); never import from the client's cwd.
    sys.path.insert(0, str(Path(__file__).resolve().parent))
import xai_common as xc

CURRENT = "2026-07-28"
LEGACY = "2025-11-25"
# Older initialize-based revisions whose tool messages this server also satisfies; a client that asks
# for one of them gets it echoed back, as the lifecycle rules require.
LEGACY_ALL = (LEGACY, "2025-06-18", "2025-03-26")
SUPPORTED = [CURRENT, *LEGACY_ALL]
PREFIX = "io.modelcontextprotocol/"
INFO = {"name": "cross-ai", "version": xc.VERSION}
CAPS = {"tools": {}}

TEXT = {"type": "string", "minLength": 1}
TARGET = {"type": "string", "enum": ["claude", "codex", "agy"]}
DIRECTORY = dict(TEXT, description="Working directory. Defaults to the server's launch directory.")


def tool(name, description, properties, required=()):
    return {"name": name, "description": description, "annotations": {"readOnlyHint": True},
            "inputSchema": {"type": "object", "properties": properties, "required": list(required),
                            "additionalProperties": False}}


TOOLS = {t["name"]: t for t in (
    tool("ask", "Ask another app a read-only question using its model quota.", {
        "to": TARGET, "prompt": TEXT, "cwd": DIRECTORY,
        "files": {"type": "array", "items": TEXT, "description": "Paths to attach, relative to cwd or absolute."},
        "model": dict(TEXT, pattern="^[^-]"), "effort": {"type": "string", "enum": ["low", "medium", "high"]},
        "timeout": {"type": "integer", "minimum": 1, "description": "Vendor timeout in seconds (default 900)."},
    }, ("to", "prompt")),
    tool("review", "Review Git changes with another app in read-only mode. Use at most one of base and commit.", {
        "to": TARGET, "cwd": DIRECTORY, "base": TEXT, "commit": TEXT, "focus": TEXT, "adversarial": {"type": "boolean"},
    }, ("to",)),
    tool("team_status", "Read one team summary without transcripts or worker replies.",
         {"id": TEXT}, ("id",)),
    tool("team_inbox", "Read outstanding messages for the coordinator without marking them read.",
         {"id": TEXT}, ("id",)),
    tool("quota", "Read the three apps' available quota windows.", {}),
    tool("check", "Check local CLI versions and sign-in status.", {}),
)}


class RpcError(Exception):
    def __init__(self, code, message, data=None):
        self.error = {"code": code, "message": message}
        if data is not None:
            self.error["data"] = data


def tool_result(text, failed=False, structured=None):
    result = {"content": [{"type": "text", "text": text}], "isError": failed}
    if structured is not None:
        result["structuredContent"] = structured
    return result


def valid_value(value, schema):
    kind = schema["type"]
    if kind == "string":
        return (isinstance(value, str) and bool(value.strip()) and "\x00" not in value and
                ("enum" not in schema or value in schema["enum"]) and
                ("pattern" not in schema or re.search(schema["pattern"], value) is not None))
    if kind == "array":
        return isinstance(value, list) and all(valid_value(v, schema["items"]) for v in value)
    if kind == "integer":
        return type(value) is int and value >= schema["minimum"]
    return isinstance(value, bool)


def validate_arguments(name, args):
    schema = TOOLS[name]["inputSchema"]
    props = schema["properties"]
    for key in schema["required"]:
        if key not in args:
            return f"Missing argument: {key}"
    for key, value in args.items():
        if key not in props:
            return f"Unknown argument for {name}: {key}"
        if not valid_value(value, props[key]):
            return f"Invalid value for {key}"
    if "base" in args and "commit" in args:
        return "Choose either base or commit."


def run_tool(name, values, host):
    """The worker calls the same handlers as the CLI, with a fixed set of read-only options."""
    import cross_ai
    import xai_quota

    if name in ("team_status", "team_inbox"):
        from xai_team import store
        if os.environ.get(xc.DEPTH_ENV, "0") not in ("", "0"):
            raise ValueError("Worker cannot inspect the coordinator mailbox")
        state = store.observe(values["id"])
        payload = (store.brief(state) if name == "team_status" else
                   {"messages": [m for m in state["messages"] if m["to"] == "lead" and not m["read"]][-50:]})
        print(json.dumps(payload))
    elif name == "quota":
        print(json.dumps(xai_quota.refresh()))
    elif name == "check":
        cross_ai.cmd_check(Namespace())
    else:
        args = Namespace(frm=host, write=False, resume=None, keep=False, skill=[], no_auto_skill=True,
                         allow_cmd=[], background=False, timeout=900, cwd=None, model=None, effort=None,
                         context=[], file=[], out=None, scope="auto", base=None, commit=None, focus=None,
                         adversarial=False, json=True)
        vars(args).update(values)
        if name == "ask":
            cwd = Path(cross_ai.resolve_cwd(args.cwd))
            args.file = [str(cwd / Path(f).expanduser()) for f in values.get("files", [])]
            cross_ai.cmd_ask(args, prompt_text=args.prompt)
        else:
            cross_ai.cmd_review(args)


async def execute(name, args, host):
    # A private worker isolates the CLI's streams and SystemExit. Its process group includes
    # the vendor CLI, so a client can cancel a paid call while the server still answers pings.
    data = json.dumps([name, args, host]).encode()
    with tempfile.TemporaryDirectory(prefix="cross-ai-mcp-") as temp:
        env = dict(os.environ, TMPDIR=temp, TEMP=temp, TMP=temp)
        start = asyncio.create_task(asyncio.create_subprocess_exec(
            sys.executable, "-I", "-X", "utf8", str(Path(__file__).resolve()),
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            env=env, start_new_session=os.name == "posix"))
        try:
            proc = await asyncio.shield(start)
            out, err = await proc.communicate(data)
        except asyncio.CancelledError:
            proc = await start  # Cancellation can arrive while the OS is starting the worker.
            if proc.returncode is None:
                try:
                    if os.name == "posix":
                        os.killpg(proc.pid, signal.SIGKILL)
                    else:
                        proc.kill()
                except ProcessLookupError:
                    pass
                await proc.communicate()
            raise
    output = out.decode("utf-8", "replace").strip()
    if proc.returncode:
        details = err.decode("utf-8", "replace").strip()
        return tool_result(xc.scrub(output or details or f"{name} exited with status {proc.returncode}")[0], failed=True)
    if name in ("quota", "review", "team_status", "team_inbox"):
        structured = redact_fields(json.loads(output))
        return tool_result(json.dumps(structured, ensure_ascii=False, indent=2), structured=structured)
    return tool_result(xc.scrub(output)[0])


def redact_fields(value):
    if isinstance(value, dict):
        return {xc.scrub(k)[0]: redact_fields(v) for k, v in value.items()}
    if isinstance(value, list):
        return [redact_fields(v) for v in value]
    return xc.scrub(value)[0] if isinstance(value, str) else value


def implementation(info):
    return isinstance(info, dict) and all(isinstance(info.get(k), str) for k in ("name", "version"))


class Server:
    def __init__(self, host, *, handoff_only=False):
        self.host = xc.detect_host() or host
        self.tools = {k: TOOLS[k] for k in ("team_status", "team_inbox")} if handoff_only else TOOLS
        self.phase = "new"
        self.pending = {}
        self.cancelling = set()
        self.slot = asyncio.Semaphore(1)  # Run one tool at a time per local client.

    @staticmethod
    def reply(id_, **body):
        print(json.dumps({"jsonrpc": "2.0", "id": id_, **body}, allow_nan=False), flush=True)

    async def call(self, id_, params, modern):
        try:
            name = params.get("name")
            args = params.get("arguments", {})
            if not isinstance(name, str) or name not in self.tools or not isinstance(args, dict):
                raise RpcError(-32602, "Expected a known tool name and an arguments object")
            error = validate_arguments(name, args)
            if error:
                result = tool_result(error, failed=True)
            else:
                async with self.slot:
                    result = await execute(name, args, self.host)
            self.success(id_, result, modern)
        except RpcError as e:
            self.reply(id_, error=e.error)
        except (OSError, ValueError, OverflowError):
            self.reply(id_, error={"code": -32603, "message": "Could not run the local tool"})

    def success(self, id_, result, modern):
        if modern:
            result.update(resultType="complete", _meta={PREFIX + "serverInfo": INFO})
        self.reply(id_, result=result)

    def cancel(self, id_):
        if id_ in self.pending and id_ not in self.cancelling:
            self.cancelling.add(id_)
            self.pending[id_].cancel()

    def finished(self, id_):
        self.pending.pop(id_, None)
        self.cancelling.discard(id_)

    def notification(self, method, params):
        if method == "notifications/initialized" and self.phase == "initializing":
            self.phase = "ready"
        if method == "notifications/cancelled":
            id_ = params.get("requestId")
            if type(id_) in (int, str):
                self.cancel(id_)

    def dispatch(self, msg):
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or not isinstance(msg.get("method"), str):
            raise RpcError(-32600, "Invalid request")
        method = msg["method"]
        params = msg.get("params", {})
        if "id" not in msg:
            if isinstance(params, dict):
                self.notification(method, params)
            return
        id_ = msg["id"]
        if type(id_) not in (str, int) or id_ in self.pending:
            raise RpcError(-32600, "Invalid or outstanding request ID")
        if not isinstance(params, dict) or not isinstance(params.get("_meta", {}), dict):
            raise RpcError(-32602, "Expected a params object and object metadata")
        meta = params.get("_meta", {})
        version = meta.get(PREFIX + "protocolVersion")
        modern = PREFIX + "protocolVersion" in meta
        if modern:
            if version != CURRENT:
                raise RpcError(-32022, "Unsupported protocol version", {"supported": SUPPORTED, "requested": version})
            if PREFIX + "clientInfo" in meta and not implementation(meta[PREFIX + "clientInfo"]):
                raise RpcError(-32602, "Invalid client identity")
            if not isinstance(meta.get(PREFIX + "clientCapabilities"), dict):
                raise RpcError(-32602, "Missing client capabilities")
        if method == "server/discover" and modern:
            result = {"supportedVersions": SUPPORTED, "capabilities": CAPS, "ttlMs": 0, "cacheScope": "public"}
        elif method == "initialize" and not modern:
            if (self.phase != "new" or not isinstance(params.get("protocolVersion"), str)
                    or not isinstance(params.get("capabilities"), dict) or not implementation(params.get("clientInfo"))):
                raise RpcError(-32602, "Invalid initialize request")
            self.phase = "initializing"
            asked = params["protocolVersion"]
            result = {"protocolVersion": asked if asked in LEGACY_ALL else LEGACY, "serverInfo": INFO, "capabilities": CAPS}
        elif method == "ping":
            result = {}
        elif method in ("tools/list", "tools/call"):
            if not modern and self.phase != "ready":
                raise RpcError(-32002, "Initialize the server first")
            if method == "tools/call":
                task = asyncio.create_task(self.call(id_, params, modern))
                self.pending[id_] = task
                task.add_done_callback(lambda _: self.finished(id_))
                return
            if "cursor" in params:
                raise RpcError(-32602, "Unknown cursor")
            result = {"tools": list(self.tools.values())}
            if modern:
                result.update(ttlMs=0, cacheScope="public")
        else:
            raise RpcError(-32601, "Method not found")
        self.success(id_, result, modern)

    async def listen(self):
        loop = asyncio.get_running_loop()
        while True:
            line = await loop.run_in_executor(None, sys.stdin.buffer.readline)
            if not line:
                break
            id_ = None
            try:
                msg = json.loads(line.decode("utf-8"), parse_constant=reject_constant)
                if isinstance(msg, dict) and type(msg.get("id")) in (str, int):
                    id_ = msg["id"]
                self.dispatch(msg)
            except (ValueError, RecursionError):
                self.reply(id_, error={"code": -32700, "message": "Parse error"})
            except RpcError as e:
                self.reply(id_, error=e.error)
        for id_ in self.pending:
            self.cancel(id_)
        await asyncio.gather(*self.pending.values(), return_exceptions=True)


def reject_constant(value):
    raise ValueError(value)


def serve(args):
    async def start():
        await Server(args.frm, handoff_only=args.handoff_only).listen()

    asyncio.run(start())


if __name__ == "__main__":
    name, values, host = json.load(sys.stdin)
    if name not in TOOLS or not isinstance(values, dict) or validate_arguments(name, values):
        sys.exit("Invalid MCP tool arguments")
    try:
        run_tool(name, values, host)
    except (OSError, ValueError, OverflowError) as exc:
        sys.exit(str(exc))
