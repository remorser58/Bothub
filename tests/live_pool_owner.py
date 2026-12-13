"""Loopback owner API shared by the browser probe and Bot Hub delivery tests."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import re
import secrets
import threading
import uuid


class Owner(ThreadingHTTPServer):
    """Record accepted pins and advance each synthetic job at the HTTP read boundary."""

    def __init__(self, model: str, count: int):
        super().__init__(("127.0.0.1", 0), Handler)
        self.barrier = threading.Barrier(count, timeout=2)
        self.token = secrets.token_urlsafe(32)
        self.model = model
        self.provider = {"duet": "duetomation", "muse": "musemation"}[model]
        self.epoch = secrets.token_hex(16)
        binding = secrets.token_hex(32)
        self.transport = "browser:" + binding
        names = ["default", "team-b"]
        product = dict(name=model.title() + "2api", backend="browser", browser_binding=binding,
                       browser_session="dedicated_profile", fallback=False, browser_accounts=names)
        self.cap = dict(object=self.provider + ".capabilities", worker_accounts=names, fallback=False,
                        api_product=product, transport={self.provider: self.transport})
        if model == "duet":
            self.cap.update(duet_consent_epoch=self.epoch, duet_billing="claude_plan_opt_in")
        self.rows = [dict(account=n, paused=None, queued=0, in_flight=0) for n in names]
        self.profiles = {n: dict(ready=True, code="ready", provider=self.provider, transport="browser",
                                 account_identity_verified=model == "duet", reply_seen_at=90) for n in names}
        self.info = dict(object=model + "2api.readiness", provider=self.provider, ready=True, transport="browser",
                         browser_accounts=self.profiles, active_jobs={}, provider_live_verified=True)
        self.jobs: dict[str, dict] = {}
        self.answers: dict[str, str] = {}
        self.posts: list[str] = []
        self.fault = ""
        self.running_reads = 0
        self.pending_readiness: list[dict] = []
        self.lock = threading.Lock()


class Handler(BaseHTTPRequestHandler):
    server: Owner

    def log_message(self, format: str, *args: str) -> None:
        # The CLI receipt is the only output under test.
        return

    def reply(self, code: int, data: dict) -> None:
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(data).encode())

    def do_POST(self) -> None:
        s = self.server
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path.endswith("/cancel"):
            uid = self.path.split("/")[-2]
            if self.headers.get("Authorization") != "Bearer " + s.token or body != {}:
                return self.reply(403, {})
            with s.lock:
                job = s.jobs[uid]
                if s.fault == "pickup_on_cancel":
                    job.update(dispatch_started=True, accepted_at=100)
                job.update(state="cancelled", ended_at=101)
                return self.reply(200, job)
        with s.lock:
            s.posts.append(self.headers.get("Idempotency-Key", ""))
        if (self.path != "/v1/jobs" or not self.headers.get("Idempotency-Key")
                or self.headers.get("Authorization") != "Bearer " + s.token
                or self.headers.get("X-Duet-Consent") != (s.epoch if s.model == "duet" else None)
                or self.headers.get("X-Muse-Transport") != (s.transport if s.model == "muse" else None)
                or body.get("account") not in s.profiles or body["model"] != s.provider
                or body["workspace"] != "none" or not 5 <= body["ttl_seconds"] <= 600):
            return self.reply(403, {})
        if s.fault == "replace_pool_on_post":
            s.transport = "browser:" + secrets.token_hex(32)
        if "expected_transport" in body:
            if s.model != "duet":
                return self.reply(400, {})
            if body["expected_transport"] != s.transport:
                return self.reply(409, {"error": {"code": "duet_transport_changed"}})
        try:
            s.barrier.wait()
        except threading.BrokenBarrierError:
            return self.reply(503, {})
        uid = str(uuid.uuid4())
        job = dict(id=uid, model=s.provider, account=body["account"], workspace="none", role=body["role"],
                   transport=s.transport, state="queued", dispatch_started=False, accepted_at=None, ended_at=None)
        with s.lock:
            s.jobs[uid] = job
            s.answers[uid] = body["prompt"].split()[-1]
        if s.fault == "lost_ack":
            self.close_connection = True
            return
        self.reply(201, job)

    def do_GET(self) -> None:
        s = self.server
        if self.headers.get("Authorization") != "Bearer " + s.token:
            return self.reply(401, {})
        if self.path == "/v1/capabilities":
            return self.reply(200, s.cap)
        if self.path == "/v1/accounts":
            return self.reply(200, dict(object="list", paused=None, data=s.rows))
        if self.path == "/v1/readiness":
            info = s.pending_readiness.pop(0) if s.jobs and s.pending_readiness else s.info
            return self.reply(200 if info["ready"] else 503, info)
        uid, separator, query = self.path.removeprefix("/v1/jobs/").partition("?")
        if separator and not re.fullmatch(r"wait=(?:[0-9]|1[0-9]|2[0-5])", query):
            return self.reply(400, {})
        if uid not in s.jobs:
            return self.reply(404, {})
        with s.lock:
            job = s.jobs[uid]
            if s.fault in ("queued", "pickup_on_cancel"):
                return self.reply(200, job)
            if s.fault == "unseen":
                # The product never started this job: its window showed nowhere until the deadline.
                job["state"] = "expired"
                return self.reply(200, job)
            job.update(dispatch_started=True, accepted_at=100)
            if s.running_reads > 0:
                s.running_reads -= 1
                job["state"] = "running"
            else:
                if s.fault != "stale":
                    s.profiles[job["account"]]["reply_seen_at"] = 100
                job.update(state="completed", output=s.answers[uid], ended_at=100)
                if s.fault == "duplicate":
                    job["output"] = next(iter(s.answers.values()))
                if s.fault == "incorrect":
                    job["output"] = "private-wrong-answer"
                if s.fault == "id":
                    job["id"] = str(uuid.uuid4())
                if s.fault == "account":
                    job["account"] = "other"
                if s.fault == "route":
                    job["transport"] = "connector"
                if s.fault == "uncertain":
                    job["state"] = "uncertain"
            self.reply(200, job)
