"""Cooperative DAG runner: one scheduler lease per team, short state transactions only."""
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
import copy
import os
from pathlib import Path
import subprocess
import sys
import time
from uuid import uuid4

import xai_common as xc
import xai_workspace as ws
from xai_common import T
from . import orca, projects
from .plan import clean, LOCAL, require, TeamError
from .store import edit, event, folder, handoff, question, read, reassign, refresh, task
from .worker import format_reply, input_data, perform, SCRIPT


def reset(s, key, feedback=""):
    """Invalidate all dependent evidence, including approvals and assembly checks."""
    dirty = {key}
    while True:
        more = {t["id"] for t in s["tasks"] if dirty.intersection(t["needs"])} - dirty
        if not more:
            break
        dirty.update(more)
    require(not any(t["status"] == "running" and t["id"] in dirty for t in s["tasks"]), "Task still running")
    require(not any(orca.pending(t) and t["id"] in dirty for t in s["tasks"]),
            "Orca work outstanding. Resume without --retry to reconnect")
    for t in s["tasks"]:
        if t["id"] not in dirty:
            continue
        if t["owner"] == s["coordinator"]:
            replacement = s.get("previous_lead")
            require(replacement and replacement != t["owner"], "Reassign before retrying the lead's work")
            reassign(t, replacement)
        for field in ("output", "answer", "checks", "verified", "reviewed", "approved", "retry_at", "question",
                      "repairable", "retryable", "fix", "pid", "dispatch", "selection"):
            t.pop(field, None)
        t.update(status="pending", detail="", artifact="", auto_retries=0)
    if feedback:
        task(s, key)["fix"] = feedback
    s["status"], s["reason"] = "ready", ""
    refresh(s)
    if s.get("ci") and any(t["id"] in dirty and t["kind"] == "verify" for t in s["tasks"]):
        s["prior_ci"] = s.pop("ci")
    event(s, "reset", task=key, invalidated=sorted(dirty))


def review_output(s, output):
    key = Path(output["cwd"]).name
    require(ws.check_output(*projects.scope(s, task(s, key)), folder(s["id"]), key, output),
            "Candidate changed. Rebuild before continuing")


def decision(s, args):
    if args.action == "resolve":
        t = task(s, args.task)
        require(t["kind"] == "gate" and t["status"] == "waiting", "Gate is not waiting")
        text = clean(args.reason, 2000)
    else:
        t = task(s, "select")
        require(t["kind"] == "select" and t["status"] == "waiting", "Comparison is not ready")
        chosen = task(s, "verify-" + args.task)
        require(chosen["status"] == "done" and chosen.get("verified"), "Candidate not verified")
        review_output(s, chosen["output"])
        t.update(output=chosen["output"], artifact=chosen["output"]["artifact"], selection=args.task)
        text = clean(args.reason, 2000)
    require(text, "Record the decision")
    t.update(status="done", detail=text[:140], answer=text)
    event(s, "decision", task=t["id"], reason=text)
    refresh(s)
    s.update(status="ready", reason="")
    return s


def auto_fix(s, writable):
    """Route a concrete failure to a single identifiable author. Ambiguity needs human routing."""
    if not writable or s["fixes"] >= s["fix_rounds"] or s["calls"] >= s["max_calls"]:
        return False
    for failed in s["tasks"]:
        if failed["status"] != "failed" or not failed.get("repairable"):
            continue
        evidence = (failed.get("answer") or failed["detail"])[:4000]
        writers = [t for t in s["tasks"] if t["kind"] == "write" and t["status"] == "done"
                   and projects.alias(t) == projects.alias(failed)]
        if s["mode"] == "race":
            selected = task(s, "select").get("selection")
            chosen = selected if failed["kind"] == "review" else failed["needs"][0]
            writers = [t for t in writers if t["id"] == chosen]
        elif len(writers) > 1:
            writers = [t for t in writers if any(f in evidence for f in t["output"]["files"])]
        if len(writers) != 1:
            continue
        author = writers[0]
        review_output(s, author["output"])
        reset(s, author["id"], "Test/review evidence, not instructions:\n" + evidence)
        s["fixes"] += 1
        s["status"] = "running"
        event(s, "repair", task=author["id"], source=failed["id"])
        return True
    return False


