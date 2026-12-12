#!/usr/bin/env python3
"""Scripted Orca CLI in a disposable HOME. No external processes or provider credentials."""
import json
import os
from pathlib import Path
import sys
from uuid import uuid4

args = sys.argv[1:]
root = Path.home()
request = sys.stdin.read() if "-" in args else ""
assert args[-3:] == ["--environment", "local", "--json"], args
assert "ORCA_PAIRING_CODE" not in os.environ
with (root / "commands").open("a") as out:
    print(json.dumps([args, request]), file=out)


def opt(name, default=""):
    return args[args.index("--" + name) + 1] if "--" + name in args else default


def result(**values):
    print(json.dumps(dict(ok=True, result=values)))
    sys.exit()


def unique(prefix):
    return prefix + "_" + uuid4().hex[:12]


def rows():
    return [json.loads(f.read_text()) for f in sorted(root.glob("ctx_*"))]


def dispatch(key):
    return json.loads((root / key).read_text())


def envelope(r, kind, **payload):
    return dict(id="msg_" + kind + r["dispatchId"], type=kind, run_id=r["runId"],
                to_handle="run:" + r["runId"], from_handle=r["terminal"],
                payload=json.dumps(dict(dispatchId=r["dispatchId"], taskId=r["taskId"], **payload)),
                body="Which port?" if kind == "question" else "worker result")


op = " ".join(args[:2])
if args[0] == "status":
    ready = not os.getenv("OFFLINE")
    result(runtime=dict(reachable=ready, appVersion="1.4.308", state="ready" if ready else "offline"))
if op == "worktree show":
    selector = opt("worktree")
    path = str(Path(selector.split("::", 1)[1] if selector.startswith("id:") else selector[5:]).resolve())
    if os.getenv("HIDDEN") and Path(path).parent.name == "workspaces" and not selector.startswith("id:repo::"):
        sys.exit(1)
    if os.getenv("INDEXING") and Path(path).parent.name == "workspaces" and not (root / "discovered").exists():
        (root / "discovered").touch()
        print(json.dumps(dict(ok=False, error=dict(code="selector_not_found"))))
        sys.exit(1)
    result(worktree=dict(id="repo::" + path, repoId="repo", path="/wrong" if os.getenv("WRONG") else path))
if op == "terminal create":
    result(terminal=dict(handle="term_primary"))
if op == "orchestration run-create":
    assert opt("from") == "term_primary"
    result(runId="run_demo")
if op in ("orchestration worker-start", "orchestration send"):
    assert opt("from") == "term_primary" and opt("run") == "run_demo"
    assert "Never" in request and "example" in request
    if os.getenv("REFUSE") or (op.endswith("send") and os.getenv("NO_FOLLOW")):
        print(json.dumps(dict(ok=False, error=dict(code="runtime_error", data={"effectsApplied": False}))))
        sys.exit(1)
    if op.endswith("send") and os.getenv("UNCERTAIN_FOLLOW"):
        sys.exit(1)
    if op.endswith("worker-start"):
        assert opt("spec-file") == "-" and "--keep-open" in args
        assert opt("agent") in ("claude", "codex", "antigravity")
        selector = opt("worktree")
        workspace = selector.split("::", 1)[1] if selector.startswith("id:") else selector[5:]
        worker = unique("structworker")
        agent = opt("agent")
        extra = {}
    else:
        assert opt("body-file") == "-" and opt("to").startswith("dispatch:ctx_")
        prev = dispatch(opt("to")[9:])
        workspace = prev["workspace"].split("::")[1]
        worker, agent = prev["terminal"], prev["agent"]
        extra = dict(delivery="follow_up", followUpOf=prev["dispatchId"])
    dest = Path(workspace)
    assert dest.is_dir() and dest.parent.name == "workspaces"
    file = "illegal.txt" if os.getenv("WRONG_SCOPE") else dest.name + ".txt"
    (dest / file).write_text("fixed" if extra or "FIX_REQUEST" in request else "initial")
    r = dict(dispatchId=unique("ctx"), taskId=unique("task"), runId="run_demo", terminal=worker,
             agent=agent, model=opt("model") or "worker", state="ready", workspace="repo::" + workspace, **extra)
    if os.getenv("WRONG_REPO"):
        r["workspace"] = "foreign::" + workspace
    if not os.getenv("LOST"):
        (root / r["dispatchId"]).write_text(json.dumps(r))
    if os.getenv("DROP") or os.getenv("LOST"):
        sys.exit(1)
    result(**r)
if op == "orchestration worker-list":
    assert opt("run") == "run_demo"
    result(workers=rows())
if op == "orchestration worker-show":
    r = dispatch(opt("dispatch"))
    result(**dict(r, state="failed" if os.getenv("DEAD") else "ready"))
if op == "orchestration inbox":
    assert opt("run") == "run_demo" and "--full" in args
    if os.getenv("DISCONNECT"):
        sys.exit(1)
    messages = []
    for row in rows():
        messages.append(envelope(dict(row, runId="run_other"), "worker_done", outcome="succeeded"))
        messages.append(envelope(dict(row, taskId="task_other"), "worker_done", outcome="succeeded"))
        messages.append(envelope(dict(row, dispatchId="ctx_other"), "worker_done", outcome="succeeded"))
        if os.getenv("QUESTION"):
            messages.append(envelope(row, "question"))
            if not (root / "answered").exists():
                continue
            messages.append(dict(id="msg_responded", type="status", run_id=row["runId"], body="8080",
                                 thread_id="msg_question" + row["dispatchId"], from_handle="run:" + row["runId"],
                                 to_handle="dispatch:" + row["dispatchId"]))
        if os.getenv("NEVER"):
            continue
        messages.append(envelope(row, "worker_done", outcome=os.getenv("OUTCOME", "succeeded")))
    result(messages=messages)
if op == "orchestration reply":
    assert opt("from") == "term_primary" and opt("run") == "run_demo"
    assert opt("id").startswith("msg_question") and request == "8080"
    (root / "answered").touch()
    if os.getenv("LOSE_REPLY"):
        sys.exit(1)
    result(messageId="msg_reply")
if op in ("orchestration worker-release", "orchestration worker-stop"):
    assert dispatch(opt("dispatch"))
    result(state="released" if op.endswith("release") else "stopped")
if op == "terminal close":
    assert opt("terminal") == "term_primary"
    result(closed=True)
raise AssertionError(args)
