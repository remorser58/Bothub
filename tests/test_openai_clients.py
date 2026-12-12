"""Chat completions as a stock OpenAI client sends them. Synthetic replies and loopback only."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import http.client
import json
import os
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import bothub
import chat
import core
import web

ROOT = Path(__file__).resolve().parents[1]
PATH = "/v1/chat/completions"
INTRO = "Answer the final user turn of this supplied transcript.\n"


class Routes:
    def __init__(self):
        self.settings = {m: {"enabled": True} for m in core.PRODUCTS}
        self.prompts = []
        self.reply = lambda row: {"state": "completed", "output": "answer from " + row["model"]}

    def binding(self, model):
        return core.digest(model)

    def precheck(self, model, ws):
        return self.binding(model)

    def submit(self, row):
        self.prompts.append(row["prompt"])
        return self.reply(row)


class ParseTests(unittest.TestCase):
    def test_string_messages_keep_the_prompt_bytes_of_stored_jobs(self):
        # Key order as a client sent it. A stored fingerprint must still match after the upgrade.
        old = [{"content": "규칙", "role": "system"}, {"role": "user", "content": "안녕"}]
        request, stream = chat.parse({"model": "muse", "messages": old})
        self.assertEqual(request["prompt"],
                         INTRO + json.dumps(old, ensure_ascii=False, separators=(",", ":")))
        self.assertFalse(stream)

    def test_stock_controls_and_text_parts(self):
        body = {"model": "muse2api", "stream": True, "stream_options": {"include_usage": True},
                "temperature": 0.7, "max_tokens": 256, "stop": ["\n"], "user": "u1", "tools": [],
                "tool_choice": "auto", "response_format": {"type": "text"},
                "messages": [{"role": "user", "content": [{"type": "text", "text": "첫 줄"},
                                                          {"type": "text", "text": "둘째 줄"}]}]}
        request, stream = chat.parse(body)
        self.assertTrue(stream)
        self.assertEqual(json.loads(request["prompt"][len(INTRO):]),
                         [{"role": "user", "content": "첫 줄\n둘째 줄"}])
        self.assertEqual(set(body) - set(chat.IGNORED),
                         {"model", "stream", "stream_options", "tools", "tool_choice",
                          "response_format", "messages"})

    def test_unsupported_requests_name_their_reason(self):
        ok = {"model": "muse", "messages": [{"role": "user", "content": "x"}]}
        half = {"role": "system", "content": "가" * 5600}
        image = [{"type": "image_url", "image_url": {"url": "data:"}}]
        for change, code in (({"tools": [{"type": "function"}]}, "tools_unsupported"),
                             ({"tool_choice": "required"}, "tools_unsupported"),
                             ({"response_format": {"type": "json_object"}}, "response_format_unsupported"),
                             ({"logprobs": True}, "unsupported_chat_fields"),
                             ({"stream_options": {"include_usage": True}}, "invalid_stream_options"),
                             ({"messages": [{"role": "user", "content": image}]}, "text_messages_only"),
                             ({"messages": [{"role": "user", "content": []}]}, "text_messages_only"),
                             ({"messages": [half, {**half, "role": "user"}]}, "context_length_exceeded"),
                             ({"messages": [{"role": "user", "content": "a" * (core.PROMPT_BYTES + 1)}]},
                              "context_length_exceeded")):
            with self.assertRaises(core.Problem) as raised:
                chat.parse({**ok, **change})
            self.assertEqual((raised.exception.code, raised.exception.status), (code, 400))
            self.assertNotEqual(core.error_body(400, code)["error"]["message"], code)


class KeylessChat(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        home = Path(temp.name)
        mode = os.umask(0o077)
        try:
            bothub.init(home)
        finally:
            os.umask(mode)
        self.hub, self.auth, _ = bothub.load(home)
        self.hub.routes = Routes()
        self.srv = web.Endpoint(0, self.hub, {"owner": self.auth["owner"]}, True, chat_wait=0, keyless=True)
        self.srv.keepalive = .05
        threading.Thread(target=self.srv.serve_forever, args=(.01,), daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        self.chat = {"model": "muse", "messages": [{"role": "user", "content": "질문"}]}

    def open(self, body, **headers):
        conn = http.client.HTTPConnection("127.0.0.1", self.srv.server_port, timeout=10)
        self.addCleanup(conn.close)
        conn.request("POST", PATH, json.dumps(body).encode(),
                     {"Authorization": "Bearer " + self.auth["owner"],
                      "Content-Type": "application/json", **headers})
        return conn.getresponse()

    def post(self, body, status, **headers):
        response = self.open(body, **headers)
        raw = response.read()
        self.assertEqual(response.status, status, raw[:200])
        return response, json.loads(raw)

    def frames(self, raw):
        return [json.loads(line[6:]) for line in raw.decode().split("\n")
                if line.startswith("data: {")]

    def test_the_key_stays_required_without_the_flag(self):
        self.srv.keyless = False
        _, body = self.post(self.chat, 400)
        self.assertEqual(body["error"]["code"], "invalid_idempotency_key")
        self.assertFalse(self.hub.routes.prompts)

    def test_same_request_joins_then_replays_then_starts_again(self):
        first, waiting = self.post(self.chat, 504)
        self.assertEqual(waiting["error"]["code"], "still_running")
        self.assertEqual((first.getheader("X-Should-Retry"), first.getheader("Retry-After")), ("true", "1"))
        job = first.getheader("X-Job-Id")
        self.assertEqual(self.post({**self.chat, "model": "Muse2api"}, 504)[0].getheader("X-Job-Id"), job)
        self.hub.step("muse")
        done, answer = self.post(self.chat, 200)
        self.assertEqual((done.getheader("X-Job-Id"), answer["choices"][0]["message"]["content"]),
                         (job, "answer from muse"))
        # Neither an ignored control nor the order of fields in a message makes a new request.
        self.assertEqual(self.post({**self.chat, "temperature": 1}, 200)[0].getheader("X-Job-Id"), job)
        swapped = {"model": "muse", "messages": [{"content": "질문", "role": "user"}]}
        self.assertEqual(self.post(swapped, 200)[0].getheader("X-Job-Id"), job)
        # A request with a key keeps the bytes it was sent with.
        self.assertIn('{"content":"질문","role":"user"}', chat.parse(swapped)[0]["prompt"])
        self.assertIn('{"role":"user","content":"질문"}', chat.canonical(chat.parse(swapped)[0])["prompt"])
        self.assertEqual(len(self.hub.routes.prompts), 1)
        with patch.object(core, "REPLAY_SECONDS", 0):
            later = self.post(self.chat, 504)[0].getheader("X-Job-Id")
        self.assertNotEqual(later, job)
        keyed = self.post(self.chat, 202, **{"Idempotency-Key": "mine"})[1]
        self.assertNotIn(keyed["id"], (job, later))

    def test_a_failure_is_returned_once_before_a_new_job_starts(self):
        self.hub.routes.reply = lambda row: {"state": "failed", "error": "upstream_rejected"}
        job = self.post(self.chat, 504)[0].getheader("X-Job-Id")
        self.hub.step("muse")
        # A client that retries the 504 on its own gets the failure, not a second send.
        failed, body = self.post(self.chat, 409)
        self.assertEqual((failed.getheader("X-Job-Id"), failed.getheader("X-Should-Retry")), (job, "false"))
        self.assertEqual(body["error"]["code"], "upstream_rejected")
        # A second caller, a lost response or a client that retries the failure itself:
        # the failure is repeated from its first return, however long ago the job ended.
        with self.hub.tx() as db:
            db.execute("UPDATE jobs SET ended_at=ended_at-3600 WHERE id=?", (job,))
        self.assertEqual(self.post(self.chat, 409)[0].getheader("X-Job-Id"), job)
        self.hub.step("muse")
        self.assertEqual(len(self.hub.routes.prompts), 1)
        with patch.object(core, "FAILURE_SECONDS", 0):
            again = self.post(self.chat, 504)[0].getheader("X-Job-Id")
        self.assertNotEqual(again, job)
        self.hub.step("muse")
        self.assertEqual(len(self.hub.routes.prompts), 2)

    def test_a_key_is_forgotten_by_last_use_and_never_while_its_job_runs(self):
        request = {"model": "muse", "prompt": "p"}

        def age():
            with sqlite3.connect(self.hub.path, isolation_level=None) as db:
                db.execute("UPDATE auto_keys SET used_at=1")
            db.close()

        def other(text):  # a different request, whose new key triggers the clean-up
            return self.hub.auto_key("owner", {"model": "muse", "prompt": text})

        key = self.hub.auto_key("owner", request)
        age()
        self.assertEqual(self.hub.auto_key("owner", request), key)  # a reuse counts as use
        other("b")
        job, _ = self.hub.submit("owner", key, request)
        age()
        other("c")
        self.assertEqual(self.hub.auto_key("owner", request), key)  # unfinished job keeps it
        self.hub.step("muse")
        self.assertEqual(self.hub.get("owner", job["id"])["state"], "completed")
        age()
        other("d")
        self.assertNotEqual(self.hub.auto_key("owner", request), key)

    def test_only_a_returned_failure_starts_its_window_and_counts_as_use(self):
        self.hub.routes.reply = lambda row: {"state": "failed", "error": "upstream_rejected"}
        request = {"model": "muse", "prompt": "p"}
        key = self.hub.auto_key("owner", request)
        self.hub.submit("owner", key, request)
        self.hub.step("muse")
        # Looking the key up is not a return, so it starts no window.
        self.assertEqual(self.hub.auto_key("owner", request), key)
        with patch.object(core, "FAILURE_SECONDS", 0):
            self.assertEqual(self.hub.auto_key("owner", request), key)
        # The return counts as a use, so the clean-up run by an unrelated request keeps the key.
        raw = sqlite3.connect(self.hub.path, isolation_level=None)
        try:
            raw.execute("UPDATE auto_keys SET used_at=1")
        finally:
            raw.close()
        self.hub.told(key)
        self.hub.auto_key("owner", {"model": "muse", "prompt": "another request"})
        self.assertEqual(self.hub.auto_key("owner", request), key)
        with patch.object(core, "FAILURE_SECONDS", 0):
            self.assertNotEqual(self.hub.auto_key("owner", request), key)

    def test_a_failure_reply_that_could_not_be_written_starts_no_window(self):
        self.hub.routes.reply = lambda row: {"state": "failed", "error": "upstream_rejected"}
        job = self.post(self.chat, 504)[0].getheader("X-Job-Id")
        self.hub.step("muse")
        written = web.Handler.send

        def send(handler, status, value=None, extra=None):
            if status == 409:
                raise BrokenPipeError  # the client is gone before the stored failure is written
            return written(handler, status, value, extra)

        with patch.object(web.Handler, "send", send):
            with self.assertRaises(http.client.RemoteDisconnected):
                self.open(self.chat)
        # That client never received the failure, so even a window of no length is not over:
        # its retry gets the failure instead of a second job. That return then starts the window.
        with patch.object(core, "FAILURE_SECONDS", 0):
            self.assertEqual(self.post(self.chat, 409)[0].getheader("X-Job-Id"), job)
            self.assertNotEqual(self.post(self.chat, 504)[0].getheader("X-Job-Id"), job)
        self.assertEqual(len(self.hub.routes.prompts), 1)

    def test_nothing_follows_the_failure_event_when_its_return_cannot_be_recorded(self):
        self.hub.routes.reply = lambda row: {"state": "failed", "error": "upstream_rejected"}
        # A busy ledger, and the hub's own refusal of a ledger it no longer recognizes.
        for number, error in enumerate((sqlite3.OperationalError("database is locked"),
                                        core.Problem(503, "database_version"))):
            ask = {"model": "muse", "messages": [{"role": "user", "content": f"질문 {number}"}]}
            response = self.open({**ask, "stream": True})
            self.assertEqual(response.fp.readline(), b": waiting\n")
            with patch.object(self.hub, "told", side_effect=error), \
                    patch.object(self.srv, "handle_error") as reported:
                self.hub.step("muse")
                frames = self.frames(response.read())
            self.assertEqual([f["error"]["code"] for f in frames], ["upstream_rejected"])
            reported.assert_called_once()
            # The return was not recorded, so the failure is repeated, and recorded on that return.
            self.assertEqual(self.post(ask, 409)[0].getheader("X-Job-Id"), response.getheader("X-Job-Id"))

    def test_a_return_is_timed_before_the_ledger_is_waited_for_and_the_earliest_is_kept(self):
        self.hub.routes.reply = lambda row: {"state": "failed", "error": "upstream_rejected"}
        request = {"model": "muse", "prompt": "p"}
        key = self.hub.auto_key("owner", request)
        self.hub.submit("owner", key, request)
        self.hub.step("muse")
        now, opened = [1_800_000_000], self.hub.tx

        @contextmanager
        def slow(*args, **kwargs):
            now[0] += 3  # three seconds pass while the write lock is waited for
            with opened(*args, **kwargs) as db:
                yield db

        def stored():
            raw = sqlite3.connect(self.hub.path, isolation_level=None)
            try:
                return tuple(raw.execute("SELECT told_at,used_at FROM auto_keys WHERE key=?", (key,)).fetchone())
            finally:
                raw.close()

        with patch.object(core.time, "time", lambda: now[0]):
            with patch.object(self.hub, "tx", slow):
                self.hub.told(key)
            self.assertEqual(stored(), (1_800_000_000, 1_800_000_000))
            now[0] = 1_800_000_000 - 10  # a handler that wrote earlier commits later
            self.hub.told(key)
            self.assertEqual(stored(), (1_800_000_000 - 10, 1_800_000_000))

    def told_at(self):
        raw = sqlite3.connect(self.hub.path, isolation_level=None)
        try:
            return [row[0] for row in raw.execute("SELECT told_at FROM auto_keys")]
        finally:
            raw.close()

    def test_a_stream_client_that_closed_before_the_failure_starts_no_window(self):
        self.hub.routes.reply = lambda row: {"state": "failed", "error": "upstream_rejected"}
        self.srv.holds = threading.BoundedSemaphore(1)
        conn = http.client.HTTPConnection("127.0.0.1", self.srv.server_port, timeout=10)
        self.addCleanup(conn.close)
        conn.request("POST", PATH, json.dumps({**self.chat, "stream": True}).encode(),
                     {"Authorization": "Bearer " + self.auth["owner"], "Content-Type": "application/json"})
        response = conn.getresponse()
        self.assertEqual(response.fp.readline(), b": waiting\n")
        job = response.getheader("X-Job-Id")
        response.close()
        conn.close()  # the client gives up; the kernel still accepts one more write to it
        self.hub.step("muse")
        self.assertTrue(self.srv.holds.acquire(timeout=10))  # the handler has finished
        self.srv.holds.release()
        self.assertEqual(self.told_at(), [None])
        # No client was sent the failure, so even a window of no length is not over.
        with patch.object(core, "FAILURE_SECONDS", 0):
            self.assertEqual(self.post(self.chat, 409)[0].getheader("X-Job-Id"), job)
        self.assertEqual(len(self.hub.routes.prompts), 1)

    def test_a_client_that_closed_its_side_before_the_failure_reply_starts_no_window(self):
        self.hub.routes.reply = lambda row: {"state": "failed", "error": "upstream_rejected"}
        self.srv.chat_wait = 10
        conn = http.client.HTTPConnection("127.0.0.1", self.srv.server_port, timeout=10)
        self.addCleanup(conn.close)
        conn.request("POST", PATH, json.dumps(self.chat).encode(),
                     {"Authorization": "Bearer " + self.auth["owner"], "Content-Type": "application/json"})
        for _ in range(500):
            with self.hub.tx(write=False) as db:
                if db.execute("SELECT 1 FROM jobs WHERE state='queued'").fetchone():
                    break
            time.sleep(.01)
        # The client closes its sending side while the hub waits. Unlike a full close this
        # never makes the write fail, so only the check before the write can tell.
        conn.sock.shutdown(socket.SHUT_WR)
        done, closing = threading.Event(), self.srv.shutdown_request

        def closed(request):
            closing(request)
            done.set()

        with patch.object(self.srv, "shutdown_request", closed):
            self.hub.step("muse")
            self.assertTrue(done.wait(10))
        self.assertEqual(self.told_at(), [None])
        self.srv.chat_wait = 0
        with patch.object(core, "FAILURE_SECONDS", 0):
            self.assertEqual(self.post(self.chat, 409)[1]["error"]["code"], "upstream_rejected")
        self.assertEqual(len(self.hub.routes.prompts), 1)

    def test_concurrent_identical_requests_share_one_job(self):
        with ThreadPoolExecutor(8) as pool:
            jobs = set(pool.map(lambda _: self.post(self.chat, 504)[0].getheader("X-Job-Id"), range(16)))
        self.assertEqual(len(jobs), 1)
        self.hub.step("muse")
        self.assertFalse(self.hub.step("muse"))
        self.assertEqual(len(self.hub.routes.prompts), 1)

    def test_a_thread_is_part_of_the_request_identity(self):
        room = self.hub.open_thread("owner", "방", ["muse"])["id"]
        plain = self.post(self.chat, 504)[0].getheader("X-Job-Id")
        threaded = self.post(self.chat, 504, **{"X-Bothub-Thread": room})[0].getheader("X-Job-Id")
        self.assertNotEqual(plain, threaded)
        self.assertEqual(self.hub.get("owner", threaded)["thread"], room)

    def test_a_stream_is_held_with_comments_until_the_answer(self):
        response = self.open({**self.chat, "stream": True, "stream_options": {"include_usage": True}})
        self.assertEqual((response.status, response.getheader("Content-Length")), (200, None))
        self.assertTrue(response.getheader("Content-Type").startswith("text/event-stream"))
        head = response.fp.readline()
        self.assertEqual(head, b": waiting\n")
        self.hub.step("muse")
        raw = head + response.read()
        frames = self.frames(raw)
        self.assertEqual([f["choices"][0]["delta"].get("content") for f in frames],
                         [None, "answer from muse", None])
        self.assertEqual(frames[-1]["choices"][0]["finish_reason"], "stop")
        self.assertTrue(raw.endswith(b"data: [DONE]\n\n"))
        self.assertTrue(all("usage" not in f for f in frames))
        # No blank line follows a comment: some clients read one as an empty event.
        self.assertNotIn(b": waiting\n\n", raw)
        replay = self.open({**self.chat, "stream": True})
        self.assertEqual(replay.getheader("X-Job-Id"), response.getheader("X-Job-Id"))
        self.assertEqual(self.frames(replay.read()), frames)

    def test_a_stream_is_held_for_a_client_that_sent_its_own_key(self):
        self.srv.keyless = False  # a key was sent: the flag for keyless clients plays no part
        response = self.open({**self.chat, "stream": True}, **{"Idempotency-Key": "own-key-1"})
        self.assertEqual((response.status, response.getheader("Content-Length")), (200, None))
        self.assertTrue(response.getheader("Content-Type").startswith("text/event-stream"))
        self.assertEqual(response.fp.readline(), b": waiting\n")
        self.hub.step("muse")
        frames = self.frames(response.read())
        self.assertEqual([f["choices"][0]["delta"].get("content") for f in frames],
                         [None, "answer from muse", None])
        # A failure inside such a stream is an event too, and starts no window of a keyless request.
        self.hub.routes.reply = lambda row: {"state": "failed", "error": "provider_preflight"}
        other = {**self.chat, "messages": [{"role": "user", "content": "다른 질문"}], "stream": True}
        with patch.object(self.hub, "told") as told:
            failed = self.open(other, **{"Idempotency-Key": "own-key-2"})
            self.assertEqual(failed.fp.readline(), b": waiting\n")
            self.hub.step("muse")
            self.assertEqual(self.frames(failed.read())[-1]["error"]["code"], "provider_preflight")
        told.assert_not_called()
        # Without stream the client's own key still gets the job to poll while it is unfinished.
        self.hub.routes.reply = lambda row: {"state": "completed", "output": "late"}
        third = {**self.chat, "messages": [{"role": "user", "content": "세 번째"}]}
        _, waiting = self.post(third, 202, **{"Idempotency-Key": "own-key-3"})
        self.assertEqual(waiting["state"], "queued")

    def test_a_held_stream_reports_the_failure_and_the_next_request_starts_again(self):
        self.hub.routes.reply = lambda row: {"state": "quota_exhausted", "error": "quota_exhausted"}
        response = self.open({**self.chat, "stream": True})
        self.assertEqual(response.fp.readline(), b": waiting\n")
        self.hub.step("muse")
        raw = response.read()
        error = self.frames(raw)[-1]["error"]
        self.assertEqual((error["code"], error["type"], error["job_id"]),
                         ("quota_exhausted", "rate_limit_error", response.getheader("X-Job-Id")))
        self.assertNotIn(b"[DONE]", raw)
        # The failure is repeated first. After that the held route still refuses a new job.
        self.assertEqual(self.post(self.chat, 429)[1]["error"]["code"], "quota_exhausted")
        with patch.object(core, "FAILURE_SECONDS", 0):
            self.assertEqual(self.post(self.chat, 409)[1]["error"]["code"], "route_paused")
        self.assertEqual(len(self.hub.routes.prompts), 1)

    def test_a_stopping_hub_ends_held_streams_with_an_event(self):
        self.srv.keepalive = 60  # only the stop signal can end this wait in time
        response = self.open({**self.chat, "stream": True})
        self.assertEqual(response.fp.readline(), b": waiting\n")
        self.hub.stop.set()
        self.hub.notify()
        error = self.frames(response.read())[-1]["error"]
        self.assertEqual((error["code"], error["job_id"]), ("still_running", response.getheader("X-Job-Id")))
        self.srv.drain(5)
        self.assertTrue(all(self.srv.holds.acquire(blocking=False) for _ in range(self.srv.held)))

    def test_without_a_free_hold_the_stream_request_is_answered_at_once(self):
        self.srv.holds = threading.BoundedSemaphore(1)
        self.srv.holds.acquire()
        response, body = self.post({**self.chat, "stream": True}, 504)
        self.assertEqual((response.getheader("Content-Type"), body["error"]["code"]),
                         ("application/json", "still_running"))
        # A stream client that sent its own key is told the same, not handed a job to poll.
        keyed, body = self.post({**self.chat, "stream": True}, 504, **{"Idempotency-Key": "own-key"})
        self.assertEqual((keyed.getheader("X-Should-Retry"), body["error"]["code"]), ("true", "still_running"))

    def test_without_a_free_hold_an_answer_inside_the_wait_is_still_a_stream(self):
        class Taken(threading.BoundedSemaphore):
            """Every hold is taken. Tells when a request has asked for one."""

            def __init__(self):
                super().__init__(1)
                super().acquire()
                self.asked = threading.Event()

            def acquire(self, blocking=True, timeout=None):
                got = super().acquire(blocking, timeout)
                self.asked.set()
                return got

        self.srv.holds, self.srv.chat_wait = Taken(), 10
        conn = http.client.HTTPConnection("127.0.0.1", self.srv.server_port, timeout=15)
        self.addCleanup(conn.close)
        conn.request("POST", PATH, json.dumps({**self.chat, "stream": True}).encode(),
                     {"Authorization": "Bearer " + self.auth["owner"], "Content-Type": "application/json"})
        # The request was refused a hold while its job was unfinished. Only then does the job end.
        self.assertTrue(self.srv.holds.asked.wait(10))
        self.hub.step("muse")
        response = conn.getresponse()
        raw = response.read()
        self.assertEqual(response.status, 200, raw[:200])
        self.assertTrue(response.getheader("Content-Type").startswith("text/event-stream"))
        self.assertIsNotNone(response.getheader("Content-Length"))  # sent whole, not held open
        self.assertEqual([f["choices"][0]["delta"].get("content") for f in self.frames(raw)],
                         [None, "answer from muse", None])
        self.assertTrue(raw.endswith(b"data: [DONE]\n\n"))

    def test_a_dropped_stream_frees_its_hold_and_keeps_the_answer(self):
        self.srv.holds = threading.BoundedSemaphore(1)
        response = self.open({**self.chat, "stream": True})
        self.assertEqual(response.fp.readline(), b": waiting\n")
        job = response.getheader("X-Job-Id")
        response.close()
        self.hub.step("muse")
        self.assertTrue(self.srv.holds.acquire(timeout=10))
        self.srv.holds.release()
        done, answer = self.post(self.chat, 200)
        self.assertEqual((done.getheader("X-Job-Id"), answer["choices"][0]["message"]["content"]),
                         (job, "answer from muse"))
        self.assertEqual(len(self.hub.routes.prompts), 1)

    def test_capabilities_describe_the_chat_contract(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.srv.server_port, timeout=5)
        self.addCleanup(conn.close)
        conn.request("GET", "/v1/capabilities", headers={"Authorization": "Bearer " + self.auth["owner"]})
        info = json.loads(conn.getresponse().read())
        self.assertEqual(info["chat_controls_ignored"], list(chat.IGNORED))
        self.assertEqual(info["keyless_chat"]["enabled"], True)
        self.assertEqual((info["keyless_chat"]["replay_seconds"], info["usage"]), (core.REPLAY_SECONDS, False))
        self.assertEqual(info["keyless_chat"]["failure_seconds"], core.FAILURE_SECONDS)


class ServedFlag(unittest.TestCase):
    def test_serve_flag_turns_keyless_chat_on(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        home = Path(temp.name)
        mode = os.umask(0o077)
        try:
            bothub.init(home)
        finally:
            os.umask(mode)
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        env = {"HOME": str(home), "BOTHUB_HOME": str(home), "LC_ALL": "C.UTF-8", "BOTHUB_PORT": str(port)}
        proc = subprocess.Popen([sys.executable, "-B", str(ROOT / "bothub.py"), "serve", "--keyless-chat"],
                                env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            self.assertIn(str(port).encode(), proc.stdout.readline())
            token = (home / "owner.key").read_text().strip()
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            self.addCleanup(conn.close)
            body = {"model": "dots2api", "messages": [{"role": "user", "content": "x"}]}
            conn.request("POST", PATH, json.dumps(body).encode(),
                         {"Authorization": "Bearer " + token, "Content-Type": "application/json"})
            response = conn.getresponse()
            # Dots is off in a fresh configuration. Reaching that check proves no key was demanded.
            self.assertEqual((response.status, json.loads(response.read())["error"]["code"]),
                             (503, "not_configured"))
        finally:
            proc.terminate()
            _, err = proc.communicate(timeout=6)
            self.assertEqual(err, b"")


if __name__ == "__main__":
    unittest.main()
