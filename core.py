"""SQLite is the decision point. External I/O never holds a database lock."""
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import threading
import time
import uuid
from contextlib import contextmanager

from providers import Providers, _secret, _deadline, _read_json

PRODUCTS = {"duet":"duetomation", "muse":"musemation", "dots":"dotomation","gemini":"gemination"}
NAMES = {v:k for k,v in PRODUCTS.items()} | {k:k for k in PRODUCTS}
NAMES.update({alias: name for name in PRODUCTS for alias in (name+"2api", name.title()+"2api")})
SINGLES = ("duet", "muse")
ROLES = ("worker", "reviewer", "researcher")
HOLDS = {"uncertain","quota_exhausted","login_required"}
FINAL = HOLDS | {"completed","expired","cancelled","failed","blocked"}
ACTIVE = ("queued","sending","running")
ALLOWED_BILLING = ("duet_credits_only_verified", "claude_plan_opt_in")


class Problem(Exception):
    def __init__(self, status, code):
        self.status, self.code = status, code
        super().__init__(code)


def require(ok, code="invalid_request", status=400):
    if not ok:
        raise Problem(status, code)


def valid_text(value, maximum, code="invalid_text"):
    require(isinstance(value,str) and value.strip() and "\x00" not in value, code)
    try:
        require(len(value.encode()) <= maximum, code)
    except UnicodeError:
        raise Problem(400,code) from None
    return value


def digest(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(",",":")).encode()).hexdigest()


def normalize(request):
    require(isinstance(request,dict) and request.keys() <=
            {"model","role","prompt","ttl_seconds","workspace"})
    name = request.get("model")
    require(isinstance(name,str) and name in NAMES, "unknown_model")
    model = NAMES[name]
    prompt = valid_text(request.get("prompt"),32768)
    role = request.get("role","worker")
    ttl = request.get("ttl_seconds",3600)
    ws = request.get("workspace","none")
    require(type(ttl) is int and 10 <= ttl <= 86400, "invalid_ttl")
    require(role in ROLES and ws in ("none","read","write"))
    require(ws == "none" or model in SINGLES, "workspace_unsupported")
    require(ws != "write" or role == "worker", "write_scope_denied",403)
    return model, prompt, role, ttl, ws


def visible(row):
    fields = ("id","sender","model","role","workspace","state","created_at","deadline",
              "sent_at","ended_at","error","output")
    return {k:row[k] for k in fields if row[k] is not None}


def remote(cfg, path, payload=None, key=None, epoch=None, *, muse_transport=None):
    port = cfg["port"]
    token = _secret(cfg["key_file"])
    require(type(port) is int and 1 <= port <= 65535, "invalid_port")
    headers = {"Authorization":"Bearer "+token,"Content-Type":"application/json",
               "Host":f"127.0.0.1:{port}"}
    if epoch is not None:
        headers["X-Duet-Consent"] = epoch
    if muse_transport is not None:
        require(muse_transport in ("connector","gadget"),"invalid_muse_transport")
        headers["X-Muse-Transport"] = muse_transport
    if key:
        headers["Idempotency-Key"] = key
    conn = http.client.HTTPConnection("127.0.0.1",port,timeout=6)
    try:
        conn.connect()
        with _deadline(conn.sock,8):
            conn.request("GET" if payload is None else "POST", path,
                         None if payload is None else json.dumps(payload).encode(), headers)
            res = conn.getresponse()
            require(res.headers.get_content_type()=="application/json", "upstream_protocol",502)
            data = _read_json(res.read(1024*1024+1))
            require(token not in json.dumps(data), "upstream_secret",502)
            return res.status, data
    finally:
        conn.close()


