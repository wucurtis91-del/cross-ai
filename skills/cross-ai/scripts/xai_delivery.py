"""Per-worktree writer exclusion and delivery receipts for cross-ai ask/review."""
import contextlib
import os
from pathlib import Path
import re
import uuid

import xai_common as xc


def workspace_root(cwd):
    """Each linked checkout has its own .git file. Never lock by shared git-dir."""
    root = Path(cwd).resolve()
    for parent in (root, *root.parents):
        if (parent / ".git").exists():
            return parent, True
    return root, False


def _overlaps(root, git, other, other_git):
    if root == other:
        return True
    with contextlib.suppress(OSError):
        if root.samefile(other):
            return True
    if git and other_git:
        return False
    return root in other.parents or other in root.parents


@contextlib.contextmanager
def workspace_lock(cwd):
    """Claim even when a second process starts in a different subdirectory.

    Only the short registration operation is serialized. A crashed process
    leaves a record that the next registrant can reclaim after checking its PID.
    """
    root, git = workspace_root(cwd)
    directory = xc.data_dir() / "locks"
    claim = directory / (uuid.uuid4().hex + ".writer")
    acquired = False
    with xc.locked(directory / "writers.lock", wait=2) as registry:
        if registry:
            for record in directory.glob("*.writer"):
                item = xc.read_json(record)
                if not isinstance(item, dict) or not xc.pid_alive(item.get("pid")):
                    record.unlink(missing_ok=True)
                    continue
                other = Path(item["cwd"])
                if other.exists() and _overlaps(root, git, other, item.get("git")):
                    break
            else:
                xc.write_json(claim, {"pid": os.getpid(), "cwd": str(root), "git": git})
                acquired = True
    try:
        yield acquired
    finally:
        if acquired:
            claim.unlink(missing_ok=True)


def outcome(targets, results, review=False, status=None):
    """Transport, delivery and acceptance are separate signals."""
    delivered = {r["target"] for r in results if r["ok"]}
    missing = [t for t in targets if t not in delivered]
    state = status or ("failed" if not delivered else "partial" if missing else "done")
    verdict = "incomplete" if state != "done" else "unverified"
    if review and state == "done":
        reports = [r.get("review") for r in results]
        if any(r and (r["findings"] or r["verdict"] == "needs-attention") for r in reports):
            verdict = "needs-attention"
        elif reports and all(r and r["verdict"] == "approve" and not r["missing_context"] for r in reports):
            verdict = "approve"
    return {"status": state, "delivered": len(delivered), "expected": len(targets),
            "missing": missing, "verdict": verdict}


def progress_path(jobs):
    jid = os.environ.get(xc.JOB_ENV, "")
    if re.fullmatch(r"\d{4}-\d{6}-[0-9a-f]+", jid):
        return jobs / f"{jid}.progress"
    return None


def begin_retry(jobs, args):
    """Persist intent before invoking a peer. A crash must never re-enable the original replay."""
    spec = getattr(args, "_retry_job", None)
    if not spec:
        return
    cached = spec["replay"]["cached"]
    active = {k: v for k, v in spec.items() if k not in ("pgid", "finished", "exit", "saved_output")}
    active.update(status="running", retrying=True, pid=os.getpid(),
                  progress=[r for r in spec.get("progress", []) if r["ok"]],
                  outcome=outcome(spec["targets"], cached, status="running"))
    try:
        xc.write_json(jobs / (spec["id"] + ".json"), active)
    except OSError:
        xc.die(xc.T("无法保存补跑状态，未发起调用。", "Cannot save retry state. No calls made."))


def record(jobs, targets, results, review=False, final=False, args=None):
    retry = getattr(args, "_retry_job", None)
    if retry and not final:
        results = retry["replay"]["cached"] + results
    summary = outcome(targets, results, review, status=None if final else "running")
    progress = jobs / (retry["id"] + ".progress") if retry else progress_path(jobs)
    if progress is not None:
        payload = {"outcome": summary,
                   "progress": [{"target": r["target"], "ok": r["ok"], "seconds": r["seconds"]} for r in results]}
        if summary["status"] == "partial" and getattr(args, "_signature", None):
            payload["replay"] = {"signature": args._signature, "missing": summary["missing"],
                                 "cached": [r for r in results if r["ok"]]}
        if retry and final:
            args._receipt = payload
        try:
            # Keep the last replies available until the worker commits the final job record.
            xc.write_json(progress, dict(payload, early=results))
        except OSError:
            xc.note(xc.T("无法写入任务进度，请保留本次输出。", "Could not save job progress. Keep this output."))
    return summary


