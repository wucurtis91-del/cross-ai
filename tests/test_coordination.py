"""Rotating coordinators and per-project routing through the public CLI."""
import json
from pathlib import Path
import subprocess
import sys
import time

from test_team import TeamCase, SCRIPT


HOSTS = {"claude": {"CLAUDECODE": "1"}, "codex": {"CODEX_THREAD_ID": "demo"},
         "agy": {"ANTIGRAVITY_SESSION": "demo"}}


class Coordination(TeamCase):
    def test_entry_client_owns_the_plan_and_profiles_are_local(self):
        self.call("profile", "--save", "--from", "claude", "--to", "agy,codex,claude", "--backend", "relay")
        self.assertEqual(self.call("plan", "demo")["coordinator"], "claude")
        for lead, env in HOSTS.items():
            p = self.call("plan", "--mode", "build", "demo", env=env)
            self.assertEqual(p["coordinator"], lead)
            self.assertEqual([t["owner"] for t in p["tasks"] if t["kind"] == "write"],
                             [x for x in ("agy", "codex", "claude") if x != lead])
            self.assertEqual(p["backend"], "relay")
        other = self.home / "other"
        other.mkdir()
        self.assertEqual(self.call("plan", "--cwd", str(other), "--mode", "build", "demo",
                                   env=HOSTS["claude"])["backend"], "orca")
        override = self.call("plan", "--from", "agy", "--to", "codex", "--reviewer", "claude",
                             "--mode", "build", "demo")
        self.assertEqual([t["owner"] for t in override["tasks"] if t["owner"] != "local"], ["codex", "claude"])
        self.assertEqual(list(self.project.iterdir()), [])
        self.call("profile", "--clear")
        self.call("plan", "demo", code=2)
        self.assertFalse(self.prompts())

    def test_route_is_advisory_and_cannot_grant_write(self):
        for goal, expected in (("改一个文案", "solo"), ("修复登录和密码", "solo"),
                               ("找另一家给个意见", "ask"), ("独立审查这次改动", "review"),
                               ("两家分别分析两种方案", "team"), ("并行开发前端和后端", "orca")):
            suggestion = self.call("route", goal, env=HOSTS["claude"])
            self.assertEqual(suggestion["strategy"], expected, suggestion)
            self.assertEqual(suggestion["coordinator"], "claude")
            self.assertEqual(suggestion["calls"], 0)
        plain = self.call("plan", "并行开发前端和后端", env=HOSTS["claude"])
        self.assertTrue(all(t["kind"] == "ask" for t in plain["tasks"]))
        self.assertEqual(plain["backend"], "relay")
        self.assertFalse((self.data / "teams").exists())
        self.assertFalse(self.prompts())

    def test_all_six_swaps_keep_mail_limits_and_avoid_self_calls(self):
        for outgoing in HOSTS:
            for incoming in HOSTS:
                if outgoing == incoming:
                    continue
                f = self.home / "plan.json"
                f.write_text(json.dumps(dict(goal="test", tasks=[
                    dict(id="next", owner=incoming, model="old", effort="high")])))
                run = self.call("create", "--file", str(f), "--max-calls", "3", env=HOSTS[outgoing])["id"]
                msg = self.call("ask", run, "--sender", "next", "Port?")
                self.call("takeover", run, "--from", incoming, code=2)
                h = self.call("takeover", run, "--from", incoming, "--swap", env=HOSTS[incoming])
                self.assertEqual((h["coordinator"], h["remaining_calls"]), (incoming, 3))
                self.assertEqual(h["unresolved"][0]["id"], msg["id"])
                s = self.call("status", run)
                self.assertEqual(s["history"][-1]["moved"], ["next"])
                t = s["tasks"][0]
                self.assertEqual(t["owner"], outgoing)
                self.assertNotIn("model", t)
                self.assertNotIn("effort", t)
                self.call("run", run, env=HOSTS[outgoing], code=2)
        self.assertFalse(self.prompts())

    def test_pause_drains_active_worker_then_new_lead_resumes_only_remainder(self):
        f = self.home / "bin"
        f.mkdir()
        for name in ("agy", "claude"):
            exe = f / name
            exe.write_text("""#!/usr/bin/env python3
import json, os, sys, time
from pathlib import Path
if '--help' in sys.argv:
    sys.exit()
task = os.environ['CROSS_AI_TEAM_TASK']
Path(task+'.started').touch()
if task == 'task1':
    for i in range(400):
        if Path('unblock').exists(): break
        time.sleep(.03)
print(json.dumps(dict(status='SUCCESS',response='ok',result='ok',is_error=False)))
""")
            exe.chmod(0o700)
        self.env["PATH"] = str(f) + ":" + self.env["PATH"]
        run = self.call("create", "--to", "agy,claude", "--parallel", "1", "demo", env=HOSTS["codex"])["id"]
        proc = subprocess.Popen([sys.executable, str(SCRIPT), "team", "run", run, "--json"], cwd=self.project,
                                env=dict(self.env, **HOSTS["codex"]), stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            for _ in range(150):
                if (self.project / "task1.started").exists() or proc.poll() is not None:
                    break
                time.sleep(.04)
            self.assertTrue((self.project / "task1.started").exists())
            self.call("takeover", run, "--from", "agy", "--swap", code=2)
            self.call("pause", run)
        finally:
            (self.project / "unblock").touch()
            output, errors = proc.communicate(timeout=20)
        self.assertEqual(proc.returncode, 1, errors)
        paused = json.loads(output)
        self.assertEqual((paused["calls"], paused["status"]), (1, "blocked"))
        self.assertFalse((self.project / "task2.started").exists())
        before = paused["tasks"][0]
        self.call("takeover", run, "--from", "agy", "--swap", env=HOSTS["agy"])
        self.call("resume", run, env=HOSTS["codex"], code=2)
        s = self.call("resume", run, env=HOSTS["agy"])
        self.assertEqual((s["status"], s["calls"]), ("done", 2))
        self.assertEqual(s["tasks"][0], before)
        self.assertEqual(s["tasks"][1]["owner"], "claude")

    def test_profile_can_reserve_a_reviewer_but_explicit_team_and_current_client_win(self):
        self.call("profile", "--save", "--from", "claude", "--to", "codex,agy,claude", "--reviewer", "agy")
        for lead, author in (("claude", "codex"), ("codex", "claude")):
            s = self.call("plan", "--mode", "build", "demo", env=HOSTS[lead])
            self.assertEqual([(t["kind"], t["owner"]) for t in s["tasks"] if t["owner"] != "local"],
                             [("write", author), ("review", "agy")])
            self.assertEqual(s["backend"], "relay")
            route = self.call("route", "--mode", "build", "demo", env=HOSTS[lead])
            self.assertEqual((route["strategy"], route["reviewer"]), ("team", "agy"))
            inferred = self.call("route", "并行开发前端和后端", env=HOSTS[lead])
            self.assertEqual((inferred["strategy"], inferred["peers"], inferred["reviewer"]),
                             ("team", [author], "agy"))
        s = self.call("plan", "--mode", "build", "demo", env=HOSTS["agy"])
        self.assertEqual([t["owner"] for t in s["tasks"] if t["owner"] != "local"], ["codex", "claude"])
        s = self.call("plan", "--mode", "build", "--to", "agy", "demo")
        self.assertEqual([t["owner"] for t in s["tasks"] if t["owner"] != "local"], ["agy"])
        s = self.call("plan", "--mode", "review", "demo")
        self.assertEqual([t["owner"] for t in s["tasks"]], ["codex", "agy"])
        self.assertFalse(self.prompts())

    def test_specific_host_signals_beat_incidental_codex_settings(self):
        for name, host in HOSTS.items():
            s = self.call("plan", "demo", env=dict(host, CODEX_VERSION="test"))
            self.assertEqual(s["coordinator"], name)

    def test_takeover_detects_real_incoming_client_and_rejects_unknown(self):
        run = self.create("--to", "claude", "demo")
        self.call("takeover", run, "--swap", code=2)
        result = self.call("takeover", run, "--swap", env=HOSTS["claude"])
        self.assertEqual(result["coordinator"], "claude")
        self.assertEqual(result["tasks"][0]["owner"], "codex")
        self.assertEqual(self.call("takeover", run, "--swap", env=HOSTS["claude"])["transfers"],
                         result["transfers"])

    def test_auto_skips_orca_for_sequential_work_and_negation_is_respected(self):
        s = self.graph([dict(id="a", kind="write", owner="claude"),
                        dict(id="b", kind="write", owner="agy", needs=["a"])])
        self.assertEqual(s["backend"], "relay")
        for request in ("这个你自己做，不要叫其他两家并行开发", "不需要多 agent 协作，修复跨仓库问题", "Do not delegate this review"):
            self.assertEqual(self.call("route", request, env=HOSTS["agy"])["strategy"], "solo")