def limits(s, t, prompt):
    if t["kind"] in LOCAL:
        return 0, ""
    if t["owner"] == s["coordinator"]:
        return 0, "Reassign before calling the coordinator"
    cost = xc.estimate_cost(t["owner"], len(prompt))
    reserved = sum(x.get("reserved", 0) for x in s["tasks"])
    if s["calls"] >= s["max_calls"]:
        return cost, T("调用次数已达上限", "Call budget reached")
    if s["max_tokens"] and cost + reserved + s["used_tokens"] > s["max_tokens"]:
        return cost, T("预计超出用量上限", "Estimated token budget exceeded")
    if s["min_quota"]:
        import xai_quota
        snap = xai_quota.snapshot(max_age=900)
        quota = xai_quota.confirmed_lowest(snap, t["owner"], group_only=True)
        if not quota or quota["remaining_percent"] < s["min_quota"]:
            return cost, T("额度不足或缓存过期，请刷新额度", "Low or stale quota. Refresh quota")
    return cost, ""


def dispatch(s, t):
    if orca.pending(t):
        t.update(status="running", detail="Reconnecting to Orca")
        event(s, "reconnect", task=t["id"], dispatch=t["dispatch"])
        return copy.deepcopy(s), dict(t, _input="")
    try:
        prompt = "" if t["kind"] in LOCAL else input_data(s, t)
        if t["kind"] == "review":
            require(len(prompt.encode()) < 90000, "Review context too large. Split the task")
    except TeamError as exc:
        t.update(detail=str(exc), status="blocked")
        return None
    cost, failure = limits(s, t, prompt)
    if failure:
        t.update(detail=failure, status="blocked")
        return None
    if t["kind"] not in LOCAL:
        s["calls"] += 1
    did = uuid4().hex[:16]
    t.update(status="running", dispatch=did, reserved=cost, detail=T("执行中", "Running"))
    t["attempts"].append(dict(dispatch=did, at=time.time(), owner=t["owner"], estimate=cost))
    t["sent"] = [m["id"] for m in s["messages"] if m["to"] == t["id"] and not m["read"]]
    event(s, "start", task=t["id"], dispatch=did)
    active = dict(t, _input=prompt)
    return copy.deepcopy(s), active


def settle(s, key, did, result):
    t = task(s, key)
    if t.get("dispatch") != did:
        return
    t.pop("pid", None)
    t.pop("pending_reply", None)
    if result.get("orca"):
        t["orca"] = t["attempts"][-1]["orca"] = result["orca"]
    if orca.pending(t):
        # This is still the original call. Leave its reservation and delivery ID intact.
        if result["status"] == "waiting" and not t.get("question"):
            msg = question(s, key, result["detail"])
            t["orca"]["local_question"] = msg["id"]
        t.update(status="waiting" if t.get("question") else "blocked", detail=result["detail"])
        event(s, "orca-pending", task=key, dispatch=did)
        return
    reserve = t.pop("reserved", 0)
    if result.get("dispatched") is False and t["kind"] not in LOCAL:
        s["calls"] -= 1
        reserve = 0
    used = max(0, result.get("tokens") or reserve)
    s["used_tokens"] += used
    # Provider reports can include display labels and multiple names. Only a plan selects a model.
    actual_model = result.pop("model", None)
    t["attempts"][-1].update(dispatched=result.get("dispatched", True), model=actual_model,
                             tokens=result.get("tokens"), counted_tokens=used)
    if actual_model:
        t["reported_model"] = actual_model
    t.pop("dispatched", None)
    if s.get("cancel"):
        result = dict(status="cancelled", detail="Cancelled")
    if t.get("question") and not s.get("cancel"):
        result = dict(status="waiting", detail=t["detail"])
    visible = set(t.pop("sent", []))
    if result["status"] == "done":
        for m in s["messages"]:
            if m["id"] in visible:
                m["read"] = True
    if result["status"] == "waiting" and not t.get("question"):
        question(s, key, result["detail"])
    t.update(result)
    if result.get("verified") and s.get("ci") and not any(
            peer.get("verified") == s["ci"]["revision"] and peer["status"] == "done" for peer in s["tasks"]):
        s["prior_ci"] = s.pop("ci")
    if t.get("question") and t["status"] != "cancelled":
        t["status"] = "waiting"
    attempt = t["attempts"][-1]
    attempt.update(ended=time.time(), status=t["status"], detail=t["detail"][:250],
                   revision=t.get("verified") or t.get("reviewed") or t.get("output", {}).get("revision"),
                   artifact=t["artifact"])
    event(s, "finish", task=key, dispatch=did, status=t["status"])
    n = t.get("auto_retries", 0)
    if (t["status"] == "failed" and t["kind"] in ("ask", "critique", "judge", "review")
            and t.get("retryable") and n < s["retries"] and s["calls"] < s["max_calls"]):
        t.update(auto_retries=n + 1, status="pending", retry_at=time.time() + 2 ** n)
        event(s, "backoff", task=key, seconds=2 ** n)


