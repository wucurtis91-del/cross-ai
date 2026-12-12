"""Cross-client team contracts. All vendors are test executables in a temporary HOME."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "skills/cross-ai/scripts/cross_ai.py"
FAKES = ROOT / "tests/fake_bin"


class TeamCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.project = self.home / "example"
        self.project.mkdir()
        self.data = self.home / ".cross-ai"
        self.log = self.home / "log"
        self.env = dict(HOME=str(self.home), CROSS_AI_HOME=str(self.data), CODEX_HOME=str(self.home / ".codex"),
                        PATH=os.pathsep.join(map(str, (FAKES, Path(sys.executable).parent, "/usr/bin", "/bin"))),
                        CROSS_AI_ORCA="off", FAKE_PROMPTS=str(self.log), LANG="en_US.UTF-8", GIT_CONFIG_NOSYSTEM="1")

    def call(self, *args, code=0, env=None, stdin=None, cwd=None):
        p = subprocess.run([sys.executable, str(SCRIPT), "team", *args, "--json"], env=dict(self.env, **(env or {})),
                           cwd=cwd or self.project, text=True, input=stdin, capture_output=True, timeout=40)
        self.assertEqual(p.returncode, code, (args, p.stdout, p.stderr))
        if code == 2:
            self.assertNotIn("Traceback", p.stderr)
            return p.stderr
        return json.loads(p.stdout)

    def create(self, *args):
        return self.call("create", "--from", "codex", *args)["id"]

    def graph(self, tasks, *args, **kw):
        p = self.home / "plan.json"
        p.write_text(json.dumps({"goal": "example", "tasks": tasks}))
        return self.call("create", "--from", "codex", "--file", str(p), *args, **kw)

    def prompts(self):
        return [json.loads(row) for row in self.log.read_text().splitlines()] if self.log.exists() else []


class Planning(TeamCase):
    def test_preview_is_free_and_does_not_create_state(self):
        plan = self.call("plan", "--from", "codex", "--mode", "council", "选一种实现")
        self.assertEqual([t["owner"] for t in plan["tasks"][:2]], ["claude", "agy"])
        self.assertEqual(len(plan["tasks"]), 5)
        self.assertGreater(plan["estimate"], 100000)
        self.assertFalse((self.data / "teams").exists())
        self.assertEqual(self.prompts(), [])

    def test_auto_decomposition_is_read_only_until_explicitly_selected(self):
        plan = self.call("plan", "--from", "claude", "实现登录和添加自动测试")
        self.assertTrue(all(t["kind"] == "ask" for t in plan["tasks"]))
        self.assertNotEqual(plan["tasks"][0]["prompt"], plan["tasks"][1]["prompt"])
        self.assertEqual(set(t["owner"] for t in plan["tasks"]), {"codex", "agy"})

    def test_validate_graph_before_writing_or_launching(self):
        for tasks in ([{"id": "a", "owner": "claude", "needs": ["b"]}],
                      [{"id": "a", "owner": "claude", "needs": ["b"]}, {"id": "b", "owner": "agy", "needs": ["a"]}],
                      [{"id": "../a", "owner": "claude"}],
                      [{"id": "a", "owner": "claude"}, {"id": "a", "owner": "agy"}],
                      [{"id": "a", "owner": "codex"}],
                      [{"id": "a", "kind": "write", "owner": "agy", "paths": ["../oops"]}],
                      [{"id": "a", "owner": "agy", "command": ["echo"]}]):
            self.graph(tasks, code=2)
        self.assertFalse((self.data / "teams").exists())
        self.assertEqual(self.prompts(), [])

    def test_new_run_handoff_and_island_are_local_and_minimal(self):
        key = "sk-ant-" + "x" * 32
        run = self.create("--to", "agy", "demo " + key)
        self.assertRegex(run, r"^t-[a-f0-9]+$")
        root = self.data / "teams" / run
        snap = json.loads((root / "island.json").read_text())
        self.assertEqual(snap["status"], "planned")
        self.assertEqual(snap["total"], 1)
        self.assertNotIn("prompt", snap["tasks"][0])
        self.assertNotIn(key, "".join(f.read_text() for f in root.glob("*.json")))
        self.assertEqual(root.stat().st_mode & 0o077, 0)
        self.assertEqual(self.call("list")["runs"][0]["id"], run)
        self.assertEqual(self.call("handoff", run)["id"], run)
        self.assertEqual(self.call("status", run)["project"], "example")
        self.call("status", "../../example", code=2)
        self.call("run", run, env={"CROSS_AI_DEPTH": "1"}, code=2)
        self.assertEqual(self.prompts(), [])

    def test_question_stops_only_dependent_tasks_and_replies_are_durable(self):
        run = self.graph([{"id": "a", "owner": "agy"}, {"id": "b", "owner": "claude", "needs": ["a"]}])["id"]
        m = self.call("ask", run, "--sender", "a", "What colour?")
        self.assertEqual(self.call("status", run)["tasks"][0]["status"], "waiting")
        self.assertEqual(self.call("inbox", run)["messages"][0]["id"], m["id"])
        self.call("ack", run, m["id"])
        self.assertEqual(self.call("status", run)["tasks"][0]["status"], "waiting")
        self.call("reply", run, m["id"], "blue")
        self.call("reply", run, m["id"], "red", code=2)
        self.assertEqual(self.call("inbox", run, "--to", "a")["messages"][0]["body"], "blue")
        self.assertEqual(self.call("status", run)["tasks"][0]["status"], "ready")
        self.call("send", run, "--to", "b", "See A")
        self.assertEqual(self.call("inbox", run, "--to", "b")["messages"][0]["body"], "See A")

    def test_coordinator_switch_and_same_vendor_roles_require_no_new_login(self):
        run = self.graph([{"id": "a", "owner": "agy"}, {"id": "b", "owner": "agy"}])["id"]
        new = self.call("takeover", run, "--from", "claude")
        self.assertEqual(new["coordinator"], "claude")
        self.assertEqual(self.call("status", run)["coordinator"], "claude")
        self.call("takeover", run, "--from", "agy", code=2)
        self.assertFalse(self.prompts())



class Execution(TeamCase):
    def setUp(self):
        super().setUp()
        self.bin = self.home / "bin"
        self.bin.mkdir()
        self.env["PATH"] = str(self.bin) + os.pathsep + self.env["PATH"]
        self.env["TEAM_TRACE"] = str(self.home / "trace")
        for name in ("claude", "agy"):
            f = self.bin / name
            f.write_text("""#!/usr/bin/env python3
