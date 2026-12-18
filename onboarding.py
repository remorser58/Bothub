"""First start, local connection evidence and an explicit end-to-end challenge."""
from contextlib import ExitStack, suppress
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import secrets
import select
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import webbrowser

from core import DEVICE_MODELS, PRODUCTS, FINAL, SINGLES, Hub, Problem, Routes, remote, require

ROOT = Path(__file__).resolve().parent
DEFAULT_CONNECT = ("duet", "muse")
WORKER_PORTS = {"pickle": 8086, "duet": 8088, "muse": 8090, "keyring": 8094, "bird": 8096}
LINKS = {"muse":"https://muse.ai/", "duet":"https://claude.ai/settings/usage",
         "pickle":"https://www.pickle.com/", "keyring":"https://keyringapp.ai/",
         "bird":"https://bird.naver.com/"}


def arguments(commands):
    ap=commands.add_parser("connect",help="Muse · Duet · Pickle · Keyring · Bird 첫 연결 · 설정과 로컬 서버 시작")
    ap.add_argument("--wizard",action="store_true",help="한국어로 연결 방식을 안내받고 선택")
    ap.add_argument("--only",choices=(*SINGLES,"all"),help="선택한 서비스만 준비하고 실행 (all은 전체, 설정 변경 없음)")
    ap.add_argument("--parent",type=Path,default=ROOT.parent,help="저장소들이 있는 상위 폴더")
    ap.add_argument("--fetch",action="store_true",help="없는 저장소만 GitHub에서 고정판으로 받기")
    ap.add_argument("--prepare",action="store_true",help="설정만 준비하고 종료")
    ap.add_argument("--open",action="store_true",help="기본 브라우저에서 로그인과 사용량 화면 열기")
    ap.add_argument("--muse-gadget",metavar="PATH",help="페어링한 Linux 기기에서만 직접 호출")
    for name in SINGLES:
        ap.add_argument("--"+name+"-host",metavar="HOST",help="본인 소유 작업자 HTTPS 도메인")
        ap.add_argument("--"+name+"-worker-port",type=int,default=WORKER_PORTS[name])
    manual=commands.add_parser("web-check",help="임시 상태에서 직접 전달하는 Muse 사이드 채팅 확인")
    manual.add_argument("model",choices=["muse"])
    manual.add_argument("--parent",type=Path,default=ROOT.parent)
    manual.add_argument("--fetch",action="store_true",help="필요한 경우 Musemation 고정판 받기")
    manual.add_argument("--open",action="store_true",help="Muse 계정 페이지 열기")
    test=commands.add_parser("verify",help="해당 계정의 한도를 쓸 수 있는 1회 응답 확인")
    test.add_argument("model",choices=SINGLES)
    test.add_argument("--key",required=True,help="확인용 고유 키. 이전 결과 조회는 같은 키로")
    test.add_argument("--wait",type=int,default=90)


_ACTION = {
    "connector_requires_worker": "선택한 계정의 커넥터에서 reserve를 호출한 뒤 다시 확인하세요.",
    "device_app_not_installed": "앱을 설치하거나 해당 제품의 setup --app-path로 앱 경로를 지정하세요.",
    "device_app_not_running": "대상 앱을 전면에 열고 대화 화면을 선택하세요.",
    "device_composer_unavailable": "대화 입력창을 열고 작성하던 내용을 확인하세요.",
    "adb_unicode_input_required": "대상 Android 기기에서 ADB Keyboard를 선택하거나 DroidPod를 사용하세요.",
    "adb_unavailable": "adb devices에서 선택한 기기의 연결과 USB 디버깅 승인을 확인하세요.",
    "browser_composer_unavailable": "공식 소개 페이지에는 입력창이 없습니다. 호환 대화 주소를 지정하거나 기기 모드를 사용하세요.",
    "browser_draft_present": "브라우저 대화 입력창에 남은 초안을 먼저 확인하세요.",
    "keyring_jelly_required": "키링 앱에서 무료 한도와 젤리 사용 안내를 확인하세요.",
    "action_approval_required": "앱에 표시된 승인 요청을 직접 확인하세요.",
    "uncertain": "재전송하지 말고 기존 대화와 작업 기록을 확인한 뒤 보류를 해제하세요.",
    "login_required": "대상 앱에서 로그인 상태를 확인하세요.",
    "quota_exhausted": "계정의 사용 한도를 확인하세요.",
    "manual": "수동 일시 정지 상태입니다. 해당 계정의 보류 사유를 확인하세요.",
    "account_dispatch_cap": "이 계정의 5시간 배정 한도를 확인하세요.",
    "local_dispatch_cap": "이 제품의 5시간 배정 한도를 확인하세요.",
    "device_starting": "기기의 첫 화면 확인이 끝난 뒤 다시 조회하세요.",
    "browser_starting": "브라우저 연결이 끝난 뒤 다시 조회하세요.",
    "unregistered": "해당 별칭이 제품의 작업자 계정에 등록되어 있는지 확인하세요.",
    "unknown": "해당 제품의 status 명령으로 연결 상태를 확인하세요.",
}


