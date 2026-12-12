"""Failures that must not turn into approvals. No paid calls or real home."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_relay_safety import Base, SCRIPT
from test_sync_robust import Base as SyncBase
import cross_ai


class JobCase(Base):
    def repo(self):
        repo = self.home / "repo"
        repo.mkdir()
        subprocess.run(["git", "init", "-q"], cwd=repo, env=self.env, check=True)
        (repo / "x.py").write_text("x = 7\n")
        return repo

    def start(self, *args, **kw):
        out = self.run_xai(*args, "--background", check=0, **kw).stdout
        return re.search(r"\d{4}-\d{6}-[a-f\d]+", out)[0]


class Delivery(JobCase):
    def test_mixed_background_review_is_partial_even_when_exit_zero(self):
        j = self.start("review", "--to", "codex,agy", "--focus", "EMPTY-PLEASE", cwd=self.repo())
        job = self.wait_job(j)
        self.assertEqual(job["status"], "partial")
        self.assertEqual(job["exit"], 0)
        state = json.loads(self.run_xai("status", j, "--json", check=0).stdout)
        self.assertNotIn("argv", state)
        self.assertEqual(state["outcome"]["delivered"], 1)
        self.assertEqual(state["outcome"]["expected"], 2)
        self.assertEqual(state["outcome"]["missing"], ["agy"])
        self.assertIn("partial", self.run_xai("status", j, check=0).stdout)
        result = json.loads(self.run_xai("result", j, "--json", check=0).stdout)
        self.assertIn("off-by-one", result["stdout"])
        self.assertNotEqual(result["outcome"]["verdict"], "approve")
        self.run_xai("result", j, "--require-all", check=1)

    def test_mixed_strict_job_preserves_successful_answer(self):
        j = self.start("ask", "--to", "agy,codex", "--require-all", "EMPTY-PLEASE")
        spec = self.wait_job(j)
        self.assertEqual(spec["status"], "partial")
        self.assertEqual(spec["exit"], 1)
        self.assertIn("FAKE-CODEX", self.run_xai("result", j, check=1).stdout)

    def test_ask_json_preserves_order_and_session_and_team_environment(self):
        env = {"CROSS_AI_TEAM_ID": "id1", "CROSS_AI_TEAM_TASK": "job2", "CROSS_AI_DISPATCH": "att3",
               "FAKE_ECHO_ENV": "CROSS_AI_TEAM_ID,CROSS_AI_TEAM_TASK,CROSS_AI_DISPATCH"}
        p = self.run_xai("ask", "--to", "claude,agy", "--keep", "--json", "EMPTY-PLEASE", env_extra=env, check=0)
        data = json.loads(p.stdout)
        self.assertEqual(data["outcome"]["status"], "partial")
        self.assertEqual([x["target"] for x in data["answers"]], ["claude", "agy"])
        answer = data["answers"][0]
        self.assertTrue(answer["session"])
        self.assertIn("id1", answer["answer"])
        self.assertIn("job2", answer["answer"])
        self.assertIn("att3", answer["answer"])
        self.assertFalse(data["answers"][1]["ok"])
        self.assertTrue(data["answers"][1]["incomplete"])

    def test_completed_review_still_can_require_changes(self):
        p = self.run_xai("review", "--to", "codex,agy", "--require-all", "--json", cwd=self.repo(), check=0)
        outcome = json.loads(p.stdout)["outcome"]
        self.assertEqual(outcome["status"], "done")
        self.assertEqual(outcome["verdict"], "needs-attention")

    def test_plan_only_write_fails(self):
        p = self.run_xai("ask", "--to", "agy", "--write", "STUB-PLEASE", check=1)
        self.assertIn("Proceed", p.stderr)

    def test_bad_review_kept_not_counted(self):
        plugins = self.home / ".cross-ai" / "plugins"
        plugins.mkdir(parents=True)
        (plugins / "bad.py").write_text("""
def run(prompt, opts):
    return {"ok": True, "answer": '{"findings":["bad row"]}', "model": "example"}
TARGET = {"key":"bad","name":"Bad","run":run}
""")
        p = self.run_xai("review", "--to", "claude,bad", "--require-all", "--json", cwd=self.repo(), check=1)
        data = json.loads(p.stdout)
        self.assertEqual(data["outcome"]["missing"], ["bad"])
        self.assertIn("bad row", data["reviewers"][1]["raw"])
        self.assertFalse(data["reviewers"][1]["ok"])
        self.assertNotIn("Traceback", p.stderr)

    def test_progress_available_before_last_peer(self):
        plugins = self.home / ".cross-ai" / "plugins"
        plugins.mkdir(parents=True)
        flag = self.home / "release"
        (plugins / "gated.py").write_text("""
