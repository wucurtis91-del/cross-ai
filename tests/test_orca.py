"""Orca runs on disposable Git fixtures through a protocol-level test double."""
import json
from pathlib import Path
import subprocess
import sys
import time

from test_team import TeamCase, ROOT, SCRIPT


class OrcaCase(TeamCase):
    def setUp(self):
        super().setUp()
        self.env.update(CROSS_AI_ORCA=str(ROOT / "tests/fake_orca.py"), ORCA_PAIRING_CODE="unused")
        self.init_git(self.project)
        self.check = sys.executable + ' -c "import pathlib; assert list(pathlib.Path().glob(\'*.txt\'))"'

    def init_git(self, path):
        for args in (["init", "-q"], ["-c", "user.email=t@example.com", "-c", "user.name=test",
                                      "commit", "--allow-empty", "-qm", "base"]):
            subprocess.run(["git", *args], env=self.env, cwd=path, check=True)

    def commands(self, op):
        log = self.home / "commands"
        values = [json.loads(row) for row in log.read_text().splitlines()] if log.exists() else []
        return [(a, stdin) for a, stdin in values if " ".join(a[:2]) == op]

    def build(self, *args):
        return self.graph([dict(id="api", owner="claude", kind="write", paths=["api.txt"],
                                model="test-model", effort="low")], "--backend", "orca", *args)["id"]

    def execute(self, run, *args, check=None, resume=False, code=0, **env):
        return self.call("resume" if resume else "run", run, "--write", "--check", check or self.check,
                         *args, code=code, env=env)