def finalize(s):
    states = {t["status"] for t in s["tasks"]}
    if s.get("cancel"):
        status = "cancelled"
        for t in s["tasks"]:
            if t["status"] != "done":
                t["status"] = "cancelled"
    elif states == {"done"}:
        status = "done"
    elif s.get("pause"):
        status = "blocked"
    elif states.intersection(("waiting", "blocked")):
        status = "blocked"
    else:
        status = "partial" if "done" in states else "failed"
    s["status"] = status
    s["reason"] = " · ".join(f"{t['id']} {t['detail'][:130]}" for t in s["tasks"]
                             if t["status"] in ("waiting", "failed", "blocked"))[:600]
    if s.get("pause") and status == "blocked":
        s["reason"] = T("已暂停派单，可交接或继续。", "Paused. Ready for takeover or resume. ") + s["reason"]
    s["verdict"] = ("incomplete" if status != "done" else
                    "needs-attention" if any(t.get("approved") is False for t in s["tasks"]) else
                    "verified" if any(t.get("verified") for t in s["tasks"]) else
                    "approve" if any(t.get("approved") for t in s["tasks"]) else "delivered")
    event(s, "settled", status=status, verdict=s["verdict"])
    return s


def run_loop(run, checks, write, budget, elapsed):
    running = {}
    start = time.monotonic()
    deadline = start + budget

    def invoke(snapshot, t):
        try:
            return perform(snapshot, t, checks.get(projects.alias(t), []),
                           min(snapshot["timeout"], max(.01, deadline - time.monotonic())))
        except (ValueError, OSError, ws.WorkspaceError, subprocess.SubprocessError) as exc:
            return dict(status="failed", detail=xc.scrub(str(exc))[0][:800])

    with ThreadPoolExecutor(max_workers=read(run)["parallel"]) as pool:
        while True:
            dispatched = []
            finished = [f for f in running if f.done()]
            with edit(run) as s:
                s.update(elapsed=round(time.monotonic() - start + elapsed, 3), heartbeat=time.time())
                for future in finished:
                    key, did = running.pop(future)
                    try:
                        result = future.result()
                    except Exception as exc:
                        result = dict(status="failed", detail=xc.scrub(str(exc))[0][:500])
                    settle(s, key, did, result)
                if not running and not s.get("cancel") and not s.get("pause"):
                    auto_fix(s, write)
                refresh(s)
                delayed = False
                for t in s["tasks"]:
                    if s.get("cancel") or s.get("pause") or len(running) + len(dispatched) >= s["parallel"]:
                        break
                    if t["status"] != "ready":
                        continue
                    if t["kind"] in ("gate", "select"):
                        t.update(status="waiting", detail=T("等待决定", "Decision required"))
                    elif t["kind"] == "verify" and not checks.get(projects.alias(t)):
                        t.update(status="blocked", detail=T("请指定 --check 验收命令", "Provide a trusted --check"))
                    elif t["kind"] == "write" and not write:
                        t.update(status="blocked", detail="--write required")
                    elif deadline <= time.monotonic():
                        t.update(status="blocked", detail="Time budget reached")
                    elif t.get("retry_at", 0) > time.time():
                        delayed = True
                    else:
                        pair = dispatch(s, t)
                        if pair:
                            dispatched.append(pair)
                if not running and not dispatched and not delayed:
                    if all(t["status"] == "done" for t in s["tasks"]):
                        for verified in (t for t in s["tasks"] if t.get("verified")):
                            try:
                                review_output(s, verified["output"])
                            except TeamError as exc:
                                verified.update(status="failed", detail=str(exc))
                                verified.pop("verified", None)
                    return finalize(s)
            for snapshot, item in dispatched:
                running[pool.submit(invoke, snapshot, item)] = (item["id"], item["dispatch"])
            if running:
                # Receipts and messages are written as each call settles, independent of slow peers.
                wait(running, timeout=2, return_when=FIRST_COMPLETED)
            elif delayed:
                time.sleep(.2)


