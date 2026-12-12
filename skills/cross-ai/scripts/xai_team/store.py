"""Single-writer updates inside short per-run locks. No background service."""
import contextlib
import hashlib
import os
from pathlib import Path
import re
import time
from uuid import uuid4

import xai_common as xc
from . import projects
from .plan import clean, require, TeamError

RUN_ID = re.compile(r"t-[0-9a-f]{14}\Z")


def root():
    return xc.data_dir() / "teams"


def folder(run):
    require(isinstance(run, str) and RUN_ID.fullmatch(run), "Invalid team ID")
    path = root() / run
    require(not path.is_symlink(), "Run folder cannot be a link")
    return path


def read(run):
    state = xc.read_json(folder(run) / "run.json")
    require(isinstance(state, dict) and state.get("id") == run and state.get("version") == 1, "Unknown or invalid run")
    return state


def task(state, key):
    for t in state["tasks"]:
        if t["id"] == key:
            return t
    raise TeamError("Unknown task " + str(key))


def event(state, action, **data):
    state["history"].append(dict(at=time.time(), event=action, **data))
    state["history"] = state["history"][-500:]


def reassign(t, owner):
    t["owner"] = owner
    for field in ("model", "effort", "reported_model"):
        t.pop(field, None)


def unresolved(state):
    active = {t.get("question") for t in state["tasks"] if t["status"] in ("waiting", "running")}
    return [m for m in state["messages"] if m["kind"] == "question" and m["id"] in active
            and not m.get("reply") and state["status"] != "cancelled"]


def brief(state):
    s = {k: state[k] for k in ("version", "id", "title", "status", "updated", "project", "calls", "max_calls")}
    s["tasks"] = [{k: t[k] for k in ("id", "owner", "title", "status", "detail", "artifact", "repo") if k in t}
                  for t in state["tasks"]]
    questions = unresolved(state)
    pending = {m["sender"]: m["to"] for m in questions}
    s.update(coordinator=state["coordinator"], backend=state.get("backend", "relay"), unresolved_count=len(questions),
             ci_status=state.get("ci", {}).get("status", ""))
    if state.get("backend_reason"):
        s["backend_reason"] = state["backend_reason"]
    for t in s["tasks"]:
        t["question_pending"] = t["id"] in pending
        t["question_to_lead"] = pending.get(t["id"]) == "lead"
        t["detail"] = " ".join(t["detail"].split())[:150]
    s["verdict"] = state.get("verdict", "incomplete")
    s["total"] = len(s["tasks"])
    s["completed"] = sum(t["status"] == "done" for t in s["tasks"])
    s["unread"] = sum(not m["read"] and m["to"] == "lead" for m in state["messages"])
    return s


def save(state):
    state["updated"] = time.time()
    base = folder(state["id"])
    xc.write_json(base / "run.json", state)
    # The dashboard is a disposable projection. Its failure cannot undo an accepted task.
    with contextlib.suppress(OSError):
        snapshot = brief(state)
        xc.write_json(base / "island.json", snapshot)
        # Point the sync hook at a minimal, non-sensitive receipt. Do not scan runs from the hook.
        info = {k: snapshot[k] for k in ("id", "status", "completed", "total", "unread", "coordinator", "backend")}
        for directory in projects.roots(state).values():
            digest = hashlib.sha256(os.fsencode(directory)).hexdigest()
            index = root() / "projects" / (digest + ".json")
            with xc.locked(index.with_suffix(".lock")) as locked:
                if locked and xc.read_json(index) != info:
                    xc.write_json(index, info)


def create(state):
    folder(state["id"]).mkdir(parents=True, mode=0o700)
    event(state, "created")
    save(state)
    return state


def runs(project=None):
    result = []
    if not root().is_dir():
        return result
    for entry in root().iterdir():
        if not RUN_ID.fullmatch(entry.name) or entry.is_symlink():
            continue
        s = xc.read_json(entry / "island.json")
        healthy = (isinstance(s, dict) and s.get("id") == entry.name
                   and isinstance(s.get("updated"), (int, float))
                   and all(k in s for k in ("status", "completed", "total", "title")))
        if project or not healthy or s["status"] == "running":
            # A dashboard write may have failed after the primary run record was saved.
            try:
                state = observe(entry.name)
                if project and str(Path(project).expanduser().resolve()) not in projects.roots(state).values():
                    continue
                s = brief(state)
            except (TeamError, TypeError, KeyError, AttributeError):
                continue
        result.append(s)
    return sorted(result, key=lambda s: s["updated"], reverse=True)


@contextlib.contextmanager
def edit(run):
    path = folder(run)
    require(path.is_dir(), "Run not found")
    with xc.locked(path / "state.lock", 5) as locked:
        require(locked, "Team state busy, retry")
        state = read(run)
        yield state
        save(state)


def refresh(state):
    done = {t["id"] for t in state["tasks"] if t["status"] == "done"}
    for t in state["tasks"]:
        if t["status"] in ("pending", "ready"):
            ready = set(t["needs"]) <= done
            t["status"] = "ready" if ready else "pending"


def send(state, sender, to, body, kind="note", reply_to=""):
    body = clean(body, 4000)
    require(body and len(state["messages"]) < 500, "Empty message or message limit reached")
    if sender != "lead":
        task(state, sender)
    if to != "lead":
        task(state, to)
    require(sender != to, "Choose another recipient")
    msg = dict(id="m-" + uuid4().hex[:12], at=time.time(), sender=sender, to=to, kind=kind,
               body=body, read=False, reply_to=reply_to)
    state["messages"].append(msg)
    event(state, "message", message=msg["id"], sender=sender, to=to)
    return msg


