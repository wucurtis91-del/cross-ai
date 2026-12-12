"""Start or observe exactly one remote assignment for one locally budgeted attempt."""
import json
import time

import xai_common as xc
from . import orca, store
from .plan import require, TeamError


def persist(s, t, ref):
    with store.edit(s["id"]) as current:
        active = store.task(current, t["id"])
        require(active.get("dispatch") == t["dispatch"], "Stale dispatch")
        if ref["phase"] == "launching":
            require(not current.get("cancel"), "Cancelled")
        active["orca"] = active["attempts"][-1]["orca"] = ref


def workspace(row, ref):
    return (row.get("workspace") == ref["repo"] + "::" + ref["directory"]
            and row.get("host", "local") == "local")


def attach(ref, row):
    require(isinstance(row, dict) and row.get("runId", ref["runId"]) == ref["runId"]
            and workspace(row, ref) and isinstance(row.get("terminal"), str) and row["terminal"],
            "Unconfirmed Orca worker identity")
    dispatch = orca.identifier(row.get("dispatchId"), "ctx")
    task = orca.identifier(row.get("taskId"), "task")
    ref.update(dispatchId=dispatch, taskId=task, terminal=row["terminal"], phase="active",
               model=row.get("model") or ref.get("model"))


def reconnect(t, ref):
    """A dropped launch response never authorizes another worker-start."""
    past = {a.get("orca", {}).get("dispatchId") for a in t["attempts"][:-1]}
    rows = orca.call("orchestration", "worker-list", "--run", ref["runId"]).get("workers")
    require(isinstance(rows, list), "Invalid Orca worker list")
    matches = [r for r in rows if isinstance(r, dict) and workspace(r, ref)
               and r.get("dispatchId") not in past and r.get("runId", ref["runId"]) == ref["runId"]
               and str(r.get("agent", "")).split("/")[0] == orca.AGENTS[ref["owner"]]]
    require(len(matches) == 1, "Ambiguous Orca start. Inspect " + ref["runId"] + " before continuing")
    attach(ref, matches[0])


def launch(s, t, directory, prompt, ctrl, end):
    previous = t.get("orca", {})
    follow = (t.get("fix") and previous.get("phase") == "succeeded" and previous.get("owner") == t["owner"]
              and previous["directory"] == directory and previous["runId"] == ctrl["runId"])
    common = ["--from", ctrl["terminal"], "--run", ctrl["runId"]]
    remaining = end - time.monotonic()
    require(remaining > 0, "Launch deadline reached")
    ref = dict(owner=t["owner"], repo=s["orca_repo"], directory=directory, runId=ctrl["runId"],
               phase="launching", model=t.get("model"))
    persist(s, t, ref)
    t["orca"] = ref
    if follow:
        try:
            row = orca.call("orchestration", "send", *common, "--to", "dispatch:" + previous["dispatchId"],
                            "--subject", "cross-ai " + t["id"] + " repair", "--body-file", "-",
                            body=prompt, timeout=min(85, remaining))
        except orca.NotApplied:
            # Only this negative receipt permits a fresh worker for the same budgeted repair.
            follow = False
            ref["reopen"] = previous["dispatchId"]
    if not follow:
        remaining = end - time.monotonic()
        if remaining <= 0 or store.read(s["id"]).get("cancel"):
            ref.update(phase="rejected")
            persist(s, t, ref)
            raise TeamError("Stopped before dispatch")
        args = ["worker-start", *common, "--worktree", "id:" + s["orca_repo"] + "::" + directory,
                "--agent", orca.AGENTS[t["owner"]],
                "--task-title", s["id"] + " " + t["id"], "--spec-file", "-", "--keep-open",
                "--timeout-ms", str(max(1, int(min(75, remaining) * 1000)))]
        for k in ("model", "effort"):
            if t.get(k):
                args += ["--" + k, t[k]]
        try:
            row = orca.call("orchestration", *args, body=prompt, timeout=min(85, remaining))
        except orca.NotApplied:
            ref.update(phase="rejected")
            persist(s, t, ref)
            raise
    require(row.get("runId") == ref["runId"] and (not follow or row.get("followUpOf") == previous["dispatchId"]),
            "Unconfirmed Orca dispatch")
    attach(ref, row)
    persist(s, t, ref)


def payload(m, ref, ctrl):
    if (not isinstance(m, dict) or m.get("run_id") != ref["runId"]
            or m.get("from_handle") not in (ref["terminal"], "dispatch:" + ref["dispatchId"], ref["dispatchId"])
            or m.get("to_handle") not in ("run:" + ref["runId"], ctrl["terminal"])):
        return None
    data = m.get("payload")
    if isinstance(data, str):
        try:
            data = json.loads(data)
        except ValueError:
            return None
    if isinstance(data, dict) and data.get("taskId") == ref["taskId"] and data.get("dispatchId") == ref["dispatchId"]:
        return data
    return None


