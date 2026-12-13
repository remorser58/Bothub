"""Bot Hub. One explicit destination, one durable request, no inference fallback."""
import argparse
from contextlib import ExitStack, contextmanager
import fcntl
import http.client
import sqlite3
import json
import os
from pathlib import Path
import re
import secrets
import signal
import stat
import sys
import threading
import time

from core import GRANTS, HINTS, PRODUCTS, NAMES, ROLES, FINAL, Hub, Routes, Problem, error_body, require, valid_peer
from providers import account_configs, valid_account, _read_json, _secret
from protocol import rpc, check, peer_spec
from web import Endpoint, LIMIT


DEFAULTS = {
    "duet":{"enabled":True,"port":8087,"key_file":"~/.duetomation/owner.key"},
    "muse":{"enabled":True,"port":8089,"key_file":"~/.musemation/owner.key"},
    "dots":{"enabled":False,"socket":"~/.subdots/c.sock","agent":"bothub-worker",
            "dot":"REV","project":"bothub"},
    "gemini":{"enabled":False,"port":8083,"model":"gemini-web",
              "key_file":"~/.bothub/gemini.key","timeout":120},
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
def exclusive(home,code="already_running"):
    validate(home,True)
    with os.fdopen(os.open(home/"hub.lock",os.O_WRONLY|os.O_CREAT|os.O_NOFOLLOW,0o600),"w") as lock:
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
    require(DEFAULTS.keys() <= data.keys() <= DEFAULTS.keys() | {"peers"},"config_fields")
    peers=data.get("peers",[])
    require(isinstance(peers,list) and len(peers)<=32 and all(valid_peer(n) for n in peers)
            and len(set(peers))==len(peers),"invalid_peer")
    for target in PRODUCTS:
        obj=data[target]
        require(type(obj) is dict and type(obj.get("enabled")) is bool,"invalid_route")
        extra = {"agents"} if target=="dots" else {"accounts"}
        if target=="gemini":
            extra.add("account")
        require(obj.keys()<=DEFAULTS[target].keys() | extra, "invalid_options")
        try:
            pool = account_configs(target, obj)
        except (ValueError, TypeError, RuntimeError):
            raise Problem(400,"invalid_account_pool") from None
        if obj["enabled"]:
            required = {"enabled"} if target=="dots" and pool else DEFAULTS[target].keys()
            require(required<=obj.keys(),"incomplete_config")
    edges=data["edges"]
    allowed={x+">"+y for x in (*PRODUCTS,*peers) for y in PRODUCTS if x!=y}
    require(type(edges) is list and all(type(e) is str and e in allowed for e in edges),
            "invalid_peer_route")
    cap,wait=data["dispatch_cap_5h"],data["chat_wait"]
    require(type(cap) is int and 1<=cap<=10000 and type(wait) is int and 0<=wait<=600,
            "invalid_limits")


def credential_path(home: Path, name: str) -> Path:
    if name=="owner" or name in PRODUCTS:
        return home/(name+".key")
    require(valid_peer(name),"invalid_peer")
    return home/("peer-"+name+".key")


def load(home):
    validate(home, True)
    path=home/"config.json"
    validate(path)
    data=_read_json(path.read_bytes())
    validate_settings(data)
    tokens={}
    for name in ("owner",*PRODUCTS,*data.get("peers",[])):
        p=credential_path(home,name)
        validate(p)
        k=_secret(p)
        require(re.fullmatch(r"[a-zA-Z0-9_-]{43}",k) and k not in tokens.values(),"invalid_key")
        tokens[name]=k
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
        load(home)
        return {"ready":True,"home":str(home)}


def explained(check):
    """A check that names an error also names its next step."""
    hint=HINTS.get(check.get("error"))
    return {**check,"message":hint} if hint else check


def doctor(home,targets=None):
    from onboarding import account_evidence, inspect_route
    hub,_,_=load(home)
    status=hub.status("owner")
    checks={}
    for name,cfg in hub.routes.settings.items():
        if name not in PRODUCTS or (targets is not None and name not in targets):
            continue
        if not cfg["enabled"]:
            checks[name]={"state":"disabled"}
            continue
        members=status[name].get("accounts", [])
        if name in ("duet","muse"):
            check=inspect_route(hub.routes,name)
        elif not hub.routes.accounts(name):
            check=hub.routes.backends.probe(name)  # no pool: one destination, with or without a fixed account
        elif name=="gemini":
            check=hub.routes.backends.probe(name,account=members[0]["account"])
        else:
            check={}
        if members:
            observed=account_evidence(hub.routes,name,[m["account"] for m in members])
            check["accounts"]=[{**m,"provider":explained(observed[m["account"]])} for m in members]
            if name=="dots":
                ready=sum(row["state"]=="ready" for row in observed.values())
                check["state"]="ready" if ready==len(members) else "degraded" if ready else "blocked"
        checks[name]=check
    return {name:explained(check) for name,check in checks.items()}


def start(home,host,*,providers=None,keyless=False):
    owner_port,peer_port=ports()
    if host:
        peer_spec(host)
    with exclusive(home),ExitStack() as stack:
        hub,auth,chat_wait=load(home)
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
        services=[owner]
        if providers is None and (hub.edges or hub.peers):
            # Every agent key reaches its own results and threads. Delegation still needs an edge.
            peers={name:token for name,token in auth.items() if name!="owner"}
            services.append(stack.enter_context(listener(peer_port,hub,peers,False,host)))
        hub.recover()
        workers=[threading.Thread(target=hub.run,args=(m,account),
                                  name=f"{m}-{account}" if account is not None else m,daemon=True)
                 for m in PRODUCTS for account in (hub.routes.accounts(m) or (None,))]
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


def send(home,user,path,body=None,key=None,wait=0):
    port=ports()[0 if user=="owner" else 1]
    token=_secret(credential_path(home,user))
    require(re.fullmatch("[a-zA-Z0-9_-]{43}",token),"unsafe_token")
    headers={"Authorization":"Bearer "+token, "Content-Type":"application/json","Host":f"127.0.0.1:{port}"}
    if key is not None:
        require(isinstance(key,str) and re.fullmatch("[a-zA-Z0-9._:-]{1,96}",key),"invalid_idempotency_key")
        headers["Idempotency-Key"]=key
    conn=http.client.HTTPConnection("127.0.0.1",port,timeout=wait+12)
    try:
        conn.request("GET" if body is None else "POST",path,body=None if body is None else
                     json.dumps(body,ensure_ascii=False,allow_nan=False).encode(),headers=headers)
        response=conn.getresponse()
        raw=response.read(LIMIT+1)
        require(len(raw)<=LIMIT and token.encode() not in raw,"bad_response",502)
        result=_read_json(raw)
        if response.status not in (200,201):
            code=result.get("error",{}).get("code")
            raise Problem(response.status,code if isinstance(code,str) and
                          re.fullmatch("[a-z0-9_]{1,80}",code) else "upstream_error")
        return result
    except (OSError,ValueError,http.client.HTTPException,RecursionError,TypeError,AttributeError):
        raise Problem(503,"connection_or_reply_unconfirmed") from None
    finally:
        conn.close()


def call(home,user,name,args):
    check(name,args)
    wait=args.get("wait",0)
    if user!="owner":
        return send(home,user,"/peer/"+name,args,wait=wait)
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
        return send(home,user,"/v1/threads",{"title":args["title"],"members":args["members"]})
    if name=="hub_thread_post":
        return send(home,user,"/v1/threads/"+args["thread"]+"/posts",
                    {k:v for k,v in args.items() if k!="thread"})
    if name=="hub_thread_delete":
        return send(home,user,"/v1/threads/"+args["thread"]+"/delete",{})
    if name=="hub_thread_brief":
        return send(home,user,"/v1/threads/"+args["thread"]+"/brief",
                    {"text":args["text"]} if "text" in args else {})
    if name=="hub_thread_read":
        if args.get("inbox"):
            return send(home,user,f"/v1/inbox?after={args.get('after',0)}&wait={wait}",wait=wait)
        if "thread" not in args:
            return send(home,user,f"/v1/threads?after={args.get('after',0)}")
        return send(home,user,f"/v1/threads/{args['thread']}?after={args.get('after',0)}&wait={wait}",wait=wait)
    path="/v1/jobs/"+args["id"]
    if name=="hub_cancel":
        return send(home,user,path+"/cancel",{})
    if name=="hub_runs":
        return send(home,user,f"{path}/runs?after={args.get('after',0)}")
    return send(home,user,path+"?wait="+str(wait),wait=wait)


def stdio(home,user):
    while raw:=sys.stdin.buffer.readline(LIMIT+1):
        try:
            if len(raw)>LIMIT:
                while raw and not raw.endswith(b"\n"):
                    raw=sys.stdin.buffer.readline(LIMIT+1)
                raise ValueError
            request=_read_json(raw)
            answer=rpc(request,lambda name,args:call(home,user,name,args),peer=user!="owner")
        except (ValueError,RecursionError,UnicodeError):
            answer={"jsonrpc":"2.0","id":None,"error":{"code":-32700,"message":"Parse error"}}
        except (OSError,TypeError):
            answer={"jsonrpc":"2.0","id":None,"error":{"code":-32603,"message":"Local configuration"}}
        if answer is not None:
            print(json.dumps(answer,ensure_ascii=True,separators=(",",":")),flush=True)


def main():
    os.umask(0o077)
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--as-peer",help="Use one built-in bot or a registered peer's own credential.")
    cmds=ap.add_subparsers(dest="cmd",required=True)
    for c in ("init","status","omp","mcp","doctor"):
        cmds.add_parser(c)
    from onboarding import arguments
    arguments(cmds)
    import management
    management.arguments(cmds)
    import discord_bridge
    discord_bridge.register(cmds)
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
        control.add_argument("model",choices=PRODUCTS)
        control.add_argument("--account",help="Apply to one configured pool member.")
    for c in ("submit","ask"):
        sub=cmds.add_parser(c)
        sub.add_argument("model",choices=NAMES)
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
    posted=acts.add_parser("post",help="Post a note. Use - for stdin.")
    posted.add_argument("thread")
    posted.add_argument("text")
    posted.add_argument("--to",default=argparse.SUPPRESS,help="Notify one member. Everyone in the thread can read the note.")
    posted.add_argument("--reply-to",type=int,default=argparse.SUPPRESS,help="Reply to a sequence from your inbox.")
    posted.add_argument("--key",default=argparse.SUPPRESS,help="Stable message key. Required with --to or --reply-to.")
    inbox=cmds.add_parser("inbox",help="Read notes addressed to this identity across threads.")
    inbox.add_argument("--after",type=int,default=0)
    inbox.add_argument("--wait",type=int,default=0,help="Wait up to 25 seconds for a new message.")
    acts.add_parser("delete",help="Owner only. Delete an idle thread and its posts.").add_argument("thread")
    pinned=acts.add_parser("brief",help="Owner only. Set or clear the standing summary of a thread.")
    pinned.add_argument("thread")
    pinned.add_argument("text",nargs="?",help="Summary text, or - for stdin. Leave out with --clear.")
    pinned.add_argument("--clear",action="store_true")
    reading=acts.add_parser("read",help="List threads, or read posts of one thread.")
    reading.add_argument("thread",nargs="?")
    reading.add_argument("--after",type=int,default=0)
    reading.add_argument("--wait",type=int,default=0)
    args=vars(ap.parse_args())
    cmd,peer=args.pop("cmd"),args.pop("as_peer")
    require(peer is None or peer in PRODUCTS or valid_peer(peer),"invalid_peer")
    user=peer or "owner"
    home=home_dir()
    if user!="owner" and cmd in ("init","serve","pause","resume","doctor","connect","verify","web-check","discord",
                                 "duet-usage","page","accounts","peers"):
        raise Problem(403,"owner_only")
    if cmd in ("accounts","peers"):
        return management.execute(sys.modules[__name__],home,cmd,**args)
    if cmd=="discord":
        return discord_bridge.execute(sys.modules[__name__],home,**args)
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
        import onboarding
        if cmd=="web-check":
            return onboarding.manual_check(**args)
        if cmd=="connect":
            return onboarding.launch(sys.modules[__name__],home,**args)
        return onboarding.verify(sys.modules[__name__],home,**args)
    if cmd=="init":
        return init(home)
    if cmd=="doctor":
        return doctor(home)
    if cmd=="serve":
        return start(home,args["public_host"],keyless=args["keyless_chat"])
    if cmd=="mcp":
        return stdio(home,user)
    if cmd=="peer-spec":
        return peer_spec(args["host"])
    if cmd=="omp":
        a,b=ports()
        return {"mcpServers":{"bothub":{"command":sys.executable,
                 "args":["-B",str(Path(__file__).resolve())]+
                  (["--as-peer",user] if user!="owner" else [])+["mcp"],
                 "env":{"BOTHUB_HOME":str(home),"BOTHUB_PORT":str(a),"BOTHUB_PEER_PORT":str(b)}}}}
    if cmd in ("pause","resume"):
        path="/v1/quota/"+args["model"]
        if args["account"] is not None:
            require(valid_account(args["model"],args["account"]),"invalid_request")
            path+="/accounts/"+args["account"]
        return send(home,user,path+"/"+cmd,{})
    if cmd=="inbox":
        return call(home,user,"hub_thread_read",{"inbox":True,**args})
    if cmd=="thread":
        action=args.pop("action")
        if action=="open":
            members=[m.strip() for m in args["members"].split(",") if m.strip()]
            return call(home,user,"hub_thread_open",{"title":args["title"],"members":members})
        if action=="post":
            if args["text"]=="-":
                args["text"]=piped(8192)
            return call(home,user,"hub_thread_post",args)
        if action=="delete":
            return call(home,user,"hub_thread_delete",{"thread":args["thread"]})
        if action=="brief":
            require((args["text"] is None)==args["clear"],"invalid_brief")
            if args["clear"]:
                return call(home,user,"hub_thread_brief",{"thread":args["thread"]})
            text=piped(4096) if args["text"]=="-" else args["text"]
            return call(home,user,"hub_thread_brief",{"thread":args["thread"],"text":text})
        options={k:args[k] for k in ("thread","after","wait") if args[k] is not None}
        return call(home,user,"hub_thread_read",options)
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
    item=call(home,user,"hub_delegate",args)
    deadline=time.monotonic()+wait
    while cmd=="ask" and item["state"] not in FINAL:
        left=int(deadline-time.monotonic()+.999)
        if left<=0:
            break
        item=call(home,user,"hub_result",{"id":item["id"],"wait":min(left,25)})
    return item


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
            if result.get("discord_checks_ok") is False:
                sys.exit(1)
            if result.get("verification")=="pending":
                sys.exit(3)
            if result.get("verification")=="mismatch":
                sys.exit(2)
            if result.get("state") in FINAL-{"completed"}:
                sys.exit(2)
    except Problem as exc:
        report(exc.code,exc.status)
        sys.exit(1)
    except (OSError,ValueError,KeyError,TypeError,RecursionError,sqlite3.Error):
        report("invalid_or_unavailable_local_config",400)
        sys.exit(1)
    except KeyboardInterrupt:
        pass
