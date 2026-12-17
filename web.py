"""Authenticated HTTP listeners. Never expose the owner listener via a proxy."""
import hmac
import json
import re
import socket
import threading
import time
from contextlib import ExitStack
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from urllib.parse import parse_qsl,urlsplit

import chat
from core import (BRIEF_BYTES, FINAL, LIST_JOBS, NAMES, NOTE_BYTES, PRODUCTS, PROMPT_BYTES, READ_POSTS,
                  FAILURE_SECONDS, REPLAY_SECONDS, THREAD_POSTS, THREADS, UUID, Problem, error_body,
                  require)
from protocol import VERSION, VERSIONS, rpc, invoke
from providers import decode_json, unique_fields, valid_account
import responses_api

LIMIT=512*1024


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
    protocol_version = "HTTP/1.1"
    server_version = "BotHub/" + VERSION
    sys_version = ""
    timeout = 2
    committed = False  # True once a held stream has sent its 200 and headers
    finished = False   # True once a whole response, or the last event of a held stream, was written

    def handle(self):
        # A keep-alive connection has one handler thread. Reuse its statements,
        # while checking authorization and the ledger identity on every request.
        with ExitStack() as self.resources:
            self.session_open = False
            super().handle()

    def _open_session(self):
        if not self.session_open:
            self.resources.enter_context(self.server.store.session())
            self.session_open = True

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
        if re.fullmatch(r"/v1/responses/resp_[a-f0-9-]{36}/cancel", self.path):
            size = self.header("Content-Length")
            if (not size and not self.header("Content-Type")) or size == "0":
                return {}
        require(self.header("Content-Type").split(";")[0].strip().lower() == "application/json",
                "json_only", 415)
        size = self.header("Content-Length")
        require(re.fullmatch("[0-9]{1,9}", size), "length_required", 411)
        require(0 < int(size) <= LIMIT, "oversize", 413)
        raw = self.rfile.read(int(size))
        require(len(raw) == int(size), "truncated_request")
        try:
            obj = decode_json(raw)
        except (ValueError, UnicodeError, RecursionError):
            raise Problem(400, "malformed_json") from None
        require(isinstance(obj, dict))
        return obj

    def send_response_only(self, code, message=None):
        if self.request_version != "HTTP/0.9":
            if message is None:
                message = self.responses.get(code, ("",))[0]
            proto = "HTTP/1.0" if code >= 400 else self.protocol_version
            if not hasattr(self, "_headers_buffer"):
                self._headers_buffer = []
            self._headers_buffer.append(f"{proto} {code} {message}\r\n".encode("latin-1", "strict"))

    def send_html(self, status, body_bytes, extra_headers=None):
        keep = (status < 400 and not self.server.store.stop.is_set()
                and self.header("Connection", "").lower() != "close")
        self.close_connection = not keep
        self.send_response(status)
        self.send_header("Content-Length", str(len(body_bytes)))
        self.send_header("Connection", "keep-alive" if keep else "close")
        for key, val in (extra_headers or {}).items():
            self.send_header(key, val)
        self.end_headers()
        self.wfile.write(body_bytes)
        self.finished = True

    def _dispatch_portal(self, target_path):
        import portal
        allowed = {"127.0.0.1:%d" % self.server.server_port, "localhost:%d" % self.server.server_port}
        if self.server.public_host:
            allowed.update((self.server.public_host, self.server.public_host + ":443"))
        host_hdr = self.header("Host").lower()
        require(host_hdr in allowed, "invalid_host", 403)
        token = target_path[3:]
        home = self.server.store.path.parent
        if self.command == "GET":
            status, body_bytes, hdrs = portal.render_portal_get(home, token, hub=self.server.store)
            return self.send_html(status, body_bytes, hdrs)
        origin = self.header("Origin", None)
        if origin is not None:
            o_parts = urlsplit(origin)
            require((o_parts.netloc or "").lower() == host_hdr, "browser_origin_forbidden", 403)
        require("Transfer-Encoding" not in self.headers, "unsupported_encoding")
        size = self.header("Content-Length")
        require(re.fullmatch("[0-9]{1,9}", size), "length_required", 411)
        require(0 < int(size) <= 65536, "oversize", 413)
        raw = self.rfile.read(int(size))
        require(len(raw) == int(size), "truncated_request")
        ctype = self.header("Content-Type", "").split(";")[0].strip().lower()
        try:
            text = raw.decode("utf-8")
            if ctype == "application/json":
                parsed = json.loads(text, object_pairs_hook=unique_fields)
                require(isinstance(parsed, dict), "portal_invalid_payload")
                form_data = parsed
            elif ctype in ("application/x-www-form-urlencoded", ""):
                pairs = parse_qsl(text, keep_blank_values=True, max_num_fields=64)
                form_data = dict(pairs)
            else:
                raise Problem(415, "portal_invalid_payload")
        except Problem:
            raise
        except (ValueError, UnicodeError, RecursionError):
            raise Problem(400, "portal_invalid_payload") from None
        status, body_bytes, hdrs = portal.handle_portal_post(home, token, form_data)
        return self.send_html(status, body_bytes, hdrs)

    def send(self, status, value=None, extra=None):
        sse = isinstance(value, bytes)
        body = (value if sse else (b"" if value is None else
                json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()))
        keep = (not sse and status < 400 and not self.server.store.stop.is_set()
                and self.header("Connection", "").lower() != "close")
        self.close_connection = not keep
        self.send_response(status)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8" if sse else "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "keep-alive" if keep else "close")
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

    def hold(self, user, key, job, extra, *, completion=chat.completion, stream_error=chat.stream_error):
        """Keep one stream open until its job ends. False when no hold is free.
        `key` is the key the hub made for a keyless request, or None for the client's own."""
        hub = self.server.store
        if not self.server.holds.acquire(blocking=False):
            return False
        try:
            self.close_connection = True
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
            self.wfile.write(completion(job, True) if done else stream_error(failure(job)[1]))
            self.finished = True
            if tell:
                # Only a failure written to a client that had not closed starts the window.
                hub.told(key)
        finally:
            self.server.holds.release()
        return True

    def stream_events(self, user, after_post, after_job, thread_id):
        hub = self.server.store
        # Validate thread and cursor upfront before committing SSE headers.
        initial = hub.events(user, after_post=after_post, after_job=after_job, thread=thread_id, wait=0)
        require(self.server.holds.acquire(blocking=False), "queue_full", 503)
        try:
            self.close_connection = True
            self.send_response(200)
            for name, value in {"Content-Type":"text/event-stream; charset=utf-8",
                                "Cache-Control":"no-store", "Connection":"close",
                                "X-Accel-Buffering":"no"}.items():
                self.send_header(name, value)
            self.committed = True
            self.api_stream_error = lambda body: (
                "event: error\ndata: " + json.dumps(body, ensure_ascii=False, separators=(",", ":")) + "\n\n"
            ).encode()
            self.end_headers()
            prefix = b": ok\n\n"
            data = initial
            while True:
                if data["posts"] or data["jobs"]:
                    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
                    self.wfile.write(prefix + f"event: batch\ndata: {payload}\n\n".encode())
                    prefix = b""
                    after_post = data["next_post"]
                    after_job = data["next_job"]
                else:
                    self.wfile.write(prefix + b": waiting\n")
                    prefix = b""
                self.wfile.flush()
                if hub.stop.is_set() or self.gone():
                    break
                data = hub.events(user, after_post=after_post, after_job=after_job, thread=thread_id,
                                  wait=min(self.server.keepalive, 25))
                if hub.stop.is_set() or self.gone():
                    if data["posts"] or data["jobs"]:
                        payload = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
                        self.wfile.write(f"event: batch\ndata: {payload}\n\n".encode())
                        self.wfile.flush()
                    break
            self.finished = True
        except OSError:
            pass
        finally:
            self.server.holds.release()

    def fail(self, status, body):
        if self.finished:
            # Nothing may follow a finished response. The error being handled goes to the
            # server's own output. A failure whose return was not recorded is repeated,
            # never resent.
            raise
        if not self.committed:
            return self.send(status, body)
        try:
            render_err = getattr(self, "api_stream_error", chat.stream_error)
            self.wfile.write(render_err(body))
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
        if responses_api.route(self,user,body,failure=failure,error_body=error_body):
            return
        if not post:
            if path=="/v1/models":
                return self.send(200,{"object":"list","data":[{"id":m,"object":"model",
                    "created":0,"owned_by":v,"aliases":sorted(a for a,n in NAMES.items() if n==m and a!=m and a not in hub.peers)}
                    for m,v in PRODUCTS.items() if m not in hub.peers]})
            if path=="/v1/quota":
                return self.send(200,hub.status(user))
            if path=="/v1/capabilities":
                return self.send(200,{"object":"bothub.capabilities","version":VERSION,
                    "fallback":False,"chat":"text_only","stream":"buffered_sse",
                    "tools":False,"duet":"upstream_attestation_required",
                    "models":{k:v for k,v in PRODUCTS.items() if k not in hub.peers},
                    "responses":True,"routing":"explicit_auto_only","smart_routing_model":"auto",
                    "auto_fallback":"before_dispatch_or_confirmed_rejection",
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
            if target.path=="/v1/events":
                try:
                    pairs=parse_qsl(target.query,keep_blank_values=True,strict_parsing=bool(target.query),max_num_fields=5)
                except ValueError:
                    raise Problem(400,"invalid_query") from None
                raw_q=dict(pairs)
                require(len(raw_q)==len(pairs) and raw_q.keys()<={"after_post","after_job","wait","thread","stream"},
                        "invalid_query")
                for num_key in ("after_post","after_job","wait","stream"):
                    if num_key in raw_q:
                        require(re.fullmatch(r"[0-9]{1,15}",raw_q[num_key]),"invalid_query")
                after_post=int(raw_q.get("after_post",0))
                after_job=int(raw_q.get("after_job",0))
                wait=int(raw_q.get("wait",0))
                stream_ev=int(raw_q.get("stream",0))
                require(wait<=25 and stream_ev in (0,1),"invalid_query")
                thread_id=raw_q.get("thread")
                if thread_id is not None:
                    require(UUID.fullmatch(thread_id),"invalid_thread")
                if not stream_ev:
                    return self.send(200,hub.events(user,after_post=after_post,after_job=after_job,
                                                    thread=thread_id,wait=wait))
                return self.stream_events(user,after_post,after_job,thread_id)
            if target.path=="/v1/jobs":
                options=query(target.query,{"after","active"})
                require(options.get("active",0) in (0,1),"invalid_query")
                return self.send(200,hub.jobs(user,options.get("active",0)==1,options.get("after",0)))
            if target.path=="/v1/memories":
                import mnemopi_store
                try:
                    pairs=parse_qsl(target.query,keep_blank_values=True,strict_parsing=bool(target.query),max_num_fields=4)
                except ValueError:
                    raise Problem(400,"invalid_query") from None
                qmap = dict(pairs)
                require(len(qmap)==len(pairs) and qmap.keys()<={"bot","q","limit","shared"}, "invalid_query")
                bot = qmap.get("bot", "owner")
                limit = int(qmap["limit"]) if "limit" in qmap and qmap["limit"].isdigit() else 8
                inc = qmap.get("shared", "1") != "0"
                return self.send(200, mnemopi_store.recall(hub.path.parent, bot, qmap.get("q", "*"),
                                                          limit=limit, include_shared=inc))
            if target.path=="/v1/dots":
                import dotomation_bridge
                try:
                    pairs=parse_qsl(target.query,keep_blank_values=True,strict_parsing=bool(target.query),max_num_fields=3)
                except ValueError:
                    raise Problem(400,"invalid_query") from None
                qmap = dict(pairs)
                require(len(qmap)==len(pairs) and qmap.keys()<={"alias","live","history"}, "invalid_query")
                alias = qmap.get("alias")
                if not alias:
                    return self.send(200, dotomation_bridge.subdots_status(hub.path.parent))
                if qmap.get("history") == "1":
                    return self.send(200, {"alias": dotomation_bridge.valid_dot_alias(alias),
                                           "backups": dotomation_bridge.list_dot_backups(hub.path.parent, alias)})
                return self.send(200, dotomation_bridge.get_dot_instructions(
                    hub.path.parent, alias, live=(qmap.get("live") == "1")))
            if target.path=="/v1/decisions":
                import decisions
                try:
                    pairs=parse_qsl(target.query,keep_blank_values=True,strict_parsing=bool(target.query),max_num_fields=2)
                except ValueError:
                    raise Problem(400,"invalid_query") from None
                qmap = dict(pairs)
                require(len(qmap)==len(pairs) and qmap.keys()<={"status","limit"}, "invalid_query")
                lim = int(qmap["limit"]) if "limit" in qmap and qmap["limit"].isdigit() else 30
                store = decisions.DecisionStore(hub.path.parent)
                return self.send(200, {"decisions": store.list(status=qmap.get("status", "all"), limit=lim)})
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
        if path=="/v1/memories":
            import mnemopi_store
            require(isinstance(body, dict) and isinstance(body.get("content"), str), "invalid_memory_content")
            return self.send(201, mnemopi_store.retain(
                hub.path.parent,
                body.get("bot", "owner"),
                body["content"],
                kind=body.get("kind", "episodic"),
                scope=body.get("scope", "global"),
                importance=body.get("importance", 0.65),
                tags=body.get("tags", ()),
                author_id=user,
                share_to_shared=bool(body.get("share_to_shared", False)),
            ))
        if path=="/v1/memories/edit":
            import mnemopi_store
            require(isinstance(body, dict) and isinstance(body.get("memory_id"), str), "invalid_memory_id")
            return self.send(200, mnemopi_store.memory_edit(
                hub.path.parent,
                body.get("bot", "owner"),
                body["memory_id"],
                action=body.get("action", "update"),
                new_content=body.get("new_content"),
                reason=body.get("reason", ""),
            ))
        if path=="/v1/dots/instructions":
            import dotomation_bridge
            require(isinstance(body, dict) and isinstance(body.get("alias"), str), "invalid_dot_alias")
            mode = body.get("mode", "set")
            if mode == "restore":
                return self.send(200, dotomation_bridge.restore_dot_instructions(
                    hub.path.parent,
                    body["alias"],
                    body.get("backup_id"),
                    sync_aside=bool(body.get("sync_aside", True)),
                    author=user,
                ))
            text = body.get("text", "")
            require(isinstance(text, str), "invalid_dot_instructions")
            return self.send(200, dotomation_bridge.update_dot_instructions(
                hub.path.parent,
                body["alias"],
                mode,
                text,
                preserve_rules=bool(body.get("preserve_rules", True)),
                sync_aside=bool(body.get("sync_aside", True)),
                author=user,
            ))
        if path=="/v1/portal":
            import portal
            require(isinstance(body, dict) and isinstance(body.get("kind"), str) and isinstance(body.get("title"), str),
                    "portal_invalid_payload")
            payload = body.get("payload") if isinstance(body.get("payload"), dict) else {}
            base = body.get("base_url") or f"http://127.0.0.1:{self.server.server_port}"
            ttl = body.get("ttl_seconds", 86400)
            return self.send(201, portal.create_portal_page(hub.path.parent, body["kind"], body["title"],
                                                             payload, ttl_seconds=ttl, base_url=base))
        if path=="/v1/decisions":
            import decisions
            require(isinstance(body, dict) and isinstance(body.get("title"), str), "decision_invalid_answer")
            store = decisions.DecisionStore(hub.path.parent)
            base = body.get("portal_base_url") or f"http://127.0.0.1:{self.server.server_port}"
            if body.get("kind") == "approval":
                dec = store.create_approval(
                    body["title"],
                    str(body.get("summary") or body["title"]),
                    command_preview=str(body.get("command_preview") or ""),
                    risk=str(body.get("risk") or "high"),
                    owner_id=body.get("owner_id"),
                    platform=body.get("platform"),
                    channel_id=body.get("channel_id"),
                    portal_base_url=base,
                )
            else:
                dec = store.create(
                    body["title"],
                    body.get("questions"),
                    summary=str(body.get("summary") or ""),
                    tier=str(body.get("tier") or "owner"),
                    author=user,
                    owner_id=body.get("owner_id"),
                    platform=body.get("platform"),
                    channel_id=body.get("channel_id"),
                    thread_id=body.get("thread_id"),
                    job_id=body.get("job_id"),
                    portal_base_url=base,
                    default_option=body.get("default_option"),
                )
            return self.send(201, dec)
        match=re.fullmatch(r"/v1/decisions/([a-f0-9-]{36})/answer",path)
        if match:
            import decisions
            require(isinstance(body, dict) and "answers" in body, "decision_invalid_answer")
            store = decisions.DecisionStore(hub.path.parent)
            return self.send(200, store.answer(
                match[1],
                body["answers"],
                actor_id=str(body.get("actor_id") or user),
                owner_id=body.get("owner_id"),
                source=str(body.get("source") or "api"),
                secret_redacted=bool(body.get("secret_redacted", False)),
            ))
        if path=="/v1/threads":
            require({"title","members"}<=body.keys()<={"title","members","max_hops"},"invalid_thread_fields")
            return self.send(201,hub.open_thread(user,body["title"],body["members"],max_hops=body.get("max_hops")))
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
        match=re.fullmatch(r"/v1/threads/([a-f0-9-]{36})/limit",path)
        if match:
            require(body.keys()<={"max_hops"},"invalid_max_hops")
            return self.send(200,hub.thread_limit(user,match[1],body.get("max_hops")))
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
        targets=(*PRODUCTS,*hub.peers)
        match=re.fullmatch(rf"/v1/quota/({'|'.join(map(re.escape,targets))})(?:/accounts/([^/?#]+))?/(pause|resume)",path)
        require(match and (match[2] is None or (match[1] in PRODUCTS and valid_account(match[1],match[2]))),"not_found",404)
        return self.send(200,hub.control(match[1],match[3]=="pause",account=match[2]))

    def pin_account(self,request: dict) -> None:
        account=self.header("X-Worker-Account",None)
        if account is not None:
            require("account" not in request or request["account"]==account,"invalid_request")
            request["account"]=account

    def dispatch(self):
        self.committed = False
        self.finished = False
        self.api_stream_error = None
        try:
            if self.server.owner:
                try:
                    tpath = urlsplit(self.path).path
                except ValueError:
                    tpath = ""
                if tpath.startswith("/p/"):
                    self._open_session()
                    self._dispatch_portal(tpath)
                    return
            user=self.authenticate()
            body=self.read_object() if self.command=="POST" else None
            self._open_session()
            self.route(user,body)
        except Problem as exc:
            self.fail(exc.status,error_body(exc.status,exc.code))
        except (ConnectionError,TimeoutError):
            pass
        except Exception:
            self.fail(503,error_body(503,"service_error"))

    do_POST=do_GET=dispatch