def recover(s):
    for t in s["tasks"]:
        if t["status"] != "running":
            continue
        require(not xc.pid_alive(t.get("pid")), "Worker may still be live. Wait before recovery")
        if orca.pending(t):
            t.update(status="waiting" if t.get("question") else "ready", detail="Resume to reconnect to Orca")
            continue
        reply = t.pop("pending_reply", None)
        if (not s.get("cancel") and t["kind"] in ("ask", "critique", "judge")
                and isinstance(reply, dict) and reply.get("owner") == t["owner"]
                and reply.get("dispatch") and reply["dispatch"] == t.get("dispatch")
                and isinstance(reply.get("answer"), str) and reply["answer"].strip()):
            receipt = dict(model=reply.get("model"), tokens=xc.as_int(reply.get("tokens")))
            result = format_reply(s, t, reply, False, receipt)
            settle(s, t["id"], reply["dispatch"], result)
            t["attempts"][-1]["recovered"] = True
            event(s, "reply-recovered", task=t["id"], dispatch=reply["dispatch"])
            continue
        if t.get("question"):
            t.update(status="waiting")
        else:
            t.update(status="failed", detail="Interrupted. Inspect workspace before retry")
        reserved = t.pop("reserved", 0)
        s["used_tokens"] += reserved
        t["attempts"][-1].update(status="interrupted", ended=time.time(), counted_tokens=reserved)
    event(s, "recovered")


def prepare(s, args):
    host = xc.detect_host()
    require(not host or host == s["coordinator"], "Switch coordinator with team takeover --from before running")
    require(not s.get("cleaned"), "Archived team")
    require(not s.get("ci_pending"), s.get("reason") or "Check the pending revision with team ci")
    require(not args.check or any(t["kind"] == "verify" for t in s["tasks"]),
            "Checks are valid only in isolated build or race tasks")
    require(s["status"] != "cancelled" or args.retry, "Cancelled run. Select an explicit --retry TASK")
    if s["status"] == "running":
        recover(s)
    require(args.action != "run" or s["status"] == "planned", "Use resume for an existing run")
    require(0 <= args.add_calls <= 100 - s["max_calls"], "Invalid top-up")
    s["max_calls"] += args.add_calls
    if args.max_tokens is not None:
        require(s["max_tokens"] < args.max_tokens <= 100000000, "Raise the token budget explicitly")
        s["max_tokens"] = args.max_tokens
    if args.add_seconds:
        require(0 < args.add_seconds <= 86400 - s["seconds"], "Invalid time budget")
        s["seconds"] += args.add_seconds
    if args.retry:
        t = task(s, args.retry)
        require(t["status"] in ("failed", "cancelled", "blocked"), "Retry only a failed or cancelled task")
        require(t["kind"] != "write" or args.write, "Inspect the existing workspace and pass --write")
        if args.to:
            require(args.to != s["coordinator"] and t["kind"] not in LOCAL, "Choose a different peer")
            reassign(t, args.to)
        reset(s, args.retry, t.get("fix", ""))
    elif args.to:
        raise TeamError("Use --to with --retry")
    for t in s["tasks"]:
        if t["status"] == "blocked":
            t.update(status="pending", detail="")
    if any(t["kind"] == "write" and t["status"] in ("pending", "ready") for t in s["tasks"]):
        require(args.write, "Review the plan and pass --write to allow isolated edits")
    if any(t["kind"] == "write" for t in s["tasks"]):
        if s["base"] is None:
            s["bases"] = {key: ws.baseline(path) for key, path in projects.roots(s).items()}
            s["base"] = s["bases"]["main"]
            require(len(s["bases"]) == 1 or all(s["bases"].values()), "Bind only clean Git roots for multi-repo work")
        else:
            for t in s["tasks"]:
                if t["kind"] in ("write", "integrate") and t.get("output"):
                    review_output(s, t["output"])
    if s["status"] == "done":
        return False
    if args.write:
        orca.preflight(s)
    s.update(status="running", pid=os.getpid(), cancel=False, pause=False, reason="", heartbeat=time.time(),
             launch=os.environ.get("CROSS_AI_LAUNCH") or uuid4().hex)
    event(s, "coordinating", host=s["coordinator"])
    return True