def inbox(ref, timeout=12):
    result = orca.call("orchestration", "inbox", "--run", ref["runId"], "--full", "--limit", "500", timeout=timeout)
    messages = result.get("messages")
    require(isinstance(messages, list), "Invalid Orca inbox")
    return messages


def forward_reply(s, t, ref, ctrl):
    remote = ref.get("question")
    if not remote:
        return
    reply = next((m for m in s["messages"] if m.get("reply_to") == ref.get("local_question")
                  and m["kind"] == "reply" and m["to"] == t["id"]), None)
    require(reply, "Answer the outstanding Orca question first")
    if ref.get("sending"):
        require(any(isinstance(m, dict) and m.get("type") == "status" and m.get("thread_id") == remote
                    and m.get("run_id") == ref["runId"] and m.get("body") == reply["body"]
                    and m.get("from_handle") in ("run:" + ref["runId"], ctrl["terminal"])
                    and m.get("to_handle") in ("dispatch:" + ref["dispatchId"], ref["terminal"])
                    for m in inbox(ref)), "Check the unconfirmed reply in Orca")
    else:
        ref["sending"] = True
        persist(s, t, ref)
        try:
            orca.call("orchestration", "reply", "--from", ctrl["terminal"], "--run", ref["runId"], "--id", remote,
                      "--body-file", "-", body=reply["body"])
        except orca.NotApplied:
            ref.pop("sending", None)
            persist(s, t, ref)
            raise
    ref.setdefault("answered", []).append(remote)
    for field in ("question", "local_question", "sending"):
        ref.pop(field, None)
    persist(s, t, ref)


def watch(s, t, ctrl, end):
    ref = t["orca"]
    require(ref["runId"] == ctrl["runId"], "Mismatch with the original Orca run")
    if ref["phase"] == "launching":
        reconnect(t, ref)
        persist(s, t, ref)
    forward_reply(s, t, ref, ctrl)
    next_status = 0
    completed = False
    while True:
        cancelled = store.read(s["id"]).get("cancel")
        remaining = end - time.monotonic()
        if cancelled or remaining <= 0:
            orca.stop(t)
            return dict(status="cancelled" if cancelled else "failed", detail="Cancelled" if cancelled else "Timed out")
        question = None
        for m in inbox(ref, min(12, remaining)):
            data = payload(m, ref, ctrl)
            if not data:
                continue
            if m.get("type") == "worker_done":
                success = data.get("outcome") == "succeeded"
                ref["phase"] = "succeeded" if success else "failed"
                answer = xc.scrub(str(m.get("body") or ""))[0][:24000]
                return dict(status="done" if success else "failed", answer=answer, model=ref.get("model"),
                            detail="Orca completed" if success else "Orca worker did not succeed")
            if m.get("type") == "question" and m.get("id") not in ref.get("answered", []):
                question = m
        if question:
            ref["question"] = orca.identifier(question.get("id"), "msg")
            text = xc.scrub(str(question.get("body") or question.get("subject") or "Orca question"))[0][:4000]
            return dict(status="waiting", detail=text)
        require(not completed, "Missing the matching Orca completion receipt")
        if time.monotonic() >= next_status:
            status = orca.call("orchestration", "worker-show", "--dispatch", ref["dispatchId"],
                               timeout=min(12, max(.1, end - time.monotonic())))
            require(all(status.get(k) == ref[k] for k in ("runId", "taskId", "dispatchId")),
                    "Unmatched Orca worker status")
            if status.get("state") in ("failed", "stopped", "cancelled", "canceled"):
                ref["phase"] = "failed"
                return dict(status="failed", detail="Orca worker " + status["state"])
            completed = status.get("state") == "succeeded"
            next_status = time.monotonic() + 10
        time.sleep(min(1.5, max(0, end - time.monotonic())))


def await_workspace(s, directory, end):
    # The local runtime may cache the repo's previous worktree list for about 30 seconds.
    until = min(end, time.monotonic() + 40)
    delay = .5
    while True:
        try:
            return orca.worktree(directory, s["orca_repo"])
        except orca.MissingWorkspace:
            if time.monotonic() >= until:
                raise
        next_probe = min(until, time.monotonic() + delay)
        while time.monotonic() < next_probe:
            require(not store.read(s["id"]).get("cancel"), "Cancelled")
            time.sleep(max(0, min(.5, next_probe - time.monotonic())))
        delay = min(delay * 2, 4)


def perform(s, t, directory, prompt, seconds):
    end = time.monotonic() + seconds
    try:
        ctrl = orca.controller(s["id"])
        if not orca.pending(t):
            await_workspace(s, directory, end)
            launch(s, t, directory, prompt, ctrl, end)
        require(t["orca"]["directory"] == directory, "Wrong Orca checkout")
        result = watch(s, t, ctrl, end)
    except TeamError as exc:
        if not orca.pending(t):
            return dict(status="failed", detail=str(exc), dispatched=False)
        result = dict(status="blocked", detail=str(exc) + ". Resume to reconnect without dispatching again")
    return dict(**result, orca=t["orca"])
