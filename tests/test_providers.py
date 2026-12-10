"""Local protocol fixtures only. No real account, hub, model, or billing."""
import http.server
import json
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

from providers import Providers


JOB = "a4eea0ad-5d5a-4dda-9a18-9949f3228e1a"
TOKEN = "local-test-credential-only"
MESSAGE = "m-20261211T003510Z-a110"
AGENT = {"agent_id": "worker-01", "project": "project-a", "dot": "first",
         "state": "waiting", "active_poll_count": 1}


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
                result = {"agents": [self.server.agent]}
            elif method == "agent.status":
                result = {"agent": self.server.agent, "recent_messages": self.server.history}
            elif method == "message.inbox":
                result = {"messages": self.server.inbox}
            elif method == "message.send_read_only":
                if self.server.lose:
                    return
                result = {"ok": True, "message": dict(req["params"], id=MESSAGE, read_only=True,
                                                       direction="to_agent")}
            elif method == "message.await":
                result = {"found": self.server.reply is not None, "reply": self.server.reply}
            else:
                raise AssertionError("unexpected hub method")
            response["result"] = result
            self.wfile.write(json.dumps(response).encode() + b"\n")


class BrowserFixture(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def dispatch(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        self.server.calls.append((self.command, self.path, self.headers, raw))
        if self.command == "GET":
            status, headers, data = self.server.preflight
        else:
            if self.server.lose:
                return
            status, headers, data = self.server.completion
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
        self.home = Path(self.temp.name)
        if len(str(self.home).encode()) > 85:
            self.temp2 = tempfile.TemporaryDirectory(dir="/tmp")
            self.addCleanup(self.temp2.cleanup)
            self.home = Path(self.temp2.name)

    def run_fixture(self, endpoint):
        endpoint.lose = False
        endpoint.calls = []
        thread = threading.Thread(target=endpoint.serve_forever, args=(.01,), daemon=True)
        thread.start()
        self.addCleanup(endpoint.server_close)
        self.addCleanup(endpoint.shutdown)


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
            def __enter__(self):
                return self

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

    def test_correlated_answer_only(self):
        handle = self.submit()["handle"]
        for changes in ({"agent_id": "other"}, {"task": "other"}, {"re_id": "other"},
                        {"project": "other"}, {"direction": "to_agent"},
                        {"text": ""}, {"text": "가" * 22000}, {"kind": "anything"}):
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
        self.api = http.server.HTTPServer(("127.0.0.1", 0), BrowserFixture)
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
