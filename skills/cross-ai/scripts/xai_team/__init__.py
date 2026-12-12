"""Opt-in team command. Other cross-ai commands do not import the scheduler."""
import argparse
import json
import os
import sys

import xai_common as xc
from xai_common import T
from . import routing, store
from .plan import MODES, VENDORS, TeamError, plan, require


def parser():
    ap = argparse.ArgumentParser(prog="cross-ai team", allow_abbrev=False,
        description=T("分工、并行开发、交接和圆桌评审。plan 和 create 不调用模型。",
                      "Split work, coordinate handoffs and review. Planning and creation are offline."))
    sub = ap.add_subparsers(dest="action", required=True)

    def command(name, help_text, run=True):
        p = sub.add_parser(name, help=help_text, allow_abbrev=False)
        if run:
            p.add_argument("id")
        p.add_argument("--json", action="store_true")
        return p
    for name, help_text in (("plan", T("预览分工", "Preview")), ("create", T("创建任务单", "Save a plan")),
                            ("route", T("离线建议协作方式", "Recommend a strategy offline")),
                            ("profile", T("本地项目分工", "Local project defaults"))):
        p = command(name, help_text, False)
        p.add_argument("--from", dest="host", choices=VENDORS)
        p.add_argument("--to", help="claude,codex,agy")
        p.add_argument("--cwd")
        p.add_argument("--backend", choices=routing.BACKENDS)
        if name == "profile":
            p.add_argument("--reviewer", choices=VENDORS)
            group = p.add_mutually_exclusive_group()
            group.add_argument("--save", action="store_true")
            group.add_argument("--clear", action="store_true")
            continue
        p.add_argument("goal", nargs="?")
        p.add_argument("--mode", choices=MODES, default="auto")
        if name == "route":
            continue
        p.add_argument("--file", help="JSON task graph")
        p.add_argument("--repo", action="append", default=[], metavar="NAME=PATH", help="Bind a second repository")
        p.add_argument("--reviewer", choices=VENDORS)
        p.add_argument("--max-calls", type=int)
        p.add_argument("--max-tokens", type=int, default=0)
        p.add_argument("--min-quota", type=int, default=0)
        p.add_argument("--timeout", type=int, default=900)
        p.add_argument("--seconds", type=int, default=3600)
        p.add_argument("--parallel", type=int, default=2)
        p.add_argument("--retries", type=int, default=0)
        p.add_argument("--fix-rounds", type=int, default=0)
    command("doctor", T("只读检查本机 Orca 与项目", "Check local Orca and project"), False).add_argument("--cwd")
    command("list", T("团队列表", "List teams"), False).add_argument("--cwd")
    command("handoff", T("接手摘要", "Handoff"))
    p = command("status", T("查看状态", "Status"))
    p.add_argument("--brief", action="store_true")
    p.add_argument("--wait", type=int, default=0)
    p = command("assign", T("更换负责人", "Reassign an unstarted task"))
    p.add_argument("task")
    p.add_argument("--to", choices=VENDORS, required=True)
    p = command("ci", T("核对当前候选的 GitHub 检查", "Check a verified candidate on GitHub"))
    p.add_argument("--revision", required=True)
    p.add_argument("--task", help="Route a confirmed failure to the owning writer")
    p.add_argument("--wait", type=int, default=0)
    p = command("takeover", T("切换协调者", "Transfer coordination"))
    p.add_argument("--from", dest="host", choices=VENDORS)
    p.add_argument("--swap", action="store_true", help="Move unfinished assignments to the outgoing lead")
    command("pause", T("完成当前工作后暂停派单", "Drain active tasks before handoff"))
    for name in ("send", "ask", "reply", "ack", "inbox"):
        p = command(name, T("团队消息", "Team messages"))
        if name in ("send", "ask", "inbox"):
            p.add_argument("--to")
        if name in ("send", "ask"):
            p.add_argument("--sender")
        if name in ("reply", "ack"):
            p.add_argument("mid")
        if name in ("send", "ask", "reply"):
            p.add_argument("body")
        if name == "inbox":
            p.add_argument("--all", action="store_true")
    for name in ("run", "resume"):
        p = command(name, T("执行或继续", "Run or resume"))
        p.add_argument("--write", action="store_true")
        p.add_argument("--check", action="append", default=[], help="Trusted verification command, no shell")
        p.add_argument("--check-in", action="append", default=[], metavar="NAME=COMMAND")
        p.add_argument("--background", action="store_true")
        p.add_argument("--retry", metavar="TASK")
        p.add_argument("--to", choices=VENDORS)
        p.add_argument("--add-calls", type=int, default=0)
        p.add_argument("--add-seconds", type=int, default=0)
        p.add_argument("--max-tokens", type=int)
    command("cancel", T("停止任务", "Cancel"))
    command("cleanup", T("清理干净的工作树", "Remove clean worktrees"))
    p = command("select", T("选择候选方案", "Select the verified candidate"))
    p.add_argument("task")
    p.add_argument("--reason", required=True)
    p = command("resolve", T("记录决策", "Resolve a gate"))
    p.add_argument("task")
    p.add_argument("reason")
    return ap