def inspect_route(routes,name):
    """Only export a small set of typed fields. Never echo server text or secrets."""
    record={}
    status={"state":"blocked","owner_api":False,"check":"not_reached"}
    try:
        routes.precheck(name, "none", record=record, require_ready=name in DEVICE_MODELS)
    except Problem as exc:
        status["error"]=exc.code
    if not record:
        return status
    model=PRODUCTS[name]
    transport=record["transport"][model]
    kind=transport.partition(":")[0]
    status.update(owner_api=True,transport=kind,check="owner_api_only")
    # Only device and browser capabilities guarantee a validated worker list.
    registered = set(record["worker_accounts"]) if name in DEVICE_MODELS or "availability" in record else set()
    configured = set(routes.accounts(name)) or registered
    # Aggregate timestamps cannot prove activity on a subset of the provider's accounts.
    scoped = name in DEVICE_MODELS and configured != registered
    info = None if scoped else record.get("connection")
    if type(info) is dict and info.get("transport")==transport:
        latest=int(time.time())  # a worker is seen by now, and its reply no later than the worker
        for key,check in (("worker_seen_at","worker_seen"),("reply_seen_at","reply_seen")):
            at=info.get(key)
            if type(at) is not int or not 0<at<=latest:
                break
            status.update({key:at},check=check)
            latest=at
    if name=="duet":
        policy=record.get("duet_billing")
        status["billing"]=policy if policy in ("blocked","claude_plan_opt_in","duet_credits_only_verified") else "unknown"
    if name == "keyring":
        status["keyring_jelly_policy"] = record["keyring_jelly_policy"]
    if "availability" in record:
        idle, busy = record["availability"]
        status["provider_ready"] = bool(configured & idle)
        if name in DEVICE_MODELS:
            reasons = record["account_state"]
            if kind == "connector":
                # Readiness summarizes the pool. A held account has its own recovery action.
                unavailable = (configured & registered) - idle
                if unavailable:
                    for alias, evidence in account_evidence(routes, name, unavailable).items():
                        if evidence["state"] == "paused":
                            reasons[alias] = evidence.get("reason", "unknown")
                        elif evidence["state"] != "registered" and reasons[alias] == "connector_requires_worker":
                            reasons[alias] = "unknown"
            states = {}
            for alias in sorted(configured):
                reason = reasons.get(alias, "unregistered")
                if alias in idle:
                    states[alias] = {"state": "ready"}
                elif alias in busy:
                    states[alias] = {"state": "busy"}
                else:
                    code = reason if isinstance(reason, str) and reason in _ACTION else "unknown"
                    states[alias] = {"state": "blocked", "code": code, "action": _ACTION[code]}
            status["provider_accounts"] = states
            if scoped and status["provider_ready"]:
                status["check"] = "worker_seen" if kind == "connector" else "device_ready"
        if configured.isdisjoint(idle | busy):
            status["error"] = "accounts_unavailable"
    if "error" not in status:
        status["state"]=status["check"]
    return status