from pathlib import Path
import os,sys,time,json
name=Path(sys.argv[0]).name
if '--help' in sys.argv:
    print('ok')
    sys.exit()
key=os.environ['CROSS_AI_TEAM_TASK']
if 'GIT_DIR' in os.environ or 'GIT_INDEX_FILE' in os.environ:
    (Path.home()/'inherited-git').touch()
prompt = sys.stdin.read() if name == 'claude' else next(a[8:] for a in sys.argv if a.startswith('--print='))
with Path(os.environ['TEAM_TRACE']).open('a') as log:
    print(json.dumps([key,os.getcwd(),prompt,os.environ['CROSS_AI_DEPTH']]),file=log)
if os.getenv("SLOW")==key: time.sleep(4)
if os.getenv('ASK') == key: text='CROSS_AI_QUESTION: Which port?'
elif os.getenv('FAIL') == key: text=''
elif '<output_contract>' in prompt:
    verdict='needs-attention' if os.getenv('REJECT') else 'approve'
    text=json.dumps(dict(verdict=verdict,summary='reviewed',findings=[],missing_context=[]))
else:
    if 'accept-edits' in sys.argv or 'acceptEdits' in sys.argv:
        if os.getenv('WRITE')!='skip':
            Path(key+'.txt').write_text(('fixed' if 'FIX_REQUEST' in prompt and not os.getenv('SAME') else key)+'\\\\n')
    text='answer-'+key
