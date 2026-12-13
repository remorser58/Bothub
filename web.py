"""Authenticated HTTP listeners. Never expose the owner listener via a proxy."""
import hmac
import json
import re
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from urllib.parse import parse_qsl,urlsplit

import chat
from core import (BRIEF_BYTES, FINAL, LIST_JOBS, NAMES, NOTE_BYTES, PRODUCTS, PROMPT_BYTES, READ_POSTS,
                  FAILURE_SECONDS, REPLAY_SECONDS, THREAD_POSTS, THREADS, Problem, error_body,
                  require)
from protocol import VERSION, VERSIONS, rpc, invoke
from providers import valid_account

LIMIT=512*1024


def unique(pairs):
    value=dict(pairs)
    if len(value)!=len(pairs):
        raise ValueError
    return value


def invalid_number(_):
    raise ValueError


def query(raw, allowed):
    """Unique non-negative integer parameters only."""
    try:
        pairs = parse_qsl(raw, keep_blank_values=True, strict_parsing=bool(raw),
                          max_num_fields=len(allowed))
    except ValueError:
        raise Problem(400, "invalid_query") from None
    values = dict(pairs)
    require(len(values) == len(pairs) and values.keys() <= allowed and
            all(re.fullmatch("[0-9]{1,15}", v) for v in values.values()), "invalid_query")
    return {k: int(v) for k, v in values.items()}


def failure(job):
    """Status and body for a chat job that has no answer."""
    if job["state"] not in FINAL:
        return 504, error_body(504, "still_running", job_id=job["id"])
    status = 429 if job["state"] == "quota_exhausted" else 409
    return status, error_body(status, job.get("error", job["state"]), job_id=job["id"])


class Endpoint(ThreadingHTTPServer):
    request_queue_size = 32
    daemon_threads = True
    keepalive = 15  # seconds between comment lines on a held stream
    held = 8        # streams kept open at once, well below the request slots

    def __init__(self, port, store, auth, owner, public_host=None, chat_wait=30, keyless=False):
        self.store, self.auth, self.owner = store, auth, owner
        self.public_host, self.chat_wait, self.keyless = public_host, chat_wait, keyless
        # Leave request slots for writers while each registered bot waits on its own inbox.
        self.slots = threading.BoundedSemaphore(32 if owner else 12+len(auth))
        self.holds = threading.BoundedSemaphore(self.held)
        super().__init__(("127.0.0.1", port), Handler)

    def drain(self, seconds):
        """Let held streams send their last event before the process exits."""
        until, taken = time.monotonic() + seconds, 0
        while taken < self.held and self.holds.acquire(timeout=max(0, until - time.monotonic())):
            taken += 1
        for _ in range(taken):
            self.holds.release()

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()