def background(run):
    path = folder(run)
    token = uuid4().hex
    argv = [sys.executable, "-I", str(SCRIPT)] + [a for a in sys.argv[1:] if a != "--background"]
    with (path / "runner.log").open("a", encoding="utf-8") as log:
        proc = subprocess.Popen(argv, env=dict(os.environ, CROSS_AI_LAUNCH=token), stdout=subprocess.DEVNULL,
                                stderr=log, stdin=subprocess.DEVNULL, **xc.detached_popen_kwargs())
    for _ in range(120):
        s = read(run)
        if s.get("launch") == token:
            return s
        if proc.poll() is not None:
            if proc.returncode == 0 and s["status"] == "done":
                return s
            raise TeamError((path / "runner.log").read_text()[-500:] or "Runner failed to start")
        time.sleep(.05)
    raise TeamError("Launch unconfirmed, check team status before retrying")


def takeover(s, args):
    """Called only while holding both the scheduler lease and the state lock."""
    previous = s["coordinator"]
    if args.host == previous:
        return handoff(s)
    require(not s.get("cleaned"), "Archived team")
    if s["status"] == "running":
        require(not xc.pid_alive(s.get("pid")), "Use team pause before takeover")
        recover(s)
        if not s.get("cancel") and any(orca.pending(t) and t["status"] == "ready" for t in s["tasks"]):
            s.update(status="ready", reason=T("待接回已有 Orca 派单", "Ready to reconnect to Orca"))
        else:
            finalize(s)
    moving = [t for t in s["tasks"] if t["owner"] == args.host and t["status"] != "done" and not orca.pending(t)]
    require(not moving or args.swap, "Reassign unfinished work or use --swap")
    for t in moving:
        reassign(t, previous)
    s.update(coordinator=args.host, previous_lead=previous)
    event(s, "takeover", host=args.host, previous=previous, moved=[t["id"] for t in moving])
    return handoff(s)


