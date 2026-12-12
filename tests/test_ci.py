"""Exercise the read-only CI bridge with a local stand-in for GitHub CLI."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/cross-ai/scripts"))
import xai_ci  # noqa: E402

SHA = "a1" * 20
KEY = "ghp_" + "x" * 40


def check(run_id, result="success", state="completed", revision=SHA):
    return {"id": run_id, "name": f"build {run_id}", "head_sha": revision,
            "status": state, "conclusion": result, "output": {"summary": "untrusted comment"}}


class ChecksTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        exe = self.root / "gh"
        exe.write_text("""#!/usr/bin/env python3
import json, os, sys, time
from pathlib import Path
Path("request").write_text(json.dumps([sys.argv[1:], os.getenv("GH_REPO")]))
time.sleep(float(os.getenv("DELAY", "0")))
if Path("error").exists():
    print(Path("error").read_text(), file=sys.stderr)
    sys.exit(1)
print(Path("response").read_text())
""")
        exe.chmod(0o755)
        env = mock.patch.dict(os.environ, HOME=str(self.root), GH_REPO="wrong/repo",
                              PATH=os.pathsep.join((str(self.root), str(Path(sys.executable).parent), "/usr/bin", "/bin")))
        env.start()
        self.addCleanup(env.stop)

    def inspect(self, *pages):
        total = sum(len(p) for p in pages)
        (self.root / "response").write_text(json.dumps([{"total_count": total, "check_runs": p} for p in pages]))
        return xai_ci.inspect(str(self.root), SHA, 4)

    def test_read_only_scoped_to_local_repo_and_exact_commit(self):
        result = self.inspect([check(1), check(2, "skipped")])
        self.assertEqual((result["status"], result["revision"]), ("passed", SHA))
        args, repo = json.loads((self.root / "request").read_text())
        self.assertIsNone(repo)
        self.assertIn("--paginate", args)
        self.assertIn("GET", args)
        self.assertIn("repos/{owner}/{repo}/commits/" + SHA + "/check-runs", " ".join(args))
        self.assertNotIn("untrusted comment", result["output"])

    def test_failed_page_wins_over_pending_and_discloses_only_redacted_details(self):
        bad = dict(check(3, "failure"), name="Lint " + KEY)
        result = self.inspect([check(1), check(2, None, "in_progress")], [bad])
        self.assertEqual(result["status"], "failed")
        self.assertIn("Lint", result["output"])
        self.assertNotIn(KEY, result["output"])
        self.assertNotIn("untrusted comment", result["output"])

    def test_pending_no_checks_wrong_sha_skips_and_incomplete_responses(self):
        for rows, expected in [
                ([check(1), check(2, None, "queued")], "pending"),
                ([check(1, "timed_out")], "failed"),
                ([check(1, "skipped"), check(2, "neutral")], "unknown"),
                ([check(1, revision="b" * 40)], "unknown"),
                ([check(2), check(2)], "unknown"),
                ([check(1), check(2, "new_value")], "unknown"),
                ([], "unknown")]:
            with self.subTest(rows=rows):
                self.assertEqual(self.inspect(rows)["status"], expected)
        for raw in ("", "{", '{"check_runs": []}', json.dumps({"total_count": 5, "check_runs": [check(1)]})):
            (self.root / "response").write_text(raw)
            self.assertEqual(xai_ci.inspect(str(self.root), SHA)["status"], "unknown")

    def test_short_or_symbolic_ref_never_reaches_gh(self):
        for ref in ("main", SHA[:7], "-v", SHA + "/oops", "", None):
            self.assertEqual(xai_ci.inspect(str(self.root), ref)["status"], "unknown")
        self.assertFalse((self.root / "request").exists())

    def test_timeout_and_errors_cannot_approve(self):
        with mock.patch.dict(os.environ, DELAY="10"):
            self.assertEqual(xai_ci.inspect(str(self.root), SHA, .2)["status"], "unknown")
        (self.root / "error").write_text("x" * 10000 + KEY)
        error = xai_ci.inspect(str(self.root), SHA)
        self.assertEqual(error["status"], "unknown")
        self.assertNotIn(KEY, error["output"])
        self.assertLessEqual(len(error["output"]), 4096)


if __name__ == "__main__":
    unittest.main()