def account_evidence(routes, name, accounts):
    """Read provider-side state for only the aliases configured by the owner. No generation or send."""
    if name == "dots":
        return {alias: routes.backends.probe(name, account=alias) for alias in accounts}
    gateway = name in ("gemini", "modu")
    if gateway:
        path, kind, field, identity = "/v1/pool", PRODUCTS[name] + ".pool", "accounts", "id"
        states = (("ready", "cooldown", "login_required") if name == "modu" else
                  ("ready", "busy", "egress_busy", "cooldown", "waiting_interval"))
        delay_field = "cooldown_remaining_sec" if name == "modu" else "retry_after_seconds"
    else:
        path, kind, field, identity = ("/v1/accounts", "list", "data", "account")
    unavailable = {alias: {"state": "unknown", "error": "preflight_unavailable"} for alias in accounts}
    observed = {}
    try:
        code, body = remote(routes.settings[name], path)
        require(code == 200 and isinstance(body, dict) and body.get("object") == kind)
        if name == "modu":
            from providers import decode_pool
            decode_pool(body, name)
        rows = body.get(field)
        require(isinstance(rows, list) and len(rows) <= 32)
        for row in rows:
            require(isinstance(row, dict) and isinstance(row.get(identity), str))
            alias = row[identity]
            if alias not in unavailable:
                continue
            require(alias not in observed)
            if gateway:
                state = row.get("state")
                info = {"state": state if state in states else "unknown"}
                delay = row.get(delay_field)
                if type(delay) is int and delay >= 0:
                    info["retry_after_seconds"] = delay
            else:
                hold = row.get("paused")
                active = row.get("in_flight")
                if hold is not None:
                    info = {"state": "paused"}
                    if hold in ("manual", "uncertain", "quota_exhausted", "login_required", "account_dispatch_cap"):
                        info["reason"] = hold
                else:
                    info = {"state": "busy" if type(active) is int and active > 0 else "registered"}
                for key in ("dispatches_5h", "cap_5h", "queued", "in_flight"):
                    count = row.get(key)
                    if type(count) is int and count >= 0:
                        info[key] = count
            observed[alias] = info
    except (Problem, OSError, ValueError, http.client.HTTPException):
        return unavailable
    return {alias: observed.get(alias, {"state": "unregistered"}) for alias in accounts}


def challenge(model,key):
    require(model in SINGLES and isinstance(key,str) and re.fullmatch(r"[a-zA-Z0-9._:-]{1,72}",key),
            "invalid_verification_key")
    digest=hashlib.sha256((model+"|"+key).encode()).hexdigest()
    tag=digest[:10].upper()
    a,b=[10+int(digest[i:i+2],16)%80 for i in (10,12)]
    prompt=(f"Connection check {tag}. No tools or external actions. Add {a} and {b}. "
            f"Reply only with BH-{tag}- followed by the sum in decimal digits, without spaces.")
    return prompt,f"BH-{tag}-{a+b}"


def delegate(call,home,user,task,wait):
    item=call(home,user,"hub_delegate",task)
    deadline=time.monotonic()+wait
    while wait and item["state"] not in FINAL:
        left=int(deadline-time.monotonic()+.999)
        if left<=0:
            break
        item=call(home,user,"hub_result",{"id":item["id"],"wait":min(25,left)})
    return item


def verify(api,home,model,key,wait):
    """An explicit job only. Echoed, stale, partial and arbitrary replies cannot pass."""
    require(0<=wait<=600,"invalid_wait")
    prompt,expected=challenge(model,key)
    item=delegate(api.call,home,"owner",{"key":"verify."+model+"."+key,
                  "prompt":prompt,"model":model,"workspace":"none","ttl_seconds":900},wait)
    require(item["model"]==model and item["sender"]=="owner","verification_route_mismatch")
    if item["state"]=="completed":
        verdict="matched" if item.get("output","").strip()==expected else "mismatch"
    else:
        verdict="failed" if item["state"] in FINAL else "pending"
    return {"id":item["id"],"model":model,"state":item["state"],"verification":verdict,
            "job_created_at":item.get("created_at"),"job_ended_at":item.get("ended_at"),
            "same_key_returns_saved_job":True,
            "account_identity_verified":False,"billing_verified":False}


def _command(path,script,cache):
    # Run only verified sources. Isolate import paths from user site, inherited
    # Python settings and stale bytecode in the checkout.
    bootstrap=("import runpy,sys; sys.path.insert(0,sys.argv.pop(1)); "
               "sys.argv.pop(0); runpy.run_path(sys.argv[0],run_name='__main__')")
    return [sys.executable,"-I","-S","-B","-X","pycache_prefix="+cache,
            "-c",bootstrap,str(path),str(path/script)]


def _stop(proc):
    if proc.poll() is None:
        proc.terminate()
    try:
        proc.wait(timeout=6)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=3)
    finally:
        proc.stdout.close()