print(json.dumps(dict(status='SUCCESS',response=text,result=text,is_error=False,usage={'total_tokens':16})))
""")
            f.chmod(0o700)

    def trace(self):
        f = Path(self.env["TEAM_TRACE"])
        return [json.loads(row) for row in f.read_text().splitlines()] if f.exists() else []

    def git(self):
        for args in (["init", "-q"], ["-c", "user.email=t@example.com", "-c", "user.name=test", "commit",
                                       "--allow-empty", "-qm", "base"]):
            subprocess.run(["git", *args], env=self.env, cwd=self.project, check=True)

    def test_task_level_retry_does_not_repeat_successful_peer(self):
        run = self.create("--max-calls", "3", "analyse")
        self.assertEqual(self.call("run", run, env={"FAIL": "task2"}, code=1)["status"], "partial")
        self.assertEqual(self.call("resume", run, code=1)["calls"], 2)
        fixed = self.call("resume", run, "--retry", "task2")
        self.assertEqual((fixed["calls"], fixed["status"]), (3, "done"))
        self.assertEqual(sorted(x[0] for x in self.trace()), ["task1", "task2", "task2"])
        self.assertNotEqual(*[a["dispatch"] for a in fixed["tasks"][1]["attempts"]])

    def test_council_blind_second_round_then_final_synthesis(self):
        run = self.create("--mode", "council", "choose")
        s = self.call("run", run)
        self.assertEqual((s["calls"], s["status"]), (5, "done"))
        prompts = {k: p for k, _, p, _ in self.trace()}
        self.assertNotIn("answer-p2", prompts["p1"])
        self.assertIn("answer-p2", prompts["ballot1"])
        self.assertIn("answer-p1", prompts["ballot2"])
        self.assertIn("answer-ballot1", prompts["verdict"])
        self.assertIn("answer-ballot2", prompts["verdict"])
        self.assertEqual(self.trace()[-1][0], "verdict")
        self.assertEqual(set(line[-1] for line in self.trace()), {"1"})
        self.assertIn("answer-verdict", Path(s["tasks"][-1]["artifact"]).read_text())
        self.assertEqual(self.call("resume", run)["calls"], 5)

    def test_limited_calls_suspend_work_until_explicit_top_up(self):
        run = self.create("--max-calls", "1", "--parallel", "2", "discuss")
        state = self.call("run", run, code=1)
        self.assertEqual(state["calls"], 1)
        self.assertEqual(len(self.trace()), 1)
        self.assertEqual(self.call("resume", run, "--add-calls", "1")["status"], "done")
        self.assertEqual(len(self.trace()), 2)

    def test_tokens_and_stale_quota_prevent_dispatch(self):
        for limits in (("--max-tokens", "5"), ("--min-quota", "20")):
            run = self.create("--to", "agy", *limits, "demo")
            s = self.call("run", run, code=1)
            self.assertEqual(s["status"], "blocked")
            self.assertEqual(self.trace(), [])

    def test_budget_waits_for_a_fresh_reading_after_reset(self):
        from datetime import datetime, timedelta, timezone
        now = datetime.now(timezone.utc)
        path = self.data / "quota" / "claude.json"
        path.parent.mkdir(parents=True)
        usage = {"fetched_at": (now - timedelta(seconds=30)).isoformat(),
                 "windows": [{"name": "5h", "remaining_percent": 1,
                              "resets_at_iso": (now - timedelta(seconds=5)).isoformat()},
                             {"name": "weekly", "remaining_percent": 80}]}
        path.write_text(json.dumps(usage))
        run = self.create("--to", "claude", "--min-quota", "20", "demo")
        first = self.call("run", run, code=1)
        self.assertEqual((first["calls"], first["status"]), (0, "blocked"))
        self.assertEqual(self.trace(), [])
        usage.update(fetched_at=now.isoformat())
        usage["windows"][0].update(remaining_percent=93, resets_at_iso=(now + timedelta(hours=5)).isoformat())
        path.write_text(json.dumps(usage))
        self.assertEqual(self.call("resume", run)["status"], "done")
        self.assertEqual(len(self.trace()), 1)

    def test_asks_suspend_only_originating_worker(self):
        run = self.create("--max-calls", "3", "feature")
        s = self.call("run", run, env={"ASK": "task1"}, code=1)
        self.assertEqual([t["status"] for t in s["tasks"]], ["waiting", "done"])
        self.call("reply", run, s["tasks"][0]["question"], "port 4211")
        self.assertEqual(self.call("resume", run)["status"], "done")
        self.assertIn("port 4211", self.trace()[-1][2])

    def test_gate_is_closed_until_coordinator_records_a_decision(self):
        run = self.graph([{"id":"approval", "kind":"gate"}, {"id":"a","owner":"agy","needs":["approval"]}])["id"]
        self.assertEqual(self.call("run", run, code=1)["status"], "blocked")
        self.assertEqual(self.trace(), [])
        self.call("resolve", run, "approval", "go ahead")
        self.assertEqual(self.call("resume", run)["status"], "done")
        self.assertIn("go ahead", self.trace()[0][2])

    def test_timeout_and_background_cancel_do_not_leave_live_claims(self):
        run = self.create("--to", "agy", "--timeout", "1", "demo")
        self.assertEqual(self.call("run", run, env={"SLOW":"task1"}, code=1)["status"], "failed")
        run = self.create("--to", "claude", "demo")
        self.call("run", run, "--background", env={"SLOW":"task1"})
        for _ in range(40):
            if len(self.trace()) > 1:
                break
            time.sleep(0.1)
        self.assertEqual(len(self.trace()), 2)
        self.call("resume", run, code=2)
        self.call("cancel", run)
        for _ in range(40):
            s = self.call("status", run)
            if s["status"] != "running":
                break
            time.sleep(0.1)
        self.assertEqual(s["status"], "cancelled")
        self.assertNotIn("running", [t["status"] for t in s["tasks"]])

    def test_retry_limit_and_write_permission(self):
        run = self.create("--to", "agy", "--retries", "1", "--max-calls", "4", "feature")
        s = self.call("run", run, env={"FAIL":"task1"}, code=1)
        self.assertEqual(s["calls"], 2)
        run = self.create("--mode", "build", "--to", "agy", "--retries", "2", "--max-calls", "4", "make")
        self.call("run", run, code=2)
        self.assertEqual(len(self.trace()), 2)
        s = self.call("run", run, "--write", env={"WRITE":"skip"}, code=1)
        self.assertEqual(s["calls"], 1)
        self.assertNotEqual(s["status"], "done")

    def test_real_git_parallel_writes_tests_and_review_are_bound_to_candidate(self):
        self.git()
        run = self.create("--mode", "build", "--reviewer", "agy", "add feature")
        s = self.call("run", run, "--write", "--check", "python3 -c 'import os; assert os.path.isfile(\"task2.txt\")'")
        self.assertEqual([t["status"] for t in s["tasks"]], ["done"] * 5)
        self.assertEqual(len(set(line[1] for line in self.trace())), 3)
        self.assertFalse((self.project / "task2.txt").exists())
        self.assertEqual(s["tasks"][2]["output"]["revision"], s["tasks"][3]["verified"])
        self.assertEqual(s["tasks"][4]["reviewed"], s["tasks"][3]["verified"])
        self.assertTrue(Path(s["tasks"][2]["artifact"]).is_file())
        self.call("cleanup", run)
        self.assertTrue(Path(s["tasks"][2]["artifact"]).is_file())

    def test_failure_is_returned_to_owner_and_tests_run_again(self):
        self.git()
        run = self.create("--mode", "build", "--to", "claude", "--fix-rounds", "1", "--max-calls", "2", "fix")
        check = "python3 -c 'assert \"fixed\" in open(\"task1.txt\").read()'"
        s = self.call("run", run, "--write", "--check", check)
        self.assertEqual((s["status"], s["calls"], s["fixes"]), ("done", 2, 1))
        self.assertEqual([line[0] for line in self.trace()], ["task1", "task1"])
        self.assertIn("FIX_REQUEST", self.trace()[1][2])
        self.assertEqual(len(s["tasks"][-1]["attempts"]), 2)

    def test_race_keeps_candidates_separate_and_requires_a_choice(self):
        self.git()
        run = self.create("--mode", "race", "alternative")
        s = self.call("run", run, "--write", "--check", "true", code=1)
        self.assertEqual(s["status"], "blocked")
        self.call("select", run, "task1", "--reason", "smaller diff")
        self.assertEqual(self.call("resume", run)["status"], "done")
        self.assertEqual(self.call("status", run)["tasks"][-1]["output"]["files"], ["task1.txt"])
        self.assertEqual(len(self.trace()), 2)

    def test_unverified_is_never_done_and_no_automatic_git_writes(self):
        run = self.create("--mode", "build", "--to", "agy", "create a file")
        s = self.call("run", run, "--write", code=1)
        self.assertEqual(s["status"], "blocked")
        self.assertEqual(self.call("resume", run, "--check", "true")["status"], "done")
        self.assertEqual(list(self.project.iterdir()), [])


    def test_status_does_not_acknowledge_or_export_private_messages(self):
        run = self.create("--to", "agy", "goal")
        self.call("send", run, "--sender", "task1", "raw/private/message")
        first = self.call("status", run, "--brief")
        self.assertNotIn("raw/private/message", json.dumps(first))
        self.assertEqual(first["unread"], 1)
        self.assertEqual(self.call("status", run, "--brief")["unread"], 1)
        self.call("inbox", run, env={"CROSS_AI_TEAM_ID": run, "CROSS_AI_DEPTH": "1",
                  "CROSS_AI_TEAM_TASK":"task1", "CROSS_AI_DISPATCH":"bogus"}, code=2)

    def test_declared_scopes_clash_before_any_write(self):
        self.graph([{"id":"a","owner":"claude","kind":"write","paths":["src/**"]},
                    {"id":"b","owner":"agy","kind":"write","paths":["src/file.py"]}], code=2)
        self.assertFalse(self.trace())

    def test_reassign_waiting_work_before_takeover(self):
        run = self.create("demo")
        self.call("assign", run, "task1", "--to", "agy")
        state = self.call("takeover", run, "--from", "claude")
        self.assertEqual(state["coordinator"], "claude")
        self.assertEqual(self.call("resume", run)["status"], "done")
        self.call("assign", run, "task1", "--to", "codex", code=2)

    def test_no_op_repair_cannot_keep_claiming_new_outputs(self):
        self.git()
        run = self.create("--mode", "build", "--to", "agy", "--fix-rounds", "2", "--max-calls", "3", "fix")
        s = self.call("run", run, "--write", "--check", "false", env={"SAME":"1"}, code=1)
        self.assertEqual(s["calls"], 2)
        self.assertEqual(s["used_tokens"], 32)
        self.assertEqual(s["tasks"][0]["attempts"][-1]["tokens"], 16)
        self.assertEqual(s["tasks"][0]["status"], "failed")

    def test_ci_failure_targets_author_and_invalidates_old_checks(self):
        self.git()
        run = self.create("--mode","build","--to","claude","--max-calls","2","build")
        done = self.call("run", run, "--write", "--check", "true")
        sha = done["tasks"][-1]["verified"]
        self.call("ci", run, "--revision", "a"*40, code=2)
        fake = self.bin / "gh"
        fake.write_text("#!/usr/bin/env python3\nimport json\nprint(json.dumps(" + repr(
            {"total_count":1, "check_runs":[dict(id=42,head_sha=sha,name="unit",status="completed",conclusion="failure")]}) + "))\n")
        fake.chmod(0o700)
        bad = self.call("ci", run, "--revision", sha, code=1)
        self.assertEqual(bad["ci"]["status"], "failed")
        self.assertNotEqual(bad["status"], "done")
        self.assertEqual(self.call("inbox", run, "--to", "task1")["messages"][0]["kind"], "ci")
        done = self.call("resume", run, "--write", "--check", "true")
        self.assertNotEqual(done["tasks"][-1]["verified"], sha)
        self.assertFalse(done.get("ci"))
        self.assertEqual(done["prior_ci"]["revision"], sha)
        self.assertIn("FIX_REQUEST", self.trace()[-1][2])

    def test_changed_candidate_refuses_resume_and_does_not_spend_a_call(self):
        self.git()
        run = self.create("--mode","build","--to","claude","build")
        s = self.call("run", run, "--write", code=1)
        (Path(s["tasks"][1]["output"]["cwd"]) / "new").write_text("changed")
        self.call("resume", run, "--check", "true", code=2)
        self.assertEqual(len(self.trace()), 1)

    def test_only_a_matching_workspace_gets_a_short_team_handoff(self):
        run = self.create("do not embed this private sentence")
        sync = ROOT / "sync"
        code = ("import sys;sys.path.insert(0,sys.argv[1]);import ai_sync as a;"
                "print(a.hook_context('claude','prompt',{'session_id':'demo','cwd':sys.argv[2]},sync=False))")
        def hook(cwd):
            return subprocess.check_output([sys.executable, "-I", "-c", code, str(sync), str(cwd)],
                                           cwd=self.home, text=True, env=self.env)
        self.assertNotIn(run, hook(self.home))
        match = hook(self.project)
        self.assertIn(run, match)
        self.assertNotIn("private sentence", match)
        self.assertNotIn(run, hook(self.project))
        self.call("takeover", run, "--from", "claude", "--swap")
        change = hook(self.project)
        self.assertIn(run, change)
        self.assertIn("claude", change)
        self.assertIn("relay", change)
        self.assertNotIn("private sentence", change)
        self.assertNotIn(run, hook(self.project))

    def test_interrupted_dispatch_needs_explicit_recovery_and_read_only_status_preserves_history(self):
        run = self.create("--to", "agy", "job")
        path = self.data/"teams"/run/"run.json"
        s = json.loads(path.read_text())
        s.update(status="running",pid=0)
        s["tasks"][0].update(status="running",attempts=[{"dispatch":"lost"}])
        path.write_text(json.dumps(s))
        self.assertEqual(self.call("status", run)["status"], "interrupted")
        self.assertEqual(self.call("resume", run, code=1)["status"], "failed")
        self.assertFalse(self.trace())
        self.assertEqual(self.call("resume", run,"--retry","task1")["status"], "done")


    def test_reply_to_a_live_worker_never_releases_its_claim_early(self):
        run = self.create("--to","agy","--max-calls","2","slow")
        self.call("run", run, "--background", env={"SLOW":"task1"})
        try:
            for _ in range(50):
                if self.trace():
                    break
                time.sleep(.05)
            s = self.call("status", run)
            t = s["tasks"][0]
            child = {"CROSS_AI_DEPTH":"1", "CROSS_AI_TEAM_ID":run, "CROSS_AI_TEAM_TASK":"task1",
                     "CROSS_AI_DISPATCH":t["dispatch"]}
            msg = self.call("ask", run, "question?", env=child)
            self.call("reply", run, msg["id"], "yes")
            self.assertEqual(self.call("status",run)["tasks"][0]["status"],"running")
            self.assertEqual(len(self.trace()), 1)
            self.assertEqual(self.call("inbox",run,env=child)["messages"][0]["body"],"yes")
        finally:
            self.call("cancel",run)
            self.call("status",run,"--wait","5")

    def test_unresolved_ci_cannot_be_made_green_via_resume(self):
        self.git()
        run = self.create("--mode","build","feature")
        s = self.call("run",run,"--write","--check","true")
        sha = s["tasks"][-1]["verified"]
        fake = self.bin/"gh"
        fake.write_text("#!/usr/bin/env python3\nimport json\nprint(json.dumps(" + repr(
            {"total_count":1, "check_runs":[dict(id=32,head_sha=sha,name="unit",status="completed",conclusion="failure")]}) + "))\n")
        fake.chmod(0o700)
        self.call("ci",run,"--revision",sha,code=1)
        self.call("resume",run,code=2)
        self.assertEqual(self.call("status",run)["status"],"blocked")

    def test_dry_run_review_must_not_expose_untrusted_additional_argv(self):
        run = self.create("--mode", "review", "--to", "agy", "check")
        self.call("run",run,"--check","touch malicious",code=2)
        self.assertEqual(self.trace(), [])
        self.assertFalse((self.project/"malicious").exists())

    def test_conflict_resolution_is_bound_to_active_dispatch(self):
        run = self.create("--to", "agy", "request")
        self.call("run", run)
        self.call("send",run,"--to","lead","--sender","task1","late",env={
            "CROSS_AI_TEAM_ID":run,"CROSS_AI_TEAM_TASK":"task1","CROSS_AI_DEPTH":"1","CROSS_AI_DISPATCH":"other"},code=2)
        self.call("assign",run,"task1","--to","claude",code=2)
        self.assertEqual(self.call("inbox",run)["messages"],[])

    def test_no_shell_is_invoked_when_a_worker_asks_for_an_external_action(self):
        run = self.create("--mode","build","--to","agy","demo")
        bad = self.call("run",run,"--write","--check","false",code=1)
        self.assertNotEqual(bad["status"], "done")
        fixed = self.call("resume",run,"--retry","verify","--check","true")
        self.assertEqual(len(self.trace()),1)
        self.assertEqual(fixed["status"], "done")


    def test_lost_coordinator_can_be_cancelled_without_restarting(self):
        run = self.create("--to","agy","check")
        f = self.data / "teams" / run / "run.json"
        s = json.loads(f.read_text())
        s.update(status="running",pid=0)
        f.write_text(json.dumps(s))
        self.assertEqual(self.call("cancel",run)["status"],"cancelled")
        self.call("resume",run,code=2)
        self.assertEqual(len(self.trace()),0)

    def test_failed_delivery_keeps_messages_unacknowledged(self):
        run = self.create("--to","agy","--max-calls","2","check")
        self.call("send",run,"--to","task1","please verify twice")
        self.call("run",run,env={"FAIL":"task1"},code=1)
        self.assertEqual(len(self.call("inbox",run,"--to","task1")["messages"]),1)
        self.call("resume",run,"--retry","task1")
        self.assertIn("please verify twice", self.trace()[-1][-2])
        self.assertFalse(self.call("inbox",run,"--to","task1")["messages"])

    def test_no_partial_review_context_is_silently_dropped(self):
        self.git()
        (self.project/"x").write_text("one")
        run = self.create("--to","agy","--mode","review","a" * 7000)
        self.call("send",run,"--to","review1","this cannot be silently truncated")
        self.call("run",run)
        self.assertIn("this cannot be silently truncated",self.trace()[0][2])


    def test_runner_does_not_export_parent_git_index_to_workers(self):
        run = self.create("--to","agy","job")
        self.call("run",run,env={"GIT_DIR":"/bad","GIT_INDEX_FILE":"/bad-index"})
        self.assertFalse((self.home/"inherited-git").exists())

    def test_readonly_run_never_silently_reuses_old_approvals(self):
        self.git()
        run = self.create("--mode","build","--to","agy","--reviewer","claude","--max-calls","3","job")
        s = self.call("run",run,"--write","--check","true",env={"REJECT":"1"},code=1)
        self.assertEqual(s["tasks"][-1]["status"],"failed")
        self.assertNotEqual(s["verdict"],"verified")
        s = self.call("resume",run,"--retry","inspect")
        self.assertEqual(s["verdict"],"verified")
        self.assertEqual([r[0] for r in self.trace()], ["task1","inspect","inspect"])

    def test_unknown_large_context_blocks_one_task_without_claiming_or_charging(self):
        run = self.create("--to","agy","--mode","review","审"*12000)
        for _ in range(6):
            self.call("send",run,"--to","review1","信"*4000)
        s = self.call("run",run,code=1)
        self.assertEqual(s["calls"],0)
        self.assertEqual(s["status"],"blocked")
        self.assertFalse(self.trace())

    def test_team_requires_explicit_reassignment_before_switching_cli(self):
        run = self.create("--to","agy","job")
        self.call("run",run,env={"CLAUDECODE":"1"},code=2)
        self.assertFalse(self.trace())
        self.call("takeover",run,"--from","claude")
        self.assertEqual(self.call("resume",run,env={"CLAUDECODE":"1"})["status"],"done")

    def test_pending_and_unknown_remote_checks_cannot_be_called_verified(self):
        self.git()
        run = self.create("--mode", "build", "--to", "agy", "ship")
        done = self.call("run", run, "--write", "--check", "true")
        sha = done["tasks"][-1]["verified"]
        fake = self.bin / "gh"
        for step, conclusion, expected in [("in_progress", None, "pending"),
                                            ("completed", "neutral", "unknown"),
                                            ("completed", "success", "passed")]:
            checks = {"total_count": 1, "check_runs": [dict(id=9, head_sha=sha, name="build",
                                                            status=step, conclusion=conclusion)]}
            fake.write_text("#!/usr/bin/env python3\nprint(" + repr(json.dumps(checks)) + ")\n")
            fake.chmod(0o700)
            passed = expected == "passed"
            status = self.call("ci", run, "--revision", sha, code=0 if passed else 1)
            self.assertEqual(status["status"], "done" if passed else "blocked")
            self.assertEqual(status["verdict"], "verified" if passed else "incomplete")
            snap = json.loads((self.data / "teams" / run / "island.json").read_text())
            self.assertEqual(snap["ci_status"], expected)
            self.assertEqual(self.call("handoff", run)["ci_status"], expected)
            if not passed:
                self.call("resume", run, code=2)
                self.assertIn(sha, self.call("status", run)["reason"])
        self.assertEqual(len(self.trace()), 1)

    def test_unanswered_questions_survive_ack_and_multiple_replies(self):
        run = self.create("check")
        msg1 = self.call("ask", run, "--sender", "task1", "Ready?")
        msg2 = self.call("ask", run, "--sender", "task2", "Ports?")
        self.call("ack", run, msg1["id"])
        snapshot = self.data / "teams" / run / "island.json"
        info = json.loads(snapshot.read_text())
        self.assertEqual(info["unread"], 1)
        self.assertEqual(info.get("unresolved_count"), 2)
        self.assertTrue(info["tasks"][0]["question_pending"])
        self.call("reply", run, msg2["id"], "9090")
        self.assertEqual(self.call("status", run, "--brief")["unresolved_count"], 1)
        view = self.cli_text("handoff", run)
        self.assertIn(msg1["id"], view)
        self.assertNotIn(msg2["id"], view)
        self.call("reply", run, msg1["id"], "yes")
        self.assertEqual(json.loads(snapshot.read_text())["unresolved_count"], 0)

    def cli_text(self, *argv):
        return subprocess.check_output([sys.executable, str(SCRIPT), "team", *argv],
                                       env=self.env, cwd=self.project, text=True)

    def test_preview_has_no_reusable_id_and_brief_has_verdict_and_owner(self):
        self.assertNotRegex(self.cli_text("plan", "--from", "codex", "plan"), r"t-[0-9a-f]{14}")
        run = self.create("--to", "agy", "check")
        self.call("run", run)
        self.call("send", run, "--sender", "task1", "Check the attached report")
        summary = self.cli_text("status", run, "--brief")
        self.assertIn("codex", summary)
        self.assertIn("delivered", summary)
        self.assertIn("1/1", summary)
        self.assertIn("1 未读", summary)
        self.assertIn("delivered", self.cli_text("list"))
        self.assertNotIn("Check the attached report", summary)

    def test_interrupted_status_and_list_agree_without_writing_on_read(self):
        run = self.create("--to", "agy", "job")
        folder = self.data / "teams" / run
        for f in ("island.json", "run.json"):
            path = folder / f
            state = json.loads(path.read_text())
            state.update(status="running", pid=0)
            path.write_text(json.dumps(state))
        snapshots = [p.read_bytes() for p in (folder / "island.json", folder / "run.json")]
        self.assertEqual(self.call("list")["runs"][0]["status"], "interrupted")
        self.assertEqual(self.call("handoff", run)["status"], "interrupted")
        self.assertEqual(snapshots, [p.read_bytes() for p in (folder / "island.json", folder / "run.json")])


    def test_retry_preserves_interrupted_draft_and_does_not_rerun_the_other_writer(self):
        self.git()
        fake = self.bin / "claude"
        fake.write_text(fake.read_text().replace("if os.getenv('ASK') == key:", """if os.getenv('DRAFT'):
    Path(key + '.txt').write_text('original interrupted draft')
    sys.exit(1)
