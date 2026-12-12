"""Offline project preferences and routing. A recommendation never authorizes a call."""
import hashlib
import os
from pathlib import Path
import re

import xai_common as xc
from .plan import clean, require, VENDORS

BACKENDS = ("auto", "relay", "orca")


def project(args):
    cwd = Path(args.cwd or ".").expanduser().resolve()
    require(cwd.is_dir(), "Project folder does not exist")
    return cwd


def profile(args):
    cwd = project(args)
    digest = hashlib.sha256(os.fsencode(str(cwd))).hexdigest()
    path = xc.data_dir() / "profiles" / (digest + ".json")
    if args.action == "profile":
        changing = args.host or args.backend or args.to or args.reviewer
        require(not changing or args.save, "Use --save to replace the project profile")
        if args.clear:
            path.unlink(missing_ok=True)
        if args.save:
            require(changing, "Supply --from, --to, --reviewer or --backend")
            roster = [v.strip() for v in args.to.split(",")] if args.to else list(VENDORS)
            require(all(v in VENDORS for v in roster) and len(set(roster)) == len(roster),
                    "Choose distinct project members")
            xc.write_json(path, dict(cwd=str(cwd), fallback=args.host, roster=roster, reviewer=args.reviewer,
                                     backend=args.backend or "auto"))
    if not path.exists():
        return dict(cwd=str(cwd), fallback=None, roster=list(VENDORS), backend="auto")
    p = xc.read_json(path)
    require(isinstance(p, dict) and p.get("cwd") == str(cwd) and p.get("backend") in BACKENDS
            and (p.get("fallback") is None or p.get("fallback") in VENDORS)
            and (p.get("reviewer") is None or p.get("reviewer") in VENDORS)
            and isinstance(p.get("roster"), list) and all(v in VENDORS for v in p["roster"]),
            "Invalid project profile. Inspect it or use team profile --clear")
    return p


def settings(args, *, inferred_build=False):
    p = profile(args)
    lead = args.host or xc.detect_host() or p["fallback"]
    require(lead in VENDORS, "Choose the coordinator with --from claude|codex|agy")
    peers = ([s.strip() for s in args.to.split(",")] if args.to else [v for v in p["roster"] if v != lead])
    reviewer = getattr(args, "reviewer", None)
    if (args.mode == "build" or inferred_build) and not (args.to or reviewer) and p.get("reviewer") not in (None, lead):
        reviewer = p["reviewer"]
        peers = [v for v in peers if v != reviewer]
    return p["cwd"], lead, peers, args.backend or p["backend"], reviewer


def parallel_writers(tasks):
    """A chain of writes in one repo does not need a parallel backend."""
    writers = [t for t in tasks if t["kind"] == "write"]
    if len({t.get("repo", "main") for t in writers}) > 1:
        return writers
    graph = {t["id"]: set(t["needs"]) for t in tasks}
    for key in graph:
        for deps in graph.values():
            if key in deps:
                deps.update(graph[key])
    for a in writers:
        for b in writers:
            if a != b and a["id"] not in graph[b["id"]] and b["id"] not in graph[a["id"]]:
                return writers
    return writers[:1]


def backend(policy, writers, parallel):
    if not writers:
        return "relay"
    if policy != "auto":
        return policy
    return "orca" if len(writers) > 1 and parallel > 1 else "relay"


def route(args):
    goal = clean(args.goal or "").lower()
    multi = re.search(r"并行|分工|分别|多仓|跨仓|两家|三家|多智能体|多\s*agent|parallel|multi[- ]repo|split work", goal)
    build = re.search(r"实现|开发|改造|修复|改动|编写|重构|\b(build|implement|develop|refactor|fix)\b", goal)
    alone = re.search(r"不(要|用|必|许|需要)(再)?(找|调|叫|多|分工|并行|协作)|只[由让]你|单独完成|你自己做|\bsolo\b|"
                      r"\b(do not|don't|never) (delegate|parallelize|call|ask)\b", goal)
    review = re.search(r"审查|复核|审阅|评审|\breview\b", goal)
    inferred = args.mode == "auto" and multi and build and not (review or alone)
    cwd, lead, peers, policy, reviewer = settings(args, inferred_build=inferred)
    require(goal and all(v in VENDORS and v != lead for v in peers), "Invalid goal or peer")
    if alone:
        strategy = "solo"
    elif args.mode in ("build", "race"):
        strategy = "team" if backend(policy, peers, 2) == "relay" else "orca"
    elif args.mode == "review":
        strategy = "review"
    elif args.mode in ("split", "council"):
        strategy = "team"
    elif review:
        strategy = "review"
    elif multi:
        strategy = "orca" if build and backend(policy, peers, 2) == "orca" else "team"
    elif args.to or re.search(r"另一家|第二意见|问问|second opinion|ask (claude|codex|agy)", goal):
        strategy = "ask"
    else:
        strategy = "solo"
    return dict(coordinator=lead, cwd=cwd, peers=peers, reviewer=reviewer, strategy=strategy, policy=policy, calls=0)
