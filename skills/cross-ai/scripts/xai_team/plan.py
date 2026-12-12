"""Offline plans. Uploaded plans contain data only, never shell commands or permissions."""
import fnmatch
import re
from pathlib import Path
from uuid import uuid4

import xai_common as xc
from xai_common import T

VENDORS = ("claude", "codex", "agy")
MODES = ("auto", "split", "council", "build", "race", "review")
LOCAL = {"integrate", "verify", "gate", "select"}
ID = re.compile(r"[a-z][a-z0-9_-]{0,39}\Z")


class TeamError(ValueError):
    pass


def require(ok, message):
    if not ok:
        raise TeamError(message)


def clean(text, limit=12000):
    require(isinstance(text, str) and len(text) <= limit and "\0" not in text, "Invalid or oversized text")
    return xc.scrub(xc.fix_surrogates(text.strip()))[0]


def job(key, owner, kind, title, prompt="", needs=(), **extras):
    return dict(id=key, title=title, owner=owner, kind=kind, prompt=prompt,
                needs=list(needs), paths=[], status="pending", detail="", artifact="",
                attempts=[], **extras)


def custom(tasks, coordinator, repos=("main",)):
    require(isinstance(tasks, list) and 1 <= len(tasks) <= 40, "Expected 1–40 tasks")
    result = []
    ids = set()
    for item in tasks:
        require(isinstance(item, dict) and not set(item).difference(
            {"id", "title", "owner", "prompt", "needs", "kind", "paths", "model", "effort", "accept", "repo"}),
            "Unknown task field. Never put commands in a plan")
        key = item.get("id", "")
        require(isinstance(key, str) and ID.fullmatch(key) and key != "lead" and key not in ids,
                "Invalid, reserved or duplicate task id")
        ids.add(key)
        owner, kind = item.get("owner"), item.get("kind", "ask")
        require(kind in ("ask", "write", "review", "gate"), "Unknown task kind")
        if kind == "gate":
            owner = "local"
        else:
            require(owner in VENDORS and owner != coordinator, "Invalid owner or self call")
        needs = item.get("needs", [])
        require(isinstance(needs, list) and all(isinstance(n, str) for n in needs) and
                len(set(needs)) == len(needs), "Invalid dependencies")
        task = job(key, owner, kind, clean(item.get("title", key), 150), clean(item.get("prompt", "")), needs)
        repo = item.get("repo", "main")
        require(isinstance(repo, str) and repo in repos, "Bind each repository with --repo NAME=PATH")
        if repo != "main":
            task["repo"] = repo
        for field in ("model", "effort", "accept"):
            if field in item:
                task[field] = clean(item[field], 1000 if field == "accept" else 120)
                if field != "accept":
                    require(re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_:./+-]*", task[field]), "Invalid model or effort")
        paths = item.get("paths", [])
        require(isinstance(paths, list) and len(paths) <= 100, "Invalid paths")
        for p in paths:
            require(isinstance(p, str) and p and len(p) < 512 and not Path(p).is_absolute()
                    and not {"..", ".git"}.intersection(Path(p).parts) and "\\" not in p
                    and "\0" not in p and ":" not in p, "Use relative paths inside the task workspace")
        task["paths"] = paths
        result.append(task)
    by_project = {}
    for t in result:
        if t["kind"] != "write":
            continue
        scopes = by_project.setdefault(t.get("repo", "main"), {})
        for pattern in t["paths"]:
            normalized = pattern.casefold().replace("//", "/")
            if normalized.endswith("/"):
                normalized += "**"
            for previous, owner in scopes.items():
                if owner != t["id"]:
                    require(not (fnmatch.fnmatchcase(previous, normalized) or fnmatch.fnmatchcase(normalized, previous)
                                 or previous == normalized), f"Overlapping file reservations: {previous}, {pattern}")
            scopes[normalized] = t["id"]
    remaining = {r["id"]: set(r["needs"]) for r in result}
    seen = set()
    while remaining:
        ready = {k for k, deps in remaining.items() if deps <= seen}
        require(ready, "Unknown dependency or cycle")
        for key in ready:
            remaining.pop(key)
        seen.update(ready)
    return result


def template(mode, goal, owners):
    if mode == "council":
        require(len(owners) >= 2 and len(owners) == len(set(owners)), "Council needs different peers")
        proposals = [job("p%d" % i, o, "ask", T("独立提案", "Proposal"),
                         T("给出独立方案、证据与不确定点。", "Propose a solution, evidence and uncertainties."))
                     for i, o in enumerate(owners, 1)]
        keys = [t["id"] for t in proposals]
        votes = [job("ballot%d" % i, o, "critique", T("匿名互评", "Blind ranking"),
                     T("针对匿名提案逐条质疑。按证据排名，指出可验证的分歧和反例。",
                       "Challenge each anonymous proposal. Rank by evidence and point out testable disagreements."),
                     keys) for i, o in enumerate(owners, 1)]
        return proposals + votes + [job("verdict", owners[0], "judge", T("汇总分歧", "Synthesis"),
            T("基于证据裁定分歧，保留有依据的少数意见，列出仍需验证的事实。",
              "Resolve disagreements by evidence. Keep justified minority views and state open questions."),
            keys + [t["id"] for t in votes])]
    if mode == "race":
        require(len(owners) >= 2, "Race needs two or more candidates")
    if mode == "review":
        return [job("review%d" % i, o, "review", T("独立审查", "Review"), goal)
                for i, o in enumerate(owners, 1)]
    roles = [T("实现与接口", "Implementation and interfaces"), T("测试与风险", "Testing and risks"),
             T("文档与示例", "Documentation and examples")]
    # A simple, transparent split. For nuanced ownership use an explicit graph.
    parts = [p.strip() for p in re.split(r"[\n；;]|(?:以及|并且|和| and )", goal) if p.strip()]
    out = []
    for i, owner in enumerate(owners):
        role = roles[i % len(roles)]
        if mode == "race":
            role = T("独立方案", "Independent candidate") + " %d" % (i + 1)
            prompt = goal
        elif len(owners) == 1:
            role, prompt = goal[:60], goal
        elif len(parts) >= len(owners):
            prompt = "\n".join(parts[i::len(owners)])
            role = prompt[:60]
        else:
            prompt = T("只负责以下部分", "Only handle this part") + " — " + role
        out.append(job("task%d" % (i + 1), owner, "write" if mode in ("race", "build") else "ask", role, prompt))
    return out