if os.getenv('ASK') == key:"""))
        run = self.create("--mode", "build", "--max-calls", "3", "split")
        first = self.call("run", run, "--write", "--check", "true", code=1, env={"DRAFT": "1"})
        self.assertEqual(first["tasks"][0]["status"], "failed")
        fixed = self.call("resume", run, "--retry", "task1", "--write", "--check", "true")
        t = fixed["tasks"][0]
        self.assertTrue(t.get("draft"))
        self.assertEqual(t["draft"], t["attempts"][-1]["draft"])
        self.assertEqual((Path(t["draft"]) / "files/task1.txt").read_text(), "original interrupted draft")
        self.assertEqual(first["tasks"][1]["output"], fixed["tasks"][1]["output"])
        self.assertFalse((self.project / "task1.txt").exists())
        self.assertIn(t["draft"], self.cli_text("handoff", run))

    def test_repair_compares_content_after_an_empty_commit(self):
        self.git()
        fake = self.bin / "agy"
        fake.write_text(fake.read_text().replace("if os.getenv('ASK') == key:", """if 'FIX_REQUEST' in prompt:
    import subprocess
    subprocess.run(['git', '-c', 'user.email=t@example.invalid', '-c', 'user.name=Test',
                    'commit', '--allow-empty', '-qm', 'retry'], check=True)
    text='Retried'
