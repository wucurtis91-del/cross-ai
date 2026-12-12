"""Local team workspaces. A checkout isolates files, not external services.

Never check out, stage, merge or commit in the caller's directory. Each edit
has a detached worktree (an empty output folder for non-Git projects). Only
declared, captured revisions can feed a separate integration candidate.
"""
import contextlib
import fnmatch
import functools
import hashlib
import math
import os
from pathlib import Path, PureWindowsPath
import re
import shutil
import signal
import stat
import subprocess
import tempfile
import time
import unicodedata

import xai_common as xc


class WorkspaceError(Exception):
    """An operation cannot proceed safely. Leave the workspace for inspection."""


def _public(fn):
    @functools.wraps(fn)
    def checked(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except (OSError, subprocess.SubprocessError, UnicodeError) as exc:
            raise WorkspaceError(xc.scrub(str(exc))[0]) from exc
    return checked


def _env():
    # Inherited GIT_DIR or GIT_INDEX_FILE would silently redirect writes.
    env = {k: v for k, v in xc.child_env().items()
           if not k.startswith("GIT_") or k in ("GIT_CONFIG_GLOBAL", "GIT_CONFIG_NOSYSTEM")}
    env.update(GIT_TERMINAL_PROMPT="0", GIT_NO_REPLACE_OBJECTS="1", GIT_NO_LAZY_FETCH="1",
               PYTHONDONTWRITEBYTECODE="1")
    return env


def _git(directory, *args, check=True, index=None, output=subprocess.PIPE):
    env = _env()
    if index:
        env["GIT_INDEX_FILE"] = str(index)
    cmd = ["git", "--no-pager", "--no-optional-locks", "-c", "core.hooksPath=" + os.devnull,
           "-c", "core.fsmonitor=false", "-c", "submodule.recurse=false", "-c", "commit.gpgSign=false",
           "-c", "user.name=cross-ai", "-c", "user.email=cross-ai@localhost", *args]
    p = subprocess.run(cmd, cwd=directory, env=env, stdin=subprocess.DEVNULL,
                       stdout=output, stderr=subprocess.PIPE, timeout=120)
    if check and p.returncode:
        detail = xc.scrub(p.stderr.decode("utf-8", "replace"))[0].strip()
        raise WorkspaceError(f"git {args[0]} ({p.returncode}) {detail[-800:]}")
    return p


def _value(directory, *args, **kwargs):
    return _git(directory, *args, **kwargs).stdout.decode().rstrip("\n")


def _repo(directory):
    root = _git(directory, "rev-parse", "--show-toplevel", check=False)
    if root.returncode:
        for parent in (directory, *directory.parents):
            if os.path.lexists(parent / ".git") or ((parent / "HEAD").is_file() and (parent / "objects").is_dir()):
                raise WorkspaceError(f"Cannot identify Git root at {directory}")
        return False
    if Path(root.stdout.decode().rstrip("\n")).resolve() != directory:
        raise WorkspaceError(f"Use the Git repository root: {directory}")
    return True


def _head(directory):
    return _value(directory, "rev-parse", "--verify", "HEAD^{commit}")


def _clean(directory, ignored=False):
    # Git status omits skip-worktree and assume-unchanged entries. Refuse to
    # retry, verify or remove a workspace Git cannot fully account for.
    flags = _git(directory, "ls-files", "-v", "-z").stdout
    if re.search(rb"(?:^|\0)[Sa-z] ", flags):
        raise WorkspaceError("Cannot inspect skip-worktree or assume-unchanged files")
    opts = ["--ignored=matching"] if ignored else []
    return not _git(directory, "status", "--porcelain=v1", "-z", "--untracked-files=all",
                    "--ignore-submodules=none", *opts).stdout


@_public
def baseline(cwd):
    """Pin Git work to a real, clean HEAD. A plain folder is output-only."""
    root = Path(cwd).resolve(strict=True)
    if not _repo(root):
        return ""
    if not _clean(root):
        raise WorkspaceError("Commit or set aside local changes before starting isolated edits")
    return _head(root)


def _oid(value):
    if not isinstance(value, str) or not re.fullmatch(r"[a-f0-9]{40}(?:[a-f0-9]{24})?", value):
        raise WorkspaceError("Invalid revision")
    return value


def _inside(folder, name):
    path = folder / name
    if path.is_symlink():
        raise WorkspaceError(f"Refusing symlink {path}")
    return path


def _folder(parent, name):
    directory = _inside(parent, name)
    directory.mkdir(exist_ok=True, mode=0o700)
    return directory


def _relative(name):
    if (not isinstance(name, str) or not name or "\\" in name or PureWindowsPath(name).drive
            or any(part.casefold() in ("", ".", "..", ".git") for part in name.split("/"))
            or any(ord(ch) < 32 for ch in name)):
        raise WorkspaceError(f"Unsafe relative path {name!r}")
    return name


def _matches(name, pattern):
    # Whole relative paths. '*' stays within a component, '**' spans zero
    # or more, including a file directly in the matched directory.
    names, parts = name.split("/"), pattern.split("/")

    @functools.lru_cache(None)
    def visit(i, j):
        if j == len(parts):
            return i == len(names)
        if parts[j] == "**":
            return visit(i, j + 1) or (i < len(names) and visit(i + 1, j))
        return i < len(names) and fnmatch.fnmatchcase(names[i], parts[j]) and visit(i + 1, j + 1)

    return visit(0, 0)


def _scope(files, paths):
    if not files:
        raise WorkspaceError("No changed files to deliver")
    if not isinstance(paths, (list, tuple)):
        raise WorkspaceError("Expected a list of relative paths or globs")
    patterns = [_relative(p + "**" if isinstance(p, str) and p.endswith("/") else p) for p in paths]
    for name in files:
        _relative(name)
        if patterns and not any(_matches(name, p) for p in patterns):
            raise WorkspaceError(f"Outside task scope: {name}")


def _plain(directory, *, names_only=False):
    """Hash ordinary output files only, never follow links to unrelated data."""
    digest = hashlib.sha256()
    files = []

    def walk(folder):
        for path in sorted(folder.iterdir()):
            name = _relative(path.relative_to(directory).as_posix())
            st = path.lstat()
            if stat.S_ISDIR(st.st_mode):
                walk(path)
            elif stat.S_ISREG(st.st_mode) and st.st_nlink == 1:
                files.append(name)
                if names_only:
                    continue
                digest.update(name.encode() + b"\0")
                digest.update(f"{st.st_mode}:{st.st_size}:".encode())
                with path.open("rb") as f:
                    for chunk in iter(lambda: f.read(131072), b""):
                        digest.update(chunk)
            else:
                raise WorkspaceError(f"Unsupported output file: {name}")

    walk(directory)
    return digest.hexdigest(), sorted(files)


def _files(directory, *args):
    return {x.decode() for x in _git(directory, *args).stdout.split(b"\0") if x}


def _changed(directory, base):
    diff = ("diff", "--name-only", "--no-renames", "--no-ext-diff", "--no-textconv", "-z")
    names = _files(directory, *diff, base, "--") | _files(directory, "ls-files", "--others", "--exclude-standard", "-z")
    # Don't silently discard a partially staged edit.
    if _files(directory, *diff, "--cached", "HEAD", "--") & _files(directory, *diff, "--"):
        raise WorkspaceError("Resolve partially staged changes before capture")
    for name in names:
        path = directory / _relative(name)
        if os.path.lexists(path) and (not path.is_file() or path.resolve() != path):
            raise WorkspaceError(f"Unsupported change: {name}")
    return sorted(names)


def _digest(path):
    hasher = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(131072), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def _save_patch(directory, base, revision, artifact):
    # Stream binary diffs to a sibling file. No partial patch is ever published.
    with tempfile.TemporaryDirectory(dir=artifact.parent) as tmp:
        staged = Path(tmp) / "delivery.patch"
        with staged.open("wb") as out:
            _git(directory, "diff", "--binary", "--no-color", "--no-ext-diff", "--no-textconv",
                 "--no-renames", "--full-index", "--src-prefix=a/", "--dst-prefix=b/",
                 base, _oid(revision), "--", output=out)
        if not staged.stat().st_size:
            raise WorkspaceError("Empty patch")
        digest = _digest(staged)
        if artifact.exists():
            if not artifact.is_file() or _digest(artifact) != digest:
                raise WorkspaceError("Refusing to replace a modified patch")
        else:
            staged.chmod(0o600)
            staged.rename(artifact)
        return digest


class _Slot:
    """Private metadata stays outside the worker's writable checkout."""
    def __init__(self, cwd, base, run_dir, task):
        if not isinstance(task, str) or not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}", task):
            raise WorkspaceError("Invalid workspace task id")
        self.root = Path(cwd).resolve(strict=True)
        self.base = _oid(base) if base else ""
        self.run = Path(run_dir).resolve()
        if self.run == self.root or (base and self.root in self.run.parents):
            raise WorkspaceError("Store team data outside the source checkout")
        self.run.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.task = task
        self.work = _inside(_folder(self.run, "workspaces"), task)
        self.meta = _inside(_folder(self.run, ".workspaces"), task + ".json")
        self.identity = {"project": str(self.root), "base": self.base, "task": task}

    @contextlib.contextmanager
    def lock(self):
        with xc.locked(self.meta.with_suffix(".lock"), wait=5) as acquired:
            if not acquired:
                raise WorkspaceError(f"Workspace busy: {self.task}")
            yield

    def state(self):
        doc = xc.read_json(self.meta)
        if not isinstance(doc, dict) or any(doc.get(k) != v for k, v in self.identity.items()):
            raise WorkspaceError(f"Unrecognized workspace: {self.task}")
        return doc

    def check(self, doc, clean=False):
        if not self.work.is_dir() or self.work.resolve() != self.work or doc.get("removed"):
            raise WorkspaceError(f"Missing or moved workspace: {self.task}")
        if not self.base:
            return
        def git_path(folder, opt):
            return (folder / _value(folder, "rev-parse", opt)).resolve()
        if (not _repo(self.work) or git_path(self.work, "--git-common-dir") != git_path(self.root, "--git-common-dir")
                or str(git_path(self.work, "--git-dir")) != doc.get("gitdir")
                or _git(self.work, "symbolic-ref", "-q", "HEAD", check=False).returncode != 1
                or _git(self.work, "merge-base", "--is-ancestor", self.base, "HEAD", check=False).returncode):
            raise WorkspaceError(f"Expected the original detached checkout: {self.task}")
        if clean and (_head(self.work) != doc.get("delivery", {}).get("revision", self.base) or not _clean(self.work)):
            raise WorkspaceError(f"Workspace changed since capture: {self.task}")

    def prepare(self):
        if self.meta.exists():
            doc = self.state()
            if not doc.get("removed"):
                self.check(doc)
                return doc
        else:
            doc = self.identity.copy()
        if self.work.exists():
            raise WorkspaceError(f"Refusing to overwrite {self.work}")
        if self.base:
            if not _repo(self.root):
                raise WorkspaceError("Source repository unavailable")
            start = _oid(doc.get("delivery", {}).get("revision", self.base))
            _git(self.root, "worktree", "add", "--detach", str(self.work), start)
            doc["gitdir"] = str((self.work / _value(self.work, "rev-parse", "--git-dir")).resolve())
        else:
            self.work.mkdir(mode=0o700)
        doc.pop("removed", None)
        xc.write_json(self.meta, doc)
        return doc

    def record(self, doc, revision, files):
        artifact = self.work
        if self.base:
            artifact = _inside(_folder(self.run, "artifacts"), f"{self.task}-{revision}.patch")
            doc["patch_sha256"] = _save_patch(self.root, self.base, revision, artifact)
        doc["delivery"] = {"revision": revision, "files": files, "artifact": str(artifact), "cwd": str(self.work)}
        xc.write_json(self.meta, doc)
        return doc["delivery"]