class Orca(OrcaCase):
    def test_mismatched_repository_receipt_cannot_authorize_delivery_or_redispatch(self):
        run = self.build()
        s = self.execute(run, WRONG_REPO="1", code=1)
        self.assertEqual(s["status"], "blocked")
        self.assertEqual(self.execute(run, resume=True, code=1)["status"], "blocked")
        self.assertFalse(any(t.get("verified") for t in s["tasks"]))
        self.assertEqual(len(self.commands("orchestration worker-start")), 1)

    def test_another_client_recovers_a_crashed_scheduler_with_zero_budget_left(self):
        run = self.build()
        proc = subprocess.Popen([sys.executable, str(SCRIPT), "team", "run", run, "--write", "--check", self.check],
                                env=dict(self.env, NEVER="1"), cwd=self.project, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE)
        try:
            for _ in range(240):
                if self.commands("orchestration inbox") or proc.poll() is not None:
                    break
                time.sleep(.05)
            self.assertIsNone(proc.poll())
            self.assertTrue(self.commands("orchestration inbox"))
        finally:
            if proc.poll() is None:
                proc.kill()
            proc.communicate(timeout=5)
        self.assertEqual(self.call("status", run)["status"], "interrupted")
        h = self.call("takeover", run, "--swap", env={"CLAUDECODE": "1"})
        self.assertEqual(h["status"], "ready")
        self.assertEqual(h["remaining_calls"], 0)
        self.assertTrue(h["requires_checks"])
        self.assertEqual(h["check_hints"]["main"][0][0], sys.executable)
        self.assertEqual(h["dispatches"]["api"]["phase"], "active")
        s = self.execute(run, resume=True, CLAUDECODE="1")
        self.assertEqual((s["coordinator"], s["verdict"], s["calls"]), ("claude", "verified", 1))
        self.assertEqual(len(self.commands("orchestration worker-start")), 1)
        self.assertEqual(len(s["tasks"][0]["attempts"]), 1)

    def test_lost_answer_receipt_is_recovered_without_sending_the_reply_twice(self):
        run = self.build()
        s = self.execute(run, QUESTION="1", code=1)
        self.call("reply", run, s["tasks"][0]["question"], "8080")
        self.execute(run, QUESTION="1", LOSE_REPLY="1", resume=True, code=1)
        s = self.execute(run, QUESTION="1", resume=True)
        self.assertEqual((s["calls"], s["verdict"]), (1, "verified"))
        self.assertEqual(len(self.commands("orchestration reply")), 1)

    def test_worker_failure_without_mail_stops_waiting_for_a_success(self):
        run = self.build("--timeout", "4")
        s = self.execute(run, NEVER="1", DEAD="1", code=1)
        self.assertEqual(s["tasks"][0]["status"], "failed")
        self.assertIn("Orca worker", s["tasks"][0]["detail"])
        self.assertFalse(self.commands("orchestration worker-stop"))

    def test_definite_no_effect_can_reopen_same_checkout_but_uncertainty_cannot(self):
        check = sys.executable + ' -c "assert open(\'api.txt\').read()==\'fixed\'"'
        run = self.build("--fix-rounds", "1", "--max-calls", "2")
        verified = self.execute(run, check=check, NO_FOLLOW="1")
        self.assertEqual((verified["calls"], verified["verdict"]), (2, "verified"))
        starts = self.commands("orchestration worker-start")
        self.assertEqual(len(starts), 2)
        self.assertEqual(starts[0][0][0:10], starts[1][0][0:10])
        self.assertIn("FIX_REQUEST", starts[1][1])
        run = self.build("--fix-rounds", "1", "--max-calls", "2")
        blocked = self.execute(run, check=check, UNCERTAIN_FOLLOW="1", code=1)
        self.assertEqual((blocked["calls"], blocked["status"]), (2, "blocked"))
        self.assertEqual(len(self.commands("orchestration worker-start")), 3)

    def test_definitively_refused_launch_does_not_spend_calls(self):
        run = self.build()
        s = self.execute(run, code=1, REFUSE="1")
        self.assertEqual((s["calls"], s["tasks"][0]["status"]), (0, "failed"))
        self.assertEqual(self.execute(run, "--retry", "api", resume=True)["verdict"], "verified")

    def test_orca_worker_cannot_dispatch_again_without_relay_environment(self):
        run = self.build()
        s = self.execute(run, DISCONNECT="1", code=1)
        subdir = Path(s["tasks"][0]["orca"]["directory"]) / "src"
        subdir.mkdir()
        self.call("create", "--from", "claude", "again", cwd=subdir, code=2)
        p = subprocess.run([sys.executable, str(SCRIPT), "ask", "--from", "claude", "--to", "agy", "again"],
                           env=self.env, cwd=subdir, text=True, capture_output=True, timeout=8)
        self.assertNotEqual(p.returncode, 0)
        self.assertFalse(self.prompts())

    def test_reopening_work_by_the_incoming_lead_does_not_call_that_lead(self):
        run = self.build("--fix-rounds", "1", "--max-calls", "2")
        first = self.call("run", run, "--write", code=1)
        self.assertEqual(first["tasks"][0]["status"], "done")
        self.call("takeover", run, "--from", "claude", "--swap")
        s = self.execute(run, resume=True, code=1, check=sys.executable + ' -c "raise SystemExit(1)"')
        sent = self.commands("orchestration worker-start")
        self.assertEqual([a[a.index("--agent")+1] for a, _ in sent], ["claude", "codex"])
        self.assertNotIn("--model", sent[1][0])
        self.assertFalse(self.commands("orchestration send"))
        self.assertEqual([a["owner"] for a in s["tasks"][0]["attempts"]], ["claude", "codex"])

    def test_delayed_discovery_only_retries_the_read_not_the_launch(self):
        s = self.execute(self.build(), INDEXING="1")
        self.assertEqual((s["calls"], s["verdict"]), (1, "verified"))
        self.assertEqual(len(self.commands("worktree show")), 3)
        self.assertEqual(len(self.commands("orchestration worker-start")), 1)

    def test_new_linked_worktree_uses_its_registered_repo_id_even_if_not_listed(self):
        run = self.build()
        verified = self.execute(run, HIDDEN="1")
        self.assertEqual(verified["verdict"], "verified")
        [(a, _)] = self.commands("orchestration worker-start")
        self.assertTrue(a[a.index("--worktree")+1].startswith("id:repo::"))

    def test_read_only_probe_and_preflight_do_not_dispatch_on_unverified_target(self):
        self.assertTrue(self.call("doctor")["ready"])
        for flag in ("WRONG", "OFFLINE"):
            self.assertFalse(self.call("doctor", env={flag: "1"})["ready"])
            run = self.build()
            self.execute(run, code=2, **{flag: "1"})
            self.assertEqual(self.call("status", run)["calls"], 0)
        self.assertFalse(self.commands("terminal create"))
        self.assertFalse(self.prompts())

    def test_auto_parallel_uses_one_orca_run_and_correct_peers_from_each_host(self):
        for lead in ("claude", "codex", "agy"):
            r = self.call("create", "--from", lead, "--mode", "build", "example")
            if lead == "claude":
                self.assertFalse(self.commands("terminal create"))
            self.assertEqual(r["backend"], "orca")
            s = self.execute(r["id"])
            self.assertEqual((s["calls"], s["verdict"]), (2, "verified"))
            sent = self.commands("orchestration worker-start")[-2:]
            self.assertEqual({a[a.index("--agent")+1] for a, _ in sent},
                             {("antigravity" if v == "agy" else v) for v in ("claude", "codex", "agy") if v != lead})
            self.assertTrue(all("example" not in a and "example" in msg for a, msg in sent))
            h = self.call("handoff", r["id"])
            self.assertEqual(h["orca_run"], "run_demo")
            self.assertEqual(set(h["dispatches"]), {"task1", "task2"})
            self.assertEqual(self.execute(r["id"], resume=True)["calls"], 2)
            self.call("cleanup", r["id"])
        self.assertEqual(len(self.commands("orchestration run-create")), 3)
        self.assertEqual(len(self.commands("orchestration worker-release")), 6)
        self.assertEqual(len(self.commands("terminal close")), 3)
        self.assertFalse(self.prompts())
        self.assertFalse(list(self.project.glob("*.txt")))

    def test_auto_pins_fallback_before_spending_and_never_switches_mid_run(self):
        run = self.create("--mode", "build", "--max-calls", "0", "example")
        s = self.execute(run, OFFLINE="1", code=1)
        self.assertEqual((s["backend"], s["calls"]), ("relay", 0))
        self.assertTrue(s["backend_reason"])
        self.assertEqual(self.execute(run, resume=True, code=1)["backend"], "relay")
        self.assertFalse(self.commands("terminal create"))
        self.assertFalse(self.prompts())

    def test_only_verified_local_evidence_triggers_a_targeted_followup(self):
        run = self.build("--fix-rounds", "1", "--max-calls", "2")
        check = sys.executable + ' -c "assert open(\'api.txt\').read()==\'fixed\', \'api.txt\'"'
        s = self.execute(run, check=check)
        self.assertEqual((s["verdict"], s["fixes"], s["calls"]), ("verified", 1, 2))
        [(start, _)] = self.commands("orchestration worker-start")
        self.assertEqual(start[start.index("--model")+1], "test-model")
        [(args, message)] = self.commands("orchestration send")
        self.assertIn("FIX_REQUEST", message)
        self.assertEqual(args[args.index("--to")+1], "dispatch:" + s["tasks"][0]["attempts"][0]["orca"]["dispatchId"])
        self.assertFalse(self.prompts())

    def test_wrong_receipts_and_out_of_scope_writes_cannot_pass(self):
        for env in (dict(OUTCOME="failed"), dict(WRONG_SCOPE="1")):
            s = self.execute(self.build(), code=1, **env)
            self.assertEqual(s["tasks"][0]["status"], "failed")
            self.assertFalse(any(t.get("verified") for t in s["tasks"]))
        self.assertFalse(self.prompts())

    def test_reconnect_after_lost_receipt_reuses_work_and_reservations(self):
        for flag in ("DROP", "DISCONNECT"):
            run = self.build()
            partial = self.execute(run, code=1, **{flag: "1"})
            self.assertEqual((partial["status"], partial["calls"]), ("blocked", 1))
            self.execute(run, "--retry", "api", "--add-calls", "1", resume=True, code=2)
            self.call("takeover", run, "--from", "agy", "--swap")
            done = self.execute(run, resume=True)
            self.assertEqual((done["calls"], done["verdict"]), (1, "verified"))
            self.assertEqual(len(done["tasks"][0]["attempts"]), 1)
            self.assertEqual(done["used_tokens"], done["tasks"][0]["attempts"][0]["counted_tokens"])
        self.assertEqual(len(self.commands("orchestration worker-start")), 2)
        self.assertFalse(self.prompts())

    def test_ambiguous_launch_is_never_dispatched_twice(self):
        run = self.build()
        self.execute(run, code=1, LOST="1")
        for _ in range(2):
            s = self.execute(run, resume=True, code=1)
            self.assertEqual((s["calls"], s["status"]), (1, "blocked"))
        self.assertEqual(len(self.commands("orchestration worker-start")), 1)
        self.assertFalse(self.prompts())

    def test_answer_after_takeover_keeps_the_same_dispatch(self):
        run = self.build()
        s = self.execute(run, QUESTION="1", code=1)
        self.assertEqual(s["tasks"][0]["status"], "waiting")
        h = self.call("takeover", run, "--from", "agy", "--swap")
        [q] = h["unresolved"]
        self.assertEqual(q["body"], "Which port?")
        self.call("reply", run, q["id"], "8080")
        done = self.execute(run, resume=True, QUESTION="1")
        self.assertEqual((done["verdict"], done["calls"]), ("verified", 1))
        self.assertEqual(len(self.commands("orchestration worker-start")), 1)
        self.assertEqual(len(self.commands("orchestration reply")), 1)
        self.assertFalse(self.prompts())

    def test_cancel_fences_only_the_outstanding_dispatch(self):
        run = self.build()
        s = self.execute(run, DISCONNECT="1", code=1)
        self.assertEqual(self.call("cancel", run)["status"], "cancelled")
        [(args, _)] = self.commands("orchestration worker-stop")
        self.assertEqual(args[args.index("--dispatch")+1], s["tasks"][0]["orca"]["dispatchId"])
        self.assertFalse(self.prompts())


