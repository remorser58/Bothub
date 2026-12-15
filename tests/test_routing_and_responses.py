"""Tests for opt-in auto smart routing (without silent named-model fallback) and POST /v1/responses."""
import http.client
import json
import threading
import time
import unittest

import bothub
import core
import web
from tests.loopback import Loopback, private_home


class RoutingStub:
    def __init__(self):
        self.settings = {m: {"enabled": True} for m in core.PRODUCTS}
        self.blocked = set()
        self.sent = []

    def precheck(self, model, ws):
        if model in self.blocked:
            raise core.Problem(503, "preflight_unavailable")
        return core.digest(model)

    def submit(self, row):
        self.sent.append(row["model"])
        return {"state": "completed", "output": "ROUTED:" + row["model"] + ":" + row["prompt"]}


class RoutingAndResponsesTests(Loopback):
    def setUp(self):
        self.home = private_home(self)
        self.auth = {}
        self.env = {"HOME": str(self.home), "BOTHUB_HOME": str(self.home), "LC_ALL": "C.UTF-8"}
        self.cli("peers", "add", "horon")
        self.routes = RoutingStub()
        self.hub, self.auth, _ = bothub.load(self.home)
        self.hub.routes = self.routes
        self.o = web.Endpoint(0, self.hub, {"owner": self.auth["owner"]}, True, chat_wait=0, keyless=True)
        self.p = web.Endpoint(0, self.hub, {n: self.auth[n] for n in (*core.PRODUCTS, "horon")}, False)
        for srv in (self.o, self.p):
            threading.Thread(target=srv.serve_forever, args=(.01,), daemon=True).start()
            self.addCleanup(srv.server_close)
            self.addCleanup(srv.shutdown)
        self.env.update({"BOTHUB_PORT": str(self.o.server_port), "BOTHUB_PEER_PORT": str(self.p.server_port)})

    def test_routing_cli_persistence_and_explicit_auto_only_policy(self):
        # Empty home: model="auto" refuses loudly with 409 routing_not_configured.
        self.http("/v1/jobs", {"model": "auto", "prompt": "hi"}, key="auto-unset", status=409)

        # Configure routing via CLI (and verify disk persistence via bothub.load).
        set_w = json.loads(self.cli("routing", "set", "worker", "muse", "duet", "horon"))
        self.assertTrue(set_w["changed"])
        set_r = json.loads(self.cli("routing", "set", "reviewer", "dots", "muse"))
        self.assertEqual(set_r["routing"]["reviewer"], ["dots", "muse"])
        listed = json.loads(self.cli("routing", "list"))
        self.assertEqual(listed["routing"], {"worker": ["muse", "duet", "horon"], "reviewer": ["dots", "muse"]})
        loaded_hub, _, _ = bothub.load(self.home)
        self.assertEqual(loaded_hub.routes.settings["routing"], listed["routing"])

        # Apply routing into active routes and test role selection & unhealthy skip.
        self.routes.settings["routing"] = listed["routing"]
        j_worker = self.http("/v1/jobs", {"model": "auto", "role": "worker", "prompt": "p1"}, key="w1", status=201)
        self.assertEqual(j_worker["model"], "muse")
        j_rev = self.http("/v1/jobs", {"model": "auto", "role": "reviewer", "prompt": "p2"}, key="r1", status=201)
        self.assertEqual(j_rev["model"], "dots")

        # Pausing muse makes auto skip to duet; blocking duet preflight makes auto skip to horon.
        self.http("/v1/quota/muse/pause", {})
        self.routes.blocked.add("duet")
        j_skip = self.http("/v1/jobs", {"model": "auto", "role": "worker", "prompt": "p3"}, key="w2", status=201)
        self.assertEqual(j_skip["model"], "horon")

        # Critical invariant: explicit named model NEVER falls back silently even when routing is configured!
        self.http("/v1/jobs", {"model": "muse", "role": "worker", "prompt": "strict"}, key="named-muse", status=409)

        # If all candidates for a role are paused/blocked, auto returns 409 no_healthy_route.
        self.http("/v1/quota/horon/pause", {})
        self.http("/v1/jobs", {"model": "auto", "role": "worker", "prompt": "none"}, key="w3", status=409)

        cleared = json.loads(self.cli("routing", "clear", "reviewer"))
        self.assertNotIn("reviewer", cleared["routing"])
        cleared_all = json.loads(self.cli("routing", "clear"))
        self.assertEqual(cleared_all["routing"], {})

    def test_responses_api_sync_background_empty_cancel_stream_and_keyless_auto(self):
        caps = self.http("/v1/capabilities")
        self.assertTrue(caps["responses"])
        self.assertEqual(caps["routing"], "explicit_auto_only")
        self.assertEqual(caps["smart_routing_model"], "auto")

        # Validation errors on /v1/responses.
        self.http("/v1/responses", {"model": "muse", "input": "hi", "store": False}, key="bad-1", status=400)
        self.http("/v1/responses", {"model": "muse", "input": "hi", "previous_response_id": "resp_1"},
                  key="bad-2", status=400)

        # Background create -> GET retrieval -> non-background cancel refused.
        self.routes.settings["routing"] = {"worker": ["muse", "duet"]}
        bg = self.http("/v1/responses", {
            "model": "auto",
            "instructions": "Be brief.",
            "input": [{"role": "user", "content": [{"type": "input_text", "text": "ping"}]}],
            "background": True,
            "metadata": {"source": "test"},
        }, key="resp-bg-1", status=200)
        self.assertEqual((bg["object"], bg["status"], bg["model"]), ("response", "queued", "muse"))
        rid = bg["id"]
        self.assertTrue(rid.startswith("resp_"))

        # Empty-body POST /v1/responses/<id>/cancel without Content-Type or Content-Length works cleanly.
        conn = http.client.HTTPConnection("127.0.0.1", self.o.server_port, timeout=5)
        try:
            conn.request("POST", f"/v1/responses/{rid}/cancel", headers={"Authorization": "Bearer " + self.auth["owner"]})
            cancel_resp = conn.getresponse()
            self.assertEqual(cancel_resp.status, 200)
            cancelled = json.loads(cancel_resp.read())
            self.assertEqual(cancelled["status"], "cancelled")
        finally:
            conn.close()

        # Run a second background response through completion & GET retrieve.
        room = self.http("/v1/threads", {"title": "resp room", "members": ["muse"]}, status=201)["id"]
        bg2 = self.http("/v1/responses", {"model": "muse", "input": "complete me", "background": True},
                        key="resp-bg-2", extra={"X-Bothub-Thread": room}, status=200)
        self.hub.step("muse")
        done = self.http("/v1/responses/" + bg2["id"])
        self.assertEqual(done["status"], "completed")
        out_text = done["output"][0]["content"][0]["text"]
        self.assertTrue(out_text.startswith("ROUTED:muse:"))
        self.assertIn("complete me", out_text)

        # Streaming SSE response (holds until worker step finishes).
        def finish_soon():
            time.sleep(0.08)
            self.hub.step("muse")

        threading.Thread(target=finish_soon, daemon=True).start()
        conn = http.client.HTTPConnection("127.0.0.1", self.o.server_port, timeout=5)
        try:
            payload = json.dumps({"model": "muse", "input": "stream me", "stream": True}).encode()
            conn.request("POST", "/v1/responses", payload, headers={
                "Authorization": "Bearer " + self.auth["owner"],
                "Content-Type": "application/json",
                "Content-Length": str(len(payload)),
                "Idempotency-Key": "resp-stream-1",
            })
            s_resp = conn.getresponse()
            self.assertEqual(s_resp.status, 200)
            raw_sse = s_resp.read().decode("utf-8")
            self.assertIn("event: response.created", raw_sse)
            self.assertIn("event: response.output_text.delta", raw_sse)
            self.assertIn("event: response.completed", raw_sse)
            self.assertIn("ROUTED:muse:", raw_sse)
            self.assertIn("stream me", raw_sse)
        finally:
            conn.close()

        # Keyless replay: send twice without Idempotency-Key -> same job ID after completion.
        first = self.http("/v1/responses", {"model": "muse", "input": "keyless once", "background": True}, status=200)
        self.hub.step("muse")
        second = self.http("/v1/responses", {"model": "muse", "input": "keyless once", "background": True}, status=200)
        self.assertEqual(first["id"], second["id"])
        self.assertEqual(second["status"], "completed")


if __name__ == "__main__":
    unittest.main()
