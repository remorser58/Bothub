"""Bot Hub. Named routes stay pinned. Explicit auto jobs may switch on a confirmed refusal."""
import os
import sys

def _exec_client(args: list[str]) -> None:
    """Keep existing launcher paths without importing the server for short commands."""
    if not args or os.getenv("BOTHUB_NATIVE_CLI") == "0" or os.getenv("BOTHUB_NATIVE") == "0":
        return
    pos = 2 if args[0] == "--as-peer" else int(args[0].startswith("--as-peer="))
    if pos >= len(args) or args[pos] not in {
        "ask", "submit", "status", "jobs", "get", "cancel", "runs", "usage", "mcp", "inbox",
    }:
        return
    root = os.path.dirname(os.path.realpath(__file__))
    cli = os.path.join(root, "target", "release", "bothub")
    if os.path.isfile(cli) and os.access(cli, os.X_OK):
        env = dict(os.environ, BOTHUB_ROOT=root, BOTHUB_PYTHON=sys.executable)
        os.execve(cli, [cli, *args], env)


if __name__ == "__main__":
    _exec_client(sys.argv[1:])

import argparse
from contextlib import ExitStack, contextmanager
import fcntl
import http.client
import sqlite3
import json
from pathlib import Path
import re
import secrets
import signal
import stat
import threading
import time
import urllib.parse

from core import DEVICE_MODELS, GRANTS, HINTS, PRODUCTS, SINGLES, NAMES, ROLES, FINAL, UUID, Hub, Routes, Problem, error_body, require, valid_peer
from providers import account_configs, fixed_account, valid_account, _read_json, _secret
from protocol import rpc, check, peer_spec
from web import Endpoint, LIMIT
from sources import SourceError
from bothub_native import native


OPTIONAL_ROUTES = (*DEVICE_MODELS, "gemini-agent", "modu")
DEFAULTS = {
    "duet":{"enabled":True,"port":8087,"key_file":"~/.duetomation/owner.key"},
    "muse":{"enabled":True,"port":8089,"key_file":"~/.musemation/owner.key"},
    "pickle":{"enabled":False,"port":8085,"key_file":"~/.picklimation/owner.key"},
    "keyring":{"enabled":False,"port":8093,"key_file":"~/.keyrimation/owner.key"},
    "bird":{"enabled":False,"port":8095,"key_file":"~/.birdomation/owner.key"},
    "dots":{"enabled":False,"socket":"~/.subdots/c.sock","agent":"bothub-worker",
            "dot":"REV","project":"bothub"},
    "gemini":{"enabled":False,"port":8083,"model":"gemini-web",
              "key_file":"~/.bothub/gemini.key","timeout":120},
    "gemini-agent":{"enabled":False,"port":8084,"model":"gemini-agents",
                    "key_file":"~/.bothub/gemini-agent.key","timeout":600},
    "modu":{"enabled":False,"port":8790,"model":"modu/auto",
            "key_file":"~/.config/modutomation/owner.key","timeout":120},
    "edges":[], "dispatch_cap_5h":25, "chat_wait":30
}


def home_dir():
    return Path(os.environ.get("BOTHUB_HOME") or "~/.bothub").expanduser().absolute()


def ports():
    try:
        values=[int(os.getenv(k,n)) for k,n in (("BOTHUB_PORT","8091"),("BOTHUB_PEER_PORT","8092"))]
    except ValueError:
        raise Problem(400,"invalid_ports") from None
    require(all(1<=p<=65535 for p in values) and len(set(values))==2,"invalid_ports")
    return values


def validate(path, directory=False):
    st=path.lstat()
    ok=stat.S_ISDIR(st.st_mode) if directory else stat.S_ISREG(st.st_mode) and st.st_nlink==1
    require(ok and st.st_uid==os.getuid() and not st.st_mode & 0o077, "unsafe_file_permissions")


@contextmanager
def exclusive(home,code="already_running",*,filename="hub.lock"):
    validate(home,True)
    with os.fdopen(os.open(home/filename,os.O_WRONLY|os.O_CREAT|os.O_NOFOLLOW,0o600),"w") as lock:
        try:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            raise Problem(409,code) from None
        yield


def listener(port,*args,**options):
    try:
        return Endpoint(port,*args,**options)
    except OSError:
        raise Problem(409,"port_unavailable") from None


def piped(limit):
    """Text from standard input, one byte past the limit so that too much is refused, not cut."""
    try:
        return sys.stdin.buffer.read(limit+1).decode()
    except UnicodeError:
        raise Problem(400,"invalid_text") from None


