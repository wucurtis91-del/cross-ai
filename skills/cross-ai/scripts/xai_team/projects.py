"""Repository bindings come from the operator, never a task file or worker message."""
from pathlib import Path
import re
import shlex

from .plan import ID, require

REF = re.compile(r"\{repo:([^{}]*)\}")


def bindings(args, cwd):
    paths = {"main": str(cwd)}
    for item in args.repo:
        name, sep, directory = item.partition("=")
        require(args.file and sep and directory and ID.fullmatch(name) and name not in paths,
                "Use --file and distinct --repo NAME=PATH bindings. main is the primary root")
        path = Path(directory).expanduser().resolve()
        require(path.is_dir() and str(path) not in paths.values(), "Choose distinct project folders")
        paths[name] = str(path)
    return paths


def roots(s):
    return s.get("repos") or {"main": s["cwd"]}


def alias(t):
    return t.get("repo", "main")


def scope(s, t):
    key = alias(t)
    if key == "main":
        return s["cwd"], s["base"]
    return s["repos"][key], s["bases"][key]


def suffix(key):
    return "" if key == "main" else "-" + key


def checks(s, args):
    commands = {"main": [shlex.split(c) for c in args.check]}
    repos = roots(s)
    for item in args.check_in:
        name, sep, command = item.partition("=")
        require(sep and name in repos and name != "main", "Use --check-in NAME=COMMAND for an additional repository")
        commands.setdefault(name, []).append(shlex.split(command))
    if len(repos) > 1 and s["status"] != "done":
        require(all(commands.get(name) for name in repos), "Supply --check and --check-in for every project")
    for group in commands.values():
        for argv in group:
            require(argv and all("\0" not in v for v in argv), "Invalid verification command")
            for value in argv:
                require(all(k in repos and len(repos) > 1 for k in REF.findall(value)), "Unknown candidate reference")
    return commands


def expand(s, argv):
    """After argv parsing, substitute only isolated candidates. Never interpolate shell strings."""
    if len(roots(s)) == 1:
        return argv
    paths = {alias(t): t["output"]["cwd"] for t in s["tasks"] if t["kind"] == "integrate" and t.get("output")}
    return [REF.sub(lambda m: paths[m[1]], value) for value in argv]
