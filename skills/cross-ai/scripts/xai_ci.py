"""Read-only GitHub Checks for one exact commit, using the user's gh login."""
import json
import math
import re
import subprocess
import tempfile

import xai_common as xc


def _summarize(pages, revision):
    if isinstance(pages, dict):
        pages = [pages]
    if not isinstance(pages, list) or not pages:
        return "unknown", "No check pages"
    groups = {"failed": [], "unknown": [], "pending": [], "passed": [], "skipped": []}
    seen = set()
    total = None
    for page in pages:
        if not isinstance(page, dict) or not isinstance(page.get("check_runs"), list):
            return "unknown", "Invalid check page"
        count = page.get("total_count")
        if type(count) is not int or (total is not None and count != total):
            return "unknown", "Inconsistent check count"
        total = count
        for row in page["check_runs"]:
            if not isinstance(row, dict) or row.get("head_sha") != revision:
                return "unknown", "Unexpected check revision"
            ident = row.get("id")
            if type(ident) is not int or ident in seen:
                return "unknown", "Missing or duplicate check id"
            seen.add(ident)
            state, result = row.get("status"), row.get("conclusion")
            if state in ("queued", "in_progress", "waiting", "pending", "requested") and result is None:
                group = "pending"
            elif state != "completed":
                group = "unknown"
            elif result in ("failure", "timed_out", "startup_failure", "action_required", "cancelled", "stale"):
                group = "failed"
            elif result == "success":
                group = "passed"
            elif result in ("neutral", "skipped"):
                group = "skipped"
            else:
                group = "unknown"
            # Names are untrusted. Do not copy annotations, logs, URLs or free-form summaries.
            name = " ".join(xc.scrub(str(row.get("name", "")))[0].split())[:160]
            outcome = (result or state) if group != "unknown" else group
            groups[group].append(f"#{ident} {name} [{outcome}]")
    if not seen or len(seen) != total:
        return "unknown", "No checks or incomplete check set"
    status = next((k for k in ("failed", "unknown", "pending", "passed") if groups[k]), "unknown")
    return status, "\n".join(line for group in groups.values() for line in group)


def inspect(cwd: str, revision: str, timeout: int = 30) -> dict:
    """Use gh's current-directory placeholders, never a default branch or GH_REPO."""
    def report(status, output):
        return {"status": status, "revision": revision, "output": xc.scrub(output)[0][:4096]}

    if not isinstance(revision, str) or not re.fullmatch(r"[0-9a-fA-F]{40}(?:[0-9a-fA-F]{24})?", revision):
        return report("unknown", "A full commit ID is required")
    if type(timeout) not in (int, float) or not math.isfinite(timeout) or timeout <= 0:
        return report("unknown", "Invalid timeout")
    revision = revision.lower()
    endpoint = "repos/{owner}/{repo}/commits/" + revision + "/check-runs?filter=latest&per_page=100"
    env = {k: v for k, v in xc.child_env().items() if k != "GH_REPO" and not k.startswith("GIT_")}
    env.update(GH_PROMPT_DISABLED="1", GH_NO_UPDATE_NOTIFIER="1", GIT_TERMINAL_PROMPT="0")
    try:
        with tempfile.TemporaryFile() as data:
            result = subprocess.run(["gh", "api", "--method", "GET", "--paginate", "--slurp", endpoint],
                                    cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=data,
                                    stderr=subprocess.DEVNULL, timeout=timeout)
            if result.returncode:
                return report("unknown", f"gh api failed (exit {result.returncode})")
            if data.tell() > 16 * 1024 * 1024:
                return report("unknown", "Check response too large")
            data.seek(0)
            return report(*_summarize(json.load(data), revision))
    except subprocess.TimeoutExpired:
        return report("unknown", "Reading GitHub Checks timed out")
    except (OSError, ValueError, RecursionError):
        return report("unknown", "GitHub Checks unavailable or malformed")
