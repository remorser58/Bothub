"""Offline cross-repository contracts using only disposable local state and simulated agents.

Run with trusted sibling checkouts of Duetomation and Musemation. No real account,
API endpoint, deployment path, device, proxy, account key or CLI profile is used.
"""
from contextlib import contextmanager
from pathlib import Path
import select
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import core


ROOT = Path(__file__).resolve().parents[2]
DUET = ROOT / "Duetomation"
MUSE = ROOT / "Musemation"


def local_ports():
    with socket.socket() as owner, socket.socket() as worker:
        owner.bind(("127.0.0.1", 0))
        worker.bind(("127.0.0.1", 0))
        return owner.getsockname()[1], worker.getsockname()[1]


class SiblingTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.project = self.root / "project"
        self.project.mkdir()
        self.python = [sys.executable, "-B", "-E", "-s"]

    @contextmanager
    def service(self, repo):
        private = self.root / "state"
        model = repo.name.lower()
        self.env = {"HOME": str(self.root), model.upper() + "_HOME": str(private),
                    "LC_ALL": "C.UTF-8"}
        cmd = self.python + [str(repo / "server.py")]
        subprocess.run(cmd + ["init"], cwd=self.root, env=self.env,
                       capture_output=True, check=True, timeout=10)
        owner, worker = local_ports()
        args = ["serve", "--port", str(owner), "--worker-port", str(worker)]
        if repo == MUSE:
            args += ["--workspace", str(self.project), "--allow-write"]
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


class SharedParser(unittest.TestCase):
    @unittest.skipUnless((DUET / "chat.py").is_file() and (MUSE / "chat.py").is_file(),
                         "requires sibling Duetomation and Musemation")
    def test_the_chat_parser_is_one_file_in_three_repositories(self):
        ours = "from core import PROMPT_BYTES, require, valid_text\n"
        hub = (Path(__file__).resolve().parents[1] / "chat.py").read_text()
        self.assertEqual(hub.count(ours), 1)
        shared = hub.replace(ours, "from ledger import PROMPT_BYTES, require, valid_text\n")
        for repo in (DUET, MUSE):
            self.assertEqual((repo / "chat.py").read_text(), shared, repo.name)
