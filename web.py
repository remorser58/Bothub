"""Authenticated HTTP listeners. Never expose the owner listener via a proxy."""
import hmac
import json
import re
import threading
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from urllib.parse import parse_qsl,urlsplit

import chat
from core import (FINAL, NAMES, NOTE_BYTES, PRODUCTS, PROMPT_BYTES, READ_POSTS, THREAD_POSTS,
                  THREADS, Problem, error_body, require)
from protocol import VERSION, VERSIONS, rpc, invoke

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


class Endpoint(ThreadingHTTPServer):
    request_queue_size = 32
    daemon_threads = True

    def __init__(self, port, store, auth, owner, public_host=None, chat_wait=30):
        self.store, self.auth, self.owner = store, auth, owner
        self.public_host, self.chat_wait = public_host, chat_wait
        self.slots = threading.BoundedSemaphore(32 if owner else 12)
        super().__init__(("127.0.0.1", port), Handler)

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
        if status >= 400 or status == 202:
            self.send_header("X-Should-Retry", "false")
        if status == 401:
            self.send_header("WWW-Authenticate", "Bearer")
        if status == 405:
            self.send_header("Allow", "POST")
        for key, val in (extra or {}).items():
            self.send_header(key, val)
        self.end_headers()
        self.wfile.write(body)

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
                    "threads":{"members":"owner_selected","context":"json_lines_untrusted",
                               "workspace_context":"never","delete":"owner_when_idle",
                               "chat_header":"X-Bothub-Thread",
                               "max_threads":THREADS,"max_posts":THREAD_POSTS,
                               "note_bytes":NOTE_BYTES,"read_posts":READ_POSTS,"read_wait_seconds":25}})
            try:
                target=urlsplit(path)
            except ValueError:
                raise Problem(400,"invalid_path") from None
            if target.path=="/v1/threads":
                options=query(target.query,{"after"})
                return self.send(200,hub.read(user,None,options.get("after",0)))
            match=re.fullmatch(r"/v1/threads/([a-f0-9-]{36})",target.path)
            if match:
                options=query(target.query,{"after","wait"})
                require(options.get("wait",0)<=25,"invalid_wait")
                return self.send(200,hub.read(user,match[1],options.get("after",0),options.get("wait",0)))
            match=re.fullmatch(r"/v1/jobs/([a-f0-9-]{36})(?:\?wait=([0-9]{1,2}))?",path)
            require(match,"not_found",404)
            wait=int(match[2] or 0)
            require(wait<=25)
            return self.send(200,hub.get(user,match[1],wait))
        if path=="/v1/jobs":
            item,fresh=hub.submit(user,self.header("Idempotency-Key"),body)
            return self.send(201 if fresh else 200,item)
        if path=="/v1/threads":
            require(body.keys()=={"title","members"},"invalid_thread_fields")
            return self.send(201,hub.open_thread(user,body["title"],body["members"]))
        match=re.fullmatch(r"/v1/threads/([a-f0-9-]{36})/posts",path)
        if match:
            require(body.keys()=={"text"},"invalid_post_fields")
            return self.send(201,hub.post(user,match[1],body["text"]))
        match=re.fullmatch(r"/v1/threads/([a-f0-9-]{36})/delete",path)
        if match:
            require(body=={})
            return self.send(200,hub.delete_thread(user,match[1]))
        if path=="/v1/chat/completions":
            request,stream=chat.parse(body)
            thread=self.header("X-Bothub-Thread",None)
            if thread is not None:
                # OpenAI-compatible clients join a shared thread with one header.
                request["thread"]=thread
            job,_=hub.submit(user,self.header("Idempotency-Key"),request)
            job=hub.get(user,job["id"],self.server.chat_wait)
            more={"X-Job-Id":job["id"],"Location":"/v1/jobs/"+job["id"]}
            if job["state"]=="completed":
                return self.send(200,chat.completion(job,stream),more)
            if job["state"] not in FINAL:
                return self.send(202,job,more)
            err=job.get("error",job["state"])
            status=429 if job["state"]=="quota_exhausted" else 409
            return self.send(status,error_body(status,err,job_id=job["id"]),more)
        require(body=={})
        match=re.fullmatch(r"/v1/jobs/([a-f0-9-]{36})/cancel",path)
        if match:
            return self.send(200,hub.cancel(user,match[1]))
        match=re.fullmatch(r"/v1/quota/(duet|dots|muse|gemini)/(pause|resume)",path)
        require(match,"not_found",404)
        return self.send(200,hub.control(match[1],match[2]=="pause"))

    def dispatch(self):
        try:
            user=self.authenticate()
            self.route(user,self.read_object() if self.command=="POST" else None)
        except Problem as exc:
            self.send(exc.status,error_body(exc.status,exc.code))
        except (ConnectionError,TimeoutError):
            pass
        except Exception:
            self.send(503,{"error":{"code":"service_error","type":"api_error",
                                    "message":"Check stored job state."}})

    do_POST=do_GET=dispatch