elif os.getenv('ASK') == key:"""))
        run = self.create("--mode", "build", "--to", "agy", "--fix-rounds", "2", "--max-calls", "3", "fix")
        state = self.call("run", run, "--write", "--check", "false", code=1)
        self.assertEqual(state["calls"], 2)
        self.assertEqual(state["tasks"][0]["status"], "failed")
        self.assertEqual(state["tasks"][0]["attempts"][-1]["tokens"], 16)

    def test_retry_after_a_failed_fix_keeps_the_original_evidence(self):
        self.git()
        run = self.create("--mode", "build", "--to", "agy", "--fix-rounds", "1", "--max-calls", "3", "fix")
        check = "python3 -c 'assert \"fixed\" in open(\"task1.txt\").read(), \"reason-for-repair\"'"
        first = self.call("run", run, "--write", "--check", check, code=1, env={"SAME": "1"})
        self.assertEqual(first["tasks"][0]["status"], "failed")
        fixed = self.call("resume", run, "--retry", "task1", "--write", "--check", check)
        self.assertIn("reason-for-repair", self.trace()[-1][2])
        self.assertEqual(fixed["verdict"], "verified")
        self.assertEqual(len(self.trace()), 3)


    def test_rejected_write_preparation_never_consumes_a_model_reservation(self):
        self.git()
        run = self.create("--mode", "build", "--to", "agy", "--max-calls", "2", "make")
        first = self.call("run", run, "--write", "--check", "true", code=1, env={"FAIL": "task1"})
        cwd = Path(self.trace()[0][1])
        (cwd / ".env").write_text("private")
        refused = self.call("resume", run, "--retry", "task1", "--write", "--check", "true", code=1)
        self.assertEqual(len(self.trace()), 1)
        self.assertEqual(refused["calls"], first["calls"])
        self.assertEqual(refused["used_tokens"], first["used_tokens"])
        self.assertFalse(refused["tasks"][0]["attempts"][-1]["dispatched"])
        (cwd / ".env").unlink()
        fixed = self.call("resume", run, "--retry", "task1", "--write", "--check", "true")
        self.assertEqual((fixed["calls"], fixed["verdict"]), (2, "verified"))

    @unittest.skipIf(sys.platform == "win32", "POSIX coordinator process termination")
    def test_paid_read_only_reply_survives_coordinator_exit_without_replay(self):
        run = self.create("--to", "agy", "deliver an answer")
        fake = self.bin / "agy"
        fake.write_text(fake.read_text().replace("if os.getenv('ASK') == key:", """for tick in range(250):
    if (Path.home()/'release').exists(): break
    time.sleep(.02)