import time
from pathlib import Path
def run(prompt, opts):
    for _ in range(300):
        if (Path.home() / 'release').is_file():
            break
        time.sleep(0.05)
    return {"ok": True, "answer": 'late delivery'}
TARGET = {"key":"gated","name":"Gated","run":run}
""")
        j = self.start("ask", "--to", "gated,agy", "first")
        try:
            deadline = time.monotonic() + 12
            while time.monotonic() < deadline:
                state = json.loads(self.run_xai("status", j, "--json", check=0).stdout)
                if state["outcome"]["delivered"]:
                    break
                time.sleep(0.08)
            self.assertEqual(state["status"], "running")
            self.assertEqual(state["outcome"]["delivered"], 1)
            early = json.loads(self.run_xai("result", j, "--json", check=3).stdout)
            self.assertIn("FAKE-AGY", str(early))
        finally:
            flag.touch()
            self.wait_job(j)

    def test_out_save_failure_keeps_the_delivered_answer(self):
        job = self.start("ask", "--to", "claude,agy", "--out", str(self.home), "EMPTY-PLEASE")
        state = self.wait_job(job)
        self.assertEqual(state["status"], "partial")
        self.assertEqual(state["exit"], 1)
        p = self.run_xai("result", job, check=1)
        self.assertIn("FAKE-CLAUDE", p.stdout)
        self.assertIn("--out", p.stderr)
        self.assertNotIn("Traceback", p.stderr)
        self.run_xai("retry", job, check=2)
        self.assertEqual(len(self.calls("claude")), 1)

    def test_aborted_review_retains_visible_evidence_without_blind_replay(self):
        plugins = self.home / ".cross-ai" / "plugins"
        plugins.mkdir(parents=True)
        (plugins / "abort.py").write_text("""
import os, time
from pathlib import Path
def run(prompt, opts):
    jobs = Path.home() / '.cross-ai/jobs'
    for _ in range(400):
        if list(jobs.glob('*.progress')):
            os._exit(17)  # exit only the fake CLI worker after the other reply arrived
        time.sleep(.02)
    raise RuntimeError('expected one reply')
TARGET = {"key":"abort","name":"Abort","run":run}
""")
        job = self.start("review", "--to", "codex,abort", cwd=self.repo())
        state = self.wait_job(job)
        self.assertEqual(state["exit"], 17)
        self.assertEqual(state["status"], "partial")
        data = json.loads(self.run_xai("result", job, "--json", check=1).stdout)
        self.assertEqual(data["outcome"]["missing"], ["abort"])
        self.assertEqual(data["outcome"]["verdict"], "incomplete")
        self.assertIn("off-by-one", self.run_xai("result", job, check=1).stdout)
        log = self.home / ".cross-ai/calls.jsonl"
        self.assertTrue(log.exists(), "the completed review should be accounted for before other peers finish")
        self.assertEqual([json.loads(line)["to"] for line in log.read_text().splitlines()], ["codex"])
        self.run_xai("retry", job, check=2)
        self.assertEqual(len(self.calls("codex")), 1)

    def test_second_writer_blocked_within_git_worktree_but_reader_allowed(self):
        repo = self.repo()
        for sub in ("left", "right"):
            (repo / sub).mkdir()
        job = self.start("ask", "--to", "agy", "--write", "first", cwd=repo / "left", env_extra={"FAKE_SLEEP": "20"})
        try:
            deadline = time.monotonic() + 10
            while not self.calls("agy") and time.monotonic() < deadline:
                time.sleep(0.05)
            p = self.run_xai("ask", "--to", "claude", "--write", "next", cwd=repo / "right", check=2)
            self.assertIn("写入", p.stderr)
            self.assertFalse(self.calls("claude"))
            self.run_xai("ask", "--to", "claude", "reader", cwd=repo / "right", check=0)
        finally:
            self.run_xai("cancel", job)
            self.wait_job(job)
        self.run_xai("ask", "--to", "claude", "--write", "after", cwd=repo, check=0)


class SelectiveRetry(JobCase):
    def setUp(self):
        super().setUp()
        plugins = self.home / ".cross-ai" / "plugins"
        plugins.mkdir(parents=True)
        (plugins / "later.py").write_text("""