class MultiProject(OrcaCase):
    def setUp(self):
        super().setUp()
        self.client = self.home / "other project"
        self.client.mkdir()
        self.init_git(self.client)
        self.bind = "web=" + str(self.client)
        self.writers = [
            dict(id="api", kind="write", owner="claude", paths=["*.txt"]),
            dict(id="client", kind="write", owner="agy", repo="web", paths=["*.txt"])]

    def test_data_cannot_grant_access_to_a_repo_or_skip_one_projects_checks(self):
        self.graph(self.writers, code=2)
        self.graph(self.writers, "--repo", "web=" + str(self.project), code=2)
        self.graph(self.writers, "--repo", self.bind, "--repo", self.bind, code=2)
        self.graph([dict(t, repo=str(self.client)) for t in self.writers], "--repo", self.bind, code=2)
        run = self.graph(self.writers, "--repo", self.bind)["id"]
        self.execute(run, code=2)
        self.execute(run, "--check-in", "unknown=echo", code=2)
        self.assertEqual(self.call("status", run)["calls"], 0)
        self.assertFalse(self.commands("terminal create"))

    def test_one_lead_two_repos_handoff_verification_and_scoped_cleanup(self):
        s = self.graph(self.writers, "--repo", self.bind, "--backend", "orca")
        run = s["id"]
        self.assertEqual(self.call("list", "--cwd", str(self.client))["runs"][0]["id"], run)
        self.assertEqual(self.call("handoff", run)["repos"]["web"], str(self.client))
        joint = (sys.executable + ' -c "import pathlib,sys; assert open(\'api.txt\').read()=='
                 '(pathlib.Path(sys.argv[1])/\'client.txt\').read_text()" "{repo:web}"')
        done = self.execute(run, "--check-in", "web=" + self.check, check=joint)
        self.assertEqual((done["calls"], done["verdict"]), (2, "verified"))
        verified = [t for t in done["tasks"] if t.get("verified")]
        self.assertEqual({t["id"] for t in verified}, {"verify", "verify-web"})
        for t in verified:
            expected = ["client.txt"] if t["id"] == "verify-web" else ["api.txt"]
            self.assertEqual(t["output"]["files"], expected)
        self.assertEqual(len(self.commands("orchestration run-create")), 1)
        self.assertFalse(list(self.client.glob("*.txt")))
        self.assertFalse(list(self.project.glob("*.txt")))
        self.assertEqual(len(self.call("cleanup", run)["removed"]), 4)
        self.assertFalse(self.prompts())

    def test_repair_in_one_repo_keeps_other_delivery_but_rechecks_both(self):
        run = self.graph(self.writers, "--repo", self.bind, "--fix-rounds", "1", "--max-calls", "3")["id"]
        fix = sys.executable + ' -c "assert open(\'client.txt\').read()==\'fixed\'"'
        s = self.execute(run, "--check-in", "web=" + fix)
        self.assertEqual((s["verdict"], s["fixes"], s["calls"]), ("verified", 1, 3))
        counts = {t["id"]: len(t["attempts"]) for t in s["tasks"]}
        self.assertEqual(counts, dict(api=1, client=2, bundle=1, verify=2, **{"bundle-web": 2, "verify-web": 2}))
        self.assertEqual(len(self.commands("orchestration send")), 1)