if os.getenv('ASK') == key:"""))
        p = subprocess.Popen([sys.executable, str(SCRIPT), "team", "run", run],
                             env=self.env, cwd=self.project, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            for _ in range(150):
                if self.trace():
                    break
                time.sleep(.04)
            self.assertEqual(len(self.trace()), 1)
        finally:
            p.terminate()
            p.wait(timeout=5)
            (self.home / "release").touch()
        self.assertEqual(self.call("status", run)["status"], "interrupted")
        for _ in range(60):
            p = subprocess.run([sys.executable, str(SCRIPT), "team", "resume", run, "--json"],
                               env=self.env, cwd=self.project, capture_output=True, text=True, timeout=10)
            if p.returncode != 2:
                break
            time.sleep(.05)
        self.assertEqual(p.returncode, 0, p.stderr or p.stdout[:400])
        state = json.loads(p.stdout)
        self.assertEqual((state["calls"], state["status"], state["used_tokens"]), (1, "done", 16))
        self.assertEqual(len(self.trace()), 1)
        self.assertEqual(Path(state["tasks"][0]["artifact"]).read_text().strip(), "answer-task1")
        self.assertTrue(state["tasks"][0]["attempts"][0]["recovered"])
        self.assertFalse(state["tasks"][0].get("pending_reply"))

    def test_default_model_label_is_never_passed_as_a_model_on_resume(self):
        fake = self.bin / "agy"
        fake.write_text(fake.read_text().replace("if os.getenv('ASK') == key:", """if '--model' in sys.argv:
    sys.exit(9)