def question(state, key, body, to="lead"):
    t = task(state, key)
    require(t["owner"] != "local" and t["status"] in ("pending", "ready", "running")
            and not t.get("question"), "Cannot suspend this task")
    msg = send(state, key, to, body, "question")
    # A live worker retains its dispatch until the actual process returns.
    t.update(detail=msg["body"][:180], question=msg["id"])
    if t["status"] != "running":
        t["status"] = "waiting"
    if state["status"] != "running":
        state["status"] = "blocked"
    return msg


def answer(state, mid, body=None):
    msg = next((m for m in state["messages"] if m["id"] == mid), None)
    require(msg, "Unknown message")
    msg["read"] = True
    if body is None:
        return {"acknowledged": mid}
    require(not msg.get("reply"), "Message already answered")
    reply = send(state, msg["to"], msg["sender"], body, "reply", mid)
    msg["reply"] = reply["id"]
    if msg["kind"] == "question":
        t = task(state, msg["sender"])
        require(t.get("question") == mid and t["status"] in ("waiting", "running"), "Stale question")
        if t["status"] == "running":
            t.update(question=None, detail=xc.T("已收到回复", "Reply available"))
            return reply
        t.update(status="pending", detail="", question=None)
        refresh(state)
        if state["status"] != "running":
            state["status"] = "ready"
            state["reason"] = ""
    return reply


def deposit_reply(response):
    """Let a read-only relay leave a receipt even if the coordinator pipe closes."""
    run, key, did = (os.environ.get(k) for k in
                     ("CROSS_AI_TEAM_ID", "CROSS_AI_TEAM_TASK", "CROSS_AI_DISPATCH"))
    if not (run and key and did and response.get("ok") and response.get("answer")):
        return
    with edit(run) as state:
        t = task(state, key)
        require(not state.get("cancel") and t["kind"] in ("ask", "critique", "judge")
                and t["status"] == "running" and t.get("dispatch") == did
                and t["owner"] == response.get("target") and t.get("pid", os.getpid()) == os.getpid(),
                "Inactive read-only assignment")
        t["pending_reply"] = dict(dispatch=did, owner=t["owner"],
                                  answer=xc.scrub(response["answer"])[0],
                                  tokens=xc.as_int(response.get("tokens")), model=response.get("model"))


def worker_identity(state):
    """A child may exchange mail only as its current assignment."""
    if os.environ.get(xc.DEPTH_ENV, "0") in ("", "0"):
        return None
    key = os.environ.get("CROSS_AI_TEAM_TASK")
    require(os.environ.get("CROSS_AI_TEAM_ID") == state["id"] and key, "Missing team identity")
    t = task(state, key)
    require(t["status"] == "running" and t.get("dispatch") == os.environ.get("CROSS_AI_DISPATCH"),
            "Inactive dispatch")
    return key


def mailbox(state, args):
    child = worker_identity(state)
    op = args.action
    if op == "inbox":
        recipient = child or args.to or "lead"
        return {"messages": [m for m in state["messages"] if m["to"] == recipient and
                             (args.all or not m["read"])]}
    if op in ("send", "ask"):
        sender = child or args.sender or "lead"
        if op == "ask":
            require(sender != "lead", "Use --sender TASK for a blocking question")
            return question(state, sender, args.body, args.to or "lead")
        return send(state, sender, args.to or "lead", args.body)
    if child:
        require(any(m["id"] == args.mid and m["to"] == child for m in state["messages"]), "Not your message")
    return answer(state, args.mid, args.body if op == "reply" else None)


def handoff(s):
    return {**brief(s), "cwd": s["cwd"], "base": s["base"], "repos": projects.roots(s),
            "goal": s["goal"], "check_hints": s.get("check_hints", {}),
            "pending_checks": [t["id"] for t in s["tasks"] if t["kind"] == "verify" and t["status"] != "done"],
            "reserved_tokens": sum(t.get("reserved", 0) for t in s["tasks"]),
            "used_tokens": s["used_tokens"], "max_tokens": s["max_tokens"],
            "transfers": [e for e in s["history"] if e["event"] == "takeover"][-10:],
            "orca_run": s.get("orca", {}).get("runId"),
            "dispatches": {t["id"]: {k: t["orca"].get(k) for k in ("taskId", "dispatchId", "phase", "owner")}
                           for t in s["tasks"] if t.get("orca")},
            "remaining_seconds": max(0, int(s["seconds"] - s["elapsed"])),
            "requires_write": any(t["kind"] == "write" and t["status"] != "done" for t in s["tasks"]),
            "requires_checks": any(t["kind"] == "verify" and t["status"] != "done" for t in s["tasks"]),
            "drafts": {t["id"]: t["draft"] for t in s["tasks"] if t.get("draft")},
            "reason": s["reason"], "remaining_calls": s["max_calls"] - s["calls"],
             "unresolved": unresolved(s),
            "versions": {t["id"]: t["output"]["revision"] for t in s["tasks"] if t.get("output")},
            "next": [t["id"] for t in s["tasks"] if t["status"] not in ("cancelled", "done")]}



def observe(run, wait=0):
    """Read only. A missing scheduler is not proof that a vendor has exited."""
    require(0 <= wait <= 3600, "Wait must be 0–3600 seconds")
    end = time.monotonic() + wait
    while True:
        s = read(run)
        if s["status"] == "running" and not xc.pid_alive(s.get("pid")):
            s.update(status="interrupted", reason=xc.T("协调进程已退出，继续前先检查仍在运行的成员",
                                                     "Coordinator stopped. Inspect workers before resume"))
        if s["status"] != "running" or time.monotonic() >= end:
            return s
        time.sleep(.25)