@_public
def prepare(cwd, base, run_dir, task_id):
    slot = _Slot(cwd, base, run_dir, task_id)
    with slot.lock():
        slot.prepare()
        return str(slot.work)


@_public
def same_content(cwd, base, revision, previous):
    """A rewritten Git commit can have exactly the same tree as an older repair."""
    if not isinstance(previous, list):
        raise WorkspaceError("Expected previous revisions")
    revisions = [_oid(value) for value in [revision, *previous]]
    if not base:
        return revision in previous
    trees = _value(cwd, "rev-parse", *[value + "^{tree}" for value in revisions]).splitlines()
    if len(trees) != len(revisions):
        raise WorkspaceError("Cannot compare repair revisions")
    return trees[0] in trees[1:]


_DRAFT_BYTES = 8 * 1024 * 1024
_PRIVATE_PATH = re.compile(
    r"(?i)(?:^|/)(?:\.env(?:\..*)?|\.ssh|\.aws|\.netrc|\.npmrc|\.pypirc|id_(?:rsa|ed25519)|"
    r"credentials?(?:\..*)?|secrets?(?:\..*)?|.*\.(?:key|pem|p12|pfx))(?:$|/)")


def _draft(slot, paths):
    """Preserve interrupted work without moving the checkout or changing its index."""
    if slot.base:
        if _clean(slot.work):
            return ""
        head = _head(slot.work)
        files = _changed(slot.work, head)
    else:
        head = ""
        _, files = _plain(slot.work, names_only=True)
        if not files:
            return ""
    _scope(files, paths)
    if len(files) > 256:
        raise WorkspaceError("Too many files for a retry backup. Save the draft manually")
    deleted, remaining = [], _DRAFT_BYTES
    with tempfile.TemporaryDirectory(dir=slot.run) as temp:
        stage = Path(temp) / "snapshot"
        content = stage / "files"
        content.mkdir(parents=True, mode=0o700)
        for name in files:
            if _PRIVATE_PATH.search(name) or xc.SECRET_RE.search(name):
                raise WorkspaceError("Sensitive filename. Move the file out before retrying")
            source = slot.work / name
            if not os.path.lexists(source):
                deleted.append(name)
                continue
            info = source.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or source.resolve() != source:
                raise WorkspaceError(f"Unsupported draft file: {name}")
            if info.st_size > remaining:
                raise WorkspaceError("Retry backup exceeds 8 MiB. Save the draft manually")
            with source.open("rb") as f:
                if not os.path.samestat(info, os.fstat(f.fileno())):
                    raise WorkspaceError("Draft changed during backup")
                data = f.read(info.st_size + 1)
                if len(data) != info.st_size or info.st_mtime_ns != os.fstat(f.fileno()).st_mtime_ns:
                    raise WorkspaceError("Draft changed during backup")
            remaining -= len(data)
            if b"\0" in data or xc.SECRET_RE.search(data.decode("utf-8", "replace")):
                raise WorkspaceError(f"Binary or sensitive draft. Move it out before retrying: {name}")
            target = content / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            target.chmod(0o700 if info.st_mode & 0o111 else 0o600)
        xc.write_json(stage / "manifest.json", {"head": head, "deleted": deleted})
        digest, _ = _plain(stage)
        saved = _inside(_folder(_folder(slot.run, "drafts"), slot.task), digest)
        if not saved.exists():
            stage.rename(saved)
        elif _plain(saved)[0] != digest:
            raise WorkspaceError("Saved draft was edited. Move it aside before retrying")
        return str(saved)


