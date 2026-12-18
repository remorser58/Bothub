"""Offline cross-repository contracts using only disposable local state and simulated agents.

Run with trusted sibling checkouts of Duetomation and Musemation. No real account,
API endpoint, deployment path, device, proxy, account key or CLI profile is used.
"""
from contextlib import contextmanager
from pathlib import Path
import select
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import core
from tests.loopback import local_ports


ROOT = Path(__file__).resolve().parents[2]
DUET = ROOT / "Duetomation"
MUSE = ROOT / "Musemation"
PICKLE = ROOT / "Picklimation"
KEYRING = ROOT / "Keyrimation"
BIRD = ROOT / "Birdomation"


def confined():
    """Whether this machine can run a sibling's confined commands: macOS with a working sandbox-exec."""
    try:
        return sys.platform == "darwin" and subprocess.run(
            ["/usr/bin/sandbox-exec", "-p", "(version 1)(allow default)", "/usr/bin/true"],
            capture_output=True, timeout=20).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


class SiblingTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.project = self.root / "project"
        self.project.mkdir()
        self.commands = False  # whether Musemation is started with --allow-exec
        self.python = [sys.executable, "-B", "-E", "-s"]

    @contextmanager
    def service(self, repo, accounts=()):
        private = self.root / "state"
        model = repo.name.lower()
        self.env = {"HOME": str(self.root), model.upper() + "_HOME": str(private),
                    "LC_ALL": "C.UTF-8"}
        cmd = self.python + [str(repo / "server.py")]
        subprocess.run(cmd + ["init"], cwd=self.root, env=self.env,
                       capture_output=True, check=True, timeout=10)
        for account in accounts:
            subprocess.run(cmd + ["account-add", account], cwd=self.root, env=self.env,
                           capture_output=True, check=True, timeout=10)
        owner, worker = local_ports()
        args = ["serve", "--port", str(owner), "--worker-port", str(worker)]
        if repo in (MUSE, PICKLE):
            args += ["--workspace", str(self.project), "--allow-write"] + ["--allow-exec"] * self.commands
        proc = subprocess.Popen(cmd + args, cwd=self.root, env=self.env,
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE)
        try:
            readable, _, _ = select.select([proc.stdout], [], [], 10)
            self.assertTrue(readable, "Sibling failed to start within ten seconds")
            ready = proc.stdout.readline()
            self.assertIn(f"127.0.0.1:{owner}".encode(), ready)
            self.assertIn(f"127.0.0.1:{worker}".encode(), ready)
            local = {"port": owner, "enabled": True, "key_file": str(private / "owner.key")}
            connector = {"port": worker, "key_file": str(private / (model + ".key"))}
            yield local, connector
        finally:
            if proc.poll() is None:
                proc.terminate()
            try:
                proc.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.communicate()
                self.fail("Sibling did not stop")

    def command(self, config, action, payload=None, expected=200):
        status, result = core.remote(config, "/work/" + action, payload or {})
        self.assertEqual(status, expected, action)
        return result

    def synthetic_policy(self, allow):
        # Never run the real interactive approval flow or touch a configured user home.
        path = self.root / "state" / "jobs.sqlite3"
        self.assertTrue(path.is_file() and path.resolve().parent == self.root / "state")
        script = ("from ledger import Ledger; import sys; "
                  "Ledger(sys.argv[1]).set_plan_consent(sys.argv[2] == 'allow')")
        subprocess.run(self.python + ["-c", script, str(path), "allow" if allow else "deny"],
                       cwd=DUET, env=self.env, check=True, capture_output=True, timeout=10)

    def pooled_roundtrip(self, repo, model):
        accounts = ("default", "team")
        with self.service(repo, accounts=("team",)) as (owner, default):
            if repo == DUET:
                self.synthetic_policy(True)
            routes = core.Routes({model: {**owner, "accounts": list(accounts)}})
            db = self.root / "hub.sqlite3"
            hub = core.Hub(db, routes, create=True)
            requests = [{"model": model, "prompt": text} for text in ("계약 검토", "결과 요약")]
            jobs = [hub.submit("owner", str(i), task)[0] for i, task in enumerate(requests)]
            self.assertEqual({job["account"] for job in jobs}, set(accounts))
            workers = {"default": default, "team": {**default, "key_file": str(self.root/"state"/"account.team.key")}}
            proof = {}
            # Both jobs reach their own worker while neither has returned its result.
            for job, task in zip(jobs, requests):
                account = job["account"]
                hub.step(model, account=account)
                offer = self.command(workers[account], "reserve")
                self.assertTrue(offer["available"])
                proof[account] = {k: offer[k] for k in ("id", "ticket")}
                received = self.command(workers[account], "receive", proof[account])
                self.assertEqual(received["input"], task["prompt"])
            self.assertEqual(hub.status("owner")[model]["in_flight"], 2)
            self.command(workers["team"], "report", {**proof["team"], "outcome": "quota_exhausted"})
            self.command(workers["default"], "report", {**proof["default"], "outcome": "completed", "output": "완료"})

            restored = core.Hub(db, routes)
            restored.recover()
            for account in accounts:
                restored.step(model, account=account)
            for i, (job, task) in enumerate(zip(jobs, requests)):
                again, fresh = restored.submit("owner", str(i), task)
                state = "completed" if job["account"] == "default" else "quota_exhausted"
                self.assertEqual((fresh, again["id"], again["account"], again["state"]),
                                 (False, job["id"], job["account"], state))
            route = restored.status("owner")[model]
            self.assertEqual((route["paused"], route["dispatches_5h"]), (None, 2))
            self.assertEqual({m["account"]: m["paused"] for m in route["accounts"]},
                             {"default": None, "team": "quota_exhausted"})

    @unittest.skipUnless((MUSE / "server.py").is_file(), "requires sibling Musemation")
    def test_muse_pool_keeps_both_worker_receipts_across_recovery(self):
        self.pooled_roundtrip(MUSE, "muse")

    @unittest.skipUnless((DUET / "server.py").is_file(), "requires sibling Duetomation")
    def test_duet_pool_keeps_both_worker_receipts_across_recovery(self):
        self.pooled_roundtrip(DUET, "duet")

    @unittest.skipUnless((DUET / "server.py").is_file(), "requires sibling Duetomation")
    def test_duet_default_gate_and_queued_consent_rotation(self):
        with self.service(DUET) as (owner, agent):
            routes = core.Routes({"duet": owner})
            hub = core.Hub(self.root / "hub.sqlite3", routes, create=True)
            request = {"model": "duet", "prompt": "synthetic review"}
            with self.assertRaisesRegex(core.Problem, "duet_credit_source_unverified") as denied:
                hub.submit("owner", "blocked", request)
            self.assertEqual(denied.exception.status, 403)
            self.command(agent, "reserve", expected=403)
            self.assertEqual(hub.status("owner")["duet"]["dispatches_5h"], 0)

            self.synthetic_policy(True)
            old = routes.precheck("duet", "none")
            queued, _ = hub.submit("owner", "old", request)
            self.synthetic_policy(False)
            self.synthetic_policy(True)
            self.assertNotEqual(old, routes.precheck("duet", "none"))
            hub.step("duet")
            self.assertEqual(hub.get("owner", queued["id"])["state"], "blocked")
            # Simulate the even narrower race between final preflight and sibling POST.
            code, error = core.remote(owner, "/v1/jobs", {**request, "model": "duetomation"},
                                      "stale-wire", old.rsplit(":", 1)[-1])
            self.assertEqual(code, 403)
            self.assertEqual(error["error"]["code"], "duet_consent_changed")
            self.assertFalse(self.command(agent, "reserve")["available"])

            accepted, _ = hub.submit("owner", "fresh", request)
            hub.step("duet")
            self.assertEqual(hub.get("owner", accepted["id"])["state"], "running")
            ticket = self.command(agent, "reserve")
            self.assertTrue(ticket["available"])
            self.synthetic_policy(False)
            self.command(agent, "receive", {k:ticket[k] for k in ("id","ticket")}, expected=403)
            hub.step("duet")
            self.assertEqual(hub.get("owner", accepted["id"])["state"], "cancelled")

    @unittest.skipUnless((MUSE / "server.py").is_file(), "requires sibling Musemation")
    def test_muse_scoped_edit_restart_replay_and_peer_reply(self):
        with self.service(MUSE) as (owner, agent):
            routes = core.Routes({"muse": owner})
            path = self.root / "hub.sqlite3"
            hub = core.Hub(path, routes, edges=("dots>muse",), create=True)
            note = self.project / "note.txt"
            note.write_text("원본", encoding="utf-8")
            request = {"model":"musemation", "role":"worker", "workspace":"write",
                       "prompt":"note.txt를 수정해 줘."}
            with self.assertRaisesRegex(core.Problem,"peer_denied"):
                hub.submit("dots", "restricted", request)
            job, fresh = hub.submit("owner", "edit", request)
            self.assertTrue(fresh)
            hub.step("muse")
            self.assertEqual(hub.get("owner",job["id"])["state"],"running")
            # A status read that times out on the real sibling leaves the job running, unheld.
            with patch.object(core, "POLL_WAIT", 1):
                self.assertFalse(hub.step("muse"))
            self.assertEqual(hub.get("owner",job["id"])["state"],"running")
            self.assertIsNone(hub.status("owner")["muse"]["paused"])
            ticket = self.command(agent, "reserve")
            proof = {k:ticket[k] for k in ("id", "ticket")}
            task = self.command(agent, "receive", proof)
            self.assertEqual((task["workspace"],task["input"]),("write",request["prompt"]))
            read = {**proof, "path":note.name}
            before = self.command(agent, "workspace_read", read)
            self.assertEqual(before["content"], "원본")
            change = {**read,"content":"수정 완료","expected_sha256":before["sha256"]}
            self.command(agent, "workspace_write", change)
            self.command(agent, "workspace_write", change, expected=422)
            self.assertEqual(note.read_text(encoding="utf-8"),"수정 완료")
            self.command(agent, "report", {**proof, "outcome":"completed", "output":"검증 완료"})
            self.command(agent, "workspace_read", read, expected=409)

            # Recovery should only poll the durable receipt. A second POST would create a new job.
            hub = core.Hub(path,routes,edges=("dots>muse",))
            hub.recover()
            hub.step("muse")
            answer, fresh = hub.submit("owner", "edit", request)
            self.assertFalse(fresh)
            self.assertEqual((answer["id"],answer["state"],answer["output"]),
                             (job["id"],"completed","검증 완료"))
            self.assertFalse(self.command(agent, "reserve")["available"])
            self.assertEqual(hub.status("owner")["muse"]["dispatches_5h"], 1)
            peer, _ = hub.submit("dots","edit",{"model":"muse","prompt":"synthetic question"})
            hub.step("muse")
            ticket = self.command(agent, "reserve")
            proof = {k:ticket[k] for k in ("id","ticket")}
            self.assertEqual(self.command(agent, "receive", proof)["workspace"], "none")
            self.command(agent, "workspace_read", {**proof, "path":note.name}, expected=403)
            self.command(agent, "report", {**proof,"outcome":"completed","output":"synthetic reply"})
            hub.step("muse")
            self.assertEqual(hub.get("dots",peer["id"])["output"],"synthetic reply")
            with self.assertRaisesRegex(core.Problem, "not_found"):
                hub.get("dots",job["id"])


    @unittest.skipUnless((MUSE / "server.py").is_file(), "requires sibling Musemation")
    def test_an_exec_job_is_not_sent_to_a_server_that_runs_no_commands(self):
        with self.service(MUSE) as (owner, agent):
            hub = core.Hub(self.root / "hub.sqlite3", core.Routes({"muse": owner}), create=True)
            # The real server reports that it allows write, not exec: nothing is stored or sent.
            with self.assertRaisesRegex(core.Problem, "workspace_disabled"):
                hub.submit("owner", "run", {"model":"muse", "workspace":"exec", "prompt":"테스트를 실행해 줘."})
            self.assertEqual(hub.jobs("owner")["jobs"], [])
            self.assertFalse(self.command(agent, "reserve")["available"])
            job, _ = hub.submit("owner", "write", {"model":"muse", "workspace":"write", "prompt":"수정해 줘."})
            self.assertEqual(hub.runs("owner", job["id"]), {"id": job["id"], "runs": [], "next_after": 0, "more": False})

    @unittest.skipUnless((MUSE / "server.py").is_file() and confined(),
                         "requires sibling Musemation and macOS sandbox-exec")
    def test_muse_runs_a_granted_command_and_the_hub_reads_its_record(self):
        self.commands = True
        with self.service(MUSE) as (owner, agent):
            hub = core.Hub(self.root / "hub.sqlite3", core.Routes({"muse": owner}), edges=("dots>muse",),
                           create=True)
            (self.project / "note.txt").write_text("원본\n", encoding="utf-8")
            request = {"model":"muse", "role":"worker", "workspace":"exec", "prompt":"note.txt를 확인해 줘."}
            with self.assertRaisesRegex(core.Problem, "peer_denied"):
                hub.submit("dots", "run", request)
            job, _ = hub.submit("owner", "run", request)
            hub.step("muse")
            ticket = self.command(agent, "reserve")
            proof = {k:ticket[k] for k in ("id", "ticket")}
            self.assertEqual(self.command(agent, "receive", proof)["workspace"], "exec")
            command = "cat note.txt; echo made > made.txt; exit 3"
            done = self.command(agent, "workspace_exec", {**proof, "command":command})
            self.assertEqual((done["outcome"], done["exit_code"], done["output"]), ("exited", 3, "원본\n"))
            self.assertEqual((self.project / "made.txt").read_text(), "made\n")
            # The owner reads the record while the job runs, and still after it ended.
            during = hub.runs("owner", job["id"])["runs"]
            self.assertEqual([(r["command"], r["cwd"], r["outcome"], r["exit_code"], r["output_bytes"])
                              for r in during], [(command, ".", "exited", 3, 7)])
            self.assertNotIn("output", during[0])
            self.command(agent, "report", {**proof, "outcome":"completed", "output":"확인"})
            hub.step("muse")
            self.assertEqual(hub.get("owner", job["id"])["state"], "completed")
            self.assertEqual(hub.runs("owner", job["id"])["runs"], during)
            self.command(agent, "workspace_exec", {**proof, "command":"true"}, expected=409)
            with self.assertRaisesRegex(core.Problem, "owner_only"):
                hub.runs("dots", job["id"])

    @unittest.skipUnless((PICKLE / "server.py").is_file(), "requires sibling Picklimation")
    def test_pickle_roundtrip_and_approval_contract(self):
        with self.service(PICKLE) as (owner, agent):
            hub = core.Hub(self.root / "hub.sqlite3", core.Routes({"pickle": owner}), create=True)
            job, _ = hub.submit("owner", "p1", {"model": "pickle", "prompt": "주문 메뉴를 확인해 줘."})
            hub.step("pickle")
            ticket = self.command(agent, "reserve")
            proof = {k: ticket[k] for k in ("id", "ticket")}
            self.assertEqual(self.command(agent, "receive", proof)["input"], "주문 메뉴를 확인해 줘.")
            self.command(agent, "report", {**proof, "outcome": "completed", "output": "확인 완료"})
            hub.step("pickle")
            done = hub.get("owner", job["id"])
            self.assertEqual((done["state"], done["output"]), ("completed", "확인 완료"))

    @unittest.skipUnless((KEYRING / "server.py").is_file(), "requires sibling Keyrimation")
    def test_keyring_roundtrip_connector_contract(self):
        with self.service(KEYRING) as (owner, agent):
            hub = core.Hub(self.root / "hub.sqlite3", core.Routes({"keyring": owner}), create=True)
            job, _ = hub.submit("owner", "k1", {"model": "keyring", "prompt": "오늘 할 일 확인해 줘."})
            hub.step("keyring")
            ticket = self.command(agent, "reserve")
            proof = {k: ticket[k] for k in ("id", "ticket")}
            self.assertEqual(self.command(agent, "receive", proof)["input"], "오늘 할 일 확인해 줘.")
            self.command(agent, "report", {**proof, "outcome": "completed", "output": "키링 확인"})
            hub.step("keyring")
            done = hub.get("owner", job["id"])
            self.assertEqual((done["state"], done["output"]), ("completed", "키링 확인"))

    @unittest.skipUnless((BIRD / "server.py").is_file(), "requires sibling Birdomation")
    def test_bird_roundtrip_connector_contract(self):
        with self.service(BIRD) as (owner, agent):
            hub = core.Hub(self.root / "hub.sqlite3", core.Routes({"bird": owner}), create=True)
            job, _ = hub.submit("owner", "b1", {"model": "bird", "prompt": "오늘 네이버 일정 확인해 줘."})
            hub.step("bird")
            ticket = self.command(agent, "reserve")
            proof = {k: ticket[k] for k in ("id", "ticket")}
            self.assertEqual(self.command(agent, "receive", proof)["input"], "오늘 네이버 일정 확인해 줘.")
            self.command(agent, "report", {**proof, "outcome": "completed", "output": "버드 확인"})
            hub.step("bird")
            done = hub.get("owner", job["id"])
            self.assertEqual((done["state"], done["output"]), ("completed", "버드 확인"))


class SharedParser(unittest.TestCase):
    @unittest.skipUnless((DUET / "chat.py").is_file() and (MUSE / "chat.py").is_file(),
                         "requires sibling Duetomation and Musemation")
    def test_the_chat_parser_is_one_file_in_three_repositories(self):
        ours = "from core import PROMPT_BYTES, require, valid_text\n"
        hub = (Path(__file__).resolve().parents[1] / "chat.py").read_text()
        self.assertEqual(hub.count(ours), 1)
        shared = hub.replace(ours, "from ledger import PROMPT_BYTES, require, valid_text\n")
        for repo in (DUET, MUSE, PICKLE, KEYRING, BIRD):
            if repo in (DUET, MUSE) or (repo / "chat.py").is_file():
                self.assertEqual((repo / "chat.py").read_text(), shared, repo.name)