def validate_settings(data: dict) -> None:
    require((DEFAULTS.keys() - set(OPTIONAL_ROUTES)) <= data.keys() <= DEFAULTS.keys() | {"peers", "routing", "max_hops"},
            "config_fields")
    peers=data.get("peers",[])
    require(isinstance(peers,list) and len(peers)<=32 and all(valid_peer(n, existing=True) for n in peers)
            and len(set(peers))==len(peers),"invalid_peer")
    for target in PRODUCTS:
        if target in OPTIONAL_ROUTES and target not in data:
            continue
        obj=data[target]
        require(type(obj) is dict and type(obj.get("enabled")) is bool,"invalid_route")
        extra = {"agents"} if target=="dots" else {"accounts"}
        if target in ("gemini", "modu"):
            extra.add("account")
        require(obj.keys()<=DEFAULTS[target].keys() | extra, "invalid_options")
        try:
            pool = account_configs(target, obj)
        except (ValueError, TypeError, RuntimeError):
            raise Problem(400,"invalid_account_pool") from None
        if obj["enabled"]:
            require(target not in peers, "peer_identity_used", 409)
            required = {"enabled"} if target=="dots" and pool else DEFAULTS[target].keys()
            require(required<=obj.keys(),"incomplete_config")
    edges=data["edges"]
    allowed={x+">"+y for x in (*PRODUCTS,*peers) for y in (*PRODUCTS,*peers) if x!=y}
    require(type(edges) is list and all(type(e) is str and e in allowed for e in edges),
            "invalid_peer_route")
    if "routing" in data:
        routing=data["routing"]
        require(type(routing) is dict and routing.keys()<=set(ROLES),"invalid_routing")
        route_targets=set(PRODUCTS)|set(peers)
        for targets in routing.values():
            require(isinstance(targets,list) and 1<=len(targets)<=16 and len(set(targets))==len(targets)
                    and all(type(t) is str and t in route_targets for t in targets),"invalid_routing")
    if "max_hops" in data:
        require(type(data["max_hops"]) is int and 1<=data["max_hops"]<=64,"invalid_max_hops")
    cap,wait=data["dispatch_cap_5h"],data["chat_wait"]
    require(type(cap) is int and 1<=cap<=10000 and type(wait) is int and 0<=wait<=600,
            "invalid_limits")


def credential_path(home: Path, name: str) -> Path:
    if name=="modu" and os.path.lexists(home/"peer-modu.key"):
        return home/"peer-modu.key"
    if name=="owner" or name in PRODUCTS:
        return home/(name+".key")
    require(valid_peer(name, existing=True),"invalid_peer")
    return home/("peer-"+name+".key")


def load(home, *, connecting=()):
    validate(home, True)
    path=home/"config.json"
    validate(path)
    data=_read_json(path.read_bytes())
    validate_settings(data)
    for optional_route in OPTIONAL_ROUTES:
        if optional_route not in data:
            data[optional_route]=dict(DEFAULTS[optional_route])
    tokens={}
    for name in dict.fromkeys(("owner",*PRODUCTS,*data.get("peers",[]))):
        if name == "modu" and name not in data.get("peers",[]) and os.path.lexists(home/"peer-modu.key"):
            require(not data[name]["enabled"], "peer_identity_used", 409)
            continue
        p=credential_path(home,name)
        if name in OPTIONAL_ROUTES and name not in data.get("peers",[]) and not data[name]["enabled"] and not p.exists():
            continue
        validate(p)
        k=_secret(p)
        require(re.fullmatch(r"[a-zA-Z0-9_-]{43}",k) and k not in tokens.values(),"invalid_key")
        tokens[name]=k
    # connect is owner-only. Explicitly selected optional routes need no new peer key or config edit.
    for name in DEVICE_MODELS:
        if name in connecting and not data[name]["enabled"]:
            data[name] = {**DEFAULTS[name], **data[name], "enabled": True}
    backends=Routes(data)
    return Hub(home/"ledger.sqlite3",backends,data["edges"],data["dispatch_cap_5h"]),tokens,data["chat_wait"]


