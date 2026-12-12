"""Local Orca control plane. A run owns one neutral terminal, independent of the lead's client."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys

import xai_common as xc
from .plan import require, TeamError
from . import projects, store

AGENTS = {"claude": "claude", "codex": "codex", "agy": "antigravity"}


class MissingWorkspace(TeamError):
    """The runtime may still be indexing a newly created Git worktree."""


class NotApplied(TeamError):
    """Orca explicitly confirmed that a mutation had no effect."""


def executable():
    override = os.environ.get("CROSS_AI_ORCA")
    if override:
        p = Path(override).expanduser()
        return str(p) if p.is_absolute() and p.is_file() and os.access(p, os.X_OK) else None
    if sys.platform == "darwin":
        for root in (Path.home() / "Applications", Path("/Applications")):
            path = root / "Orca.app/Contents/Resources/bin/orca"
            if path.is_file() and os.access(path, os.X_OK):
                return str(path)
    return xc.find_bin("orca-ide") or xc.find_bin("orca")


def call(*args, body="", timeout=12):
    """No shell, paired environment, automatic retry or prompt text on the command line."""
    exe = executable()
    require(exe, "Orca CLI unavailable")
    env = {k: v for k, v in os.environ.items() if not k.startswith(("ORCA_", "GIT_"))
           or k in ("ORCA_USER_DATA_PATH", "ORCA_SERVE_RUNTIME")}
    label = " ".join(args[:2])
    try:
        p = subprocess.run([exe, *args, "--environment", "local", "--json"], env=env,
                           input=body, capture_output=True, text=True, timeout=max(.1, timeout))
        data = json.loads(p.stdout)
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        raise TeamError("Orca " + label + " unconfirmed") from exc
    if (not isinstance(data, dict) or p.returncode or data.get("ok") is not True
            or not isinstance(data.get("result"), dict)):
        error = data.get("error") if isinstance(data, dict) else None
        code = error.get("code") if isinstance(error, dict) else None
        details = error.get("data") if isinstance(error, dict) else None
        if isinstance(details, dict) and details.get("effectsApplied") is False:
            raise NotApplied("Orca " + label + " not applied")
        if label == "worktree show" and code == "selector_not_found":
            raise MissingWorkspace("Orca has not indexed this Git workspace. Check project registration")
        raise TeamError("Orca " + label + " unconfirmed" + (" · " + xc.scrub(str(code))[0][:80] if code else ""))
    return data["result"]


def worktree(path, repo=None):
    selector = "id:" + repo + "::" + str(path) if repo else "path:" + str(path)
    tree = call("worktree", "show", "--worktree", selector).get("worktree") or {}
    require(isinstance(tree, dict) and isinstance(tree.get("path"), str) and tree["path"]
            and Path(tree["path"]).resolve() == Path(path).resolve(), "Orca workspace mismatch")
    key = tree.get("repoId")
    require(isinstance(key, str) and re.fullmatch(r"[a-zA-Z0-9_-]+", key) and (not repo or key == repo)
            and tree.get("id") == key + "::" + tree["path"], "Orca repository mismatch")
    return key


def doctor(path):
    info = dict(ready=False, cwd=str(path), calls=0)
    try:
        runtime = call("status", timeout=5).get("runtime")
        require(isinstance(runtime, dict) and runtime.get("reachable") is True, "Local Orca runtime unavailable")
        info.update(version=runtime.get("appVersion"), state=runtime.get("state"))
        require(runtime.get("state") == "ready", "Open the local Orca workspace window")
        info.update(ready=True, repo=worktree(path))
    except TeamError as exc:
        info.update(reason=str(exc))
    return info


def preflight(s):
    """Freeze a fallback only before the first launch. Resumption always uses the same provider."""
    if s.get("backend") != "orca" or s.get("orca") or s.get("backend_checked"):
        return
    reason = ""
    if not s["base"]:
        reason = "Orca requires a clean registered Git repository"
    else:
        ids = {}
        for key, path in projects.roots(s).items():
            report = doctor(path)
            if not report["ready"]:
                reason = key + " · " + report["reason"]
                break
            ids[key] = report["repo"]
        if not reason:
            s["orca_repos"] = ids
    if reason:
        require(s["backend_policy"] == "auto", reason)
        s.update(backend="relay", backend_reason=reason)
        store.event(s, "fallback", reason=reason)
    else:
        require(not any(t.get("effort") and not t.get("model") for t in s["tasks"] if t["kind"] == "write"),
                "Orca requires --model with --effort")
    s["backend_checked"] = True


def identifier(value, prefix):
    require(isinstance(value, str) and re.fullmatch(prefix + r"_[a-zA-Z0-9_-]{1,150}", value),
            "Unconfirmed Orca " + prefix + " identifier")
    return value


def controller(run):
    """Only the first eligible writer creates a controller. Never take over an existing user tab."""
    with xc.locked(store.folder(run) / "orca.lock", 35) as held:
        require(held, "Orca controller busy")
        s = store.read(run)
        require(not s.get("cancel"), "Cancelled")
        ctrl = s.get("orca") or {}
        if "terminal" not in ctrl:
            terminal = call("terminal", "create", "--worktree", "path:" + s["cwd"],
                            "--title", "cross-ai " + run).get("terminal")
            require(isinstance(terminal, dict), "Invalid Orca terminal")
            ctrl["terminal"] = identifier(terminal.get("handle"), "term")
            with store.edit(run) as current:
                current["orca"] = ctrl
        if "runId" not in ctrl:
            result = call("orchestration", "run-create", "--from", ctrl["terminal"], "--objective", "cross-ai " + run)
            ctrl["runId"] = identifier(result.get("runId"), "run")
            with store.edit(run) as current:
                current["orca"] = ctrl
                store.event(current, "orca-run", run=ctrl["runId"])
        return ctrl


def pending(t):
    return t.get("orca", {}).get("phase") in ("launching", "active")


def stop(t):
    ref = t["orca"]
    require(ref.get("dispatchId"), "Unconfirmed Orca launch. Inspect the run before cancellation")
    call("orchestration", "worker-stop", "--dispatch", identifier(ref["dispatchId"], "ctx"))
    ref["phase"] = "stopped"


def release(s):
    ctrl = s.get("orca")
    if not ctrl or ctrl.get("closed"):
        return
    require(not any(pending(t) for t in s["tasks"]), "Resolve outstanding Orca work before cleanup")
    seen = set()
    for t in s["tasks"]:
        for attempt in reversed(t["attempts"]):
            ref = attempt.get("orca", {})
            if ref.get("dispatchId") and ref["terminal"] not in seen and ref["phase"] != "stopped":
                result = call("orchestration", "worker-release", "--dispatch", identifier(ref["dispatchId"], "ctx"))
                require(result.get("state") not in ("release_pending", "release_unknown"), "Retry Orca cleanup")
                seen.add(ref["terminal"])
    call("terminal", "close", "--terminal", identifier(ctrl["terminal"], "term"))
    ctrl.update(closed=True)
