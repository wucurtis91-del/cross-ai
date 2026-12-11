"""One-way full-note copies. The caller serializes writers with the sync lock."""
import fnmatch
import hashlib
import json
import os
import re
import tempfile
from collections import Counter
from pathlib import Path
from urllib.parse import quote

import xai_common as xc

T = xc.T
FORMAT = "cross-ai-memory-mirror-v1"


def digest(data):
    return hashlib.sha256(data).hexdigest()


def json_bytes(obj):
    return (json.dumps(obj, sort_keys=True, indent=2, ensure_ascii=True) + "\n").encode()


def atomic_write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    try:
        with tmp:
            tmp.write(data)
        os.replace(tmp.name, path)
    finally:
        Path(tmp.name).unlink(missing_ok=True)


def project_dir(path):
    return next((p.parent for p in path.parents if p.name == "memory"), path.parent)


def component(name, identity):
    # Limit by bytes as well as characters on filesystems with a NAME_MAX.
    label = re.sub(r"[^\w.-]+", "-", name).strip(".-") or "note"
    label = label.encode()[:160].decode(errors="ignore")
    return label + "-" + digest(os.fsencode(identity))[:16]


def copy_name(app, source):
    folder = Path(app.lower())
    if app == "Claude":
        project = project_dir(source)
        folder /= component(project.name, project)
    return (folder / (component(source.stem, source) + ".md")).as_posix()


def md_text(text):
    # A description is plain text, even when its first line is Markdown or HTML.
    text = " ".join(xc.fix_surrogates(xc.scrub(text)[0]).split())
    return re.sub(r"([\\`*_{}\[\]()<>#!|~])", r"\\\1", text)


def render_index(groups):
    lines = [T("# 记忆镜像", "# Memory mirror"), "",
             T("只读镜像。请在来源应用中编辑笔记。", "Read-only mirror. Edit notes in the source app."), ""]
    for app, projects in sorted(groups.items()):
        lines += ["## " + app, ""]
        counts = Counter(p.name for p in projects if p)
        for project, entries in sorted(projects.items()):
            if project:
                label = project.name if counts[project.name] == 1 else str(project)
                lines += ["### " + md_text(label), ""]
            for rel, name, summary in sorted(entries):
                lines.append(f"- [{md_text(name)}]({quote(rel)}) — {md_text(summary)}")
            lines.append("")
    return "\n".join(lines).encode()


def file_hash(root, rel):
    """None for absent, 'blocked' for symlinks, directories or a blocked parent."""
    path = root / rel
    for parent in path.parents:
        if parent == root:
            break
        if parent.is_symlink() or (parent.exists() and not parent.is_dir()):
            return "blocked"
    if path.is_symlink() or (path.exists() and not path.is_file()):
        return "blocked"
    try:
        return digest(path.read_bytes())
    except FileNotFoundError:
        return None


def check_record(rel, record):
    if isinstance(record, dict):
        app = record.get("app")
        source = record.get("source")
        if (app in ("Claude", "Codex", "Antigravity") and isinstance(source, str)
                and Path(source).is_absolute() and copy_name(app, Path(source)) == rel
                and all(re.fullmatch("[0-9a-f]{64}", str(record.get(k))) for k in ("source_hash", "copy_hash"))):
            return
    raise ValueError(T("镜像清单的文件记录无效", "Invalid file record in mirror manifest"))


