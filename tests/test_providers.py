"""Local protocol fixtures only. No real account, hub, model, or billing."""
import http.server
import json
import copy
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import os
import socketserver
import stat
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import patch
import tempfile
import threading
import unittest
import uuid

import bothub
from providers import Providers
from core import Hub, Routes, Problem, NAMES, HINTS, remote


JOB = "a4eea0ad-5d5a-4dda-9a18-9949f3228e1a"
TOKEN = "local-test-credential-only"
MESSAGE = "m-20261211T003510Z-a110"
AGENT = {"agent_id": "worker-01", "project": "project-a", "dot": "first",
         "state": "waiting", "active_poll_count": 1}
TURN = {"model": "gemini", "prompt": "turn"}


class SocketFixture(socketserver.StreamRequestHandler):
    def handle(self):
        for line in self.rfile:
            req = json.loads(line)
            method = req["method"]
            self.server.calls.append(req)
            response = {"id": req["id"]}
            if method == "hello":
                result = {"protocol_version": 1}
            elif method == "agent.list":
                result = {"agents": getattr(self.server,"agents",[self.server.agent])}
            elif method == "agent.status":
                listed = getattr(self.server,"agents",[self.server.agent])
                asked = next((a for a in listed if a["agent_id"]==req["params"]["agent_id"]),self.server.agent)
                result = {"agent": asked, "recent_messages": self.server.history}
            elif method == "message.inbox":
                result = {"messages": self.server.inbox}
            elif method == "message.send_read_only":
                if self.server.lose:
                    return
                result = {"ok": True, "message": dict(req["params"], id=MESSAGE, read_only=True,
                                                       direction="to_agent")}
            elif method == "message.await":
                reply = getattr(self.server,"replies",{}).get(req["params"]["agent_id"],self.server.reply)
                result = {"found": reply is not None, "reply": reply}
            else:
                raise AssertionError("unexpected hub method")
            response["result"] = result
            self.wfile.write(json.dumps(response).encode() + b"\n")