if os.getenv('ASK') == key:"""))
        run = self.create("--to", "agy", "--max-calls", "2", "question")
        first = self.call("run", run, env={"ASK": "task1"}, code=1)
        self.call("reply", run, first["tasks"][0]["question"], "continue")
        done = self.call("resume", run)
        self.assertEqual((done["calls"], done["status"]), (2, "done"))
        self.assertTrue(done["tasks"][0]["attempts"][0].get("model"))

    def test_reported_models_cannot_replace_the_selected_model_on_repair(self):
        fake = self.bin / "claude"
        code = fake.read_text().replace("if os.getenv('ASK') == key:", """if '--model' not in sys.argv or sys.argv[sys.argv.index('--model')+1] != 'preferred-model':
    sys.exit(9)
if os.getenv('ASK') == key:""")
        fake.write_text(code.replace("dict(status='SUCCESS'", "dict(modelUsage={'engine-v1':{},'engine-v2':{}},status='SUCCESS'"))
        run = self.graph([{"id": "editor", "owner": "claude", "kind": "write", "model": "preferred-model"}],
                         "--fix-rounds", "1", "--max-calls", "2")["id"]
        check = "python3 -c 'assert \"fixed\" in open(\"editor.txt\").read()'"
        done = self.call("run", run, "--write", "--check", check)
        self.assertEqual(done["tasks"][0]["model"], "preferred-model")
        self.assertEqual(done["tasks"][0]["attempts"][1]["model"], "engine-v1,engine-v2")
        self.assertEqual(done["verdict"], "verified")

    def test_task_cannot_use_the_coordinator_mailbox_as_its_identity(self):
        self.graph([{"id": "lead", "owner": "agy"}], code=2)
        self.assertFalse((self.data / "teams").exists())

    def test_an_explicit_default_model_remains_a_user_setting_when_retried(self):
        fake = self.bin / "agy"
        fake.write_text(fake.read_text().replace("if os.getenv('ASK') == key:", """if '--model' not in sys.argv or sys.argv[sys.argv.index('--model')+1] != 'default':
    sys.exit(9)