def save_retry(jobs, spec, stdout, stderr):
    """A missing output sidecar must not make a completed call eligible for replay."""
    jid = spec["id"]
    spec.pop("saved_output", None)
    try:
        atomic_text(jobs / f"{jid}.out", stdout)
        atomic_text(jobs / f"{jid}.err", stderr)
    except OSError:
        spec["saved_output"] = {"stdout": stdout, "stderr": stderr}
        xc.note(xc.T("独立输出文件写入失败，结果改存到任务记录。", "Saving results inside the job record."))
    xc.write_json(jobs / f"{jid}.json", spec)
    with contextlib.suppress(OSError):
        (jobs / f"{jid}.progress").unlink(missing_ok=True)


def job_output(jobs, spec, key):
    if spec.get("saved_output"):
        return spec["saved_output"].get(key, "")
    ext = "out" if key == "stdout" else "err"
    try:
        return (jobs / f"{spec['id']}.{ext}").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def job_info(jobs, spec, status, with_output=False):
    """Expose neither raw arguments nor stdin nor the host's environment."""
    jid = spec["id"]
    receipt = xc.read_json(jobs / f"{jid}.progress") if status in ("running", "interrupted", "cancelled") else {}
    details = {k: spec.get(k) for k in ("id", "kind", "targets", "created", "finished", "exit")}
    details["status"] = status
    details["progress"] = receipt.get("progress", spec.get("progress", []))
    summary = receipt.get("outcome") or spec.get("outcome")
    if not summary:  # legacy jobs did not persist delivery counts
        summary = {"status": status, "expected": len(spec["targets"]), "delivered": None,
                   "missing": None, "verdict": "unverified"}
    if summary["status"] != status:
        summary = dict(summary, status=status, verdict="incomplete")
    details["outcome"] = summary
    if with_output:
        for key in ("stdout", "stderr"):
            details[key] = "" if spec.get("retrying") else job_output(jobs, spec, key)
        early = receipt.get("early") or spec.get("early")
        if spec.get("retrying") and not early:
            early = spec["replay"]["cached"]
        if early:
            details["early"] = early
    return details


def replay_cache(args, targets, cwd, prompt, allow, *, unsafe=False, patch=""):
    """Bind retained answers to the same prompt, attachments and Git revision.

    Hash the generated prompt and material, never save another copy of them.
    Calls with side effects or missing file contents cannot be replayed.
    """
    retry = getattr(args, "_retry", None)
    if not retry and (not os.environ.get(xc.JOB_ENV) or len(targets) < 2):
        return {}
    safe = not unsafe and not allow and not any(getattr(args, k, None) for k in ("write", "resume", "out"))
    if safe:
        import hashlib
        import json
        import subprocess
        commit = ""
        if workspace_root(cwd)[1]:
            try:
                p = subprocess.run(["git", "rev-parse", "--verify", "--quiet", "HEAD"], cwd=cwd,
                                   text=True, capture_output=True, timeout=10)
                safe = p.returncode in (0, 1)  # 1 for a newly initialized repository
                commit = p.stdout.strip()
            except (OSError, subprocess.TimeoutExpired):
                safe = False
        if safe:
            models = [args.model or xc.default_model(t) for t in targets]
            data = (targets, cwd, commit, prompt, patch, models, args.effort)
            signature = hashlib.sha256(json.dumps(data).encode()).hexdigest()
            args._signature = signature
    if not retry:
        return {}
    if not safe or retry.get("signature") != signature:
        xc.die(xc.T("输入、补丁、版本或权限已经改变，不能合并旧结果。请重新发起任务。",
                    "Inputs, patch, revision or permissions changed. Start a new job."))
    cached = {r["target"]: r for r in retry["cached"] if r["ok"]}
    if (not cached or not set(cached) < set(targets)
            or [t for t in targets if t not in cached] != retry["missing"]):
        xc.die(xc.T("无法核对旧结果。请重新发起任务。", "Cannot verify saved results. Start a new job."))
    return cached


def atomic_text(path, text):
    tmp = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)