class MemoryMirror:
    def __init__(self, root, data, apps, include, exclude):
        self.root = root
        self.apps = apps
        self.include = include
        self.exclude = exclude
        self.state = data / "sync" / ("memory-mirror-" + digest(os.fsencode(root))[:20] + ".json")
        self.manifest = root / "manifest.json"
        self.index = root / "INDEX.md"

    def status(self):
        state = xc.read_json(self.state)
        info = T("待同步", "pending")
        if state.get("fingerprint") and self.index.is_file() and self.manifest.is_file():
            count, skips = state["copies"], state["skipped"]
            info = T(f"上次同步收录 {count} 个，跳过 {skips} 个", f"last sync indexed {count}, skipped {skips}")
        return T("记忆镜像", "Memory mirror") + f" ({', '.join(self.apps)}) — {xc.scrub(str(self.root))[0]} ({info})"

    def scan(self, listings):
        notes, skipped, stamps = {}, [], []
        for app, paths in listings.items():
            for path in sorted(paths):
                source = path.absolute()
                if source.resolve().is_relative_to(self.root):
                    continue  # A custom recursive glob can also match our own outputs.
                project = project_dir(source) if app == "Claude" else None
                if project and ((self.include and not any(fnmatch.fnmatchcase(project.name, p) for p in self.include))
                                or any(fnmatch.fnmatchcase(project.name, p) for p in self.exclude)):
                    skipped.append((source, T("项目筛选", "project filter")))
                    continue
                stat = source.stat()
                stamps.append((app, str(source), stat.st_mtime_ns, stat.st_size))
                if xc.SECRET_RE.search(str(source)):
                    skipped.append((source, T("路径疑似含密钥", "possible secret in path")))
                    continue
                rel = copy_name(app, source)
                notes[rel] = (app, project, source)
        stamp = digest(json_bytes([FORMAT, xc.lang(), self.apps, self.include, self.exclude, stamps]))
        return notes, skipped, stamp

    def load_manifest(self):
        if self.manifest.is_symlink():
            raise ValueError(T("镜像清单为符号链接", "Mirror manifest is a symlink"))
        if not self.manifest.exists():
            return {}
        manifest = json.loads(self.manifest.read_bytes())
        if (not isinstance(manifest, dict) or manifest.get("format") != FORMAT
                or not isinstance(manifest.get("files"), dict)
                or not re.fullmatch("[0-9a-f]{64}", str(manifest.get("index_hash")))):
            raise ValueError(T("目标已有其他清单", "Unmanaged or invalid manifest at destination"))
        for rel, record in manifest["files"].items():
            check_record(rel, record)
        return manifest

    def recover_files(self, old, state):
        managed = dict(old)
        # Recover ownership of copies installed before an interruption. An equal
        # unmanaged file with no recorded write intent is never adopted.
        for rel, records in state.get("pending", {}).items():
            for record in records:
                check_record(rel, record)
            actual = file_hash(self.root, rel)
            for record in records:
                if record["copy_hash"] == actual:
                    managed[rel] = record
        return managed

    def run(self, listings, summary, dry_run=False, incremental=False, defer=False):
        notes, skipped, stamp = self.scan(listings)
        state = xc.read_json(self.state)
        if (incremental and state.get("fingerprint") == stamp
                and self.manifest.is_file() and self.index.is_file()):
            return {}
        if defer:  # A hook only stats notes. Its background 'once' reads and copies them.
            return {"deferred": True}

        manifest = self.load_manifest()
        old = manifest.get("files", {})
        managed = self.recover_files(old, state)
        index_hash = file_hash(self.root, "INDEX.md")
        if index_hash is not None and index_hash not in [manifest.get("index_hash"), *state.get("indexes", [])]:
            raise ValueError(T("请移走目标中已有或手改的 INDEX.md", "Move the unmanaged or edited INDEX.md before syncing"))

        files, puts, removes, groups = dict(managed), {}, [], {}
        report, current = [], {}
        indexed = 0
        for rel in sorted(set(notes) | set(managed)):
            previous = managed.get(rel)
            body = None
            if rel in notes:
                app, project, source = notes[rel]
                raw = source.read_bytes()
                try:
                    body = raw.decode("utf-8")
                except UnicodeDecodeError:
                    skipped.append((source, T("非 UTF-8 文件", "not a UTF-8 note")))
                if body is not None and xc.SECRET_RE.search(body):
                    skipped.append((source, T("内容疑似含密钥", "possible secret in note")))
                    body = None
            if body is None and previous is None:
                continue
            actual = file_hash(self.root, rel)
            current[rel] = actual
            if actual is not None and (previous is None or actual != previous["copy_hash"]):
                why = T("目标已有非托管文件", "unmanaged destination") if previous is None else T("副本已手改", "edited copy")
                skipped.append((rel, why))
                continue
            if body is None:
                files.pop(rel)
                if actual is not None:
                    removes.append(rel)
                    report.append(T("移除", "remove") + f" {rel} — " + T("来源已移除或不再入选", "source gone or no longer eligible"))
                continue

            new_hash = digest(raw)
            files[rel] = {"app": app, "source": str(source), "source_hash": new_hash, "copy_hash": new_hash}
            if actual != new_hash:
                puts[rel] = raw
                action = T("新增", "add") if actual is None else T("更新", "update")
                why = T("缺少副本", "missing copy") if actual is None else T("来源已改动", "source changed")
                report.append(f"{action} {rel} — {why}")
            groups.setdefault(app, {}).setdefault(project, []).append((rel, source.name, summary(body)))
            indexed += 1

        for name, why in skipped:
            report.append(T("跳过", "skip") + f" {xc.scrub(str(name))[0]} — {why}")
        index = render_index(groups)
        next_hash = digest(index)
        next_manifest = {"format": FORMAT, "files": files, "index_hash": next_hash}
        if not dry_run:
            changed = bool(puts or removes or index_hash != next_hash or manifest != next_manifest)
            if changed:
                # Journal only ownership and hashes, never note text. Keep both
                # recovered and planned hashes across a second interruption.
                claims = {}
                for rel, record in managed.items():
                    if record != old.get(rel):
                        claims[rel] = [record]
                for rel in puts:
                    claims.setdefault(rel, []).append(files[rel])
                atomic_write(self.state, json_bytes({"pending": claims, "indexes": [index_hash, next_hash]}))
                for rel, raw in puts.items():
                    self.check_unchanged(rel, current[rel])
                    atomic_write(self.root / rel, raw)
                if index_hash != next_hash:
                    self.check_unchanged("INDEX.md", index_hash)
                    atomic_write(self.index, index)
                for rel in removes:  # Retire links before deleting their targets.
                    self.check_unchanged(rel, current[rel])
                    (self.root / rel).unlink(missing_ok=True)
                if manifest != next_manifest:
                    if self.load_manifest() != manifest:
                        raise ValueError(T("同步期间清单已变动，请重试", "Manifest changed during sync, please retry"))
                    atomic_write(self.manifest, json_bytes(next_manifest))
            done = {"fingerprint": stamp, "copies": indexed, "skipped": len(skipped)}
            if changed or state != done:
                atomic_write(self.state, json_bytes(done))
        return {"memory_mirror": report}

    def check_unchanged(self, rel, expected):
        if file_hash(self.root, rel) != expected:
            raise ValueError(T("同步期间目标已变动，请重试", "Destination changed during sync, please retry") + f" — {rel}")