def _run(stack,path,env,flags,cache,port,worker,script="server.py"):
    cmd=_command(path,script,cache)+["serve","--require-idle",*flags]
    proc=subprocess.Popen(cmd,env=env,cwd=path,stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE,start_new_session=True)
    stack.callback(_stop,proc)
    ready,_,_=select.select([proc.stdout],[],[],12)
    line=proc.stdout.readline() if ready else b""
    if proc.poll() is not None or any(f"127.0.0.1:{n}".encode() not in line.split() for n in (port,worker)):
        raise SystemExit(f"{path.name} 시작 실패. 포트 충돌과 미완료 작업을 확인하세요.")
    return proc


def _plan(api,home,names,options,*,hub=None):
    if hub is None:
        hub,_,_=api.load(home, connecting=names)
    settings=hub.routes.settings
    with hub.tx(write=False) as db:
        if db.execute("SELECT 1 FROM jobs WHERE state IN ('queued','sending','running') LIMIT 1").fetchone():
            raise SystemExit("미완료 작업이 있습니다. 기존 설정에서 상태를 먼저 확인하세요.")
    ports=set(api.ports())
    dirs={home.resolve()}
    result={}
    for name in names:
        cfg=settings[name]
        require(cfg["enabled"],name+"_disabled")
        require(isinstance(cfg["key_file"], str), "connect_requires_owner_key_path")
        path=Path(cfg["key_file"]).expanduser()
        require(path.is_absolute() and path.name=="owner.key" and ".." not in path.parts,
                "connect_requires_owner_key_path")
        folder=path.parent
        require(folder.resolve() not in dirs,"overlapping_private_storage")
        dirs.add(folder.resolve())
        env={k:v for k,v in os.environ.items() if k in ("HOME","PATH","LANG","LC_ALL","TMPDIR")}
        env[PRODUCTS[name].upper()+"_HOME"]=str(folder)
        port,worker=cfg["port"],options[name+"_worker_port"]
        for n in (port,worker):
            require(type(n) is int and 0<n<=65535 and n not in ports,"connect_port_collision")
            ports.add(n)
        env[PRODUCTS[name].upper()+"_PORT"]=str(port)
        common=["--port",str(port),"--worker-port",str(worker)]
        host=options.get(name+"_host")
        gadget=options.get("muse_gadget") if name=="muse" else None
        extra=["--muse-gadget",gadget] if gadget else []
        script = "server.py"
        setup = common+extra+(["--host",host] if host else [])
        serve = common+extra+(["--public-host",host] if host else [])
        saved = folder / "api-product.json"
        if name in DEVICE_MODELS and os.path.lexists(saved):
            api.validate(saved)
            script = name + "2api.py"
            serve.append("--no-workspace")
        result[name] = env, port, worker, setup, serve, script
    return result


def _write_fragment(api,home):
    _save_launcher(api, home / "bothub.omp.json", "bothub", api.omp_config(home,"owner"))


def _save_launcher(api, path, name, spec):
    home = path.parent
    content = (json.dumps(spec, ensure_ascii=False, indent=2) + "\n").encode()
    with api.exclusive(home, filename="hub.lock" if name == "bothub" else "server.lock"):
        previous = None
        if os.path.lexists(path):
            api.validate(path)
            previous = path.read_bytes()
        if previous is not None and previous != content:
            try:
                old = json.loads(previous)
                saved = old["mcpServers"][name]
                launch = spec["mcpServers"][name]
                args = saved["args"]
                if (not isinstance(args, list) or len(args) != 3 or not isinstance(args[1], str)
                        or not Path(args[1]).is_absolute() or Path(args[1]).name != Path(launch["args"][1]).name
                        or previous != (json.dumps(old, ensure_ascii=False, indent=2) + "\n").encode()):
                    raise ValueError
                command = saved["command"]
                if command != launch["command"]:
                    if (not isinstance(command, str) or not os.path.isabs(command)
                            or not os.path.samefile(command, launch["command"])):
                        raise ValueError
                    # Keep a working launcher spelling when only its alias changed.
                    if name == "bothub":
                        launch["command"] = command
                    else:
                        saved["command"] = launch["command"]
                    content = (json.dumps(spec, ensure_ascii=False, indent=2) + "\n").encode()
                args[1] = launch["args"][1]
                if name != "bothub":
                    port = name.upper()+"_PORT"
                    if not re.fullmatch(r"[0-9]{1,5}", saved["env"][port]) or not 0 < int(saved["env"][port]) <= 65535:
                        raise ValueError
                    saved["env"][port] = launch["env"][port]
                if old != spec:
                    raise ValueError
            except (ValueError, KeyError, TypeError, RecursionError, OSError):
                raise SystemExit(f"기존 {path}의 내용이 다릅니다. 백업하고 옮긴 뒤 다시 실행하세요.") from None
        if previous is not None and previous != content:
            backup = home / (path.name + "." + hashlib.sha256(previous).hexdigest()[:16] + ".bak")
            if os.path.lexists(backup):
                api.validate(backup)
                if backup.read_bytes() != previous:
                    raise SystemExit("기존 OMP 백업을 확인하세요. 설정은 변경하지 않았습니다.")
            else:
                with backup.open("xb") as out:
                    out.write(previous)
                    out.flush()
                    os.fsync(out.fileno())
            print("이전 실행 경로 백업", backup)
        if previous != content:
            with tempfile.NamedTemporaryFile(dir=home, delete=False) as out:
                staged = Path(out.name)
                try:
                    out.write(content)
                    out.flush()
                    os.fsync(out.fileno())
                    if previous is None:
                        os.link(staged, path)
                    else:
                        api.validate(path)
                        if path.read_bytes() != previous:
                            raise SystemExit("설정이 변경되어 덮어쓰지 않았습니다.")
                        os.replace(staged, path)
                finally:
                    staged.unlink(missing_ok=True)
    print(f"OMP 설정 조각  {path}  ·  기존 mcp.json은 변경하지 않았습니다.",flush=True)