if os.getenv('ASK') == key:"""))
        run = self.graph([{"id":"a", "owner":"agy", "model":"default"}], "--max-calls", "2")["id"]
        first = self.call("run", run, env={"ASK":"a"}, code=1)
        self.call("reply", run, first["tasks"][0]["question"], "continue")
        self.assertEqual(self.call("resume", run)["status"], "done")

    def test_list_survives_a_missing_or_invalid_dashboard_projection(self):
        run1 = self.create("--to", "agy", "first")
        run2 = self.create("--to", "agy", "second")
        path = self.data / "teams"
        (path / run1 / "island.json").unlink()
        (path / run2 / "island.json").write_text(json.dumps({"id":run2, "updated":123}))
        (path / "t-11111111111111").mkdir()
        (path / "t-11111111111111" / "run.json").write_text("{")
        runs = self.call("list")["runs"]
        self.assertEqual({s["id"] for s in runs}, {run1, run2})
        self.assertEqual({s["title"] for s in runs}, {"first", "second"})
        self.assertFalse((path / run1 / "island.json").exists())

    def test_stale_paid_reply_is_never_attached_to_another_dispatch(self):
        run = self.create("--to", "agy", "job")
        f = self.data / "teams" / run / "run.json"
        state = json.loads(f.read_text())
        state.update(status="running", pid=0, calls=1)
        task = state["tasks"][0]
        task.update(status="running", attempts=[{"dispatch":"current"}], dispatch="current",
                    pending_reply={"dispatch":"obsolete", "owner":"agy", "answer":"old"})
        f.write_text(json.dumps(state))
        result = self.call("resume", run, code=1)
        self.assertEqual(result["status"], "failed")
        self.assertFalse(result["tasks"][0].get("pending_reply"))
        self.assertFalse(result["tasks"][0].get("answer"))
        self.assertFalse(self.trace())

    def test_only_lead_questions_offer_a_coordinator_reply(self):
        run = self.create("two peers")
        peer = self.call("ask", run, "--sender", "task1", "--to", "task2", "Which port?")
        self.call("ask", run, "--sender", "task2", "Can I choose a port?")
        snap = self.call("status", run, "--brief")
        self.assertEqual(snap["unresolved_count"], 2)
        self.assertEqual([t.get("question_to_lead") for t in snap["tasks"]], [False, True])
        self.assertTrue(snap["tasks"][0]["question_pending"])
        self.assertNotIn(peer["id"], [m["id"] for m in self.call("inbox", run)["messages"]])

    def test_island_live_question_detail_uses_the_selected_language(self):
        for language, expected in (("zh", "已收到回复"), ("en", "Reply available")):
            run = self.create("--to", "agy", "question")
            folder = self.data / "teams" / run
            path = folder / "run.json"
            state = json.loads(path.read_text())
            state.update(status="running", pid=os.getpid())
            state["tasks"][0].update(status="running", dispatch="test")
            path.write_text(json.dumps(state))
            q = self.call("ask", run, "--sender", "task1", "Which port?")
            self.call("reply", run, q["id"], "8080", env={"CROSS_AI_LANG": language})
            row = json.loads((folder / "island.json").read_text())["tasks"][0]
            self.assertEqual(row["detail"], expected)
            self.assertFalse(row["question_pending"])
            self.assertEqual(row["status"], "running")