def single_status(model, job, handle=None):
    uid = job["id"]
    require(str(uuid.UUID(uid))==uid and (handle is None or uid==handle)
            and job["model"]==PRODUCTS[model], "invalid_receipt",502)
    state = job["state"]
    if state in ("queued","offered","running"):
        return dict(state="running",handle=uid)
    require(state in FINAL,"invalid_state",502)
    if state == "completed":
        return dict(state=state,output=valid_text(job["output"],65536))
    return dict(state=state,error=state)


class Routes:
    def __init__(self, settings):
        self.settings = settings
        self.backends = Providers(settings)

    def binding(self, name):
        cfg = self.settings.get(name,{})
        evidence = [name,cfg]
        if name in SINGLES or name=="gemini":
            evidence.append(digest(_secret(cfg["key_file"])))
        return digest(evidence)

    def capabilities(self, name):
        require(name in SINGLES, "wrong_provider")
        cfg = self.settings[name]
        status, cap = remote(cfg,"/v1/capabilities")
        valid = ("connector","gadget") if name=="muse" else ("connector",)
        require(status==200 and cap.get("fallback") is False and
                any(cap.get("transport")=={PRODUCTS[name]:kind} for kind in valid),
                "wrong_provider",503)
        return cap

    def precheck(self, name, ws, *, record=None):
        cfg = self.settings.get(name,{})
        require(cfg and cfg.get("enabled",True) is True,"not_configured",503)
        try:
            identity = self.binding(name)
            if name not in SINGLES:
                return identity
            cap = self.capabilities(name)
            if record is not None:
                record.update(cap)
            if name == "duet":
                require(cap.get("duet_billing") in ALLOWED_BILLING,
                        "duet_credit_source_unverified",403)
                epoch=cap.get("duet_consent_epoch")
                require(isinstance(epoch,str) and re.fullmatch("[0-9a-f]{32}",epoch),
                        "duet_consent_unbound",403)
                identity += ":" + cap["duet_billing"] + ":" + epoch
            else:
                identity += ":" + cap["transport"]["musemation"]
            if ws != "none":
                require(cap.get("workspace") in (("write",) if ws=="write" else ("read","write")),
                        "workspace_disabled",403)
            return identity
        except Problem:
            raise
        except Exception:
            raise Problem(503,"preflight_unavailable") from None

    def submit(self, row):
        model = row["model"]
        if model not in SINGLES:
            return self.backends.submit(model,row["id"],row["prompt"],row["role"])
        body = {k:row[k] for k in ("role","prompt","workspace")}
        body["model"] = PRODUCTS[model]
        remaining = row["deadline"]-int(time.time())
        if remaining < 5:
            return dict(state="expired",error="deadline")
        body["ttl_seconds"] = remaining
        epoch=row["route"].rsplit(":",1)[-1] if model=="duet" else None
        transport=row["route"].rsplit(":",1)[-1] if model=="muse" else None
        code, job = remote(self.settings[model],"/v1/jobs",body,"bothub-"+row["id"],epoch,
                           muse_transport=transport)
        if code==409 and job.get("error",{}).get("code")=="muse_transport_changed":
            return dict(state="blocked",error="muse_transport_changed")
        if code not in (200,201):
            err = job.get("error",{}).get("code")
            if err == "duet_credit_source_unverified":
                return dict(state="blocked",error=err)
            if err in ("quota_exhausted","login_required","uncertain"):
                return dict(state=err,error=err)
            if code in (400,401,403,409,413,429):
                return dict(state="failed",error="upstream_rejected")
            raise ValueError("delivery")
        require(job.get("role")==row["role"] and job.get("workspace")==row["workspace"])
        return single_status(model,job)

    def poll(self, row, cancel=False):
        model, handle = row["model"], row["handle"]
        if model not in SINGLES:
            return self.backends.poll(model,row["id"],handle)
        require(str(uuid.UUID(handle))==handle)
        path = "/v1/jobs/"+handle
        code, job = remote(self.settings[model],path+("/cancel" if cancel else ""),{} if cancel else None)
        require(code==200)
        return single_status(model,job,handle)


