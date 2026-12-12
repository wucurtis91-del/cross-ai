"""Exercise isolated delivery with actual Git repositories, never a live model."""
from concurrent.futures import ThreadPoolExecutor
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/cross-ai/scripts"))
import xai_workspace as ws  # noqa: E402


def git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, text=True,
                          capture_output=True, check=True).stdout.strip()


class WorkspaceTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.run_dir = self.home / "team run"
        self.repo = self.home / "source project"
        self.repo.mkdir()
        env = mock.patch.dict(os.environ, HOME=str(self.home), GIT_CONFIG_NOSYSTEM="1",
                              GIT_CONFIG_GLOBAL=os.devnull, CROSS_AI_HOME=str(self.home / "data"))
        env.start()
        self.addCleanup(env.stop)

    def init(self):
        git(self.repo, "init", "-q", "-b", "main")
        git(self.repo, "config", "user.name", "Test")
        git(self.repo, "config", "user.email", "test@example.com")
        (self.repo / "app.py").write_text("original\n")
        (self.repo / ".gitignore").write_text("cache/\n")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-qm", "base")
        self.base = git(self.repo, "rev-parse", "HEAD")
        self.assertEqual(ws.baseline(self.repo), self.base)

    def prepare(self, name):
        return Path(ws.prepare(str(self.repo), self.base, self.run_dir, name))

    def capture(self, name, paths=()):
        return ws.capture(self.repo, self.base, self.run_dir, name, list(paths))

    def integrate(self, *inputs):
        return ws.integrate(self.repo, self.base, self.run_dir, "candidate", list(inputs))

    def test_baseline_needs_clean_repo_root_and_commit(self):
        self.assertEqual(ws.baseline(self.repo), "")
        git(self.repo, "init", "-q", "-b", "main")
        with self.assertRaises(ws.WorkspaceError):
            ws.baseline(self.repo)
        self.init()
        sub = self.repo / "sub"
        sub.mkdir()
        with self.assertRaises(ws.WorkspaceError):
            ws.baseline(sub)
        new = sub / "dirty"
        new.write_text("x")
        with self.assertRaises(ws.WorkspaceError):
            ws.baseline(self.repo)
        git(self.repo, "add", ".")
        with self.assertRaises(ws.WorkspaceError):
            ws.baseline(self.repo)

    def test_worker_commits_binary_untracked_and_delete_survive_integration(self):
        self.init()
        one, two = self.prepare("one"), self.prepare("two")
        self.assertNotEqual(one, two)
        self.assertEqual(git(one, "rev-parse", "--abbrev-ref", "HEAD"), "HEAD")
        (one / "app.py").unlink()
        git(one, "commit", "-qam", "worker's own commit")
        (one / "new.py").write_text("print(3)")
        (two / "界面").mkdir()
        binary = bytes(range(256))
        (two / "界面" / "v 1.bin").write_bytes(binary)
        self.assertEqual(two, self.prepare("two"))
        a = self.capture("one", ["*.py"])
        b = self.capture("two", ["界面/**/*.bin"])
        self.assertEqual(sorted(a["files"]), ["app.py", "new.py"])
        self.assertEqual(b["files"], ["界面/v 1.bin"])
        out = self.integrate(a, b)
        candidate = Path(out["cwd"])
        self.assertFalse((candidate / "app.py").exists())
        self.assertEqual((candidate / "new.py").read_text(), "print(3)")
        self.assertEqual((candidate / "界面" / "v 1.bin").read_bytes(), binary)
        self.assertEqual(git(candidate, "status", "--porcelain"), "")
        self.assertEqual(git(candidate, "rev-parse", "HEAD"), out["revision"])
        self.assertIn("new.py", git(candidate, "diff", "--name-only", self.base + "...HEAD"))
        self.assertEqual(self.integrate(a, b), out)
        self.assertEqual(git(self.repo, "rev-parse", "HEAD"), self.base)
        self.assertEqual(git(self.repo, "status", "--porcelain"), "")
        git(self.repo, "apply", "--check", out["artifact"])
        self.assertTrue(Path(out["artifact"]).is_absolute())
        self.assertIn(b"GIT binary patch", Path(out["artifact"]).read_bytes())

    def test_rejects_empty_escape_scope_renames_and_symlinks(self):
        self.init()
        with self.assertRaises(ws.WorkspaceError):
            self.prepare("../escape")
        tree = self.prepare("job")
        with self.assertRaises(ws.WorkspaceError):
            self.capture("job")
        git(tree, "mv", "app.py", "other.py")
        for bad in [["other.py"], ["../**"], ["/"], ["C:/unsafe"], ["source/*.py"]]:
            with self.subTest(bad=bad), self.assertRaises(ws.WorkspaceError):
                self.capture("job", bad)
        (tree / "out").symlink_to(self.home)
        with self.assertRaises(ws.WorkspaceError):
            self.capture("job")
        self.assertTrue((tree / "other.py").exists())
        self.assertEqual((self.repo / "app.py").read_text(), "original\n")

    def test_never_executes_git_hooks_or_retargets_the_source_branch(self):
        self.init()
        hook_dir = self.home / "hooks"
        hook_dir.mkdir()
        for name in ["post-checkout", "pre-commit", "post-commit", "reference-transaction"]:
            hook = hook_dir / name
            hook.write_text('#!/bin/sh\ntouch "$HOME/hook-fired"\nexit 1\n')
            hook.chmod(0o755)
        git(self.repo, "config", "core.hooksPath", str(hook_dir))
        (self.prepare("edit") / "app.py").write_text("edited")
        self.integrate(self.capture("edit"))
        self.assertFalse((self.home / "hook-fired").exists())
        self.assertEqual(git(self.repo, "branch", "--show-current"), "main")

    def test_refuses_to_commit_after_worker_switches_to_a_branch(self):
        self.init()
        tree = self.prepare("job")
        git(tree, "switch", "-qc", "unrelated")
        (tree / "app.py").write_text("not owned")
        with self.assertRaises(ws.WorkspaceError):
            self.capture("job")
        self.assertEqual(git(tree, "rev-parse", "HEAD"), self.base)
        ws.cleanup(self.repo, self.base, self.run_dir)
        self.assertEqual((tree / "app.py").read_text(), "not owned")

    def test_overlapping_files_rejected_before_candidate_changes(self):
        self.init()
        for name in ["a", "b"]:
            (self.prepare(name) / "app.py").write_text(name)
        a, b = self.capture("a"), self.capture("b")
        with self.assertRaisesRegex(ws.WorkspaceError, "app.py"):
            self.integrate(a, b)
        with self.assertRaises(ws.WorkspaceError):
            self.integrate(dict(a, files=["innocent.txt"]), b)
        self.assertEqual((self.repo / "app.py").read_text(), "original\n")

    def test_repair_rebuilds_clean_candidate_and_keeps_old_patch(self):
        self.init()
        tree = self.prepare("fix")
        (tree / "app.py").write_text("v1")
        a = self.capture("fix")
        old = self.integrate(a)
        old_patch = Path(old["artifact"]).read_bytes()
        (tree / "app.py").write_text("v2")
        with self.assertRaises(ws.WorkspaceError):
            self.integrate(a)
        updated = self.capture("fix")
        with self.assertRaises(ws.WorkspaceError):
            self.integrate(a)
        new = self.integrate(updated)
        self.assertEqual((Path(new["cwd"]) / "app.py").read_text(), "v2")
        self.assertEqual(Path(old["artifact"]).read_bytes(), old_patch)
        self.assertNotEqual(old["revision"], new["revision"])
        hand = Path(new["cwd"]) / "hand.txt"
        hand.write_text("keep")
        with self.assertRaises(ws.WorkspaceError):
            self.integrate(updated)
        self.assertEqual(hand.read_text(), "keep")

    def test_cleanup_keeps_dirty_ignored_unowned_and_delivery_files(self):
        self.init()
        tree = self.prepare("clean")
        (tree / "app.py").write_text("changed")
        patch = self.capture("clean")["artifact"]
        dirty = self.prepare("dirty")
        (dirty / "scratch").write_text("keep")
        cached = self.prepare("cache")
        (cached / "cache").mkdir()
        (cached / "cache/user.db").write_bytes(b"keep")
        outsider = self.home / "another"
        git(self.repo, "worktree", "add", "--detach", str(outsider), self.base)
        removed = ws.cleanup(self.repo, self.base, self.run_dir)
        self.assertIn(str(tree), removed)
        self.assertFalse(tree.exists())
        self.assertEqual((dirty / "scratch").read_text(), "keep")
        self.assertTrue((cached / "cache/user.db").is_file())
        self.assertTrue((outsider / "app.py").is_file())
        self.assertTrue(Path(patch).is_file())
        self.assertEqual(ws.cleanup(self.repo, self.base, self.run_dir), [])

    def test_hidden_edits_are_never_verified_or_cleaned_up(self):
        self.init()
        for key, flag in (("assumed", "--assume-unchanged"), ("skip", "--skip-worktree")):
            tree = self.prepare(key)
            (tree / "app.py").write_text("delivered")
            out = self.capture(key)
            git(tree, "update-index", flag, "app.py")
            (tree / "app.py").write_text("local edits")
            self.assertEqual(git(tree, "status", "--porcelain"), "")
            self.assertFalse(ws.check_output(self.repo, self.base, self.run_dir, key, out))
            self.assertEqual(ws.cleanup(self.repo, self.base, self.run_dir), [])
            self.assertEqual((tree / "app.py").read_text(), "local edits")

    def test_non_git_outputs_isolated_and_integrated_without_source_copy(self):
        self.base = ws.baseline(self.repo)
        (self.repo / "private").write_text("do not copy")
        a = self.prepare("a")
        b = self.prepare("b")
        self.assertEqual(list(a.iterdir()), [])
        (a / "one").write_text("alpha")
        (b / "two").write_text("beta")
        one, two = self.capture("a", ["one"]), self.capture("b")
        out = self.integrate(one, two)
        self.assertEqual(out["artifact"], out["cwd"])
        self.assertEqual((Path(out["artifact"]) / "one").read_text(), "alpha")
        self.assertEqual((Path(out["artifact"]) / "two").read_text(), "beta")
        self.assertEqual(self.integrate(one, two), out)
        (a / "one").write_text("changed")
        with self.assertRaises(ws.WorkspaceError):
            self.integrate(one, two)
        (a / "escape").symlink_to(self.repo)
        with self.assertRaises(ws.WorkspaceError):
            self.capture("a")
        ws.cleanup(self.repo, self.base, self.run_dir)
        self.assertEqual((b / "two").read_text(), "beta")
        self.assertEqual([x.name for x in self.repo.iterdir()], ["private"])

    def test_verify_argv_scrubs_output_limits_and_rejects_mutation(self):
        self.init()
        tree = self.prepare("check")
        command = [sys.executable, "-c", "import sys;print('x'*50000);print(sys.argv[1:])",
                   "$(touch forbidden)", "sk-ant-" + "a" * 24]
        result = ws.verify(tree, command, 5)
        self.assertTrue(result["ok"], result)
        self.assertNotIn("sk-ant-", result["output"])
        self.assertIn("$(touch forbidden)", result["output"])
        self.assertFalse((tree / "forbidden").exists())
        self.assertLessEqual(len(result["output"]), 8192)
        self.assertEqual(result["exit"], 0)
        mutated = ws.verify(tree, [sys.executable, "-c", "open('app.py','w').write('edited')"], 5)
        self.assertFalse(mutated["ok"])
        self.assertEqual((tree / "app.py").read_text(), "edited")

    def test_output_check_rejects_edited_patch_changed_checkout_and_superseded_commit(self):
        self.init()
        tree = self.prepare("fix")
        (tree / "app.py").write_text("v1")
        a = self.capture("fix")

        def intact():
            return ws.check_output(self.repo, self.base, self.run_dir, "fix", a)

        self.assertTrue(intact())
        patch = Path(a["artifact"])
        original = patch.read_bytes()
        patch.write_bytes(b"replaced")
        self.assertFalse(intact())
        patch.write_bytes(original)
        self.assertTrue(intact())
        (tree / "app.py").write_text("v2")
        self.assertFalse(intact())
        self.capture("fix")
        self.assertFalse(intact())
        self.assertFalse(ws.check_output(self.repo, self.base, self.run_dir, "other", a))

    def test_non_git_check_detects_content_change(self):
        self.base = ""
        tree = self.prepare("output")
        file = tree / "report.md"
        file.write_text("answer")
        a = self.capture("output")
        self.assertTrue(ws.check_output(self.repo, "", self.run_dir, "output", a))
        file.write_text("almost")
        self.assertFalse(ws.check_output(self.repo, "", self.run_dir, "output", a))

    @unittest.skipIf(os.name == "nt", "POSIX process group")
    def test_verify_cancellation_stops_the_entire_test_group(self):
        marker = self.home / "ready"
        orphan = self.home / "orphan"
        child = ("import time, pathlib; pathlib.Path(%r).touch(); "
                 "time.sleep(1); pathlib.Path(%r).touch()") % (str(marker), str(orphan))
        script = ("import subprocess,sys,time; subprocess.Popen([sys.executable,'-c',%r]); "
                  "time.sleep(20)") % child
        result = ws.verify(self.repo, [sys.executable, "-c", script], 6, cancelled=marker.exists)
        self.assertEqual((result["ok"], result["exit"]), (False, None))
        self.assertIn("cancel", result["output"].lower())
        self.assertTrue(marker.exists())
        time.sleep(1.1)
        self.assertFalse(orphan.exists())

    def test_parallel_edits_and_integration_ignore_colored_diff_configuration(self):
        self.init()
        git(self.repo, "config", "color.ui", "always")
        git(self.repo, "config", "color.diff", "always")
        git(self.repo, "config", "diff.noprefix", "true")

        def build(name):
            tree = self.prepare(name)
            (tree / "lib").mkdir()
            (tree / "lib" / name).write_text(name)
            return self.capture(name, ["lib/"])

        with ThreadPoolExecutor(max_workers=3) as pool:
            result = list(pool.map(build, ["first", "second", "third"]))
        out = self.integrate(*result)
        self.assertEqual(sorted(out["files"]), ["lib/first", "lib/second", "lib/third"])
        git(self.repo, "apply", "--check", out["artifact"])
        self.assertEqual(git(self.repo, "rev-parse", "HEAD"), self.base)
        self.assertFalse((self.repo / "lib").exists())

    def test_swapped_patch_cannot_change_an_already_checked_delivery(self):
        self.init()
        (self.prepare("one") / "one").write_text("first")
        (self.prepare("two") / "two").write_text("second")
        one, two = self.capture("one"), self.capture("two")
        integrate_git = ws._integrate_git

        def swapped(*args):
            Path(one["artifact"]).write_bytes(Path(two["artifact"]).read_bytes())
            return integrate_git(*args)

        with mock.patch.object(ws, "_integrate_git", swapped):
            with self.assertRaises(ws.WorkspaceError):
                self.integrate(one)
        self.assertFalse((self.prepare("candidate") / "two").exists())

    def test_recapture_does_not_overwrite_a_user_edited_artifact(self):
        self.init()
        (self.prepare("owner") / "app.py").write_text("edited")
        output = self.capture("owner")
        patch = Path(output["artifact"])
        patch.write_bytes(b"hand edited")
        with self.assertRaises(ws.WorkspaceError):
            self.capture("owner")
        self.assertEqual(patch.read_bytes(), b"hand edited")
        self.assertEqual(ws.cleanup(self.repo, self.base, self.run_dir), [])

    def test_non_git_ancestor_overlap_and_repair_archive(self):
        self.base = ""
        one, two = self.prepare("one"), self.prepare("two")
        (one / "data").write_text("v1")
        (two / "DATA").mkdir()
        (two / "DATA/item").write_text("v2")
        a, b = self.capture("one"), self.capture("two")
        with self.assertRaises(ws.WorkspaceError):
            self.integrate(a, b)
        self.integrate(a)
        (one / "data").write_text("v3")
        out = self.integrate(self.capture("one"))
        self.assertEqual((Path(out["artifact"]) / "data").read_text(), "v3")
        self.assertEqual([p.read_text() for p in (self.run_dir / "artifacts").rglob("data")], ["v1"])

    def test_external_git_environment_does_not_redirect_edits(self):
        self.init()
        hostile = {"GIT_WORK_TREE": str(self.repo), "GIT_DIR": str(self.repo / ".git"),
                   "GIT_INDEX_FILE": str(self.repo / ".git/index")}
        with mock.patch.dict(os.environ, hostile):
            (self.prepare("one") / "app.py").write_text("new")
            out = self.integrate(self.capture("one"))
        self.assertEqual((self.repo / "app.py").read_text(), "original\n")
        self.assertEqual((Path(out["cwd"]) / "app.py").read_text(), "new")
        self.assertEqual(git(self.repo, "status", "--porcelain"), "")

    def test_verify_timeout_and_nonzero_exit(self):
        error = ws.verify(self.repo, [sys.executable, "-c", "raise SystemExit(7)"], 5)
        self.assertEqual((error["ok"], error["exit"]), (False, 7))
        start = time.monotonic()
        timeout = ws.verify(self.repo, [sys.executable, "-c", "import time; time.sleep(22)"], .3)
        self.assertLess(time.monotonic() - start, 6)
        self.assertEqual((timeout["ok"], timeout["exit"]), (False, None))
        with self.assertRaises(ws.WorkspaceError):
            ws.verify(self.repo, "echo no", 2)


if __name__ == "__main__":
    unittest.main()