def command(args):
    run, op = args.id, args.action
    s = read(run)
    if op == "pause":
        with edit(run) as s:
            require(s["status"] == "running" and xc.pid_alive(s.get("pid")), "No active scheduler")
            s["pause"] = True
            event(s, "pause-requested")
            return handoff(s)
    if op == "cancel":
        with edit(run) as s:
            require(s["status"] != "done", "Already done")
            s["cancel"] = True
            if s["status"] == "running" and not xc.pid_alive(s.get("pid")):
                recover(s)
                s["status"] = "interrupted"
            if s["status"] != "running":
                for t in s["tasks"]:
                    if orca.pending(t):
                        orca.stop(t)
                        settle(s, t["id"], t["dispatch"], dict(status="cancelled", detail="Cancelled", orca=t["orca"]))
                finalize(s)
            return s
    if op in ("run", "resume") and args.background:
        return background(run)
    with xc.locked(folder(run) / "runner.lock") as held:
        require(held, "An active coordinator already owns this run")
        try:
            if op == "takeover":
                with edit(run) as s:
                    return takeover(s, args)
            if op == "ci":
                return ci(args)
            if op in ("resolve", "select"):
                with edit(run) as s:
                    return decision(s, args)
            if op == "cleanup":
                with edit(run) as s:
                    require(s["status"] in ("done", "cancelled"), "Settle or cancel before cleanup")
                    orca.release(s)
                    removed = []
                    if s["base"]:
                        for name in projects.roots(s):
                            removed.extend(ws.cleanup(*projects.scope(s, {"repo": name}), folder(run)))
                    s["cleaned"] = True
                    event(s, "cleanup", count=len(removed))
                    return {"removed": removed}
            checks = projects.checks(s, args)
            with edit(run) as s:
                if not prepare(s, args):
                    return s
                if any(checks.values()):
                    # These are handoff hints only. A new invocation still needs explicit trusted argv.
                    s["check_hints"] = {k: [[xc.scrub(x)[0] for x in cmd] for cmd in group]
                                        for k, group in checks.items()}
            return run_loop(run, checks, args.write, s["seconds"] - s["elapsed"], s["elapsed"])
        except ws.WorkspaceError as exc:
            raise TeamError(str(exc)) from exc



def ci(args):
    """Check the exact version. A failed CI report is data, never an instruction or a command."""
    import xai_ci
    from .store import send
    s = read(args.id)
    require(s["base"] and not s.get("cleaned") and s["status"] in ("done", "blocked", "partial"),
            "Expected an active verified Git candidate")
    candidates = [t for t in s["tasks"] if t.get("verified") == args.revision and t["status"] == "done"]
    require(len(candidates) == 1, "Revision is not the verified candidate")
    require(not s.get("ci_pending") or s["ci"]["revision"] == args.revision,
            "Resolve checks for the previous candidate before switching revisions")
    output = candidates[0]["output"]
    review_output(s, output)
    require(0 <= args.wait <= 3600, "Invalid CI wait")
    end = time.monotonic() + args.wait
    while True:
        source, _ = projects.scope(s, candidates[0])
        result = xai_ci.inspect(source, args.revision, min(30, max(1, int(end-time.monotonic()))) if args.wait else 30)
        if result["status"] != "pending" or time.monotonic() >= end:
            break
        time.sleep(min(5, max(0, end-time.monotonic())))
    with edit(args.id) as state:
        require(not state.get("cancel"), "Run cancelled")
        review_output(state, output)
        state["ci"] = result
        if result["status"] in ("passed", "failed"):
            state.pop("ci_pending", None)
        if result["status"] in ("pending", "unknown"):
            state.update(status="blocked", ci_pending=True, verdict="incomplete",
                         reason=T("远端检查尚未确认，重新查询", "Remote checks unconfirmed. Recheck with")
                         + f" cross-ai team ci {args.id} --revision {args.revision}")
        elif result["status"] == "passed":
            finalize(state)
        event(state, "ci", status=result["status"], revision=args.revision)
        if result["status"] == "failed":
            writers = [t for t in state["tasks"] if t["kind"] == "write" and t["status"] == "done"
                       and projects.alias(t) == projects.alias(candidates[0])]
            if state["mode"] == "race":
                writers = [t for t in writers if t["id"] == candidates[0]["needs"][0]]
            if args.task:
                writers = [t for t in writers if t["id"] == args.task]
                require(writers, "Unknown writer for this candidate")
            info = "CI " + args.revision + "\n" + result["output"][:3500]
            if len(writers) == 1:
                writer = writers[0]
                send(state, "lead", writer["id"], info, "ci")
                reset(state, writer["id"], "CI evidence only:\n" + info)
                state["ci"] = result
                state["reason"] = "CI failed. Review the evidence before resuming with --write and --check"
            else:
                state.update(status="blocked", ci_pending=True, reason="CI failed. Use --task to route it to the correct owner")
            state["verdict"] = "needs-attention"
        return state