def assemble(tasks, mode, reviewer, repos=("main",)):
    from . import projects
    writers = [t["id"] for t in tasks if t["kind"] == "write"]
    if len(repos) > 1:
        require({projects.alias(t) for t in tasks if t["kind"] == "write"} == set(repos),
                "Give every bound repository a writer")
    if not writers:
        require(not reviewer, "--reviewer requires a write task")
        return
    extra = []
    if mode == "race":
        for key in writers:
            extra.append(job("verify-" + key, "local", "verify", T("验证", "Verify") + " " + key, needs=[key]))
        extra.append(job("select", "local", "select", T("选择方案", "Choose candidate"),
                         needs=[t["id"] for t in extra]))
        versions = {"main": "select"}
    else:
        bundles = {key: "bundle" + projects.suffix(key) for key in repos}
        versions = {key: "verify" + projects.suffix(key) for key in repos}
        for key in repos:
            ids = [t["id"] for t in tasks if t["kind"] == "write" and projects.alias(t) == key]
            extra.append(job(bundles[key], "local", "integrate", T("合并候选", "Integrate"), needs=ids, repo=key))
        for key in repos:
            # Cross-project checks wait for every bundle. Any repair invalidates every joint check.
            deps = [bundles[key]] + [v for k, v in bundles.items() if k != key]
            extra.append(job(versions[key], "local", "verify", T("验收测试", "Verify"), needs=deps, repo=key))
    for review in (t for t in tasks if t["kind"] == "review"):
        review["needs"].extend(versions.values())
        review["candidate"] = versions[projects.alias(review)]
    if reviewer:
        for key in repos:
            extra.append(job("inspect" + projects.suffix(key), reviewer, "review", T("复核候选", "Review candidate"),
                             needs=versions.values(), candidate=versions[key], repo=key))
    require(not set(t["id"] for t in tasks).intersection(t["id"] for t in extra), "Reserved task id")
    tasks.extend(extra)
    # A writer cannot depend on a final review of its own output.
    pending = {t["id"]: t["needs"] for t in tasks}
    while pending:
        done = [key for key, deps in pending.items() if not set(deps).intersection(pending)]
        require(done, "A writer cannot depend on the final review")
        for key in done:
            pending.pop(key)


def plan(args):
    from . import projects, routing
    directory, coordinator, owners, policy, reviewer = routing.settings(args)
    cwd = Path(directory)
    repos = projects.bindings(args, cwd)
    require(not reviewer or reviewer in VENDORS and reviewer != coordinator, "Invalid reviewer")
    mode = args.mode
    if args.file:
        import json
        require(not args.goal and not args.to and mode == "auto", "Use --file alone for custom plans")
        data = json.loads(Path(args.file).read_text(encoding="utf-8"))
        require(isinstance(data, dict) and set(data) <= {"goal", "tasks"}, "Expected goal and tasks")
        goal, mode = clean(data.get("goal")), "custom"
        tasks = custom(data.get("tasks"), coordinator, repos)
    else:
        goal = clean(args.goal or "")
        require(1 <= len(owners) <= 6 and all(v in VENDORS and v != coordinator for v in owners),
                "Choose 1–6 peer roles, without self calls")
        tasks = template(mode, goal, owners)
    require(goal, "Give the team a goal")
    assemble(tasks, mode, reviewer, repos)
    writers = routing.parallel_writers(tasks)
    require(policy != "orca" or writers or args.backend is None, "Orca needs a write task")
    selected = routing.backend(policy, writers, args.parallel)
    owners = [t for t in tasks if t["kind"] not in LOCAL]
    est = sum(xc.estimate_cost(t["owner"], len(goal) + len(t["prompt"])) for t in owners)
    calls = args.max_calls if args.max_calls is not None else len(owners)
    require(0 <= calls <= 100 and 1 <= args.parallel <= 6 and 1 <= args.timeout <= 7200 and
            1 <= args.seconds <= 86400 and 0 <= args.retries <= 3 and 0 <= args.fix_rounds <= 3
            and 0 <= args.max_tokens <= 100000000 and 0 <= args.min_quota <= 100, "Invalid budget")
    return dict(version=1, id="t-" + uuid4().hex[:14], title=goal[:72], goal=goal, mode=mode,
                coordinator=coordinator, cwd=str(cwd), project=clean(cwd.name), tasks=tasks, status="planned",
                backend=selected, backend_policy=policy, repos=repos,
                max_calls=calls, calls=0, max_tokens=args.max_tokens, estimate=est, min_quota=args.min_quota,
                used_tokens=0, parallel=args.parallel, seconds=args.seconds, timeout=args.timeout, retries=args.retries,
                fix_rounds=args.fix_rounds, fixes=0, elapsed=0, messages=[], history=[], reason="", base=None)