def init(home):
    home.mkdir(mode=0o700,parents=True,exist_ok=True)
    with exclusive(home):
        db=home/"ledger.sqlite3"
        if not db.exists():
            require(not any((home/name).exists() for name in
                    ["config.json",*(n+".key" for n in ("owner",*PRODUCTS))]),"missing_ledger")
            Hub(db,Routes(DEFAULTS),create=True)
            with (home/"config.json").open("x") as f:
                json.dump(DEFAULTS,f,indent=2)
                f.write("\n")
            for name in ("owner",*PRODUCTS):
                with (home/(name+".key")).open("x") as fp:
                    fp.write(secrets.token_urlsafe(32)+"\n")
        else:
            hub, tokens, _ = load(home)
            import peer_setup
            used = set(tokens.values())
            for name in OPTIONAL_ROUTES:
                kp = home / (name + ".key")
                if name in hub.peers or os.path.lexists(kp) or os.path.lexists(home / f"peer-{name}.key"):
                    continue
                try:
                    peer_setup.require_unused(hub, [name])
                except Problem:
                    if hub.routes.settings[name].get("enabled"):
                        raise
                    continue
                token = secrets.token_urlsafe(32)
                while token in used:
                    token = secrets.token_urlsafe(32)
                used.add(token)
                fd = os.open(kp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
                with os.fdopen(fd, "w", encoding="utf-8") as fp:
                    fp.write(token + "\n")
        load(home)
        return {"ready":True,"home":str(home)}


def explained(check):
    """A check that names an error also names its next step."""
    hint=HINTS.get(check.get("error"))
    return {**check,"message":hint} if hint else check


def doctor(home,targets=None):
    from onboarding import account_evidence, inspect_route
    hub,_,_=load(home, connecting=targets or ())
    status=hub.status("owner")
    checks={}
    for name,cfg in hub.routes.settings.items():
        if name not in PRODUCTS or (targets is not None and name not in targets):
            continue
        if name in hub.peers:
            checks[name]={"state":"external_peer"}
            continue
        if not cfg["enabled"]:
            checks[name]={"state":"disabled"}
            continue
        members=status[name].get("accounts", [])
        if name in SINGLES:
            check=inspect_route(hub.routes,name)
        elif name=="modu" and not hub.routes.accounts(name) and not fixed_account(name,cfg):
            check={"state":"blocked", "error":"modu_pool_requires_account"}
        elif not hub.routes.accounts(name):
            check=hub.routes.backends.probe(name)  # no pool: one destination, with or without a fixed account
        elif name in ("gemini", "modu"):
            check=hub.routes.backends.probe(name,account=members[0]["account"])
        else:
            check={}
        if name in ("gemini", "gemini-agent", "modu") and check.get("error")=="provider_preflight":
            import stack_setup
            check = stack_setup.diagnosis(home, name, check, cfg)
        if members:
            observed=account_evidence(hub.routes,name,[m["account"] for m in members])
            check["accounts"]=[{**m,"provider":explained(observed[m["account"]])} for m in members]
            if name=="dots" or (name=="modu" and check.get("state")=="ready"):
                ready=sum(not m["paused"] and observed[m["account"]]["state"]=="ready" for m in members)
                check["state"]="ready" if ready==len(members) else "degraded" if ready else "blocked"
        # Provider connectivity can recover while dispatch is still held in this hub.
        blocked=None
        if status[name]["paused"]:
            check["hub_paused"]=status[name]["paused"]
            blocked="route_paused"
        elif not members and status[name].get("unnamed_holds"):
            check["unnamed_holds"]=status[name]["unnamed_holds"]
            blocked="account_hold_unnamed"
        elif members and any(m["paused"] for m in members):
            available=check.get("provider_accounts", {})
            if not any(not m["paused"] and available.get(m["account"], {}).get("state") != "blocked"
                       for m in members):
                blocked="accounts_paused"
        if blocked:
            check["state"]="blocked"
            check.setdefault("error",blocked)
        checks[name]=check
    return {name:explained(check) for name,check in checks.items()}


def start(home,host,*,providers=None,keyless=False):
    owner_port,peer_port=ports()
    if host:
        peer_spec(host)
    with exclusive(home),ExitStack() as stack:
        hub,auth,chat_wait=load(home, connecting=providers or ())
        owner=stack.enter_context(listener(owner_port,hub,{"owner":auth["owner"]},True,
                                           chat_wait=chat_wait,keyless=keyless))
        if providers is not None:
            # First-run mode is deliberately scoped. Never resume an older job,
            # start another provider or expose a previously configured peer port.
            with hub.tx(write=False) as db:
                require(not db.execute("SELECT 1 FROM jobs WHERE state IN "
                                       "('queued','running','sending') LIMIT 1").fetchone(),
                        "unfinished_jobs_use_serve",409)
            for name in PRODUCTS:
                if name not in providers:
                    hub.routes.settings[name]={"enabled":False}
            hub.edges.clear()
            hub.peers = frozenset()
        services=[owner]
        if providers is None and (hub.edges or hub.peers):
            # Every agent key reaches its own results and threads. Delegation still needs an edge.
            peers={name:token for name,token in auth.items() if name!="owner"}
            services.append(stack.enter_context(listener(peer_port,hub,peers,False,host)))
        hub.recover()
        # Disabled routes cannot admit new work. Keep their workers only if
        # they still owe an outcome for a job accepted before a restart.
        with hub.tx(write=False) as db:
            pending = {r[0] for r in db.execute(
                "SELECT DISTINCT model FROM jobs WHERE state IN ('queued','running')")}
        workers=[threading.Thread(target=hub.run,args=(m,account),
                                  name=f"{m}-{account}" if account is not None else m,daemon=True)
                 for m in PRODUCTS if m not in hub.peers
                 and (m in pending or hub.routes.settings[m].get("enabled", True))
                 for account in (hub.routes.accounts(m) or (None,))]
        for srv in services:
            reader=threading.Thread(target=srv.serve_forever,daemon=True)
            reader.start()
            stack.callback(srv.shutdown)
        for t in workers:
            t.start()
        print(json.dumps({"listening":[s.server_address for s in services]}),flush=True)
        try:
            while all(t.is_alive() for t in workers):
                if providers is not None:
                    for name,proc in providers.items():
                        require(proc.poll() is None,name+"_server_stopped",503)
                time.sleep(.5)
            raise Problem(503,"dispatcher_stopped")
        finally:
            hub.stop.set()
            for event in hub.wake.values():
                event.set()
            hub.notify()
            owner.drain(1)
            for t in workers:
                t.join(.25)
            hub.conversations.drain(timeout=2.0)


def send(home,user,path,body=None,key=None,wait=0):
    port=ports()[0 if user=="owner" else 1]
    token=_secret(credential_path(home,user))
    require(re.fullmatch("[a-zA-Z0-9_-]{43}",token),"unsafe_token")
    headers={"Authorization":"Bearer "+token, "Content-Type":"application/json","Host":f"127.0.0.1:{port}"}
    if key is not None:
        require(isinstance(key,str) and re.fullmatch("[a-zA-Z0-9._:-]{1,96}",key),"invalid_idempotency_key")
        headers["Idempotency-Key"]=key
    try:
        payload = None if body is None else json.dumps(body,ensure_ascii=False,allow_nan=False).encode()
        # Python signal handlers must be able to interrupt a foreground long poll.
        if native is not None and not (wait and threading.current_thread() is threading.main_thread()):
            status, raw = native.exchange(port, path, headers, wait+12, payload)
        else:
            conn=http.client.HTTPConnection("127.0.0.1",port,timeout=wait+12)
            try:
                conn.request("GET" if body is None else "POST",path,body=payload,headers=headers)
                response=conn.getresponse()
                status, raw = response.status, response.read(LIMIT+1)
            finally:
                conn.close()
        require(len(raw)<=LIMIT and token.encode() not in raw,"bad_response",502)
        result=_read_json(raw)
        if status not in (200,201):
            code=result.get("error",{}).get("code")
            raise Problem(status,code if isinstance(code,str) and
                          re.fullmatch("[a-z0-9_]{1,80}",code) else "upstream_error")
        return result
    except (OSError,ValueError,http.client.HTTPException,RecursionError,TypeError,AttributeError):
        raise Problem(503,"connection_or_reply_unconfirmed") from None


def call(home,user,name,args):
    if name=="hub_events" and user=="owner":
        thread_q=f"&thread={urllib.parse.quote(str(args['thread']))}" if args.get("thread") else ""
        wait_v=int(args.get("wait",0))
        return send(home,user,f"/v1/events?after_post={int(args.get('after_post',0))}&after_job={int(args.get('after_job',0))}&wait={wait_v}{thread_q}",wait=wait_v)
    check(name,args)
    wait=args.get("wait",0)
    if user!="owner":
        return send(home,user,"/peer/"+name,args,wait=wait)
    if name=="hub_memory_retain":
        return send(home,user,"/v1/memories",args)
    if name=="hub_memory_recall":
        bot_q=urllib.parse.quote(str(args.get("bot","owner")))
        q_val=urllib.parse.quote(str(args["query"]))
        lim_v=int(args.get("limit",8))
        sh_v=int(bool(args.get("include_shared",True)))
        return send(home,user,f"/v1/memories?bot={bot_q}&q={q_val}&limit={lim_v}&shared={sh_v}")
    if name=="hub_memory_edit":
        return send(home,user,"/v1/memories/edit",args)
    if name=="hub_delegate":
        task=args.copy()
        key=task.pop("key")
        return send(home,user,"/v1/jobs",task,key)
    if name=="hub_status":
        return send(home,user,"/v1/quota")
    if name=="hub_jobs":
        return send(home,user,f"/v1/jobs?active={int(args.get('active',False))}&after={args.get('after',0)}")
    if name=="hub_usage":
        return send(home,user,f"/v1/usage?days={args.get('days',7)}")
    if name=="hub_thread_open":
        return send(home,user,"/v1/threads",args)
    if name in ("hub_thread_post","hub_thread_delete","hub_thread_brief"):
        body=args.copy()
        action="posts" if name=="hub_thread_post" else name.removeprefix("hub_thread_")
        return send(home,user,f"/v1/threads/{body.pop('thread')}/{action}",body)
    if name=="hub_thread_read":
        if not args.get("inbox") and "thread" not in args:
            return send(home,user,f"/v1/threads?after={args.get('after',0)}")
        path="inbox" if args.get("inbox") else "threads/"+args["thread"]
        return send(home,user,f"/v1/{path}?after={args.get('after',0)}&wait={wait}",wait=wait)
    path="/v1/jobs/"+args["id"]
    if name=="hub_cancel":
        return send(home,user,path+"/cancel",{})
    if name=="hub_runs":
        return send(home,user,f"{path}/runs?after={args.get('after',0)}")
    return send(home,user,path+"?wait="+str(wait),wait=wait)


def stdio(home,user,room=None):
    if room is not None:
        check("hub_thread_read", {"thread":room})
    while raw:=sys.stdin.buffer.readline(LIMIT+1):
        try:
            if len(raw)>LIMIT:
                while raw and not raw.endswith(b"\n"):
                    raw=sys.stdin.buffer.readline(LIMIT+1)
                raise ValueError
            request=_read_json(raw)
            answer=rpc(request,lambda name,args:call(home,user,name,args),peer=user!="owner",room=room)
        except (ValueError,RecursionError,UnicodeError):
            answer={"jsonrpc":"2.0","id":None,"error":{"code":-32700,"message":"Parse error"}}
        except (OSError,TypeError):
            answer={"jsonrpc":"2.0","id":None,"error":{"code":-32603,"message":"Local configuration"}}
        if answer is not None:
            print(json.dumps(answer,ensure_ascii=True,separators=(",",":")),flush=True)


def omp_config(home,user,room=None):
    import mnemopi_store
    a,b=ports()
    peer=[] if user=="owner" else ["--as-peer",user]
    return {
        "mcpServers":{"bothub":{"command":sys.executable,
                 "args":["-B",str(Path(__file__).resolve()),*peer,"mcp",*(["--room",room] if room else [])],
                 "env":{"BOTHUB_HOME":str(home),"BOTHUB_PORT":str(a),"BOTHUB_PEER_PORT":str(b)}}},
        "ompMemory": mnemopi_store.omp_memory_snippet(home, user),
    }


def main():
    os.umask(0o077)
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--as-peer",help="Use one built-in bot or a registered peer's own credential.")
    cmds=ap.add_subparsers(dest="cmd",required=True)
    init_cmd=cmds.add_parser("init",help="Initialize Bot Hub (add --all to configure providers, Mnemopi, and automation defaults).")
    init_cmd.add_argument("--all",action="store_true")
    setup = cmds.add_parser("setup", help="Install or update all eight products and prepare their local settings.")
    cmds.add_parser("update", help="Install the latest stable Bot Hub and its matching products side by side.")
    setup.add_argument("--start", action="store_true", help="Run the prepared services in the foreground.")
    setup.add_argument("--repair", action="store_true", help="Rebuild a clean installation, preserving user state.")
    setup.add_argument("--fetch", action="store_true", help="Download the matching release even if bundled.")
    setup.add_argument("--aside-profile", help="Aside profile ID for Gemination (with --google-account).")
    setup.add_argument("--google-account", help="Google account email for the chosen Aside profile.")
    for c in ("status","omp"):
        cmds.add_parser(c)
    doctor_cmd = cmds.add_parser("doctor", help="설정 및 공급자 연결 상태 확인")
    doctor_cmd.add_argument("--only", choices=PRODUCTS, help="지정한 제품만 진단")
    up_cmd=cmds.add_parser("up",help="Unified product supervisor: Hub HTTP/Portal/MCP + managed siblings + bridges + subdots.")
    up_cmd.add_argument("--public-host",type=str.lower)
    up_cmd.add_argument("--no-keyless-chat",dest="keyless_chat",action="store_false")
    up_cmd.add_argument("--no-siblings",dest="start_siblings",action="store_false")
    up_cmd.add_argument("--no-bridges",dest="start_bridges",action="store_false")
    up_cmd.add_argument("--no-subdots",dest="start_subdots",action="store_false")
    up_cmd.add_argument("--check",action="store_true")
    svc_cmd=cmds.add_parser("render-service",help="Render launchd plist or systemd unit for `bothub.py up`.")
    svc_cmd.add_argument("--target",choices=("launchd","systemd"),required=True)
    svc_cmd.add_argument("--out")
    cmds.add_parser("mcp").add_argument("--room", help="Default thread for posting notes.")
    # Avoid importing both chat stacks, setup and peer tools in every daemon.
    daemon = sys.argv[1] if len(sys.argv)>1 and sys.argv[1] in {"up", "serve", "discord", "slack"} else None
    if daemon is None:
        import onboarding
        onboarding.arguments(cmds)
        import management
        management.arguments(cmds)
    if daemon in (None, "discord"):
        import discord_bridge
        discord_bridge.register(cmds)
    if daemon in (None, "slack"):
        import slack_bridge
        slack_bridge.register(cmds)
    if daemon is None:
        import peer_wake
        peer_wake.register(cmds)
    usage=cmds.add_parser("duet-usage",help="Duet의 두 사용량 한도를 로컬에서 확인합니다.")
    usage.add_argument("--record",action="store_true",help="Claude 사용량 화면에서 복사한 두 항목을 표준 입력으로 받습니다.")
    cmds.add_parser("peer-spec").add_argument("host",type=str.lower)
    serve=cmds.add_parser("serve")
    serve.add_argument("--public-host",type=str.lower)
    serve.add_argument("--keyless-chat",action="store_true",
                       help="Accept chat completions without Idempotency-Key from stock OpenAI clients. "
                            "Identical requests then join one job or replay its recent answer.")
    for c in ("pause","resume"):
        control=cmds.add_parser(c)
        control.add_argument("model",type=str.lower)
        control.add_argument("--account",help="Apply to one configured pool member.")
    for c in ("submit","ask"):
        sub=cmds.add_parser(c)
        sub.add_argument("model",type=str.lower)
        sub.add_argument("prompt",help="Use - for stdin")
        sub.add_argument("--key",required=True)
        sub.add_argument("--account",default=argparse.SUPPRESS,help="Owner only. Pin a registered pool member.")
        sub.add_argument("--role",choices=ROLES,default="worker")
        sub.add_argument("--ttl-seconds",type=int,default=3600)
        sub.add_argument("--workspace",choices=GRANTS,default="none")
        sub.add_argument("--thread",help="Shared thread id. The request and its outcome are posted there.")
        sub.add_argument("--no-share",dest="share",action="store_false",
                         help="Do not give the target the earlier thread messages.")
        if c=="ask":
            sub.add_argument("--wait",type=int,default=90)
    listing=cmds.add_parser("jobs",help="List what was asked, newest first, without prompts or answers.")
    listing.add_argument("--active",action="store_true",help="Only queued and running jobs.")
    listing.add_argument("--after",type=int,default=0,help="next_after of the page before.")
    get=cmds.add_parser("get")
    get.add_argument("id")
    get.add_argument("--wait",type=int,default=0)
    cmds.add_parser("cancel").add_argument("id")
    listing_runs=cmds.add_parser("runs",help="List the commands a job with workspace exec ran, and how each "
                                             "ended, 50 at a time.")
    listing_runs.add_argument("id")
    listing_runs.add_argument("--after",type=int,default=0,help="next_after of the page before.")
    counting=cmds.add_parser("usage",help="Count what was asked per day and route. No prompts or answers.")
    counting.add_argument("--days",type=int,default=7)
    showing=cmds.add_parser("page",help="Write a read-only HTML page of routes, unfinished jobs, usage and "
                                        "what needs attention. No prompts, answers or keys.")
    showing.add_argument("--days",type=int,default=7)
    showing.add_argument("--out",help="File to write. Without it the page goes to standard output.")
    thread=cmds.add_parser("thread",help="Shared conversation between the lead and its agents.")
    acts=thread.add_subparsers(dest="action",required=True)
    opened=acts.add_parser("open",help="Owner only. Open a thread for the named agents.")
    opened.add_argument("title")
    opened.add_argument("--members",required=True,help="Comma separated, e.g. dots,muse")
    opened.add_argument("--max-hops",type=int,default=argparse.SUPPRESS,
                        help="Maximum contiguous bot-to-bot hops (1-64) before requiring owner.")
    limited=acts.add_parser("limit",help="Owner only. Set or clear max_hops on a thread.")
    limited.add_argument("thread")
    limited.add_argument("max_hops",type=int,nargs="?")
    limited.add_argument("--clear",action="store_true")
    posted=acts.add_parser("post",help="Post a note. Use - for stdin.")
    posted.add_argument("thread")
    posted.add_argument("text")
    posted.add_argument("--to",default=argparse.SUPPRESS,help="Notify one member. Everyone in the thread can read the note.")
    posted.add_argument("--reply-to",type=int,default=argparse.SUPPRESS,help="Reply to a sequence from your inbox.")
    posted.add_argument("--key",default=argparse.SUPPRESS,help="Stable message key. Required with --to or --reply-to.")
    inbox=cmds.add_parser("inbox",help="Read notes addressed to this identity across threads.")
    inbox.add_argument("--after",type=int,default=0)
    inbox.add_argument("--follow",action="store_true",help="Stream addressed notes as JSON lines until stopped.")
    inbox.add_argument("--wait",type=int,default=0,help="Wait up to 25 seconds for a new message.")
    acts.add_parser("delete",help="Owner only. Delete an idle thread and its posts.").add_argument("thread")
    pinned=acts.add_parser("brief",help="Owner only. Set or clear the standing summary of a thread.")
    pinned.add_argument("thread")
    pinned.add_argument("text",nargs="?",help="Summary text, or - for stdin. Leave out with --clear.")
    pinned.add_argument("--clear",action="store_true")
    reading=cmds_reading=acts.add_parser("read",help="List threads, or read posts of one thread.")
    reading.add_argument("thread",nargs="?")
    reading.add_argument("--after",type=int,default=0)
    reading.add_argument("--wait",type=int,default=0)
    watch=cmds.add_parser("watch",help="Owner only. Stream or fetch live thread posts and job events.")
    watch.add_argument("--thread",help="Filter events to one thread UUID.")
    watch.add_argument("--after-post",type=int,default=0)
    watch.add_argument("--after-job",type=int,default=0)
    watch.add_argument("--wait",type=int,default=25)
    watch.add_argument("--once",action="store_true")
    work=cmds.add_parser("work",help="Registered peer worker actions for delegated jobs.")
    w_acts=work.add_subparsers(dest="action",required=True)
    w_res=w_acts.add_parser("reserve")
    w_res.add_argument("--wait",type=int,default=0)
    w_rec=w_acts.add_parser("receive")
    w_rec.add_argument("id")
    w_rec.add_argument("ticket")
    w_rep=w_acts.add_parser("report")
    w_rep.add_argument("id")
    w_rep.add_argument("ticket")
    w_rep.add_argument("outcome",choices=("completed","failed","uncertain","quota_exhausted","login_required"))
    w_rep.add_argument("output",nargs="?")
    mem=cmds.add_parser("memory",help="Per-bot OMP Mnemopi memory store (retain/recall/edit/export/import/path).")
    m_acts=mem.add_subparsers(dest="action",required=True)
    m_ret=m_acts.add_parser("retain")
    m_ret.add_argument("content",help="Memory content, or - for stdin.")
    m_ret.add_argument("--bot",help="Bot name, peer ID, owner or shared.")
    m_ret.add_argument("--kind",default="episodic")
    m_ret.add_argument("--importance",type=float,default=0.65)
    m_ret.add_argument("--share",action="store_true",help="Also retain into shared Mnemopi store.")
    m_rec=m_acts.add_parser("recall")
    m_rec.add_argument("query")
    m_rec.add_argument("--bot")
    m_rec.add_argument("--limit",type=int,default=8)
    m_rec.add_argument("--no-shared",dest="include_shared",action="store_false")
    m_ed=m_acts.add_parser("edit")
    m_ed.add_argument("memory_id")
    m_ed.add_argument("edit_action",choices=("update","delete","deprecate"))
    m_ed.add_argument("--bot")
    m_ed.add_argument("--text")
    m_ed.add_argument("--reason",default="")
    m_acts.add_parser("path").add_argument("--bot")
    m_acts.add_parser("export").add_argument("--bot")
    m_imp=m_acts.add_parser("import")
    m_imp.add_argument("--bot")
    dotp=cmds.add_parser("dot",help="Dotomation subdots hub control and per-Dot custom instructions.")
    d_acts=dotp.add_subparsers(dest="action",required=True)
    d_acts.add_parser("status").add_argument("--fetch",action="store_true")
    d_get=d_acts.add_parser("get")
    d_get.add_argument("alias")
    d_get.add_argument("--live",action="store_true")
    d_set=d_acts.add_parser("set")
    d_set.add_argument("alias")
    d_set.add_argument("text")
    d_set.add_argument("--no-preserve-rules",dest="preserve_rules",action="store_false")
    d_set.add_argument("--no-sync",dest="sync_aside",action="store_false")
    d_app=d_acts.add_parser("append")
    d_app.add_argument("alias")
    d_app.add_argument("text")
    d_app.add_argument("--no-sync",dest="sync_aside",action="store_false")
    d_clr=d_acts.add_parser("clear")
    d_clr.add_argument("alias")
    d_clr.add_argument("--no-sync",dest="sync_aside",action="store_false")
    d_syn=d_acts.add_parser("sync-rules")
    d_syn.add_argument("alias")
    d_syn.add_argument("--no-sync",dest="sync_aside",action="store_false")
    d_his=d_acts.add_parser("history")
    d_his.add_argument("alias")
    d_rst=d_acts.add_parser("restore")
    d_rst.add_argument("alias")
    d_rst.add_argument("backup_id",nargs="?")
    d_rst.add_argument("--no-sync",dest="sync_aside",action="store_false")
    d_hub=d_acts.add_parser("subdots")
    d_hub.add_argument("subcmd",nargs="?",default="status")
    d_hub.add_argument("rest",nargs="*")
    args=vars(ap.parse_args())
    cmd,peer=args.pop("cmd"),args.pop("as_peer")
    require(peer is None or peer in PRODUCTS or valid_peer(peer, existing=True),"invalid_peer")
    user=peer or "owner"
    home=home_dir()
    if user!="owner" and cmd in ("init","setup","update","serve","pause","resume","doctor","connect","verify","web-check","discord",
                                 "slack","duet-usage","page","accounts","peers","routing","watch","dot","up","render-service"):
        raise Problem(403,"owner_only")
    if cmd in ("accounts","peers","routing"):
        return management.execute(sys.modules[__name__],home,cmd,**args)
    if cmd=="discord":
        return discord_bridge.execute(sys.modules[__name__],home,**args)
    if cmd=="slack":
        return slack_bridge.execute(sys.modules[__name__],home,**args)
    if cmd=="wake-run":
        return peer_wake.execute(sys.modules[__name__],home,user,**args)
    if cmd=="duet-usage":
        import duet_usage
        try:
            if args["record"]:
                if sys.stdin.isatty():
                    print("https://claude.ai/settings/usage 에서 Claude Duet 크레딧 제목부터 24시간 한도 사용액까지 붙여넣고 새 줄에서 Ctrl+D를 누르세요.",file=sys.stderr)
                return duet_usage.record(home,sys.stdin.read(8193))
            return duet_usage.status(home)
        except duet_usage.UsageError as exc:
            raise Problem(400,str(exc)) from None
    if cmd in ("connect","verify","web-check"):
        if cmd=="web-check":
            return onboarding.manual_check(**args)
        if cmd=="connect":
            return onboarding.launch(sys.modules[__name__],home,**args)
        return onboarding.verify(sys.modules[__name__],home,**args)
    if cmd=="update":
        import stack_sources
        home.mkdir(mode=0o700, parents=True, exist_ok=True)
        validate(home, True)
        return stack_sources.update(home)
    if cmd=="setup":
        import stack_setup
        return stack_setup.setup(sys.modules[__name__], home, **args)
    if cmd=="init":
        if args.get("all"):
            import bothub_product
            return bothub_product.init_all(home)
        return init(home)
    if cmd=="up":
        import bothub_product
        return bothub_product.up(sys.modules[__name__],home,**args)
    if cmd=="render-service":
        import bothub_product
        return bothub_product.render_service(home,args["target"],out=args.get("out"))
    if cmd=="doctor":
        return doctor(home, targets=(args["only"],) if args["only"] else None)
    if cmd=="serve":
        return start(home,args["public_host"],keyless=args["keyless_chat"])
    if cmd=="mcp":
        return stdio(home,user,args["room"])
    if cmd=="peer-spec":
        return peer_spec(args["host"])
    if cmd=="omp":
        return omp_config(home,user)
    if cmd in ("pause","resume"):
        require(args["model"] in PRODUCTS or valid_peer(args["model"], existing=True),"unknown_model")
        path="/v1/quota/"+args["model"]
        if args["account"] is not None:
            require(args["model"] in PRODUCTS and valid_account(args["model"],args["account"]),"invalid_request")
            path+="/accounts/"+args["account"]
        return send(home,user,path+"/"+cmd,{})
    if cmd=="watch":
        require(0<=args["wait"]<=25,"invalid_wait")
        require(args["after_post"]>=0 and args["after_job"]>=0,"invalid_after")
        if args["thread"] is not None:
            require(UUID.fullmatch(args["thread"]),"invalid_thread")
        after_post,after_job=args["after_post"],args["after_job"]
        while True:
            t_q=f"&thread={args['thread']}" if args["thread"] is not None else ""
            batch=send(home,user,f"/v1/events?after_post={after_post}&after_job={after_job}&wait={args['wait']}{t_q}",
                       wait=args["wait"])
            if args["once"]:
                return batch
            for p in batch["posts"]:
                print(json.dumps({"event":"post",**p},ensure_ascii=False),flush=True)
            for j in batch["jobs"]:
                print(json.dumps({"event":"job",**j},ensure_ascii=False),flush=True)
            after_post,after_job=batch["next_post"],batch["next_job"]
    if cmd=="work":
        require(valid_peer(user, existing=True) and (user not in PRODUCTS or (home/"peer-modu.key").exists()),
                "peer_worker_only",403)
        action=args.pop("action")
        if action=="report" and args.get("output")=="-":
            args["output"]=piped(65536)
        return call(home,user,{"reserve":"hub_work_reserve","receive":"hub_work_receive",
                               "report":"hub_work_report"}[action],
                    {k:v for k,v in args.items() if v is not None})
    if cmd=="memory":
        import mnemopi_store
        action=args.pop("action")
        bot=args.get("bot") or user
        if user!="owner" and bot not in (user,"shared"):
            raise Problem(403,"owner_only")
        if action=="path":
            return {"bot":bot,"path":str(mnemopi_store.ensure_db(home,bot)),
                    "omp":mnemopi_store.omp_memory_snippet(home,bot)}
        if action=="retain":
            content=piped(16384) if args["content"]=="-" else args["content"]
            return mnemopi_store.retain(home,bot,content,kind=args["kind"],
                                        importance=args["importance"],author_id=user,
                                        share_to_shared=args["share"])
        if action=="recall":
            return mnemopi_store.recall(home,bot,args["query"],limit=args["limit"],
                                        include_shared=args["include_shared"])
        if action=="edit":
            return mnemopi_store.memory_edit(home,bot,args["memory_id"],action=args["edit_action"],
                                             new_content=args.get("text"),reason=args.get("reason",""))
        if action=="export":
            return mnemopi_store.export_memories(home,bot)
        payload=_read_json(sys.stdin.buffer.read(LIMIT+1))
        items=payload.get("memories",payload) if isinstance(payload,dict) else payload
        return mnemopi_store.import_memories(home,bot,items)
    if cmd=="dot":
        import dotomation_bridge
        action=args.pop("action")
        if action=="status":
            if args.get("fetch"):
                dotomation_bridge.resolve_toolkit_root(home,fetch=True)
            return dotomation_bridge.subdots_status(home)
        if action=="subdots":
            if args["subcmd"]=="ensure":
                return dotomation_bridge.ensure_subdots_hub(home)
            return dotomation_bridge.run_subdots_command(home,args["subcmd"],args["rest"])
        if action=="get":
            return dotomation_bridge.get_dot_instructions(home,args["alias"],live=args["live"])
        if action=="history":
            return {"alias":dotomation_bridge.valid_dot_alias(args["alias"]),
                    "backups":dotomation_bridge.list_dot_backups(home,args["alias"])}
        if action=="restore":
            return dotomation_bridge.restore_dot_instructions(
                home,args["alias"],args.get("backup_id"),sync_aside=args["sync_aside"])
        if action in ("clear","sync-rules"):
            mode="clear_personal" if action=="clear" else "sync_rules"
            return dotomation_bridge.update_dot_instructions(home,args["alias"],mode,"",sync_aside=args["sync_aside"])
        text=piped(8001) if args["text"]=="-" else args["text"]
        return dotomation_bridge.update_dot_instructions(
            home,args["alias"],action,text,
            preserve_rules=args.get("preserve_rules",True),
            sync_aside=args["sync_aside"])
    if cmd=="inbox":
        follow=args.pop("follow")
        args["inbox"]=True
        if follow and not args["wait"]:
            args["wait"]=25
        while True:
            batch=call(home,user,"hub_thread_read",args)
            if not follow:
                return batch
            for note in batch["posts"]:
                print(json.dumps(note,ensure_ascii=False),flush=True)
            args["after"]=batch["next_after"]
    if cmd=="thread":
        action=args.pop("action")
        if action=="limit":
            require(user=="owner","owner_only",403)
            require(UUID.fullmatch(args["thread"]),"invalid_thread")
            require((args["max_hops"] is None)==args["clear"],"invalid_max_hops")
            return send(home,user,f"/v1/threads/{args['thread']}/limit",
                        {} if args["clear"] else {"max_hops":args["max_hops"]})
        if action=="open":
            args["members"]=[m.strip() for m in args["members"].split(",") if m.strip()]
        if action=="brief":
            require((args["text"] is None)==args.pop("clear"),"invalid_brief")
        if args.get("text")=="-":
            args["text"]=piped(4096 if action=="brief" else 8192)
        return call(home,user,"hub_thread_"+action,{k:v for k,v in args.items() if v is not None})
    if cmd in ("status","jobs","get","cancel","runs","usage"):
        return call(home,user,{"status":"hub_status","jobs":"hub_jobs","get":"hub_result",
                               "cancel":"hub_cancel","runs":"hub_runs","usage":"hub_usage"}[cmd],args)
    if cmd=="page":
        return page(home,args["days"],args["out"])
    wait=args.pop("wait",0)
    require(0<=wait<=3600,"invalid_wait")
    if args["prompt"]=="-":
        args["prompt"]=piped(32768)
    if args["thread"] is None:
        del args["thread"]
        require(args.pop("share"),"invalid_share")
    return onboarding.delegate(call,home,user,args,wait)


def page(home,days,out):
    """The read-only page, built from what the running hub answers its owner."""
    import duet_usage
    import page as view
    data=view.collect(lambda name,args: call(home,"owner",name,args),days)
    try:
        data["duet"]=duet_usage.status(home)
    except duet_usage.UsageError:
        data["duet"]=None  # the page says that the record cannot be read
    text=view.render(data,int(time.time()))
    if out is None:
        sys.stdout.write(text)
        return None
    target=Path(out).expanduser()
    staged=target.with_name(f".{target.name}.{os.getpid()}.tmp")
    try:
        require(not target.is_symlink() and (not target.exists() or target.is_file()),"invalid_page_path")
        with os.fdopen(os.open(staged,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600),"w",
                       encoding="utf-8") as file:
            file.write(text)
        os.replace(staged,target)
    except OSError:
        staged.unlink(missing_ok=True)
        raise Problem(400,"invalid_page_path") from None
    return {"written":str(target),"bytes":len(text.encode())}


def report(code,status):
    """One JSON line on stderr: the code for programs, and the next step for the person reading."""
    hint=error_body(status,code)["error"]["message"]
    print(json.dumps({"error":code,**({"message":hint} if hint!=code else {})},ensure_ascii=False),
          file=sys.stderr)


if __name__=="__main__":
    def stop(*_):
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM,stop)
    try:
        result=main()
        if result is not None:
            print(json.dumps(result,ensure_ascii=False,indent=2))
            if result.get("discord_checks_ok") is False or result.get("slack_checks_ok") is False:
                sys.exit(1)
            if result.get("verification")=="pending":
                sys.exit(3)
            if result.get("verification")=="mismatch":
                sys.exit(2)
            if result.get("state") in FINAL-{"completed"}:
                sys.exit(2)
    except SourceError as exc:
        sys.exit(str(exc))
    except Problem as exc:
        report(exc.code,exc.status)
        sys.exit(1)
    except (OSError,ValueError,KeyError,TypeError,RecursionError,sqlite3.Error):
        report("invalid_or_unavailable_local_config",400)
        sys.exit(1)
    except KeyboardInterrupt:
        pass