@_public
def prepare_write(cwd, base, run_dir, task_id, paths=()):
    """Return the assigned directory and a private backup path on resumed edits."""
    slot = _Slot(cwd, base, run_dir, task_id)
    with slot.lock():
        existing = slot.meta.exists()
        slot.prepare()
        return str(slot.work), _draft(slot, paths) if existing else ""


@_public
def capture(cwd, base, run_dir, task_id, paths):
    slot = _Slot(cwd, base, run_dir, task_id)
    with slot.lock():
        doc = slot.state()
        slot.check(doc)
        if base:
            files = _changed(slot.work, base)
            _scope(files, paths)
            _git(slot.work, "add", "-A", "--", ".")
            staged = _files(slot.work, "diff", "--cached", "--name-only", "--no-renames", "-z", base, "--")
            if staged != set(files):
                raise WorkspaceError("Files changed during capture")
            if _git(slot.work, "diff", "--cached", "--quiet", "HEAD", "--", check=False).returncode:
                _git(slot.work, "commit", "-qm", f"cross-ai task {task_id}")
            if not _clean(slot.work):
                raise WorkspaceError("Uncaptured edits remain")
            revision = _head(slot.work)
        else:
            revision, files = _plain(slot.work)
            _scope(files, paths)
        return slot.record(doc, revision, files)