class BrowserFixture(http.server.BaseHTTPRequestHandler):
    # Like the gateway, it keeps a connection open between requests.
    protocol_version = "HTTP/1.1"

    def log_message(self, *_):
        pass

    def dispatch(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        self.server.calls.append((self.command, self.path, self.headers, raw))
        self.server.peers.append(self.client_address)
        if self.command == "POST" and self.server.lose:
            self.close_connection = True
            return
        served = "completion" if self.command == "POST" else "pool" if self.path == "/v1/pool" else "preflight"
        reply = getattr(self.server, served)
        status, headers, data = reply(self.headers) if callable(reply) else reply
        if self.path == "/v1/capabilities" and self.server.hang_up:
            headers = {**headers, "Connection": "close"}
            self.close_connection = True
        payload = json.dumps(data).encode()
        self.send_response(status)
        for h, v in headers.items():
            self.send_header(h, v)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    do_POST = do_GET = dispatch


class Fixtures(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name).resolve()
        if len(str(self.home).encode()) > 85:
            self.temp2 = tempfile.TemporaryDirectory(dir="/tmp")
            self.addCleanup(self.temp2.cleanup)
            self.home = Path(self.temp2.name).resolve()

    def run_fixture(self, endpoint):
        endpoint.lose = endpoint.hang_up = False
        endpoint.calls, endpoint.peers = [], []
        threading.Thread(target=endpoint.serve_forever, args=(.01,), daemon=True).start()
        self.addCleanup(endpoint.server_close)
        self.addCleanup(endpoint.shutdown)

    def reopen(self, hub, settings, **options):
        """The hub starts again on the same ledger."""
        hub = Hub(hub.path, Routes(settings), **options)
        hub.recover()
        return hub


class DotTests(Fixtures):
    def setUp(self):
        super().setUp()
        self.path = self.home / "c.sock"
        try:
            self.hub = socketserver.UnixStreamServer(str(self.path), SocketFixture)
        except PermissionError:
            # Restricted sandboxes can deny AF_UNIX. Keep the same JSON-line
            # fixture/requests and exercise the protocol over an in-memory wire.
            self.path.touch(0o600)
            self.hub = SimpleNamespace(lose=False, calls=[])
            self.simulate_socket()
        else:
            self.path.chmod(0o600)
            self.run_fixture(self.hub)
        self.hub.agent = dict(AGENT)
        self.hub.reply = None
        self.hub.history, self.hub.inbox = [], []
        self.config = {"dots": {"socket": str(self.path), "agent": "worker-01",
                                "project": "project-a", "dot": "first"}}
        self.providers = Providers(self.config)

    def simulate_socket(self):
        fixture = self
        original = Path.lstat

        def mock_lstat(path):
            entry = original(path)
            if path == fixture.path:
                return os.stat_result((stat.S_IFSOCK | stat.S_IMODE(entry.st_mode), *entry[1:]))
            return entry

        class Stream(BytesIO):
            def connect(self, path):
                fixture.assertEqual(path, str(fixture.path))

            def settimeout(self, timeout):
                fixture.assertGreater(timeout, 0)

            def makefile(self, mode):
                return self

            def sendall(self, packet):
                handler = SimpleNamespace(rfile=BytesIO(packet), wfile=BytesIO(), server=fixture.hub)
                SocketFixture.handle(handler)
                self.seek(0)
                self.truncate()
                self.write(handler.wfile.getvalue())
                self.seek(0)

            def shutdown(self, mode):
                self.close()

        simulated = SimpleNamespace(AF_UNIX=1, SOCK_STREAM=1, SHUT_RDWR=2,
                                    socket=lambda *_: Stream())
        for mock in (patch.object(Path, "lstat", mock_lstat), patch("providers.socket", simulated)):
            mock.start()
            self.addCleanup(mock.stop)

    def submit(self):
        return self.providers.submit("dots", JOB, "문제를 검토", "reviewer")

    def reply(self, **changes):
        self.hub.reply = dict({"re_id": MESSAGE, "task": "bothub-" + JOB, "kind": "result",
                               "agent_id": "worker-01", "project": "project-a", "text": "보고됨",
                               "direction": "to_local"}, **changes)

    def test_probe_never_sends(self):
        self.assertEqual(self.providers.probe("dots")["state"],"ready")
        self.assertEqual([m["method"] for m in self.hub.calls],["hello","agent.list"])

    def test_one_send_many_read_only_polls(self):
        pending = self.submit()
        self.assertEqual(pending["state"], "running")
        sent = self.hub.calls[-1]
        self.assertEqual(sent["method"], "message.send_read_only")
        self.assertEqual(sent["params"]["request_id"], "bothub-" + JOB)
        self.assertIn("문제를 검토", sent["params"]["text"])
        args = ("dots", JOB, pending["handle"])
        self.assertEqual(self.providers.poll(*args), pending)
        self.assertEqual(self.hub.calls[-1]["params"],
                         {"agent_id": "worker-01", "re_id": MESSAGE, "timeout_s": 0})
        for kind in ("ack", "step", "note"):
            self.reply(kind=kind)
            self.assertEqual(self.providers.poll(*args), pending)
        for kind in ("block", "question", "exec_interrupted"):
            self.reply(kind=kind)
            self.assertEqual(self.providers.poll(*args)["state"], "failed")
        for kind in ("answer", "result"):
            self.reply(kind=kind)
            self.assertEqual(Providers(self.config).poll(*args), {"state": "completed", "output": "보고됨"})
        self.assertEqual(sum(req["method"].startswith("message.send") for req in self.hub.calls), 1)

    def test_progress_after_terminal_does_not_hide_result(self):
        handle = self.submit()["handle"]
        self.reply()
        answer = self.hub.reply
        self.reply(kind="note")
        self.hub.history = [self.hub.reply, dict(answer, re_id="irrelevant"), answer]
        poll = lambda: self.providers.poll("dots", JOB, handle)
        self.assertEqual(poll(), {"state": "completed", "output": "보고됨"})
        self.assertEqual(self.hub.calls[-1]["method"], "agent.status")
        self.hub.history += [dict(answer, text="contradiction")]
        self.assertEqual(poll()["state"], "uncertain")
        self.hub.history = [self.hub.reply] * 20
        self.hub.inbox = [answer, self.hub.reply]
        self.assertEqual(poll(), {"state": "completed", "output": "보고됨"})
        self.assertEqual(self.hub.calls[-1]["method"], "message.inbox")
        self.assertEqual(self.hub.calls[-1]["params"], {"agent_id": "worker-01", "include_read": True})
        self.assertEqual(sum(m["method"] == "message.send_read_only" for m in self.hub.calls), 1)

    def test_a_result_is_taken_without_reading_the_agents_other_messages(self):
        handle = self.submit()["handle"]
        self.reply()
        # The history holds every recent message of the agent, of any size. A result needs none of it.
        self.hub.history = [dict(self.hub.reply, re_id="another-request", text="x" * 70000)] * 20
        self.assertEqual(self.providers.poll("dots", JOB, handle), {"state": "completed", "output": "보고됨"})
        self.assertEqual([m["method"] for m in self.hub.calls if m["method"] != "hello"][-1], "message.await")

    def test_correlated_answer_only(self):
        handle = self.submit()["handle"]
        for changes in ({"agent_id": "other"}, {"task": "other"}, {"re_id": "other"},
                        {"project": "other"}, {"direction": "to_agent"},
                        {"text": ""}, {"text": "가" * 22000}, {"kind": "anything"},
                        {"kind":"question","task":"another-job"}):
            self.reply(**changes)
            self.assertEqual(self.providers.poll("dots", JOB, handle)["state"], "uncertain")
        self.hub.calls.clear()
        for model, job, ticket in (("dots", JOB, "bogus"), ("dots", str(uuid.uuid4()), handle),
                                   ("gemini", JOB, handle)):
            self.assertEqual(self.providers.poll(model, job, ticket)["state"], "uncertain")
        self.config["dots"]["agent"] = "worker-02"
        self.assertEqual(Providers(self.config).poll("dots", JOB, handle)["state"], "uncertain")
        self.assertFalse(self.hub.calls)

    def test_wrong_agent_no_send(self):
        for changes in ({"project": "other"}, {"dot": "wrong"}, {"agent_id": "forgotten"},
                        {"state": "paused"}, {"state": "dead"}):
            self.hub.agent = dict(AGENT, **changes)
            self.assertEqual(self.submit()["state"], "failed")
        self.assertFalse(any(req["method"].startswith("message.send") for req in self.hub.calls))

    def test_two_named_agents_keep_their_receipts_across_reorder_and_restart(self):
        hub=self.pooled()
        jobs=[hub.submit("owner",name,{"model":"dots","prompt":name})[0] for name in ("one","two")]
        self.assertEqual([j["account"] for j in jobs],["alpha","beta"])
        self.pool["dots"]["agents"].reverse()
        hub=self.reopen(hub,self.pool)
        hub.step("dots","beta")
        hub.step("dots","alpha")
        sent=[m["params"] for m in self.hub.calls if m["method"]=="message.send_read_only"]
        self.assertEqual([(m["agent_id"],m["dot"],m["project"],m["request_id"]) for m in sent],
                         [("worker-02","second","project-b","bothub-"+jobs[1]["id"]),
                          ("worker-01","first","project-a","bothub-"+jobs[0]["id"])])
        self.hub.replies={m["agent_id"]:dict(agent_id=m["agent_id"],project=m["project"],task=m["task"],
                             re_id=MESSAGE,kind="result",direction="to_local",text=m["project"]) for m in sent}
        hub=self.reopen(hub,self.pool)
        hub.step("dots","alpha")
        hub.step("dots","beta")
        self.assertEqual([hub.get("owner",j["id"])["output"] for j in jobs],["project-a","project-b"])
        self.assertEqual([m["params"]["agent_id"] for m in self.hub.calls if m["method"]=="message.await"],
                         ["worker-01","worker-02"])
        self.assertEqual(sum(m["method"]=="message.send_read_only" for m in self.hub.calls),2)

    def pooled(self):
        self.hub.agents=[dict(AGENT),dict(AGENT,agent_id="worker-02",project="project-b",dot="second")]
        self.pool={"dots":{"enabled":True,"socket":str(self.path),"project":"project-a","agents":[
            {"account":"alpha","agent":"worker-01","dot":"first"},
            {"account":"beta","agent":"worker-02","dot":"second","project":"project-b"}]}}
        return Hub(self.home/"hub.sqlite3",Routes(self.pool),create=True)

    def sends(self):
        return [m["params"]["agent_id"] for m in self.hub.calls if m["method"]=="message.send_read_only"]

    def test_a_member_whose_worker_is_not_waiting_gets_no_new_job(self):
        hub=self.pooled()
        self.hub.agents[0]["state"]="paused"
        job,_=hub.submit("owner","one",{"model":"dots","prompt":"one"})
        self.assertEqual(job["account"],"beta")
        del self.hub.agents[1]  # beta's worker is no longer registered
        with self.assertRaisesRegex(Problem,"dots_not_active"):
            hub.submit("owner","two",{"model":"dots","prompt":"two"})
        # The job beta already holds is not sent, and beta is held until the owner looks.
        hub.step("dots","beta")
        self.assertEqual(hub.get("owner",job["id"])["error"],"dots_not_active")
        self.assertEqual([row["paused"] for row in hub.status("owner")["dots"]["accounts"]],[None,"dots_not_active"])
        self.assertEqual(self.sends(),[])

    def test_a_hold_on_a_member_survives_the_switch_to_that_worker_alone(self):
        hub=self.pooled()
        hub.control("dots",True,account="alpha")
        # The pool is taken out. The route now names alpha's own worker and no account.
        alone={"dots":{"enabled":True,"socket":str(self.path),"project":"project-a","agent":"worker-01","dot":"first"}}
        hub=self.reopen(hub,alone)
        self.assertEqual(hub.status("owner")["dots"]["unnamed_holds"],[{"account":"alpha","paused":"manual"}])
        with self.assertRaisesRegex(Problem,"account_hold_unnamed"):
            hub.submit("owner","one",{"model":"dots","prompt":"one"})
        hub.control("dots",False,account="alpha")
        hub.submit("owner","one",{"model":"dots","prompt":"one"})
        hub.step("dots")
        self.assertEqual(self.sends(),["worker-01"])

    def test_a_changed_route_default_leaves_a_member_that_overrides_it_bound(self):
        hub=self.pooled()
        jobs=[hub.submit("owner",name,{"model":"dots","prompt":name})[0] for name in ("one","two")]
        hub.step("dots","alpha")
        hub.step("dots","beta")
        self.assertEqual(self.sends(),["worker-01","worker-02"])
        self.pool["dots"]["project"]="project-c"  # beta names its own project; alpha followed the default
        hub=self.reopen(hub,self.pool)
        self.hub.replies={"worker-02":dict(agent_id="worker-02",project="project-b",task="bothub-"+jobs[1]["id"],
                                           re_id=MESSAGE,kind="result",direction="to_local",text="done")}
        hub.step("dots","beta")
        self.assertEqual(hub.get("owner",jobs[1]["id"])["output"],"done")
        hub.step("dots","alpha")
        moved=hub.get("owner",jobs[0]["id"])
        self.assertEqual((moved["state"],moved["error"]),("uncertain","route_changed"))
        self.assertEqual(len(self.sends()),2)

    def test_missing_receipt_never_resubmits(self):
        self.hub.lose = True
        self.assertEqual(self.submit()["state"], "uncertain")
        self.assertEqual(len(self.hub.calls), 3)

    def test_unsafe_socket_rejected(self):
        self.path.chmod(0o666)
        self.assertEqual(self.submit()["state"], "failed")
        self.assertFalse(self.hub.calls)


class GeminiTests(Fixtures):
    def setUp(self):
        super().setUp()
        self.key = self.home / "key"
        self.key.write_text(TOKEN + "\n")
        self.key.chmod(0o600)
        self.api = http.server.ThreadingHTTPServer(("127.0.0.1", 0), BrowserFixture)
        self.api.preflight = (200, {}, {
            "contract_version": 1, "object": "gemination.capabilities", "backend": "browser",
            "protocols": {"chat_completions": {"supported": True, "path": "/v1/chat/completions"}},
            "idempotency": {"supported": True, "header": "Idempotency-Key",
                            "unknown_outcome": "not_resent", "replay_completed": True}})
        self.api.completion = (200, {"X-Gemination-Idempotency": "recorded"}, {
            "object": "chat.completion", "model": "gemini-web", "choices": [
                {"finish_reason": "stop", "message": {"role": "assistant", "content": "완료"}}]})
        self.run_fixture(self.api)
        self.cfg = {"port": self.api.server_port, "key_file": str(self.key)}

    def submit(self):
        return Providers({"gemini": self.cfg}).submit("gemini", JOB, "hello", "worker")

    def test_probe_never_posts(self):
        self.assertEqual(Providers({"gemini":self.cfg}).probe("gemini")["state"],"ready")
        self.assertEqual([a[:2] for a in self.api.calls],[("GET","/v1/capabilities")])

    def test_browser_contract_scope_and_single_post(self):
        self.assertEqual(self.submit(), {"state": "completed", "output": "완료"})
        self.assertEqual([a[:2] for a in self.api.calls],
                         [("GET", "/v1/capabilities"), ("POST", "/v1/chat/completions")])
        _, _, headers, body = self.api.calls[-1]
        self.assertEqual(headers["Idempotency-Key"], "bothub-" + JOB)
        self.assertEqual(headers["Authorization"], "Bearer " + TOKEN)
        self.assertNotIn(TOKEN.encode(), body)
        self.assertEqual(json.loads(body)["user"], "bothub-" + JOB)

    def test_the_check_and_the_send_share_one_connection_or_nothing_is_sent(self):
        self.assertEqual(self.submit()["state"], "completed")
        self.assertEqual(len(set(self.api.peers)), 1)
        self.api.calls.clear()
        self.api.hang_up = True  # the gateway closes the connection after the check
        self.assertEqual(self.submit(), {"state": "failed", "error": "provider_preflight"})
        self.assertEqual([a[:2] for a in self.api.calls], [("GET", "/v1/capabilities")])

    def test_pin_and_verify_pool_account(self):
        self.api.preflight[2]["pooling"] = {"enabled": True}
        self.assertEqual(self.submit()["error"], "gemini_pool_requires_account")
        self.assertEqual(len(self.api.calls), 1)
        self.cfg["account"] = "alpha"
        self.api.completion[1]["X-Gemination-Account"] = "alpha"
        self.assertEqual(self.submit()["state"], "completed")
        self.assertEqual(self.api.calls[-1][2]["X-Gemination-Account"], "alpha")
        self.api.completion[1]["X-Gemination-Account"] = "beta"
        self.assertEqual(self.submit()["state"], "uncertain")

    def pooled_hub(self,cap=25):
        self.api.pool=(200,{}, {"object":"gemination.pool","id":"work","accounts":[
                                  {"id":"alpha"},{"id":"beta"},{"id":"Unused_ALIAS"}]})
        cap_doc=self.api.preflight[2]
        cap_doc["pooling"]={"enabled":True,"id":"work","account_header":"X-Gemination-Account"}
        cap_doc["idempotency"]["account_pin_in_fingerprint"]=True
        self.cfg.update(enabled=True,accounts=["alpha","beta"])
        self.success=copy.deepcopy(self.api.completion)
        return Hub(self.home/"hub.db",Routes({"gemini":self.cfg}),edges=["dots>gemini"],cap=cap,create=True)

    def receipt(self,headers):
        status,reply,body=copy.deepcopy(self.success)
        pin=headers["X-Gemination-Account"]
        reply["X-Gemination-Account"]=pin
        body["choices"][0]["message"]["content"]=pin
        return status,reply,body

    def test_parallel_pins_enforce_aggregate_cap_and_deduplicate_after_restart(self):
        hub=self.pooled_hub(cap=2)
        request={"model":"gemini","prompt":"one synthetic turn"}
        event=threading.Event()
        first_entered=threading.Event()
        def finish(headers):
            if headers["X-Gemination-Account"]=="alpha":
                first_entered.set()
                event.wait(3)
            return self.receipt(headers)
        self.api.completion=finish
        with ThreadPoolExecutor(6) as calls:
            copies=list(calls.map(lambda _:hub.submit("owner","one",request),range(8)))
            self.assertEqual(sum(fresh for _,fresh in copies),1)
            first=copies[0][0]
            self.assertEqual({j["id"] for j,_ in copies},{first["id"]})
            one=calls.submit(hub.step,"gemini","alpha")
            try:
                self.assertTrue(first_entered.wait(2))
                peer,_=hub.submit("dots","two",request)
                self.assertNotIn("account",peer)
                self.assertEqual(hub.get("owner",peer["id"])["account"],"beta")
                self.assertNotIn("accounts",hub.status("dots")["gemini"])
                stalled,_=hub.submit("owner","three",request)
                self.assertEqual(stalled["account"],"alpha")
                self.assertFalse(hub.step("gemini","alpha"))
                self.assertTrue(hub.step("gemini","beta"))
                self.assertEqual(hub.get("dots",peer["id"])["output"],"beta")
            finally:
                event.set()
            self.assertTrue(one.result(2))
        self.assertFalse(hub.step("gemini","alpha"))
        snap=hub.status("owner")["gemini"]
        self.assertEqual((snap["dispatches_5h"],snap["queued"],snap["in_flight"]),(2,1,0))
        self.assertEqual([(a["account"],a["queued"],a["dispatches_5h"]) for a in snap["accounts"]],
                         [("alpha",1,1),("beta",0,1)])
        self.cfg["accounts"].reverse()
        replay,fresh=self.reopen(hub,{"gemini":self.cfg},cap=2).submit("owner","one",request)
        self.assertEqual((replay["id"],replay["account"],replay["output"],fresh),(first["id"],"alpha","alpha",False))
        self.assertEqual([(h["X-Gemination-Account"],h["Idempotency-Key"]) for m,_,h,_ in self.api.calls if m=="POST"],
                         [("alpha","bothub-"+first["id"]),("beta","bothub-"+peer["id"])])

    def test_account_receipt_and_cooldown_do_not_resend_or_pause_other_members(self):
        hub=self.pooled_hub()
        first,_=hub.submit("owner","one",TURN)
        self.api.completion=(429,{}, {"error":{"code":"pool_cooldown"}})
        self.assertTrue(hub.step("gemini","alpha"))
        self.assertEqual(hub.get("owner",first["id"])["error"],"gemini_cooldown")
        self.assertIsNone(hub.status("owner")["gemini"]["paused"])
        self.assertEqual(hub.status("owner")["gemini"]["accounts"][0]["paused"],"gemini_cooldown")
        hub.control("gemini",True)
        hub.control("gemini",False)
        second,_=hub.submit("owner","two",TURN)
        self.assertEqual(second["account"],"beta")
        self.api.completion=(200,{**self.success[1],"X-Gemination-Account":"alpha"},self.success[2])
        hub.step("gemini","beta")
        self.assertEqual(hub.get("owner",second["id"])["state"],"uncertain")
        with self.assertRaisesRegex(Problem,"accounts_paused"):
            hub.submit("owner","three",TURN)
        hub=self.reopen(hub,{"gemini":self.cfg})
        hub.control("gemini",False,account="alpha")
        self.api.completion=self.receipt
        third,_=hub.submit("owner","three",TURN)
        hub.step("gemini","alpha")
        self.assertEqual(hub.get("owner",third["id"])["output"],"alpha")
        self.assertFalse(hub.submit("owner","two",TURN)[1])
        self.assertEqual([h["X-Gemination-Account"] for m,_,h,_ in self.api.calls if m=="POST"],
                         ["alpha","beta","alpha"])

    def test_a_refused_gateway_key_holds_the_route_and_blocks_no_other_job(self):
        hub=self.pooled_hub()
        one,_=hub.submit("owner","one",TURN)
        two,_=hub.submit("owner","two",TURN)
        self.api.pool=(401,{}, {"error":{"code":"invalid_api_key"}})
        self.assertTrue(hub.step("gemini",one["account"]))
        refused=hub.get("owner",one["id"])
        self.assertEqual((refused["state"],refused["error"]),("login_required","gemini_gateway_auth"))
        self.assertEqual(hub.status("owner")["gemini"]["paused"],"login_required")
        self.assertFalse(hub.step("gemini",two["account"]))
        self.assertEqual(hub.get("owner",two["id"])["state"],"queued")
        with self.assertRaisesRegex(Problem,"gemini_gateway_auth"):
            hub.submit("owner","three",TURN)
        self.assertFalse(any(m=="POST" for m,_,_,_ in self.api.calls))

    def test_a_member_hold_survives_the_switch_to_one_fixed_account(self):
        hub=self.pooled_hub()
        hub.control("gemini",True,account="alpha")
        del self.cfg["accounts"]
        self.cfg["account"]="alpha"
        hub=self.reopen(hub,{"gemini":self.cfg})
        self.assertEqual([(row["account"],row["paused"]) for row in hub.status("owner")["gemini"]["accounts"]],
                         [("alpha","manual")])
        with self.assertRaisesRegex(Problem,"accounts_paused"):
            hub.submit("owner","one",TURN)
        hub.control("gemini",False,account="alpha")
        self.api.completion=self.receipt
        job,_=hub.submit("owner","one",TURN)
        self.assertNotIn("account",job)
        # A hold placed after the job was queued stops it as well.
        hub.control("gemini",True,account="alpha")
        self.assertFalse(hub.step("gemini"))
        self.assertFalse(any(m=="POST" for m,_,_,_ in self.api.calls))
        hub.control("gemini",False,account="alpha")
        self.assertTrue(hub.step("gemini"))
        self.assertEqual(hub.get("owner",job["id"])["output"],"alpha")
        self.assertEqual(hub.status("owner")["gemini"]["accounts"][0]["dispatches_5h"],1)

    def test_a_hold_on_an_account_the_route_no_longer_names_stops_the_route(self):
        hub=self.pooled_hub()
        hub.control("gemini",True,account="alpha")
        del self.cfg["accounts"]  # the gateway would now pick the account itself, perhaps the held one
        del self.api.preflight[2]["pooling"]
        hub=self.reopen(hub,{"gemini":self.cfg},edges=["dots>gemini"])
        self.assertEqual(hub.status("owner")["gemini"]["unnamed_holds"],[{"account":"alpha","paused":"manual"}])
        self.assertNotIn("unnamed_holds",hub.status("dots")["gemini"])
        with self.assertRaisesRegex(Problem,"account_hold_unnamed"):
            hub.submit("owner","one",TURN)
        for pause,account in ((True,"alpha"),(False,"beta")):  # such a hold is lifted, never placed
            with self.assertRaisesRegex(Problem,"unknown_account"):
                hub.control("gemini",pause,account=account)
        hub.control("gemini",False,account="alpha")
        self.assertNotIn("unnamed_holds",hub.status("owner")["gemini"])
        job,_=hub.submit("owner","one",TURN)
        # A job that was queued before the hub knew of such a hold waits with it.
        with hub.tx() as db:
            db.execute("INSERT INTO account_holds VALUES('gemini','alpha','manual')")
        self.assertFalse(hub.step("gemini"))
        self.assertGreater(hub.next_delay("gemini"),1)  # its dispatcher sleeps until the deadline, not 50 ms
        self.assertFalse(any(m=="POST" for m,_,_,_ in self.api.calls))
        hub.control("gemini",False,account="alpha")
        self.assertTrue(hub.step("gemini"))
        self.assertEqual(hub.get("owner",job["id"])["output"],"완료")

    def fixed_job(self):
        """A job queued for alpha after the pool was turned into that one fixed account."""
        hub=self.pooled_hub()
        del self.cfg["accounts"]
        self.cfg["account"]="alpha"
        hub=self.reopen(hub,{"gemini":self.cfg})
        self.api.completion=self.receipt
        return hub,hub.submit("owner","one",TURN)[0]

    def test_a_fixed_account_job_stays_with_the_pool_it_was_queued_for(self):
        hub,job=self.fixed_job()
        # Another gateway answers on the port. It serves a different pool under the same alias.
        self.api.pool[2]["id"]=self.api.preflight[2]["pooling"]["id"]="other"
        self.assertTrue(hub.step("gemini"))
        moved=hub.get("owner",job["id"])
        self.assertEqual((moved["state"],moved["error"]),("blocked","route_changed"))
        # The pool list reads as before. Only the check on the send's own connection sees the other pool.
        self.api.pool[2]["id"]="work"
        late,_=hub.submit("owner","two",TURN)
        self.assertTrue(hub.step("gemini"))
        moved=hub.get("owner",late["id"])
        self.assertEqual((moved["state"],moved["error"]),("blocked","route_changed"))
        self.assertFalse(any(m=="POST" for m,_,_,_ in self.api.calls))

    def fixed_job_of_the_release_before(self):
        hub,job=self.fixed_job()
        with hub.tx() as db:  # 1.4.0 stored the route of such a job without its pool
            route=db.execute("SELECT route FROM jobs WHERE id=?",(job["id"],)).fetchone()[0]
            self.assertEqual(route.partition(":")[2],"work")
            db.execute("UPDATE jobs SET route=? WHERE id=?",(route.partition(":")[0],job["id"]))
        return hub,job

    def test_a_fixed_account_job_queued_by_the_release_before_is_sent(self):
        hub,job=self.fixed_job_of_the_release_before()
        self.assertTrue(hub.step("gemini"))
        self.assertEqual(hub.get("owner",job["id"])["output"],"alpha")

    def test_a_job_of_the_release_before_is_sent_only_to_the_pool_its_dispatch_read(self):
        hub,job=self.fixed_job_of_the_release_before()
        # The pool list still says work. The gateway that answers on the send's connection serves another.
        self.api.preflight[2]["pooling"]["id"]="replacement"
        self.assertTrue(hub.step("gemini"))
        moved=hub.get("owner",job["id"])
        self.assertEqual((moved["state"],moved["error"]),("blocked","route_changed"))
        self.assertFalse(any(m=="POST" for m,_,_,_ in self.api.calls))

    def refused_together(self,where):
        """Two dispatchers have each claimed a job when the gateway refuses the key to both at `where`."""
        hub=self.pooled_hub()
        jobs=[hub.submit("owner",key,TURN)[0] for key in ("one","two")]
        served,both=getattr(self.api,where),threading.Barrier(2)
        def refuse(_headers):
            both.wait(5)  # neither is answered before both have asked
            return 401,{},{"error":{"code":"invalid_api_key"}}
        setattr(self.api,where,refuse)
        with ThreadPoolExecutor(2) as dispatchers:
            list(dispatchers.map(lambda job:hub.step("gemini",job["account"]),jobs))
        ended=[hub.get("owner",job["id"]) for job in jobs]
        self.assertEqual(sorted(job["state"] for job in ended),["login_required","queued"])
        snap=hub.status("owner")["gemini"]
        self.assertEqual((snap["paused"],snap["dispatches_5h"],snap["queued"]),("login_required",1,1))
        self.assertFalse(any(m=="POST" for m,_,_,_ in self.api.calls))
        # The job that went back to the queue kept its request and is sent once the key works again.
        setattr(self.api,where,served)
        self.api.completion=self.receipt
        hub.control("gemini",False)
        kept=next(job for job in ended if job["state"]=="queued")
        self.assertTrue(hub.step("gemini",kept["account"]))
        self.assertEqual(hub.get("owner",kept["id"])["output"],kept["account"])
        self.assertEqual(json.loads(self.api.calls[-1][3])["messages"][0]["content"].splitlines()[-1],"turn")
        self.assertEqual(sum(m=="POST" for m,_,_,_ in self.api.calls),1)

    def test_members_that_meet_a_refused_gateway_key_together_end_one_job(self):
        self.refused_together("pool")

    def test_members_refused_together_at_the_check_of_the_send_end_one_job(self):
        self.refused_together("preflight")

    def refused_while(self,hub,where,account,meanwhile):
        """A dispatcher waits for the gateway's answer at `where`. `meanwhile` runs, then the key is refused."""
        asked,answer=threading.Event(),threading.Event()
        def refuse(_headers):
            asked.set()
            answer.wait(5)
            return 401,{},{"error":{"code":"invalid_api_key"}}
        setattr(self.api,where,refuse)
        with ThreadPoolExecutor(1) as first:
            waiting=first.submit(hub.step,"gemini",account)
            try:
                self.assertTrue(asked.wait(5))
                meanwhile()
            finally:
                answer.set()
            return waiting.result(5)

    def refused_after_another(self,where):
        """The first job's dispatcher waits for the gateway's answer at `where`. Meanwhile the second
        meets a refused key at the pool list and ends. Then the first is refused as well."""
        hub=self.pooled_hub()
        jobs=[hub.submit("owner",key,TURN)[0] for key in ("one","two")]
        def second():
            self.api.pool=(401,{},{"error":{"code":"invalid_api_key"}})
            self.assertTrue(hub.step("gemini",jobs[1]["account"]))
        self.refused_while(hub,where,jobs[0]["account"],second)
        return hub,[hub.get("owner",job["id"]) for job in jobs]

    def test_a_member_refused_at_the_check_of_the_send_after_another_keeps_its_job(self):
        hub,ended=self.refused_after_another("preflight")
        self.assertEqual([job["state"] for job in ended],["queued","login_required"])
        self.assertEqual(hub.status("owner")["gemini"]["dispatches_5h"],1)
        self.assertFalse(any(m=="POST" for m,_,_,_ in self.api.calls))

    def test_a_job_the_gateway_refused_at_the_send_itself_ends_and_is_not_queued_again(self):
        hub,ended=self.refused_after_another("completion")
        self.assertEqual([(job["state"],job["error"]) for job in ended],[("login_required","gemini_gateway_auth")]*2)
        self.assertEqual(sum(m=="POST" for m,_,_,_ in self.api.calls),1)

    def test_a_refusal_met_while_the_owner_paused_the_route_is_recorded(self):
        hub=self.pooled_hub()
        job,_=hub.submit("owner","one",TURN)
        pause=lambda:hub.control("gemini",True)  # the owner pauses while the gateway is still answering
        self.assertTrue(self.refused_while(hub,"preflight",job["account"],pause))
        # The pause is no record of the refused key. The job ends with it, and the route names it.
        ended=hub.get("owner",job["id"])
        self.assertEqual((ended["state"],ended["error"]),("login_required","gemini_gateway_auth"))
        self.assertEqual(hub.status("owner")["gemini"]["paused"],"login_required")
        self.assertFalse(any(m=="POST" for m,_,_,_ in self.api.calls))

    def test_a_member_in_gateway_cooldown_gets_no_new_job(self):
        hub=self.pooled_hub()
        self.api.pool[2]["accounts"][0]["state"]="cooldown"
        self.assertEqual(hub.submit("owner","one",TURN)[0]["account"],"beta")
        self.api.pool[2]["accounts"][1]["state"]="cooldown"
        with self.assertRaisesRegex(Problem,"gemini_cooldown"):
            hub.submit("owner","two",TURN)
        self.assertFalse(any(m=="POST" for m,_,_,_ in self.api.calls))

    def test_pool_or_credential_replacement_blocks_pinned_job_before_post(self):
        hub=self.pooled_hub()
        old,_=hub.submit("owner","one",TURN)
        self.api.pool[2]["id"]="another-pool"
        hub.step("gemini",old["account"])
        self.assertEqual(hub.get("owner",old["id"])["error"],"route_changed")
        self.api.pool[2]["id"]="work"
        self.api.preflight[2]["pooling"]["id"]="new-at-final-check"
        next_job,_=hub.submit("owner","two",TURN)
        hub.step("gemini",next_job["account"])
        self.assertEqual(hub.get("owner",next_job["id"])["error"],"route_changed")
        self.api.preflight[2]["pooling"]["id"]="work"
        next_job,_=hub.submit("owner","three",TURN)
        self.key.write_text("replacement-disposable-key")
        hub.step("gemini",next_job["account"])
        self.assertEqual(hub.get("owner",next_job["id"])["error"],"route_changed")
        self.assertFalse(any(m=="POST" for m,_,_,_ in self.api.calls))

    def test_mismatches_unsupported_tools_and_ambiguous_sends(self):
        self.api.completion[1].clear()
        self.assertEqual(self.submit()["state"], "uncertain")
        self.api.completion[1]["X-Gemination-Idempotency"] = "replayed"
        self.api.completion[2]["choices"][0]["message"]["tool_calls"] = [{}]
        self.assertEqual(self.submit()["state"], "uncertain")
        self.api.calls.clear()
        self.api.lose = True
        self.assertEqual(self.submit()["state"], "uncertain")
        self.assertEqual(len(self.api.calls), 2)

    def test_gateway_and_browser_login_failures(self):
        self.api.completion = (403, {}, {"error": {"code": "browser_login_required"}})
        self.assertEqual(self.submit()["error"], "gemini_browser_login")
        self.api.completion[1]["X-Gemination-Dispatch"] = "unknown"
        self.assertEqual(self.submit()["state"], "uncertain")
        self.api.calls.clear()
        self.api.preflight = (401, {}, {"error": {"code": "invalid_api_key"}})
        self.assertEqual(self.submit()["error"], "gemini_gateway_auth")
        self.assertEqual(len(self.api.calls), 1)

    def test_secret_or_malformed_output_is_never_returned(self):
        for value in (TOKEN, "", chr(0), chr(0xd801)):
            self.api.completion[2]["choices"][0]["message"]["content"] = value
            out = self.submit()
            self.assertEqual(out["state"], "uncertain")
            self.assertNotIn("output", out)
        self.api.calls.clear()
        self.api.preflight[2]["idempotency"]["unknown_outcome"] = "retry"
        self.assertEqual(self.submit()["state"], "failed")
        self.assertEqual(len(self.api.calls), 1)

    def test_explicit_errors_are_not_conflated(self):
        for code, reason, expected in ((429, "browser_busy", "failed"), (403, "denied", "login_required"),
                                       (429, "quota_exhausted", "quota_exhausted"),
                                       (409, "idempotency_outcome_unknown", "uncertain")):
            self.api.completion = (code, {}, {"error": {"code": reason}})
            self.assertEqual(self.submit()["state"], expected)

    def test_fail_closed_before_dispatch(self):
        self.api.preflight[2]["backend"] = "other"
        self.assertEqual(self.submit()["state"], "failed")
        self.assertEqual(len(self.api.calls), 1)
        self.api.calls.clear()
        for name, value in (("url", "https://example.invalid"), ("port", True), ("enabled", False)):
            self.cfg[name] = value
            self.assertEqual(self.submit()["state"], "failed")
            del self.cfg[name]
        self.key.chmod(0o644)
        self.assertEqual(self.submit()["state"], "failed")
        self.assertFalse(self.api.calls)


class GeminiAgentTests(Fixtures):
    def setUp(self):
        super().setUp()
        self.key = self.home / "gemini-agent.key"
        self.key.write_text(TOKEN + "\n")
        self.key.chmod(0o600)
        self.api = http.server.ThreadingHTTPServer(("127.0.0.1", 0), BrowserFixture)
        self.api.preflight = (200, {}, {
            "contract_version": 1, "object": "gemination.capabilities", "backend": "agent",
            "protocols": {"chat_completions": {"supported": True, "path": "/v1/chat/completions"}},
            "idempotency": {"supported": True, "header": "Idempotency-Key",
                            "unknown_outcome": "not_resent", "replay_completed": True}})
        self.api.completion = (200, {"X-Gemination-Idempotency": "recorded"}, {
            "object": "chat.completion", "model": "gemini-agents", "choices": [
                {"finish_reason": "stop", "message": {"role": "assistant", "content": "에이전트 완료"}}]})
        self.run_fixture(self.api)
        self.cfg = {"port": self.api.server_port, "key_file": str(self.key), "model": "gemini-agents"}

    def submit(self, cfg=None):
        target = self.cfg if cfg is None else cfg
        return Providers({"gemini-agent": target}).submit("gemini-agent", JOB, "hello", "worker")

    def test_probe_and_agent_contract_single_post(self):
        self.assertEqual(NAMES["gemini-agents"], "gemini-agent")
        self.assertEqual(NAMES["geminiagents"], "gemini-agent")
        self.assertEqual(Providers({"gemini-agent": self.cfg}).probe("gemini-agent")["state"], "ready")
        self.assertEqual([a[:2] for a in self.api.calls], [("GET", "/v1/capabilities")])
        self.api.calls.clear()
        self.assertEqual(self.submit(), {"state": "completed", "output": "에이전트 완료"})
        self.assertEqual([a[:2] for a in self.api.calls],
                         [("GET", "/v1/capabilities"), ("POST", "/v1/chat/completions")])
        _, _, headers, body = self.api.calls[-1]
        self.assertEqual(headers["Idempotency-Key"], "bothub-" + JOB)
        self.assertEqual(headers["Authorization"], "Bearer " + TOKEN)
        self.assertEqual(json.loads(body)["model"], "gemini-agents")

        # Omitted model defaults to gemini-agents; legacy gemini-agent and custom suffix work.
        omitted_cfg = {"port": self.api.server_port, "key_file": str(self.key)}
        self.assertEqual(self.submit(omitted_cfg), {"state": "completed", "output": "에이전트 완료"})
        for custom_model in ("gemini-agent", "gemini-agents:custom"):
            self.api.completion = (200, {"X-Gemination-Idempotency": "recorded"}, {
                "object": "chat.completion", "model": custom_model, "choices": [
                    {"finish_reason": "stop", "message": {"role": "assistant", "content": "ok"}}]})
            self.assertEqual(self.submit({**self.cfg, "model": custom_model}), {"state": "completed", "output": "ok"})

    def test_error_mapping_and_unknown_delivery(self):
        self.api.completion = (409, {"X-Gemination-Idempotency": "unknown"},
                               {"error": {"code": "idempotency_outcome_unknown"}})
        self.assertEqual(self.submit(), {"state": "uncertain", "error": "gemini_unknown_delivery"})
        for code, reason, expected_state, expected_error in (
            (403, "agent_billing_disabled", "failed", "gemini_agent_billing_disabled"),
            (503, "GEMINI_API_KEY_required", "failed", "gemini_agent_not_configured"),
            (429, "agent_busy", "failed", "gemini_busy"),
            (429, "google_agent_http_429", "quota_exhausted", "gemini_limit"),
            (401, "unauthorized", "login_required", "gemini_gateway_auth"),
        ):
            self.api.completion = (code, {}, {"error": {"code": reason}})
            self.assertEqual(self.submit(), {"state": expected_state, "error": expected_error, "rejected": True})

        self.api.completion = (401, {}, {"error": "unauthorized"})
        self.assertEqual(self.submit(), {"state": "login_required", "error": "gemini_gateway_auth", "rejected": True})

        self.api.preflight = (401, {}, {"error": {"code": "unauthorized"}})
        self.assertEqual(self.submit(),
                         {"state": "login_required", "error": "gemini_gateway_auth", "unsent": True})
        self.api.calls.clear()
        self.cfg["account"] = "alpha"
        self.assertEqual(self.submit()["state"], "failed")
        self.assertFalse(self.api.calls)


class ModuTests(Fixtures):
    def setUp(self):
        super().setUp()
        self.key = self.home / "modu.key"
        self.key.write_text(TOKEN + "\n")
        self.key.chmod(0o600)
        self.api = http.server.ThreadingHTTPServer(("127.0.0.1", 0), BrowserFixture)
        self.api.preflight = (200, {}, {
            "contract_version": 1, "object": "modutomation.capabilities", "backend": "http",
            "protocols": {"chat_completions": {"supported": True, "path": "/v1/chat/completions"}},
            "idempotency": {"supported": True, "header": "Idempotency-Key",
                            "receipt_header": "X-Modutomation-Idempotency",
                            "unknown_outcome": "not_resent", "replay_completed": True,
                            "account_pin_in_fingerprint": True},
            "pooling": {"enabled": True, "id": "modu-providers",
                        "account_header": "X-Modutomation-Account"},
            "fallback": {"strict_no_fallback_header": "X-Modutomation-No-Fallback"}})
        self.api.pool = (200, {}, {
            "object": "modutomation.pool", "id": "modu-providers",
            "accounts": [{"id": "adot", "state": "ready"},
                         {"id": "eeum", "state": "ready"},
                         {"id": "talktalk", "state": "login_required"}]})
        self.api.completion = (200, {"X-Modutomation-Idempotency": "recorded"}, {
            "object": "chat.completion", "model": "modu/auto", "provider": "adot", "choices": [
                {"finish_reason": "stop", "message": {"role": "assistant", "content": "모두응답"}}]})
        self.run_fixture(self.api)
        self.cfg = {"port": self.api.server_port, "key_file": str(self.key), "model": "modu/auto"}

    def submit(self):
        return Providers({"modu": self.cfg}).submit("modu", JOB, "hello", "worker")

    def test_probe_never_posts_and_submit_pins_idempotency(self):
        self.assertEqual(Providers({"modu": self.cfg}).probe("modu")["state"], "ready")
        self.assertEqual([a[:2] for a in self.api.calls], [("GET", "/v1/capabilities")])
        self.api.calls.clear()
        self.api.peers.clear()
        self.assertEqual(self.submit(), {"state": "completed", "output": "모두응답"})
        self.assertEqual([a[:2] for a in self.api.calls],
                         [("GET", "/v1/capabilities"), ("POST", "/v1/chat/completions")])
        _, _, headers, body = self.api.calls[-1]
        self.assertEqual(headers["Idempotency-Key"], "bothub-" + JOB)
        self.assertEqual(headers["X-Modutomation-No-Fallback"], "1")
        self.assertEqual(json.loads(body)["model"], "modu/auto")
        self.assertEqual(len(set(self.api.peers)), 1)

    def test_error_mapping_and_pool_pinning(self):
        self.api.completion = (401, {}, {"error": {"code": "login_required"}})
        self.assertEqual(self.submit(), {"state": "login_required", "error": "modu_login_required"})
        self.api.completion = (429, {}, {"error": {"code": "provider_cooldown"}})
        self.assertEqual(self.submit(), {"state": "failed", "error": "modu_cooldown"})
        self.api.completion = (409, {"X-Modutomation-Idempotency": "unknown"},
                               {"error": {"code": "unknown_delivery"}})
        self.assertEqual(self.submit(), {"state": "uncertain", "error": "modu_unknown_delivery"})
        self.api.preflight = (401, {}, {"error": {"code": "invalid"}})
        self.assertEqual(self.submit(),
                         {"state": "login_required", "error": "modu_gateway_auth", "unsent": True})

    def test_pooled_hub_routes_and_skips_unready_accounts(self):
        self.cfg.update(enabled=True, accounts=["adot", "eeum", "talktalk"])
        hub = Hub(self.home / "hub.db", Routes({"modu": self.cfg}), edges=["dots>modu"], create=True)
        def receipt(headers):
            pin = headers["X-Modutomation-Account"]
            return 200, {"X-Modutomation-Idempotency": "replayed", "X-Modutomation-Account": pin}, {
                "object": "chat.completion", "model": f"modu/{pin}", "provider": pin, "choices": [
                    {"finish_reason": "stop", "message": {"role": "assistant", "content": pin}}]}
        self.api.completion = receipt
        j1, _ = hub.submit("owner", "one", {"model": "modu", "prompt": "hi"})
        self.assertEqual(j1["account"], "adot")
        self.assertTrue(hub.step("modu", "adot"))
        self.assertEqual(hub.get("owner", j1["id"])["output"], "adot")


class BirdTests(Fixtures):
    def test_bird_aliases_headers_hints_and_legacy_config_backfill(self):
        old_umask = os.umask(0o077)
        self.addCleanup(os.umask, old_umask)
        for alias in ("bird", "birdomation", "bird2api", "Bird2api"):
            self.assertEqual(NAMES[alias], "bird")
        self.assertIn("bird_transport_changed", HINTS)
        self.assertIn("invalid_bird_transport", HINTS)

        key = self.home / "bird.key"
        key.write_text(TOKEN + "\n", encoding="utf-8")
        key.chmod(0o600)
        device_binding = "macos:" + ("a" * 64)

        class BirdHandler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *_):
                pass

            def _send(self, code, data):
                raw = json.dumps(data).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                self.server.calls.append((self.command, self.path, self.headers, b""))
                if self.path == "/v1/capabilities":
                    return self._send(200, {
                        "object": "birdomation.capabilities", "fallback": False,
                        "transport": {"birdomation": device_binding},
                        "worker_accounts": ["default"],
                        "api_product": {
                            "name": "Bird2api", "backend": "macos", "fallback": False,
                            "device_binding": "a" * 64, "device_accounts": ["default"],
                        },
                    })
                if self.path == "/v1/readiness":
                    return self._send(200, {
                        "object": "bird2api.readiness", "ready": True, "code": "ready",
                        "transport": "macos", "provider": "birdomation",
                        "device_accounts": {
                            "default": {"transport": "macos", "provider": "birdomation", "ready": True, "code": "ready"},
                        },
                    })
                return self._send(404, {"error": {"code": "not_found"}})

            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                self.server.calls.append((self.command, self.path, self.headers, body))
                return self._send(409, {"error": {"code": "bird_transport_changed"}})

        api = http.server.ThreadingHTTPServer(("127.0.0.1", 0), BirdHandler)
        self.run_fixture(api)
        cfg = {"enabled": True, "port": api.server_port, "key_file": str(key)}

        for val in ("connector", device_binding):
            status, _ = remote(cfg, "/v1/jobs", {"prompt": "hi"}, device_transport=("bird", val))
            self.assertEqual(status, 409)
            hdrs = api.calls[-1][2]
            self.assertEqual(hdrs.get("X-Bird-Transport"), val)
            self.assertIsNone(hdrs.get("X-Keyring-Transport"))

        routes = Routes({"bird": cfg})
        row = {"id": JOB, "model": "bird", "account": None, "prompt": "hi", "role": "worker",
               "workspace": "none", "deadline": 9999999999,
               "route": f"{routes.binding('bird')}:{device_binding}"}
        self.assertEqual(routes.submit(row), {"state": "blocked", "error": "bird_transport_changed"})

        legacy_home = self.home / "legacy"
        bothub.init(legacy_home)
        bird_key = legacy_home / "bird.key"
        bird_key.unlink()
        cfg_file = legacy_home / "config.json"
        saved = json.loads(cfg_file.read_text(encoding="utf-8"))
        saved.pop("bird")
        cfg_file.write_text(json.dumps(saved, indent=2) + "\n", encoding="utf-8")

        hub, tokens, _ = bothub.load(legacy_home)
        self.assertFalse(hub.routes.settings["bird"]["enabled"])
        self.assertNotIn("bird", tokens)

        bothub.init(legacy_home)
        self.assertTrue(bird_key.is_file())
        self.assertEqual(stat.S_IMODE(bird_key.stat().st_mode), 0o600)
