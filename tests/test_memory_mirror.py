"""Opt-in memory mirror. All entry points run with a disposable home."""
import hashlib
import json
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path

from sync_fixtures import SYNC, sync_env

CLI = SYNC.parents[1] / "skills/cross-ai/scripts/cross_ai.py"


class MemoryMirrorTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.env = dict(sync_env(self.home), CROSS_AI_LANG="en", PYTHONDONTWRITEBYTECODE="1")
        self.data = self.home / ".cross-ai"
        self.root = self.data / "memory-mirror"
        self.source = self.note(".claude/projects/demo/memory/setup.md", "First line\nFull note\n")
        self.data.mkdir()

    def note(self, rel, body):
        path = self.home / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body.encode())
        return path

    def config(self, sources=("claude",), globs=None, **options):
        config = {"memory_mirror": dict(sources=list(sources), **options)}
        if globs is not None:
            config["memory_globs"] = globs
        (self.data / "config.json").write_text(json.dumps(config))

    def command(self, *args, check=True, python=None):
        cmd = [sys.executable, "-I"]
        cmd += ["-c", textwrap.dedent(python)] if python else [str(CLI), "sync", *args]
        p = subprocess.run(cmd, cwd=self.home, env=self.env, text=True, capture_output=True, timeout=30)
        if check:
            self.assertEqual(p.returncode, 0, p.stderr)
        return p

    def mirror(self, *args):
        return self.command("memory", *args).stdout

    def manifest(self):
        return json.loads((self.root / "manifest.json").read_text())

    def copies(self):
        return sorted(p for p in self.root.glob("*/*/**/*.md"))

    def test_default_off_in_cli_and_incremental(self):
        self.assertIn("disabled", self.mirror().lower())
        self.assertFalse(list(self.data.iterdir()))
        self.command("once")
        self.assertFalse(self.root.exists())
        self.assertIn("disabled", self.command("status").stdout.lower())

    def test_preview_copy_update_removal_and_unmanaged_collision(self):
        self.config()
        before = sorted(self.home.rglob("*"))
        self.assertIn("add", self.mirror("--dry-run").lower())
        self.assertEqual(sorted(self.home.rglob("*")), before)
        self.mirror()
        copy, = self.copies()
        self.assertEqual(copy.read_bytes(), self.source.read_bytes())
        index = self.root / "INDEX.md"
        self.assertIn("First line", index.read_text())
        self.assertIn("read-only", index.read_text().lower())
        record, = self.manifest()["files"].values()
        self.assertEqual(record["source"], str(self.source))
        digest = hashlib.sha256(self.source.read_bytes()).hexdigest()
        self.assertEqual((record["source_hash"], record["copy_hash"]), (digest, digest))
        self.source.write_bytes(b"---\r\ndescription: New summary\r\n---\r\nDetails\r\n")
        self.assertIn("update", self.mirror("--dry-run").lower())
        self.mirror()
        self.assertIn("New summary", index.read_text())
        self.assertEqual(copy.read_bytes(), self.source.read_bytes())
        original = self.source.read_bytes()
        self.source.unlink()
        self.assertIn("remove", self.mirror("--dry-run").lower())
        self.mirror()
        self.assertFalse(copy.exists())
        self.assertNotIn("New summary", index.read_text())
        copy.write_bytes(original)  # Unmanaged, even with identical content.
        self.source.write_bytes(original)
        self.assertIn("unmanaged", self.mirror().lower())
        self.source.unlink()
        self.mirror()
        self.assertEqual(copy.read_bytes(), original)
        self.assertFalse(self.manifest()["files"])

    def test_hand_edits_survive_update_and_source_deletion(self):
        self.config()
        self.mirror()
        copy, = self.copies()
        copy.write_text("Personal edit")
        self.source.write_text("Second version")
        self.assertIn("edited", self.mirror().lower())
        self.assertEqual(copy.read_text(), "Personal edit")
        self.assertEqual(self.source.read_text(), "Second version")
        self.source.unlink()
        self.assertIn("edited", self.mirror().lower())
        self.assertEqual(copy.read_text(), "Personal edit")

    def test_project_filters_collisions_and_app_selection(self):
        for top in ("one", "two"):
            self.note(top + "/demo/memory/setup.md", top)
        self.note("one/private/memory/omit.md", "excluded")
        self.note("one/other/memory/omit.md", "outside include")
        self.note(".codex/memories/guide.md", "codex note")
        self.note(".codex/memories/raw_memories.md", "raw")
        self.note("agy/guide.md", "other app")
        self.config(("claude", "codex", "agy"), {"claude": ["~/*/*/memory/*.md"], "agy": ["~/agy/*.md"]},
                    claude_include=["demo", "private"], claude_exclude=["private"], destination="shared/notes")
        self.root = self.data / "shared/notes"
        self.mirror()
        copies = list((self.root / "claude").glob("*/*.md"))
        self.assertEqual({p.read_text() for p in copies}, {"one", "two"})
        self.assertEqual(len({p.parent for p in copies}), 2)
        self.assertEqual((self.root / "INDEX.md").read_text().count("### "), 2)
        index = (self.root / "INDEX.md").read_text()
        for content in ("codex note", "other app"):
            self.assertIn(content, index)
        for content in ("excluded", "outside include", "raw_memories"):
            self.assertNotIn(content, index)

    def test_secrets_in_full_body_and_names(self):
        self.config()
        self.mirror()
        copy, = self.copies()
        token = "sk-ant-" + "z" * 32
        self.source.write_text("harmless\n" + "." * 10000 + token)
        self.note(".claude/projects/demo/memory/" + token + ".md", "innocuous")
        report = self.mirror()
        self.assertIn("secret", report.lower())
        self.assertNotIn(token, report)
        self.assertFalse(copy.exists())
        for p in self.root.rglob("*"):
            self.assertNotIn(token, p.name)
            if p.is_file():
                self.assertNotIn(token.encode(), p.read_bytes())

    def test_unmanaged_index_and_symlink_directory(self):
        self.config()
        self.root.mkdir()
        index = self.root / "INDEX.md"
        index.write_text("My index")
        self.assertNotEqual(self.command("memory", check=False).returncode, 0)
        self.assertEqual(index.read_text(), "My index")
        self.assertFalse(self.copies())
        index.unlink()
        (self.root / "claude").symlink_to(self.source.parent, target_is_directory=True)
        self.mirror()
        self.assertEqual(list(self.source.parent.iterdir()), [self.source])
        self.assertFalse(self.manifest()["files"])

    def test_retry_after_copy_before_index_even_if_source_changes_again(self):
        self.config()
        self.mirror()
        index = self.root / "INDEX.md"
        old_index = index.read_bytes()
        old_manifest = self.manifest()
        self.source.write_text("Second version")
        new = self.note(".claude/projects/demo/memory/new.md", "New note")
        result = self.command(check=False, python=f"""
            import os, runpy, sys
            from pathlib import Path
            replace = os.replace
            def interrupt(src, dest):
                if Path(dest) == Path({str(index)!r}):
                    raise OSError("simulated interruption")
                return replace(src, dest)
            os.replace = interrupt
            sys.argv = [{str(SYNC)!r}, "memory"]
            runpy.run_path(sys.argv[0], run_name="__main__")
        """)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("simulated interruption", result.stderr)
        self.assertEqual(index.read_bytes(), old_index)
        self.assertEqual(self.manifest(), old_manifest)
        self.assertEqual({p.read_text() for p in self.copies()}, {"Second version", "New note"})
        self.source.write_text("Third version")
        new.unlink()
        self.command("once")
        self.assertEqual([p.read_text() for p in self.copies()], ["Third version"])
        self.assertIn("Third version", index.read_text())
        self.assertEqual(len(self.manifest()["files"]), 1)

    def test_incremental_detects_rename_with_unchanged_aggregate_stats(self):
        self.config()
        self.command("once")
        copy, = self.copies()
        stamp = copy.stat().st_mtime_ns
        self.assertFalse(json.loads(self.command("once").stdout)["changed"])
        self.assertEqual(copy.stat().st_mtime_ns, stamp)
        self.source.rename(self.source.with_name("renamed.md"))
        self.command("once")
        self.assertFalse(copy.exists())
        self.assertIn("renamed", (self.root / "INDEX.md").read_text())
        self.assertIn(str(self.root), self.command("status").stdout)

    def test_manual_repair_finishes_without_scheduling_another_sync(self):
        self.config()
        self.command("once")
        copy, = self.copies()
        copy.unlink()
        self.mirror()
        self.assertEqual(copy.read_bytes(), self.source.read_bytes())
        self.assertFalse(json.loads(self.command("once").stdout)["changed"])

    def test_invalid_project_filter_fails_closed(self):
        self.config(claude_include={"typo": "demo"})
        self.assertNotEqual(self.command("memory", check=False).returncode, 0)
        self.assertFalse(self.root.exists())

    def test_nested_project_notes_and_hook_background_sync(self):
        self.source.unlink()
        self.note(".claude/projects/demo/memory/nested/setup.md", "Hook note")
        self.config(globs={"claude": ["~/.claude/projects/*/memory/**/*.md"]}, claude_include=["demo"])
        self.command("hook", "codex", "stop")
        deadline = time.monotonic() + 5
        while not (self.root / "manifest.json").exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual([p.read_text() for p in self.copies()], ["Hook note"])
        # Acquire the engine lock before cleaning up the background worker's home.
        self.mirror()

    def test_edit_during_planning_survives_source_removal(self):
        self.config()
        self.mirror()
        copy, = self.copies()
        self.source.unlink()
        self.command(check=False, python=f"""
            import os, runpy, sys
            from pathlib import Path
            replace = os.replace
            def edit_after_index(src, dest):
                replace(src, dest)
                if Path(dest) == Path({str(self.root / "INDEX.md")!r}):
                    Path({str(copy)!r}).write_text("Concurrent edit")
            os.replace = edit_after_index
            sys.argv = [{str(SYNC)!r}, "memory"]
            runpy.run_path(sys.argv[0], run_name="__main__")
        """)
        self.assertTrue(copy.is_file())
        self.assertEqual(copy.read_text(), "Concurrent edit")
        self.assertIn("edited", self.mirror().lower())

    def test_manifest_created_by_another_writer_is_preserved(self):
        self.config()
        result = self.command(check=False, python=f"""
            import os, runpy, sys
            from pathlib import Path
            replace = os.replace
            def create_manifest(src, dest):
                replace(src, dest)
                if Path(dest) == Path({str(self.root / "INDEX.md")!r}):
                    Path({str(self.root / "manifest.json")!r}).write_text("Other manifest")
            os.replace = create_manifest
            sys.argv = [{str(SYNC)!r}, "memory"]
            runpy.run_path(sys.argv[0], run_name="__main__")
        """)
        self.assertEqual((self.root / "manifest.json").read_text(), "Other manifest")
        self.assertNotEqual(result.returncode, 0)