def _validate(slot, item):
    doc = slot.state()
    if not isinstance(item, dict) or item.get("cwd") != str(slot.work) or item != doc.get("delivery"):
        raise WorkspaceError("Stale or invalid input delivery")
    slot.check(doc, clean=True)
    if slot.base:
        patch = _inside(_folder(slot.run, "artifacts"), f"{slot.task}-{_oid(item['revision'])}.patch")
        if str(patch) != item["artifact"] or not patch.is_file() or _digest(patch) != doc.get("patch_sha256"):
            raise WorkspaceError(f"Patch changed since capture: {slot.task}")
    elif _plain(slot.work) != (item["revision"], item["files"]):
        raise WorkspaceError(f"Output changed since capture: {slot.task}")
    return doc.get("patch_sha256")


def check_output(cwd, base, run_dir, task_id, output):
    """Is this still the exact captured revision, file set and artifact?"""
    try:
        slot = _Slot(cwd, base, run_dir, task_id)
        with slot.lock():
            _validate(slot, output)
        return True
    except (WorkspaceError, OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
        return False


def _inputs(dest, deliveries):
    """Validate the source manifest and reject overlaps, including file/folder aliases."""
    if not isinstance(deliveries, (list, tuple)) or not deliveries:
        raise WorkspaceError("No inputs to integrate")
    seen, parents, names, digests = set(), set(), [], []
    for item in deliveries:
        if not isinstance(item, dict) or not isinstance(item.get("cwd"), str):
            raise WorkspaceError("Invalid input workspace")
        source = _Slot(dest.root, dest.base, dest.run, Path(item["cwd"]).name)
        if source.task == dest.task:
            raise WorkspaceError("Candidate cannot be its own input")
        digests.append(_validate(source, item))
        for name in item["files"]:
            key = unicodedata.normalize("NFC", _relative(name)).casefold()
            ancestors = {p.as_posix() for p in Path(key).parents}
            if key in seen or key in parents or seen.intersection(ancestors):
                raise WorkspaceError(f"Overlapping file claims: {name}")
            parents.update(ancestors)
            seen.add(key)
            names.append(name)
    return sorted(names), digests


def _integrate_git(slot, doc, inputs, files, digests):
    # A temporary index computes the entire new tree first. A failed apply
    # leaves the old candidate, every worker and the source checkout untouched.
    with tempfile.TemporaryDirectory(dir=slot.run) as tmp:
        index = Path(tmp) / "index"
        _git(slot.root, "read-tree", slot.base, index=index)
        for i, item in enumerate(inputs):
            # Apply the exact bytes checked, even if the source patch is edited.
            snapshot = Path(tmp) / f"{i}.patch"
            shutil.copyfile(item["artifact"], snapshot, follow_symlinks=False)
            if snapshot.is_symlink() or _digest(snapshot) != digests[i]:
                raise WorkspaceError("Patch changed during integration")
            _git(slot.root, "apply", "--cached", "--binary", "--whitespace=nowarn", str(snapshot), index=index)
        tree = _value(slot.root, "write-tree", index=index)
    slot.check(doc, clean=True)
    if _value(slot.work, "rev-parse", "HEAD^{tree}") != tree:
        revision = _value(slot.root, "commit-tree", tree, "-p", slot.base,
                          "-m", f"cross-ai integration {slot.task}")
        _git(slot.work, "checkout", "--no-overwrite-ignore", "--detach", revision)
    if not _clean(slot.work) or _value(slot.work, "rev-parse", "HEAD^{tree}") != tree:
        raise WorkspaceError("Integrated checkout changed unexpectedly")
    return slot.record(doc, _head(slot.work), files)


def _integrate_plain(slot, doc, inputs, files):
    old = doc.get("delivery")
    current = _plain(slot.work)
    if (old and current != (old["revision"], old["files"])) or (not old and any(slot.work.iterdir())):
        raise WorkspaceError("Candidate contains unrecorded edits")
    with tempfile.TemporaryDirectory(dir=slot.run) as tmp:
        stage = Path(tmp) / "combined"
        stage.mkdir(mode=0o700)
        for item in inputs:
            for name in item["files"]:
                target = stage / name
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(Path(item["cwd"]) / name, target, follow_symlinks=False)
            if _plain(Path(item["cwd"])) != (item["revision"], item["files"]):
                raise WorkspaceError("Output changed during integration")
        revision, merged = _plain(stage)
        if merged != files or _plain(slot.work) != current:
            raise WorkspaceError("Candidate changed during integration")
        if old and old["revision"] == revision:
            return old
        if old:
            archive = _folder(slot.run, "artifacts")
            saved = Path(tempfile.mkdtemp(dir=archive, prefix=f"{slot.task}-{old['revision'][:12]}-"))
            slot.work.rename(saved / "previous")
        else:
            slot.work.rmdir()
        stage.rename(slot.work)
    return slot.record(doc, revision, files)


@_public
def integrate(cwd, base, run_dir, task_id, inputs):
    slot = _Slot(cwd, base, run_dir, task_id)
    with slot.lock():
        files, digests = _inputs(slot, inputs)
        doc = slot.prepare()
        if base:
            return _integrate_git(slot, doc, inputs, files, digests)
        return _integrate_plain(slot, doc, inputs, files)


def _snapshot(directory):
    if _repo(directory):
        if not _clean(directory):
            raise WorkspaceError("Verification requires an unchanged Git candidate")
        return _head(directory), _value(directory, "rev-parse", "--abbrev-ref", "HEAD")
    return _plain(directory)


def _output(log):
    # Keep only a bounded tail. Drop a split first line before redacting.
    end = log.seek(0, os.SEEK_END)
    start = max(0, end - 65536)
    log.seek(start)
    data = log.read()
    if start:
        data = data.partition(b"\n")[2]
    text = xc.scrub(data.decode("utf-8", "replace"))[0].strip()
    if start or len(text) > 8000:
        text = "[truncated]\n" + text[-8000:]
    return text


@_public
def verify(directory, command, timeout, cancelled=None):
    """Only run an explicitly supplied argv. The workspace is not an OS sandbox."""
    if (not isinstance(command, (list, tuple)) or not command
            or not all(isinstance(arg, str) and "\0" not in arg for arg in command)
            or not command[0].strip() or type(timeout) not in (int, float)
            or not math.isfinite(timeout) or timeout <= 0):
        raise WorkspaceError("Provide an argv list and a positive timeout")
    folder = Path(directory).resolve(strict=True)
    before = _snapshot(folder)
    code, stopped = None, False
    if cancelled and cancelled():
        return {"ok": False, "exit": None, "output": "Verification cancelled"}
    with tempfile.TemporaryFile() as log:
        try:
            proc = subprocess.Popen(command, cwd=folder, env=_env(), stdin=subprocess.DEVNULL, stdout=log,
                                    stderr=subprocess.STDOUT, **xc.detached_popen_kwargs())
        except OSError as exc:
            return {"ok": False, "exit": None, "output": xc.scrub(str(exc))[0][:8000]}
        deadline = time.monotonic() + timeout
        try:
            while code is None:
                stopped = bool(cancelled and cancelled())
                remaining = deadline - time.monotonic()
                if stopped or remaining <= 0:
                    break
                with contextlib.suppress(subprocess.TimeoutExpired):
                    code = proc.wait(timeout=min(remaining, .25) if cancelled else remaining)
        finally:
            if code is None:
                with contextlib.suppress(OSError):
                    if xc.IS_WINDOWS:
                        xc.kill_tree(proc.pid)
                    else:
                        os.killpg(proc.pid, signal.SIGKILL)
                proc.kill()
                proc.wait()
        output = _output(log)
    if code is None:
        reason = "cancelled" if stopped else f"timed out ({timeout}s)"
        output = f"Verification {reason}\n" + output
    try:
        same = _snapshot(folder) == before
    except (WorkspaceError, OSError):
        same = False
    if not same:
        output = "Candidate changed during verification\n" + output
    return {"ok": same and code == 0, "exit": code, "output": output[:8192]}


@_public
def cleanup(cwd, base, run_dir):
    """Return paths successfully removed. Keep patches, edits and ignored files."""
    removed = []
    if not base:
        return removed
    root = Path(run_dir).resolve()
    manifests = _inside(root, ".workspaces")
    for meta in sorted(manifests.glob("*.json")):
        try:
            slot = _Slot(cwd, base, root, meta.stem)
            with slot.lock():
                doc = slot.state()
                if "delivery" in doc:
                    _validate(slot, doc["delivery"])
                else:
                    slot.check(doc, clean=True)
                if not _clean(slot.work, ignored=True):
                    continue
                _git(slot.root, "worktree", "remove", str(slot.work))
                doc["removed"] = True
                xc.write_json(meta, doc)
                removed.append(str(slot.work))
        except (WorkspaceError, OSError, subprocess.SubprocessError):
            continue  # Never force removal or interrupt cleanup of other slots.
    return removed