import json
from pathlib import Path
def run(prompt, opts):
    flag = Path.home() / "calls"
    flag.write_text((flag.read_text() if flag.exists() else '')+'x')
    if not (Path.home() / 'ready').exists():
        return {"ok":False, "error":"temporarily offline"}
    if (Path.home() / 'hold').exists():
        import time
        (Path.home() / 'sent').touch()
        for _ in range(400):
            if not (Path.home() / 'hold').exists():
                break
            time.sleep(.02)
    if (Path.home() / 'block-commit').exists():
        import os
        job = next((Path.home()/'.cross-ai/jobs').glob('*.json'))
        job.with_name(job.name + '.' + str(os.getpid()) + '.tmp').mkdir()
    if (Path.home() / 'large').exists():
        return {"ok":True, "answer":"recovered" + "x" * 70000}
    report = {"verdict":"approve", "summary":"checked", "findings":[], "missing_context":[]}
    return {"ok":True, "answer":json.dumps(report) if "<output_contract>" in prompt else "recovered"}
TARGET = {"key":"later","name":"Later","run":run}
""")

    def held_retry(self, job):
        (self.home / "hold").touch()
        (self.home / "ready").touch()
        proc = subprocess.Popen([sys.executable, str(SCRIPT), "retry", job, "--json"], env=self.env, cwd=self.home,
                                text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.addCleanup(proc.__exit__, None, None, None)
        self.addCleanup(lambda: proc.kill() if proc.poll() is None else None)
        deadline = time.monotonic() + 6
        while not (self.home / "sent").exists() and time.monotonic() < deadline:
            time.sleep(.02)
        self.assertTrue((self.home / "sent").exists())
        return proc

    def test_concurrent_retry_shows_one_live_dispatch(self):
        job = self.start("ask", "--to", "codex,later", "compare")
        self.wait_job(job)
        proc = self.held_retry(job)
        self.run_xai("retry", job, check=2)
        self.run_xai("cancel", job, check=2)  # never signal an old or unrelated process group
        status = json.loads(self.run_xai("status", job, "--json", check=0).stdout)
        self.assertEqual(status["status"], "running")
        self.assertEqual(status["outcome"]["delivered"], 1)
        self.assertIn("FAKE-CODEX", self.run_xai("result", job, "--json", check=3).stdout)
        (self.home / "hold").unlink()
        out, err = proc.communicate(timeout=8)
        self.assertEqual(proc.returncode, 0, err)
        self.assertEqual(json.loads(out)["outcome"]["status"], "done")
        self.assertEqual((self.home / "calls").read_text(), "xx")
        self.assertEqual(len(self.calls("codex")), 1)

    def test_retry_killed_after_send_never_replays_an_uncertain_charge(self):
        job = self.start("ask", "--to", "codex,later", "compare")
        self.wait_job(job)
        proc = self.held_retry(job)
        proc.kill()
        proc.communicate(timeout=8)
        (self.home / "hold").unlink()
        self.run_xai("retry", job, check=2)
        data = json.loads(self.run_xai("result", job, "--json", check=1).stdout)
        self.assertEqual(data["status"], "interrupted")
        self.assertIn("FAKE-CODEX", str(data))
        self.assertEqual((self.home / "calls").read_text(), "xx")

    def test_retry_output_save_failure_cannot_repeat_a_completed_charge(self):
        job = self.start("review", "--to", "codex,later", cwd=self.repo())
        self.wait_job(job)
        (self.home / "ready").touch()
        out = self.jobs / (job + ".out")
        out.unlink()
        out.mkdir()  # replace fails even on machines that ignore file permissions
        result = self.run_xai("retry", job, "--json", check=0)
        self.assertEqual(json.loads(result.stdout)["outcome"]["status"], "done")
        self.assertNotIn("Traceback", result.stderr)
        self.run_xai("retry", job, check=2)
        self.assertEqual((self.home / "calls").read_text(), "xx")
        data = json.loads(self.run_xai("result", job, "--json", check=0).stdout)
        self.assertIn("checked", data["stdout"])
        self.assertIn("checked", self.run_xai("result", job, check=0).stdout)

    def test_failed_final_job_record_preserves_replies_and_blocks_replay(self):
        job = self.start("ask", "--to", "codex,later", "compare")
        self.wait_job(job)
        (self.home / "ready").touch()
        (self.home / "block-commit").touch()
        p = self.run_xai("retry", job, "--json", check=1)
        self.assertNotIn("Traceback", p.stderr)
        self.assertIn("recovered", p.stdout)
        self.run_xai("retry", job, check=2)
        receipt = json.loads(self.run_xai("result", job, "--json", check=1).stdout)
        self.assertEqual(receipt["status"], "interrupted")
        self.assertEqual(receipt["outcome"]["delivered"], 2)
        self.assertIn("recovered", str(receipt["early"]))
        self.assertEqual((self.home / "calls").read_text(), "xx")

    def test_closed_output_pipe_does_not_repeat_a_completed_retry(self):
        job = self.start("ask", "--to", "codex,later", "compare")
        self.wait_job(job)
        (self.home / "ready").touch()
        (self.home / "large").touch()
        rfd, wfd = os.pipe()
        os.close(rfd)
        with os.fdopen(wfd, "w") as sink:
            p = subprocess.run([sys.executable, str(SCRIPT), "retry", job, "--json"], env=self.env, cwd=self.home,
                               text=True, stdout=sink, stderr=subprocess.PIPE, timeout=10)
        self.assertNotEqual(p.returncode, 0)
        self.assertNotIn("Traceback", p.stderr)
        self.run_xai("retry", job, check=2)
        self.assertIn("recovered", self.run_xai("result", job, check=0).stdout)
        self.assertEqual((self.home / "calls").read_text(), "xx")

    def test_retry_only_missing_reply_then_refuse_duplicate_retry(self):
        j = self.start("ask", "--to", "codex,later", "-", stdin="from stdin")
        self.assertEqual(self.wait_job(j)["status"], "partial")
        (self.home / "ready").touch()
        p = self.run_xai("retry", j, "--json", check=0)
        data = json.loads(p.stdout)
        self.assertEqual(data["outcome"]["status"], "done")
        self.assertIn("from stdin", data["answers"][0]["answer"])
        self.assertEqual(data["answers"][1]["answer"], "recovered")
        self.assertEqual(len(self.calls("codex")), 1)
        self.assertEqual((self.home / "calls").read_text(), "xx")
        self.assertEqual(json.loads(self.run_xai("status", j, "--json", check=0).stdout)["status"], "done")
        self.assertIn("recovered", self.run_xai("result", j, check=0).stdout)
        self.run_xai("retry", j, check=2)
        self.assertEqual((self.home / "calls").read_text(), "xx")

    def test_changed_diff_rejected_before_retry(self):
        repo = self.repo()
        j = self.start("review", "--to", "codex,later", cwd=repo)
        self.assertEqual(self.wait_job(j)["status"], "partial")
        (self.home / "ready").touch()
        (repo / "x.py").write_text("x = 8\n")
        self.run_xai("retry", j, check=2)
        self.assertEqual((self.home / "calls").read_text(), "x")
        (repo / "x.py").write_text("x = 7\n")
        data = json.loads(self.run_xai("retry", j, "--json", check=0).stdout)
        self.assertEqual(len(self.calls("codex")), 1)
        self.assertEqual(data["outcome"]["verdict"], "needs-attention")
        self.assertEqual(data["reviewers"][1]["review"]["verdict"], "approve")

    def test_changed_attachment_does_not_combine_incompatible_answers(self):
        doc = self.home / "brief.txt"
        doc.write_text("before")
        j = self.start("ask", "--file", "brief.txt", "--to", "claude,later", "compare")
        self.wait_job(j)
        doc.write_text("after")
        self.run_xai("retry", j, check=2)
        self.assertEqual((self.home / "calls").read_text(), "x")
        self.assertEqual(len(self.calls("claude")), 1)

    def test_never_replays_writes_or_out_paths(self):
        j = self.start("ask", "--to", "codex,later", "--out", "answer", "compare")
        self.wait_job(j)
        (self.home / "answer").write_text("edited")
        self.run_xai("retry", j, check=2)
        self.assertEqual((self.home / "answer").read_text(), "edited")
        self.assertEqual((self.home / "calls").read_text(), "x")


class Validation(unittest.TestCase):
    def test_malformed_finding_cannot_become_clean_review(self):
        good = {"severity": "high", "title": "Issue", "file": "app.py", "line_start": 5, "line_end": 7,
                "confidence": .9, "body": "Reason", "recommendation": "Fix"}
        def parsed(f):
            return cross_ai.parse_review(json.dumps({"findings": [f], "summary": "x", "verdict": "needs-attention",
                                                     "missing_context": []}))
        self.assertIsNotNone(parsed(good))
        for invalid in ["raw", {}, {"confidence": "high"}, {"confidence": True}, {"confidence": float("nan")},
                        {"line_end": "9"}, {"line_end": 1}, {"line_start": False}, {"file": []}, {"severity": "?"}]:
            with self.subTest(invalid=invalid):
                row = dict(good, **invalid) if invalid and isinstance(invalid, dict) else invalid
                self.assertIsNone(parsed(row))

    def test_duplicate_keys_surrogates_and_unknown_fields_must_not_approve(self):
        valid = {"verdict":"approve", "summary":"good", "findings":[], "missing_context":[]}
        raw = json.dumps(valid)
        self.assertIsNotNone(cross_ai.parse_review(raw))
        for payload in [raw.replace('"findings":', '"findings":["lost"],"findings":'),
                        json.dumps(dict(valid, summary=chr(0xd800))), json.dumps(dict(valid, warnings=["lost"])),
                        json.dumps([valid]), json.dumps(dict(valid, missing_context=[""]))]:
            with self.subTest(payload=payload):
                self.assertIsNone(cross_ai.parse_review(payload))

    def test_prune_skips_retry_in_progress(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(cross_ai, "JOBS", Path(tmp)), \
                mock.patch.object(cross_ai, "KEEP_JOBS", 1):
            old = Path(tmp) / "01.json"
            old.write_text(json.dumps({"status":"partial"}))
            (Path(tmp) / "02.json").write_text(json.dumps({"status":"done"}))
            with cross_ai.xc.locked(old.with_suffix(".retry-lock")) as locked:
                self.assertTrue(locked)
                cross_ai.prune_jobs()
                self.assertTrue(old.exists())
            cross_ai.prune_jobs()
            self.assertFalse(old.exists())

    def test_non_git_ancestor_and_separate_linked_worktrees(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(cross_ai.xc, "data_dir", return_value=Path(tmp)):
            root = Path(tmp) / "main"
            sub = root / "sub"
            sub.mkdir(parents=True)
            lock = cross_ai.delivery.workspace_lock
            with lock(sub) as one, lock(root) as two:
                self.assertTrue(one)
                self.assertFalse(two)
            (root / ".git").mkdir()
            (sub / ".git").write_text("gitdir: ../.git/worktrees/sub")
            with lock(sub) as one, lock(root) as two:
                self.assertTrue(one and two)

    def test_nearby_lines_are_not_consensus(self):
        x = {"file": ".config", "line_start": 12, "title": "broken logic"}
        self.assertFalse(cross_ai._overlap(x, dict(x, title="typo", line_start=10)))
        self.assertFalse(cross_ai._overlap(x, dict(x, file="config")))
        self.assertTrue(cross_ai._overlap(x, dict(x, file="./.config")))

    def test_prune_never_removes_live_or_unknown_jobs(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(cross_ai, "JOBS", Path(tmp)), \
                mock.patch.object(cross_ai, "KEEP_JOBS", 2):
            for i, state in enumerate(["running", "waiting", "done", "done", "done", "done"]):
                (Path(tmp) / f"{i}.json").write_text(json.dumps({"status": state, "pid": os.getpid()}))
            (Path(tmp) / "2.progress").write_text("{}")
            cross_ai.prune_jobs()
            self.assertTrue((Path(tmp) / "0.json").is_file())
            self.assertTrue((Path(tmp) / "1.json").is_file())
            self.assertFalse((Path(tmp) / "2.progress").exists())
            self.assertFalse((Path(tmp) / "2.json").is_file())
            self.assertTrue((Path(tmp) / "5.json").is_file())


class PeerPriority(SyncBase):
    def test_current_repo_first_overflow_unsent_not_marked_done(self):
        self.config({"inject_max_items": 1})
        first, second, last = self.run_lib("""
            folder = mod.CHATS / "claude"
            folder.mkdir(parents=True)
            repo = Path.home() / 'project two'
            (repo / '.git').mkdir(parents=True)
            state = {}
            for i, (title, cwd) in enumerate([('other-chat', '/other'), ('desired-chat', (repo/'src').as_uri())]):
                fn = f'{i}.md'
                (folder/fn).touch()
                state[str(i)] = dict(file=fn, cwd=cwd, mtime=time.time() - i * 15, title=title)
            mod.write_json(mod.STATE, {'Claude':state})
            def turn():
                return mod.hook_context('codex','prompt',{'session_id':'one', 'cwd':str(repo/'lib')},sync=False) or ''
            print(json.dumps([turn(), turn(), turn()]))
        """)
        self.assertIn("desired-chat", first)
        self.assertNotIn("other-chat", first)
        self.assertIn("other-chat", second)
        self.assertNotIn("desired-chat", second)
        self.assertFalse(last)