def _choice(question,choices):
    while True:
        answer=input(question+"  ").strip()
        if answer in choices:
            return answer
        print("표시된 번호를 입력하세요.")


def _hostname(label):
    while True:
        value=input(label+" 작업자 HTTPS 도메인  ").strip().lower().removeprefix("https://").rstrip("/")
        labels=value.split(".")
        if (len(value)<=253 and len(labels)>=2 and not labels[-1].isdigit()
                and all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?",s) for s in labels)):
            return value
        print("본인이 운영하는 프록시의 도메인만 입력하세요. 경로와 인증 정보는 제외하세요.")


def guide(only,options):
    """Collect choices before creating files or starting any service."""
    if not sys.stdin.isatty():
        raise SystemExit("--wizard는 직접 입력 가능한 터미널에서 실행하세요. 자동 실행은 옵션으로 지정하세요.")
    if any(options.get(k) is not None for k in ("duet_host","muse_host","muse_gadget","pickle_host","keyring_host","bird_host")):
        raise SystemExit("연결 방법을 옵션으로 지정했다면 --wizard를 빼세요.")
    print("Bot Hub 첫 연결  ·  비밀번호, 토큰, 인증번호는 입력하지 마세요.")
    try:
        if not only:
            choice=_choice("시작할 앱  [1] Muse와 Duet  [2] Muse  [3] Duet  [4] Pickle  [5] Keyring  [6] Bird  [7] 전체  (기본 1)",
                           ("","1","2","3","4","5","6","7"))
            only={"2":"muse","3":"duet","4":"pickle","5":"keyring","6":"bird","7":"all"}.get(choice)
        selected = list(SINGLES) if only == "all" else ([only] if only else list(DEFAULT_CONNECT))
        if "muse" in selected:
            binary=shutil.which("musegadget") if sys.platform.startswith("linux") else None
            available=binary and os.path.isabs(binary) and os.path.isfile(binary)
            if available:
                print("이미 페어링한 기기에 한해 직접 호출 가능  "+repr(binary))
            message="Muse  [1] 로컬 준비  [2] 기존 HTTPS 커넥터"
            mode=_choice(message+("  [3] 위 기기 사용" if available else "")+"  (기본 1)",
                         ("","1","2","3") if available else ("","1","2"))
            if mode=="2":
                options["muse_host"]=_hostname("Muse")
            elif mode=="3":
                options["muse_gadget"]=binary
            else:
                print("앱에 로그인한 뒤 HTTPS 커넥터 또는 페어링된 Linux 기기를 연결해야 답변을 받습니다.")
        if "duet" in selected:
            print("Duet의 구독 사용 승인 상태는 바꾸지 않습니다. 신규 설정은 전송이 차단됩니다.")
            if _choice("Duet  [1] 로컬 준비  [2] 기존 HTTPS 커넥터  (기본 1)",("","1","2"))=="2":
                options["duet_host"]=_hostname("Duet")
        for extra_name, label in (("pickle","Pickle"),("keyring","Keyring"),("bird","Bird")):
            if extra_name in selected:
                if _choice(f"{label}  [1] 로컬 준비  [2] 기존 HTTPS 커넥터  (기본 1)",("","1","2"))=="2":
                    options[extra_name+"_host"]=_hostname(label)
    except EOFError:
        raise SystemExit("입력이 종료되어 시작하지 않았습니다.") from None
    return only


def prepare_providers(paths, plan, cache, *, relocate=None):
    for name,path in paths.items():
        env,port,worker,setup,_,_=plan[name]
        # These two pinned connectors predate path migration. Preserve custom launchers.
        if relocate is not None and name in ("muse", "duet"):
            product = PRODUCTS[name]
            fragment = Path(env[product.upper()+"_HOME"]) / "omp.json"
            if os.path.lexists(fragment):
                command = _command(path, "config.py", cache) + ["omp"]
                spec = json.loads(subprocess.check_output(command, cwd=path, env=env, timeout=10))
                _save_launcher(relocate, fragment, product, spec)
        cmd=_command(path,"connect.py",cache)+["--prepare",*setup]
        try:
            result=subprocess.run(cmd,cwd=path,env=env,stdin=subprocess.DEVNULL,timeout=25)
        except subprocess.TimeoutExpired:
            raise SystemExit(f"{name} 준비 시간이 초과됐습니다.") from None
        if result.returncode:
            raise SystemExit(f"{name} 설정을 확인하세요. 아직 서버를 시작하지 않았습니다.")


def launch(api,home,only,parent,fetch,prepare,open,wizard,**options):
    from sources import resolve_sources,SourceError
    if wizard:
        only=guide(only,options)
    names=list(SINGLES) if only=="all" else ([only] if only else list(DEFAULT_CONNECT))
    hosts=[(n,options.get(n+"_host")) for n in SINGLES if options.get(n+"_host")]
    if ((options.get("muse_gadget") and (options.get("muse_host") or "muse" not in names)) or
            len({h.lower() for _,h in hosts}) != len(hosts) or
            any(n not in names for n,_ in hosts)):
        raise SystemExit("서비스마다 다른 도메인을 사용하고 Muse 기기와 커넥터 중 하나만 선택하세요.")
    try:
        paths=resolve_sources(parent.expanduser().absolute(),names,fetch)
    except SourceError as exc:
        raise SystemExit(str(exc)) from None
    print("1/3  실행할 소스 확인 완료  ·  "+", ".join(names),flush=True)
    api.init(home)
    plan=_plan(api,home,names,options)
    with ExitStack() as stack:
        cache=stack.enter_context(tempfile.TemporaryDirectory(dir=home))
        prepare_providers(paths, plan, cache)
        _write_fragment(api,home)
        print("2/3  로컬 설정 완료  ·  계정으로 보낸 작업 없음",flush=True)
        if any(name in DEVICE_MODELS for name in names):
            print("설정에서 꺼진 Pickle·Keyring·Bird는 이번 연결에서만 활성화됩니다. "
                  "doctor와 serve에서도 사용하려면 config.json의 해당 모델에 enabled를 true로 설정하세요.", flush=True)
        if open:
            for name in names:
                with suppress(OSError,webbrowser.Error):
                    webbrowser.open_new_tab(LINKS[name])
                print(f"{name}  {LINKS[name]}")
        if prepare:
            return {"prepared":names,"started":False,"account_verified":False}
        children={}
        for name,path in paths.items():
            env,port,worker,_,serve,script=plan[name]
            children[name]=_run(stack,path,env,serve,cache,port,worker,script)
        for name,status in api.doctor(home,targets=names).items():
            require(status["owner_api"],name+"_local_check_failed")
            message = "계정 응답 미확인"
            if status.get("billing") == "blocked":
                message = "구독 보호로 전송 차단"
            elif status.get("error"):
                message = f"작업자 준비 안 됨 ({status['error']})"
            print(f"{name}  로컬 API 확인  ·  {message}", flush=True)
        print("3/3  Bot Hub 시작  ·  종료 Ctrl+C", flush=True)
        for name in names:
            print(f"{name} 연결 확인  python3 -B bothub.py doctor --only {name}", flush=True)
        if options.get("muse_host"):
            print("Muse에 등록할 서비스  https://"+options["muse_host"].lower())
            print("커넥터 등록 후 Muse에 요청할 문구")
            print("Musemation에서 reserve를 한 번 호출해. 작업이 없으면 멈춰. 있다면 받은 id와 ticket으로 "
                  "receive 후 한 건만 처리하고 같은 id와 ticket으로 report해. 다른 도구를 쓰거나 키를 표시하지 마.")
        if "muse" in names:
            print("Muse 연결 후에만 한도 사용 테스트  python3 bothub.py verify muse --key check-"
                  +secrets.token_hex(6),flush=True)
        return api.start(home,None,providers=children)


def manual_check(model,parent,fetch,open):
    """A fresh, disposable loopback bridge. Cannot access the user's live queues."""
    from sources import resolve_sources,SourceError
    require(model=="muse","manual_muse_only")
    if not sys.stdin.isatty():
        raise SystemExit("개인 단말의 터미널에서 직접 실행하세요.")
    try:
        path=resolve_sources(parent,["muse"],fetch)["muse"]
    except SourceError as exc:
        raise SystemExit(str(exc)) from None
    with ExitStack() as stack:
        temp=Path(stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        cache=stack.enter_context(tempfile.TemporaryDirectory(dir=temp))
        state=temp/"state"
        env={"HOME":str(temp),"MUSEMATION_HOME":str(state),"LC_ALL":"C.UTF-8"}
        with socket.socket() as a,socket.socket() as b:
            for s in (a,b):
                s.bind(("127.0.0.1",0))
            port,worker=a.getsockname()[1],b.getsockname()[1]
        init=_command(path,"server.py",cache)+["init"]
        try:
            subprocess.run(init,cwd=path,env=env,check=True,timeout=15,
                           stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL)
        except subprocess.SubprocessError:
            raise SystemExit("임시 저장소를 준비하지 못했습니다.") from None
        _run(stack,path,env,["--port",str(port),"--worker-port",str(worker)],cache,port,worker)
        owner={"enabled":True,"port":port,"key_file":str(state/"owner.key")}
        target={"port":worker,"key_file":str(state/"musemation.key")}
        hub=Hub(temp/"manual.db",Routes({"muse":owner}),create=True)
        def exchange(operation,data):
            status,value=remote(target,"/work/"+operation,data)
            require(status==200,"web_check_interrupted")
            return value
        key=secrets.token_hex(16)
        prompt,expected=challenge(model,key)
        job,_=hub.submit("owner",key,{"model":model,"prompt":prompt,"workspace":"none","ttl_seconds":600})
        hub.step(model)
        offer=exchange("reserve",{})
        require(offer.get("available") is True,"no_check_job")
        proof={k:offer[k] for k in ("id","ticket")}
        task=exchange("receive",proof)
        require(task["id"]==offer["id"] and task["workspace"]=="none" and task["input"]==prompt,
                "wrong_check_job")
        print("Muse 웹 수동 확인  ·  자동 연결이나 과금 검증으로 기록하지 않습니다.")
        print("1. https://muse.ai/ 에서 새 사이드 채팅을 여세요. 전송하면 Muse 한도가 사용됩니다.")
        if open:
            with suppress(OSError,webbrowser.Error):
                webbrowser.open_new_tab(LINKS["muse"])
        print("2. 아래 한 줄만 대화에 보내세요. 비밀번호와 인증번호를 여기에 입력하지 마세요.")
        print("\n"+task["input"]+"\n")
        print("3. 응답 중 BH-로 시작하는 한 줄을 10분 안에 붙여넣으세요. 취소는 Ctrl+C입니다.",flush=True)
        if not select.select([sys.stdin],[],[],max(0,task["deadline"]-time.time()))[0]:
            raise SystemExit("시간이 지났습니다. 임시 작업을 끝냅니다.")
        response=sys.stdin.readline(64).strip()
        require(re.fullmatch(r"BH-[A-F0-9]{10}-[0-9]{2,3}",response),"unexpected_response_format")
        exchange("report",{**proof,"outcome":"completed","output":response})
        hub.step(model)
        item=hub.get("owner",job["id"])
        require(item["state"]=="completed" and item.get("output")==response,"web_check_incomplete")
        return {"id":job["id"],"model":model,"state":"completed","method":"manual_web_relay",
                "verification":"matched" if item["output"]==expected else "mismatch",
                "automatic_connection":False,"account_identity_verified":False,"billing_verified":False}