def dispatch(args):
    op = args.action
    require(not xc.in_orca_assignment(), "Use Orca to report this assignment. Nested calls are disabled")
    if op == "takeover":
        args.host = args.host or xc.detect_host()
        require(args.host in VENDORS, "Choose the incoming coordinator with --from")
    if os.environ.get(xc.DEPTH_ENV, "0") not in ("0", ""):
        require(op in ("inbox", "send", "ask", "reply", "ack"), "Worker cannot coordinate or start calls")
    if op == "route":
        return routing.route(args)
    if op == "profile":
        return routing.profile(args)
    if op == "doctor":
        from . import orca
        return orca.doctor(routing.project(args))
    if op in ("create", "plan"):
        data = plan(args)
        if op == "plan":
            data.update(preview=True, id=None)
            return data
        return store.create(data)
    if op == "list":
        return {"runs": store.runs(args.cwd)}
    if op == "status":
        s = store.observe(args.id, args.wait)
        return store.brief(s) if args.brief else s
    if op == "assign":
        with store.edit(args.id) as s:
            t = store.task(s, args.task)
            require(s["status"] not in ("running", "done", "cancelled") and t["owner"] != "local"
                    and args.to != s["coordinator"] and t["status"] in ("pending", "ready", "blocked")
                    and t.get("orca", {}).get("phase") not in ("active", "launching"),
                    "Choose an unstarted task and a different peer")
            store.reassign(t, args.to)
            store.event(s, "assign", task=t["id"], owner=args.to)
            return store.brief(s)
    if op == "handoff":
        return store.handoff(store.observe(args.id))
    if op == "inbox":
        return store.mailbox(store.read(args.id), args)
    if op in ("send", "ask", "reply", "ack"):
        with store.edit(args.id) as state:
            return store.mailbox(state, args)
    from . import engine
    return engine.command(args)


def render(data):
    if "runs" in data:
        return "\n".join(f"{s['id']}  {s['status']}  {s.get('verdict', 'incomplete')}  "
                         f"{s['completed']}/{s['total']}  {s['title']}"
                         for s in data["runs"]) or T("没有团队任务", "No team runs")
    if "messages" in data and "tasks" not in data:
        return "\n".join(f"{m['id']}  {m['sender']} → {m['to']}  {m['body']}"
                         for m in data["messages"]) or T("没有消息", "No messages")
    if "tasks" not in data:
        return json.dumps(data, ensure_ascii=False)
    heading = (T("仅预览，使用 team create 保存任务", "Preview only. Use team create to save")
               if data.get("preview") else f"{data['id']}  {data['status']}")
    summary = (f"{data.get('coordinator', '')} · {data.get('backend', 'relay')} · "
               f"{data['calls']}/{data['max_calls']} " + T("次调用", "calls"))
    if data.get("verdict"):
        completed = sum(t["status"] == "done" for t in data["tasks"])
        summary += f" · {completed}/{len(data['tasks'])} " + T("已完成", "completed") + " · " + data["verdict"]
    ci = data.get("ci_status") or data.get("ci", {}).get("status")
    if ci:
        summary += f" · CI {ci}"
    unread = data.get("unread", sum(not m["read"] and m["to"] == "lead" for m in data.get("messages", [])))
    if unread:
        summary += f" · {unread} " + T("未读", "unread")
    lines = [heading + "  " + data["title"], summary]
    if data.get("backend_reason"):
        lines.append("Orca · " + data["backend_reason"])
    for m in data.get("unresolved", []):
        lines.append(T("待回复", "Reply needed") + f" · {m['sender']} → {m['to']} · {m['id']}")
    if data.get("estimate"):
        lines.append(T("首次执行预估下限（含启动开销）", "Initial estimate incl. startup") +
                     f" ~{data['estimate']:,} tokens")
    for t in data["tasks"]:
        repo = "[" + t["repo"] + "] " if t.get("repo", "main") != "main" else ""
        lines.append(f"  {t['id']:<15} {t['owner']:<7} {t['status']:<10} {repo}{t['title']}  {t['detail']}")
        if t.get("artifact"):
            lines.append("    " + t["artifact"])
    if data.get("orca_run"):
        lines.append("Orca · " + data["orca_run"])
    if data.get("transfers"):
        last = data["transfers"][-1]
        moved = ", ".join(last.get("moved", []))
        lines.append(f"{last.get('previous', '?')} → {last['host']}" + (" · " + moved if moved else ""))
    if data.get("pending_checks"):
        lines.append(T("验收前请核对上次命令", "Confirm prior commands before checking") + " · "
                     + ", ".join(data["pending_checks"]))
        for name, commands in data.get("check_hints", {}).items():
            lines.append("  " + name + " · " + json.dumps(commands, ensure_ascii=False))
    for key, path in data.get("drafts", {}).items():
        lines.append(T("重试前的草稿", "Draft before retry") + f" · {key} · {path}")
    if data.get("reason"):
        lines.append(data["reason"])
    return "\n".join(lines)


def main(argv):
    args = parser().parse_args(argv)
    try:
        data = dispatch(args)
        print(json.dumps(data, ensure_ascii=False, indent=2) if args.json else render(data))
        if args.action == "ci" and data.get("ci", {}).get("status") != "passed":
            return 1
        if args.action in ("run", "resume") and data.get("status") not in ("done", "running"):
            return 1
        return 0
    except (OSError, ValueError, OverflowError) as exc:
        print(xc.scrub(f"[cross-ai team] {exc}")[0], file=sys.stderr)
        return 2