class Hub:
    def __init__(self,path,routes,edges=(),cap=25,create=False):
        self.path = Path(path).absolute()
        self.routes, self.edges, self.cap = routes, set(edges), cap
        self.stop = threading.Event()
        self.wake={m:threading.Event() for m in PRODUCTS}
        self.cond = threading.Condition()
        if create:
            self.path.touch(mode=0o600,exist_ok=False)
        st = self.path.lstat()
        require(stat.S_ISREG(st.st_mode) and st.st_uid==os.getuid() and
                not st.st_mode & 0o077 and st.st_nlink==1,"unsafe_database")
        self.inode = (st.st_dev,st.st_ino)
        with self.tx(initial=create) as db:
            if create:
                db.execute("PRAGMA user_version=1")
                db.execute("""CREATE TABLE jobs(id TEXT PRIMARY KEY,sender TEXT, model TEXT, idem TEXT,
                    fingerprint TEXT,role TEXT, workspace TEXT,prompt TEXT,route TEXT,state TEXT,
                    created_at INTEGER, deadline INTEGER,sent_at INTEGER,ended_at INTEGER,
                    handle TEXT,output TEXT,error TEXT,UNIQUE(sender,idem))""")
                db.execute("CREATE INDEX ready ON jobs(model,state,created_at)")
                db.execute("CREATE INDEX limits ON jobs(model,sent_at)")
                db.execute("CREATE TABLE holds(model TEXT PRIMARY KEY,reason TEXT NOT NULL)")
            require(db.execute("PRAGMA quick_check").fetchone()[0]=="ok","database_corrupt")
            db.execute("SELECT sender,model,route,handle,state,deadline FROM jobs LIMIT 0")
            db.execute("SELECT reason FROM holds LIMIT 0")

    @contextmanager
    def tx(self,initial=False,write=True):
        st = self.path.lstat()
        require((st.st_dev,st.st_ino)==self.inode and stat.S_ISREG(st.st_mode)
                and st.st_uid==os.getuid() and not st.st_mode & 0o077 and st.st_nlink==1,
                "database_changed",503)
        db=sqlite3.connect(self.path.as_uri()+"?mode=rw",uri=True,isolation_level=None,timeout=4)
        db.row_factory = sqlite3.Row
        try:
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            if not initial:
                require(db.execute("PRAGMA user_version").fetchone()[0]==1,"database_version",503)
            yield db
            db.commit()
        finally:
            db.close()

    def notify(self):
        with self.cond:
            self.cond.notify_all()

    @staticmethod
    def _hold(db,model,why):
        db.execute("INSERT OR REPLACE INTO holds VALUES(?,?)",(model,why))

    def recover(self):
        # A crash between send and durable receipt cannot authorize a second POST.
        with self.tx() as db:
            for row in db.execute("SELECT DISTINCT model FROM jobs WHERE state='sending'").fetchall():
                self._hold(db,row[0],"uncertain")
            db.execute("""UPDATE jobs SET state='uncertain',error='restart_without_receipt',
                         ended_at=?,prompt=NULL WHERE state='sending'""",(int(time.time()),))

    def access(self,sender,model,workspace):
        require(sender=="owner" or (sender+">"+model in self.edges and sender!=model
                and workspace=="none"),"peer_denied",403)

    def submit(self,sender,key,data):
        require(isinstance(key,str) and re.fullmatch("[a-zA-Z0-9._:-]{1,96}",key),"invalid_idempotency_key")
        model,prompt,role,ttl,ws = norm = normalize(data)
        self.access(sender,model,ws)
        fingerprint,idem = digest(norm),digest(key)
        def previous(db):
            row=db.execute("SELECT * FROM jobs WHERE sender=? AND idem=?",(sender,idem)).fetchone()
            if row:
                require(row["fingerprint"]==fingerprint,"idempotency_conflict",409)
                return visible(row)
        with self.tx(write=False) as db:
            old=previous(db)
            if old:
                return old,False
        binding=self.routes.precheck(model,ws)
        with self.tx() as db:
            old=previous(db)
            if old:
                return old,False
            require(not db.execute("SELECT 1 FROM holds WHERE model=?",(model,)).fetchone(),
                    "route_paused",409)
            n=db.execute("SELECT count(*) FROM jobs WHERE model=? AND state='queued'",(model,)).fetchone()[0]
            require(n<100,"queue_full",429)
            uid,now=str(uuid.uuid4()),int(time.time())
            db.execute("""INSERT INTO jobs(id,sender,model,idem,fingerprint,role,workspace,prompt,
                     route,state,created_at,deadline) VALUES(?,?,?,?,?,?,?,?,?,'queued',?,?)""",
                     (uid,sender,model,idem,fingerprint,role,ws,prompt,binding,now,now+ttl))
            out=visible(self._get(db,sender,uid))
        self.wake[model].set()
        self.notify()
        return out,True

    @staticmethod
    def _get(db,sender,uid):
        require(isinstance(uid,str) and re.fullmatch("[a-f0-9-]{36}",uid),"invalid_id")
        row=db.execute("SELECT * FROM jobs WHERE id=?",(uid,)).fetchone()
        require(row and (sender=="owner" or row["sender"]==sender),"not_found",404)
        return row

    def get(self,sender,uid,wait=0):
        until=time.monotonic()+wait
        with self.cond:
            while True:
                with self.tx(write=False) as db:
                    out=visible(self._get(db,sender,uid))
                left=until-time.monotonic()
                if out["state"] in FINAL or left<=0:
                    return out
                self.cond.wait(left)

    def cancel(self,sender,uid):
        with self.tx() as db:
            row=self._get(db,sender,uid)
            if row["state"] in FINAL:
                return visible(row)
            if row["state"]!="queued":
                self._hold(db,row["model"],"uncertain")
            db.execute("UPDATE jobs SET state='cancelled',ended_at=?,prompt=NULL WHERE id=?",
                       (int(time.time()),uid))
        self.wake[row["model"]].set()
        self.notify()
        if row["state"]=="running":
            self._cancel_external(row)
        return self.get(sender,uid)

    def _cancel_external(self,row):
        try:
            if row["model"] in SINGLES and row["handle"] and self.routes.binding(row["model"])==row["route"].split(":")[0]:
                self.routes.poll(row,cancel=True)
        except Exception:
            pass  # local tombstone + route hold remain authoritative

    def control(self,model,pause):
        require(model in PRODUCTS)
        with self.tx() as db:
            if pause:
                self._hold(db,model,"manual")
            else:
                db.execute("DELETE FROM holds WHERE model=?",(model,))
        self.wake[model].set()
        self.notify()
        return self.status("owner")[model]

    def status(self,sender):
        with self.tx(write=False) as db:
            held=dict(db.execute("SELECT model,reason FROM holds"))
            return {m:{"configured":bool(self.routes.settings.get(m,{}).get("enabled",False)),
                       "paused":held.get(m),"remote_remaining":None,
                       "dispatch_cap_5h":self.cap,
                       "dispatches_5h":self._count(db,m,int(time.time()))}
                    for m in PRODUCTS if sender=="owner" or sender+">"+m in self.edges}

    @staticmethod
    def _count(db,model,now):
        return db.execute("SELECT count(*) FROM jobs WHERE model=? AND sent_at>?",(model,now-18000)).fetchone()[0]

    def claim(self,model):
        now=int(time.time())
        with self.tx() as db:
            db.execute("""UPDATE jobs SET state='expired',ended_at=?,prompt=NULL
                       WHERE model=? AND state='queued' AND deadline<=?""",(now,model,now))
            busy=db.execute("SELECT * FROM jobs WHERE model=? AND state IN ('sending','running')",
                            (model,)).fetchone()
            if busy:
                return dict(busy) if busy["state"]=="running" else None
            if db.execute("SELECT 1 FROM holds WHERE model=?",(model,)).fetchone():
                return None
            row=db.execute("""SELECT * FROM jobs WHERE model=? AND state='queued'
                            ORDER BY created_at,rowid LIMIT 1""",(model,)).fetchone()
            if row is None or self._count(db,model,now)>=self.cap:
                return None
            db.execute("UPDATE jobs SET state='sending',sent_at=?,prompt=NULL WHERE id=?",(now,row["id"]))
            return dict(row)

    def step(self,model):
        row=self.claim(model)
        if not row:
            return False
        send=row["state"]=="queued"
        expected="sending" if send else "running"
        try:
            self.access(row["sender"],model,row["workspace"])
            binding=self.routes.precheck(model,row["workspace"]) if send else self.routes.binding(model)
            require(binding==(row["route"] if send else row["route"].split(":")[0]),"route_changed")
        except Exception as exc:
            result={"state":"blocked" if send else "uncertain",
                    "error":exc.code if isinstance(exc,Problem) else "route_unavailable"}
        else:
            try:
                if self.get("owner",row["id"])["state"]!=expected:
                    return False
                if row["deadline"]<=int(time.time()):
                    result={"state":"expired" if send else "uncertain","error":"deadline"}
                    if not send:
                        self._cancel_external(row)
                else:
                    result=self.routes.submit(row) if send else self.routes.poll(row)
                require(result["state"] in FINAL|{"running"})
                if result["state"]=="running":
                    valid_text(result["handle"],512)
                if result["state"]=="completed":
                    valid_text(result["output"],65536)
            except Exception:
                result={"state":"uncertain","error":"delivery_unconfirmed"}
        state=result["state"]
        late=None
        with self.tx() as db:
            now=int(time.time())
            if row["deadline"]<=now and state in ("completed","running"):
                if state=="running":
                    late={**row,"handle":result["handle"]}
                result={"state":"uncertain","error":"late_receipt"}
                state="uncertain"
            changed=db.execute("""UPDATE jobs SET state=?,handle=?,output=?,error=?,ended_at=?
                        WHERE id=? AND state=?""",(state,result.get("handle"),result.get("output"),
                        result.get("error"),now if state in FINAL else None,row["id"],expected)).rowcount
            if changed and state in HOLDS:
                self._hold(db,model,state)
        if late is not None and (changed or send):
            self._cancel_external(late)
        if not changed and send and state=="running":
            self._cancel_external({**row,"handle":result["handle"]})
        if changed and (send or state in FINAL):
            self.notify()
        return state in FINAL

    def next_delay(self,model):
        # Idle routes sleep until explicitly signalled. Only outstanding remote
        # work needs a short periodic read. A cap or pause still observes TTL.
        with self.tx(write=False) as db:
            if db.execute("SELECT 1 FROM jobs WHERE model=? AND state='running'",(model,)).fetchone():
                return 1.25
            first=db.execute("SELECT min(deadline) FROM jobs WHERE model=? AND state='queued'",
                             (model,)).fetchone()[0]
            if first is None:
                return None
            now=int(time.time())
            if db.execute("SELECT 1 FROM holds WHERE model=?",(model,)).fetchone():
                return max(.05,first-now)
            last=db.execute("SELECT sent_at FROM jobs WHERE model=? AND sent_at>? "
                            "ORDER BY sent_at DESC LIMIT 1 OFFSET ?",(model,now-18000,self.cap-1)).fetchone()
            return max(.05,min(first,last[0]+18000)-now) if last else .05

    def run(self,model):
        signal=self.wake[model]
        while not self.stop.is_set():
            signal.clear()
            if not self.step(model) and not self.stop.is_set():
                signal.wait(self.next_delay(model))
