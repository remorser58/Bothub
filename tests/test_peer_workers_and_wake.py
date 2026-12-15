"""Tests for bidirectional peer delegation, work leases, hop guard, live events, and headless wake-run."""
import http.client
import json
from pathlib import Path
import sys
import tempfile
import unittest

import bothub
import core
import peer_wake
from tests.loopback import Loopback, private_home


class WorkerStub:
    def __init__(self):
        self.settings = {m: {"enabled": True} for m in core.PRODUCTS}
        self.sent = []

    def precheck(self, model, ws):
        return core.digest(model)

    def submit(self, row):
        self.sent.append(row["model"])
        return {"state": "completed", "output": "OK " + row["model"]}


class PeerWorkersAndWakeTests(Loopback):
    def setUp(self):
        self.home = private_home(self)
        self.auth = {}
        self.env = {"HOME": str(self.home), "BOTHUB_HOME": str(self.home), "LC_ALL": "C.UTF-8"}
        self.cli("peers", "add", "horon")
        self.cli("peers", "add", "cataly")
        self.cli("peers", "link", "muse", "horon")
        self.hub, self.auth, _ = bothub.load(self.home)
        self.hub.routes = WorkerStub()
        import web
        import threading
        self.o = web.Endpoint(0, self.hub, {"owner": self.auth["owner"]}, True, chat_wait=0)
        self.p = web.Endpoint(0, self.hub, {n: self.auth[n] for n in (*core.PRODUCTS, "horon", "cataly")}, False)
        for srv in (self.o, self.p):
            threading.Thread(target=srv.serve_forever, args=(.01,), daemon=True).start()
            self.addCleanup(srv.server_close)
            self.addCleanup(srv.shutdown)
        self.env.update({"BOTHUB_PORT": str(self.o.server_port), "BOTHUB_PEER_PORT": str(self.p.server_port)})

    def test_bidirectional_delegation_work_lease_and_quota_hold(self):
        # Unlinked agent cannot delegate to horon; workspace access rejected on peers.
        self.http("/peer/hub_delegate", {"model": "horon", "prompt": "blocked", "key": "d1"}, "dots", status=403)
        self.http("/v1/jobs", {"model": "horon", "prompt": "bad ws", "workspace": "read"}, key="w1", status=400)
        # Non-peer built-in cannot reserve peer jobs.
        self.http("/peer/hub_work_reserve", {"wait": 0}, "muse", status=403)

        # Muse delegates directly to horon via allowed edge muse>horon.
        job = self.http("/peer/hub_delegate", {"model": "horon", "prompt": "inspect API diff", "key": "m1"}, "muse")
        self.assertEqual((job["model"], job["state"]), ("horon", "queued"))

        # Reserve -> stale ticket guard -> receive -> report via HTTP and CLI.
        offer = self.http("/peer/hub_work_reserve", {"wait": 0}, "horon")
        self.assertTrue(offer["available"])
        self.assertEqual(offer["id"], job["id"])
        self.http("/peer/hub_work_receive", {"id": offer["id"], "ticket": "wrong-ticket"}, "horon", status=409)
        task = self.http("/peer/hub_work_receive", {"id": offer["id"], "ticket": offer["ticket"]}, "horon")
        self.assertEqual(task["input"], "inspect API diff")
        # Output is forbidden when outcome != completed.
        self.http("/peer/hub_work_report", {"id": offer["id"], "ticket": offer["ticket"],
                  "outcome": "failed", "output": "should fail"}, "horon", status=400)
        done = self.http("/peer/hub_work_report", {"id": offer["id"], "ticket": offer["ticket"],
                         "outcome": "completed", "output": "looks clean"}, "horon")
        self.assertEqual(done["state"], "completed")
        self.assertEqual(self.http("/peer/hub_result", {"id": job["id"]}, "muse")["output"], "looks clean")

        # CLI --as-peer horon work + quota_exhausted hold & owner resume.
        job2 = self.http("/v1/jobs", {"model": "horon", "prompt": "second task"}, key="o2", status=201)
        res2 = json.loads(self.cli("--as-peer", "horon", "work", "reserve", "--wait", "0"))
        self.assertTrue(res2["available"])
        rec2 = json.loads(self.cli("--as-peer", "horon", "work", "receive", res2["id"], res2["ticket"]))
        self.assertEqual(rec2["input"], "second task")
        rep2 = json.loads(self.cli("--as-peer", "horon", "work", "report",
                                 res2["id"], res2["ticket"], "quota_exhausted", expected=2))
        self.assertEqual(rep2["state"], "quota_exhausted")
        self.assertTrue(self.http("/v1/quota")["horon"]["paused"])
        self.http("/v1/jobs", {"model": "horon", "prompt": "third task"}, key="o3", status=409)
        self.cli("resume", "horon")
        self.assertFalse(self.http("/v1/quota")["horon"]["paused"])

    def test_hop_guard_owner_reset_limit_update_and_events_stream(self):
        opened = self.http("/v1/threads", {"title": "hop test", "members": ["horon", "cataly"], "max_hops": 2},
                           status=201)
        tid = opened["id"]
        self.assertEqual(opened["max_hops"], 2)

        # Bot-to-bot hop 1: horon -> cataly
        p1 = self.http("/peer/hub_thread_post", {"thread": tid, "to": "cataly", "text": "step 1", "key": "k1"}, "horon")
        self.assertEqual(p1["hops"], 1)
        inbox_c = self.http("/peer/hub_thread_read", {"inbox": True, "after": 0}, "cataly")
        self.assertTrue(inbox_c["posts"][0]["auto_wake_allowed"])

        # Bot-to-bot hop 2: cataly -> horon (reaches max_hops=2)
        p2 = self.http("/peer/hub_thread_post",
                       {"thread": tid, "reply_to": p1["seq"], "text": "step 2", "key": "k2"}, "cataly")
        self.assertEqual(p2["hops"], 2)
        inbox_h = self.http("/peer/hub_thread_read", {"inbox": True, "after": 0}, "horon")
        self.assertFalse(inbox_h["posts"][0]["auto_wake_allowed"])

        # Hop 3 rejected with 429 bot_hop_limit_reached until owner intervenes.
        self.http("/peer/hub_thread_post",
                  {"thread": tid, "reply_to": p2["seq"], "text": "step 3", "key": "k3"}, "horon", status=429)

        # Owner steer resets hop count to 0.
        steer = self.http(f"/v1/threads/{tid}/posts", {"text": "continue with care", "to": "horon", "key": "s1"},
                          status=201)
        self.assertEqual(steer["hops"], 0)
        p3 = self.http("/peer/hub_thread_post",
                       {"thread": tid, "reply_to": steer["seq"], "text": "back to owner", "key": "k4"}, "horon")
        self.assertEqual(p3["hops"], 1)

        # Raise and clear thread limit via HTTP and CLI.
        updated = self.http(f"/v1/threads/{tid}/limit", {"max_hops": 4})
        self.assertEqual(updated["max_hops"], 4)
        cleared = json.loads(self.cli("thread", "limit", tid, "--clear"))
        self.assertNotIn("max_hops", cleared)

        # Events endpoint + CLI watch --once + SSE /v1/events?stream=1.
        events = self.http(f"/v1/events?thread={tid}&after_post=0&after_job=0")
        self.assertGreaterEqual(len(events["posts"]), 4)
        watched = json.loads(self.cli("watch", "--thread", tid, "--wait", "0", "--once"))
        self.assertEqual(watched["next_post"], events["next_post"])

        conn = http.client.HTTPConnection("127.0.0.1", self.o.server_port, timeout=5)
        try:
            conn.request("GET", f"/v1/events?thread={tid}&after_post=0&stream=1",
                         headers={"Authorization": "Bearer " + self.auth["owner"]})
            resp = conn.getresponse()
            self.assertEqual(resp.status, 200)
            chunk = resp.fp.read1(4096).decode("utf-8")
            self.assertIn("event: batch", chunk)
        finally:
            conn.close()

    def test_wake_run_once_handles_inbox_notes_and_delegated_jobs(self):
        with tempfile.TemporaryDirectory() as tmp:
            harness = Path(tmp) / "echo_harness.py"
            harness.write_text(
                "import json, sys\n"
                "payload = json.loads(sys.stdin.read())\n"
                "tag = f\"post#{payload['seq']}\" if payload['kind'] == 'inbox_note' else payload['id']\n"
                "print(f\"handled:{payload['kind']}:{tag}\")\n",
                encoding="utf-8",
            )
            opened = self.http("/v1/threads", {"title": "wake room", "members": ["horon", "cataly"], "max_hops": 2},
                               status=201)
            tid = opened["id"]
            n1 = self.http("/peer/hub_thread_post", {"thread": tid, "to": "horon", "text": "ping horon", "key": "w1"},
                           "cataly")
            j1 = self.http("/v1/jobs", {"model": "horon", "prompt": "run delegated job"}, key="wj1", status=201)

            with self.subTest("first wake pass processes note and job"):
                import os
                old_env = dict(os.environ)
                os.environ.update(self.env)
                try:
                    summary = peer_wake.execute(
                        bothub, self.home, "horon",
                        preset="command", cmd=sys.executable, extra_args=[str(harness)],
                        auto_reply=True, handle_jobs=True, once=True,
                    )
                finally:
                    os.environ.clear()
                    os.environ.update(old_env)
            self.assertEqual((summary["processed_notes"], summary["processed_jobs"]), (1, 1))
            done = self.http("/v1/jobs/" + j1["id"])
            self.assertEqual((done["state"], done["output"]), ("completed", f"handled:peer_job:{j1['id']}"))
            inbox_c = self.http("/peer/hub_thread_read", {"inbox": True, "after": 0}, "cataly")
            self.assertEqual(inbox_c["posts"][0]["text"], f"handled:inbox_note:post#{n1['seq']}")

            # At max_hops, auto_wake_allowed is False so wake-run does NOT wake harness again.
            opened2 = self.http("/v1/threads", {"title": "cap room", "members": ["horon", "cataly"], "max_hops": 1},
                                status=201)
            self.http("/peer/hub_thread_post",
                      {"thread": opened2["id"], "to": "horon", "text": "at limit", "key": "w2"}, "cataly")
            import os
            old_env = dict(os.environ)
            os.environ.update(self.env)
            try:
                summary2 = peer_wake.execute(
                    bothub, self.home, "horon",
                    preset="command", cmd=sys.executable, extra_args=[str(harness)],
                    auto_reply=True, handle_jobs=False, once=True,
                )
            finally:
                os.environ.clear()
                os.environ.update(old_env)
            self.assertEqual(summary2["processed_notes"], 0)


if __name__ == "__main__":
    unittest.main()