class Handler(BaseHTTPRequestHandler):
    server_version = "BotHub/" + VERSION
    sys_version = ""
    timeout = 10
    committed = False  # True once a held stream has sent its 200 and headers
    finished = False   # True once a whole response, or the last event of a held stream, was written

    def log_message(self, *args):
        pass

    def header(self, name, default=""):
        values = self.headers.get_all(name) or []
        require(len(values) <= 1, "duplicate_header")
        return values[0] if values else default

    def authenticate(self):
        require(self.header("Origin", None) is None, "browser_origin_forbidden", 403)
        allowed = {"127.0.0.1:%d" % self.server.server_port, "localhost:%d" % self.server.server_port}
        if not self.server.owner and self.server.public_host:
            allowed.update((self.server.public_host, self.server.public_host + ":443"))
        require(self.header("Host").lower() in allowed, "invalid_host", 403)
        auth = self.header("Authorization")
        require(auth.isascii() and auth.startswith("Bearer "), "unauthorized", 401)
        name = next((n for n, k in self.server.auth.items() if hmac.compare_digest(auth[7:], k)), None)
        require(name is not None and (name == "owner") == self.server.owner, "unauthorized", 401)
        return name

    def read_object(self):
        require("Transfer-Encoding" not in self.headers, "unsupported_encoding")
        require(self.header("Content-Type").split(";")[0].strip().lower() == "application/json",
                "json_only", 415)
        size = self.header("Content-Length")
        require(re.fullmatch("[0-9]{1,9}", size), "length_required", 411)
        require(0 < int(size) <= LIMIT, "oversize", 413)
        raw = self.rfile.read(int(size))
        require(len(raw) == int(size), "truncated_request")
        try:
            obj = json.loads(raw.decode("utf-8"), object_pairs_hook=unique,
                             parse_constant=invalid_number)
            # Reject lone surrogates before any durable state change.
            json.dumps(obj, ensure_ascii=False, allow_nan=False).encode()
        except (ValueError, UnicodeError, RecursionError):
            raise Problem(400, "malformed_json") from None
        require(isinstance(obj, dict))
        return obj

    def send(self, status, value=None, extra=None):
        sse = isinstance(value, bytes)
        body = (value if sse else (b"" if value is None else
                json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()))
        self.send_response(status)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8" if sse else "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        headers = {}
        if status >= 400 or status == 202:
            headers["X-Should-Retry"] = "false"
        if status == 401:
            headers["WWW-Authenticate"] = "Bearer"
        if status == 405:
            headers["Allow"] = "POST"
        headers.update(extra or {})
        for key, val in headers.items():
            self.send_header(key, val)
        self.end_headers()
        self.wfile.write(body)
        self.finished = True

    def gone(self):
        """True when the client has closed its side, so it is not reading this reply.

        Asked before the reply is written. The kernel accepts one more write to a closed
        peer, so a write that succeeds says nothing about a client that already gave up."""
        sock = self.connection
        wait = sock.gettimeout()
        try:
            sock.settimeout(0)
            return sock.recv(1, socket.MSG_PEEK) == b""
        except (BlockingIOError, InterruptedError):
            return False  # open, with nothing more sent
        except OSError:
            return True
        finally:
            sock.settimeout(wait)

    def hold(self, user, key, job, extra):
        """Keep one stream open until its job ends. False when no hold is free.
        `key` is the key the hub made for a keyless request, or None for the client's own."""
        hub = self.server.store
        if not self.server.holds.acquire(blocking=False):
            return False
        try:
            self.send_response(200)
            for name, value in {"Content-Type":"text/event-stream; charset=utf-8",
                                "Cache-Control":"no-store", "Connection":"close",
                                "X-Accel-Buffering":"no", **extra}.items():
                self.send_header(name, value)
            # From the first byte on, any failure is reported inside the stream.
            self.committed = True
            self.end_headers()
            while job["state"] not in FINAL and not hub.stop.is_set():
                # A comment line keeps idle timers quiet. No blank line follows it:
                # some clients read one as an empty event.
                self.wfile.write(b": waiting\n")
                job = hub.get(user, job["id"], self.server.keepalive)
            done = job["state"] == "completed"
            tell = key is not None and not done and job["state"] in FINAL and not self.gone()
            self.wfile.write(chat.completion(job, True) if done else chat.stream_error(failure(job)[1]))
            self.finished = True
            if tell:
                # Only a failure written to a client that had not closed starts the window.
                hub.told(key)
        finally:
            self.server.holds.release()
        return True

    def fail(self, status, body):
        if self.finished:
            # Nothing may follow a finished response. The error being handled goes to the
            # server's own output. A failure whose return was not recorded is repeated,
            # never resent.
            raise
        if not self.committed:
            return self.send(status, body)
        try:
            self.wfile.write(chat.stream_error(body))
        except OSError:
            pass

    def route(self,user,body):
        hub=self.server.store
        path=self.path
        post=self.command=="POST"
        if path=="/mcp":
            require(post,"post_only",405)
            require(self.header("MCP-Protocol-Version",VERSIONS[0]) in VERSIONS,"unsupported_protocol")
            response=rpc(body,lambda name,args:invoke(hub,user,name,args),peer=not self.server.owner)
            return self.send(202 if response is None else 200,response)
        if not self.server.owner and path.startswith("/peer/"):
            require(post,"post_only",405)
            return self.send(200,invoke(hub,user,path[6:],body))
        require(self.server.owner,"not_found",404)
        if not post:
            if path=="/v1/models":
                return self.send(200,{"object":"list","data":[{"id":m,"object":"model",
                    "created":0,"owned_by":v,"aliases":sorted(a for a,n in NAMES.items() if n==m and a!=m)}
                    for m,v in PRODUCTS.items()]})
            if path=="/v1/quota":
                return self.send(200,hub.status(user))
            if path=="/v1/capabilities":
                return self.send(200,{"object":"bothub.capabilities","version":VERSION,
                    "fallback":False,"chat":"text_only","stream":"buffered_sse",
                    "tools":False,"duet":"upstream_attestation_required","models":PRODUCTS,
                    "idempotency":{"header":"Idempotency-Key","unknown_outcome":"not_resent"},
                    "chat_wait_seconds":self.server.chat_wait,"prompt_bytes":PROMPT_BYTES,
                    "usage":False,"chat_controls_ignored":list(chat.IGNORED),
                    "jobs":{"list":"newest_first_without_text","page":LIST_JOBS,"agents":"own_jobs_only",
                            "account_header":"X-Worker-Account"},
                    "keyless_chat":{"enabled":self.server.keyless,"replay_seconds":REPLAY_SECONDS,
                                    "failure_seconds":FAILURE_SECONDS,
                                    "same_request":"joins_or_replays",
                                    "stream":"held_sse_with_comments",
                                    "unfinished":"504_still_running"},
                    "threads":{"members":"owner_selected","context":"json_lines_untrusted",
                               "brief":"owner_written","brief_bytes":BRIEF_BYTES,
                               "workspace_context":"never","delete":"owner_when_idle",
                               "chat_header":"X-Bothub-Thread",
                               "inbox":"/v1/inbox","addressed_notes":"visible_to_thread_members",
                               "max_threads":THREADS,"max_posts":THREAD_POSTS,
                               "note_bytes":NOTE_BYTES,"read_posts":READ_POSTS,"read_wait_seconds":25}})
            try:
                target=urlsplit(path)
            except ValueError:
                raise Problem(400,"invalid_path") from None
            if target.path=="/v1/threads":
                options=query(target.query,{"after"})
                return self.send(200,hub.read(user,None,options.get("after",0)))
            if target.path=="/v1/inbox":
                options=query(target.query,{"after","wait"})
                return self.send(200,hub.read(user,inbox=True,**options))
            if target.path=="/v1/usage":
                return self.send(200,hub.usage(user,query(target.query,{"days"}).get("days",7)))
            if target.path=="/v1/jobs":
                options=query(target.query,{"after","active"})
                require(options.get("active",0) in (0,1),"invalid_query")
                return self.send(200,hub.jobs(user,options.get("active",0)==1,options.get("after",0)))
            match=re.fullmatch(r"/v1/threads/([a-f0-9-]{36})",target.path)
            if match:
                options=query(target.query,{"after","wait"})
                require(options.get("wait",0)<=25,"invalid_wait")
                return self.send(200,hub.read(user,match[1],options.get("after",0),options.get("wait",0)))
            match=re.fullmatch(r"/v1/jobs/([a-f0-9-]{36})/runs",target.path)
            if match:
                return self.send(200,hub.runs(user,match[1],query(target.query,{"after"}).get("after",0)))
            match=re.fullmatch(r"/v1/jobs/([a-f0-9-]{36})",target.path)
            require(match,"not_found",404)
            wait=query(target.query,{"wait"}).get("wait",0)
            require(wait<=25,"invalid_wait")
            return self.send(200,hub.get(user,match[1],wait))
        if path=="/v1/jobs":
            self.pin_account(body)
            item,fresh=hub.submit(user,self.header("Idempotency-Key"),body)
            return self.send(201 if fresh else 200,item)
        if path=="/v1/threads":
            require(body.keys()=={"title","members"},"invalid_thread_fields")
            return self.send(201,hub.open_thread(user,body["title"],body["members"]))
        match=re.fullmatch(r"/v1/threads/([a-f0-9-]{36})/posts",path)
        if match:
            require({"text"}<=body.keys()<={"text","to","reply_to","key"},"invalid_post_fields")
            return self.send(201,invoke(hub,user,"hub_thread_post",{"thread":match[1],**body}))
        match=re.fullmatch(r"/v1/threads/([a-f0-9-]{36})/brief",path)
        if match:
            # Leaving text out clears the brief. A null is a mistake, not a request to clear.
            require(body.keys()<={"text"} and ("text" not in body or isinstance(body["text"],str)),
                    "invalid_brief")
            return self.send(200,hub.brief(user,match[1],body.get("text")))
        match=re.fullmatch(r"/v1/threads/([a-f0-9-]{36})/delete",path)
        if match:
            require(body=={})
            return self.send(200,hub.delete_thread(user,match[1]))
        if path=="/v1/chat/completions":
            request,stream=chat.parse(body)
            self.pin_account(request)
            thread=self.header("X-Bothub-Thread",None)
            if thread is not None:
                # OpenAI-compatible clients join a shared thread with one header.
                request["thread"]=thread
            key=self.header("Idempotency-Key",None)
            keyless=key is None and self.server.keyless
            if keyless:
                # A stock OpenAI client sends no key. Identical requests share one job instead.
                request=chat.canonical(request)
                key=hub.auto_key(user,request)
            job,_=hub.submit(user,key or "",request)
            more={"X-Job-Id":job["id"],"Location":"/v1/jobs/"+job["id"]}
            # A client that asked for a stream gets one, whether it sent a key or not.
            if stream and job["state"] not in FINAL and self.hold(user,key if keyless else None,job,more):
                return
            job=hub.get(user,job["id"],self.server.chat_wait)
            if job["state"]=="completed":
                return self.send(200,chat.completion(job,stream),more)
            if job["state"] not in FINAL and not keyless and not stream:
                # A job to poll is the answer for a keyed request without stream only. A stream
                # that found no free hold gets still_running, like a keyless one.
                return self.send(202,job,more)
            status,body=failure(job)
            if status==504:
                # The same request sent again joins this job, so a client may retry at once.
                more.update({"X-Should-Retry":"true","Retry-After":"1"})
            tell=keyless and status!=504 and not self.gone()
            self.send(status,body,more)
            if tell:
                # Only a failure written to a client that had not closed starts the window.
                hub.told(key)
            return
        require(body=={})
        match=re.fullmatch(r"/v1/jobs/([a-f0-9-]{36})/cancel",path)
        if match:
            return self.send(200,hub.cancel(user,match[1]))
        match=re.fullmatch(r"/v1/quota/(duet|dots|muse|gemini)(?:/accounts/([^/?#]+))?/(pause|resume)",path)
        require(match and (match[2] is None or valid_account(match[1],match[2])),"not_found",404)
        return self.send(200,hub.control(match[1],match[3]=="pause",account=match[2]))

    def pin_account(self,request: dict) -> None:
        account=self.header("X-Worker-Account",None)
        if account is not None:
            require("account" not in request or request["account"]==account,"invalid_request")
            request["account"]=account

    def dispatch(self):
        try:
            user=self.authenticate()
            body=self.read_object() if self.command=="POST" else None
            with self.server.store.session():
                self.route(user,body)
        except Problem as exc:
            self.fail(exc.status,error_body(exc.status,exc.code))
        except (ConnectionError,TimeoutError):
            pass
        except Exception:
            self.fail(503,error_body(503,"service_error"))

    do_POST=do_GET=dispatch
