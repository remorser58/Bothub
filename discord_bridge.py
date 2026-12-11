"""Private, outbound-only Discord channel bridge. No model or user token of its own."""
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import sys
import threading
import time

from core import HINTS, NAMES, FINAL, Problem, require, digest, fingerprint, visible
from discord_http import DiscordHTTP, DiscordError
import discord_setup

DISCORD_EPOCH=1420070400000
PAGE=100
MAX_AGE=600
SAFE_ERRORS={
    "duet_credit_source_unverified":"Duet 전용 크레딧만 쓴다고 확인할 수 없어 전송을 차단했습니다.",
    "duet_consent_unbound":"Duet 과금 동의 상태를 검증할 수 없어 요청을 차단했습니다.",
    "not_configured":"이 대상은 허브에서 비활성 상태입니다.",
    "route_paused":"이 대상은 일시 정지되었습니다.",
    "wrong_provider":"서버가 선택한 경로와 다릅니다.",
    "queue_full":"대기열이 가득 찼습니다.",
    "preflight_unavailable":"이 대상의 로컬 서버 연결을 확인하세요.",
}


def ident(value):
    return isinstance(value,str) and bool(re.fullmatch("[1-9][0-9]{0,19}",value)) and int(value)<2**64


def scope(bot):
    value=[bot.bot_id,bot.guild_id,bot.channel_id,bot.owner_id,sorted(bot.models)]
    return hashlib.sha256(json.dumps(value).encode()).hexdigest()


def parse(bot,msg):
    """Ignore non-owner messages before reading their text. Require a leading mention."""
    author=msg.get("author")
    if (not isinstance(author,dict) or author.get("id")!=bot.owner_id or author.get("bot")
        or author.get("system") or msg.get("webhook_id") or msg.get("application_id")
        or msg.get("channel_id")!=bot.channel_id or msg.get("guild_id",bot.guild_id)!=bot.guild_id
        or msg.get("edited_timestamp") or type(msg.get("type")) is not int
        or msg["type"] not in (0,19) or msg.get("message_snapshots")):
        return
    body=msg.get("content")
    if not isinstance(body,str) or len(body)>4000 or "\x00" in body:
        return
    match=re.fullmatch(r"<@!?"+re.escape(bot.bot_id)+r">(?:\s+(.+))?",body.strip(),re.S)
    mentions=msg.get("mentions")
    if not match or not isinstance(mentions,list) or not any(
            isinstance(m,dict) and m.get("id")==bot.bot_id for m in mentions):
        return
    raw=(match[1] or "").strip()
    if msg.get("attachments") or msg.get("sticker_items"):
        return "help","첨부 파일을 전송하지 않았습니다. 텍스트로만 요청하세요."
    if not raw or raw.lower()=="help":
        return "help",""
    if raw.lower()=="status":
        return "status",""
    fields=raw.split(maxsplit=1)
    name=NAMES.get(fields[0].lower())
    if name:
        if name not in bot.models or len(fields)!=2:
            return "help","대상 또는 요청을 확인하세요."
        return name,fields[1]
    if len(bot.models)==1:
        return bot.models[0],raw
    return "help","대상을 먼저 지정하세요."


def parts(label,body):
    # Discord clients count UTF-16 code units. Keep an allowance for the prefix.
    chunks=[]
    current=[]
    count=0
    for char in body.strip():
        width=2 if ord(char)>0xffff else 1
        if count+width>1860:
            chunks.append("".join(current))
            current=[]
            count=0
        current.append(char)
        count+=width
    if current:
        chunks.append("".join(current))
    require(chunks and len(chunks)<=40,"invalid_discord_output")
    return [f"[{label} {i}/{len(chunks)}] "+v+("\n[계속]" if i<len(chunks) else "")
            for i,v in enumerate(chunks,1)]


def verify_bot(bot,http):
    me=http.me()
    require(me.get("bot") is True and me.get("id")==bot.bot_id,"discord_wrong_bot")
    channel=http.channel(bot.channel_id)
    require(channel.get("id")==bot.channel_id and channel.get("guild_id")==bot.guild_id
            and type(channel.get("type")) is int and channel.get("type")==0,"discord_wrong_channel")
    return channel


class Journal:
    """Each bot has one writer. No transaction spans a Discord or Bot Hub call."""
    def __init__(self,folder,bot,create=True):
        self.path=Path(folder)/(bot.bot_id+".sqlite3")
        self.scope=scope(bot)
        if create and not os.path.lexists(self.path):
            self.path.touch(mode=0o600,exist_ok=False)
        st=self.path.lstat()
        self.inode=(st.st_dev,st.st_ino)
        with self.tx() as db:
            if create:
                db.execute("CREATE TABLE IF NOT EXISTS cursor(scope TEXT PRIMARY KEY, last TEXT)")
                db.execute("""CREATE TABLE IF NOT EXISTS events(
                    mid TEXT PRIMARY KEY, scope TEXT, model TEXT, state TEXT,
                    prompt TEXT, fingerprint TEXT, job TEXT, output TEXT, part INTEGER DEFAULT 0,
                    sent TEXT, error TEXT, touched INTEGER)""")
                db.execute("CREATE INDEX IF NOT EXISTS pending ON events(scope,state,touched)")
                # A crash before a receipt is not evidence it is safe to resend.
                db.execute("""UPDATE events SET state='held',error='unconfirmed_'||state,
                              prompt=NULL WHERE state IN ('submitting','posting')""")

    @contextmanager
    def tx(self):
        st=self.path.lstat()
        require(stat.S_ISREG(st.st_mode) and st.st_uid==os.getuid() and st.st_nlink==1
                and not st.st_mode&0o077 and (st.st_dev,st.st_ino)==self.inode,
                "discord_unsafe_database")
        db=sqlite3.connect(self.path.absolute().as_uri()+"?mode=rw",uri=True,timeout=5)
        db.row_factory=sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def position(self):
        with self.tx() as db:
            row=db.execute("SELECT last FROM cursor WHERE scope=?",(self.scope,)).fetchone()
            return row[0] if row else None

    def ingest(self,last,batch):
        require(ident(last),"discord_invalid_cursor")
        with self.tx() as db:
            db.executemany("""INSERT OR IGNORE INTO events(mid,scope,model,state,prompt,touched)
                         VALUES (?,?,?,'queued',?,?)""",
                         [(mid,self.scope,name,text,time.time_ns()) for mid,name,text in batch])
            db.execute("INSERT OR REPLACE INTO cursor VALUES(?,?)",(self.scope,last))

    def pull(self):
        with self.tx() as db:
            return [dict(r) for r in db.execute("""SELECT * FROM events WHERE scope=?
                AND state IN ('queued','waiting','reply','confirm') ORDER BY touched,rowid LIMIT 12""",
                (self.scope,))]

    def move(self,row,state,**values):
        fields={"state":state,"touched":time.time_ns(),**values}
        assignments=",".join(k+"=?" for k in fields)
        with self.tx() as db:
            updated=db.execute("UPDATE events SET "+assignments+" WHERE mid=? AND scope=? AND state=?",
                               (*fields.values(),row["mid"],self.scope,row["state"])).rowcount
            require(updated==1,"discord_stale_event")
        row.update(fields)

    def summary(self):
        with self.tx() as db:
            counts=dict(db.execute("SELECT state,count(*) FROM events WHERE scope=? GROUP BY state",
                                   (self.scope,)))
            held=[dict(r) for r in db.execute("""SELECT mid,model,job,error,part,sent FROM events
                       WHERE scope=? AND state='held' ORDER BY touched DESC LIMIT 25""",(self.scope,))]
            for row in held:
                if row["error"] in HINTS:
                    row["message"]=HINTS[row["error"]]  # what to do about this held message
            old=db.execute("SELECT count(*) FROM events WHERE scope<>? AND state<>'done'",
                           (self.scope,)).fetchone()[0]
            return {"states":counts,"held":held,"previous_config_unfinished":old}


def age(mid):
    return time.time()-(((int(mid)>>22)+DISCORD_EPOCH)/1000)


class Bridge:
    def __init__(self,bot,http,store,call):
        self.bot,self.http,self.store,self.call=bot,http,store,call
        self.channel=bot.channel_id

    def begin(self):
        channel=verify_bot(self.bot,self.http)
        if self.store.position() is not None:
            return
        latest=self.http.messages(self.channel,limit=1)
        if latest:
            last=latest[0].get("id")
            require(latest[0].get("channel_id")==self.channel,"discord_wrong_channel")
        else:
            # Missing history permissions may also return an empty page. Never backfill.
            last=str((int(time.time()*1000)-DISCORD_EPOCH)<<22)
            if ident(channel.get("last_message_id")):
                last=str(max(int(last),int(channel["last_message_id"])))
        self.store.ingest(last,[])

    def scan(self):
        last=self.store.position()
        require(ident(last),"discord_not_initialized")
        page=self.http.messages(self.channel,after=last,limit=PAGE)
        require(all(ident(m.get("id")) and m.get("channel_id")==self.channel for m in page),
                "discord_bad_page")
        batch=[]
        cursor=int(last)
        for m in sorted(page,key=lambda v:int(v["id"])):
            mid=m["id"]
            if int(mid)<=cursor:
                continue
            cursor=int(mid)
            command=parse(self.bot,m)
            if command and -60<=age(mid)<=MAX_AGE:
                batch.append((mid,*command))
        if cursor>int(last):
            self.store.ingest(str(cursor),batch)

    def reply(self,row,text):
        require(isinstance(text,str) and 0<len(text.encode())<=65536 and text.strip(),
                "discord_empty_result")
        if self.bot.token in text:
            text="보호된 인증 정보가 포함된 응답을 차단했습니다."
        self.store.move(row,"reply",prompt=None,output=text)

    def submit(self,row):
        model=row["model"]
        if age(row["mid"])>MAX_AGE:
            return self.store.move(row,"held",prompt=None,error="stale_request")
        if model=="help":
            example=("멘션 뒤에 "+"/".join(self.bot.models)+" 중 하나와 요청을 적으세요."
                     if len(self.bot.models)>1 else "멘션 뒤에 "+self.bot.models[0]+"에 보낼 요청을 적으세요.")
            return self.reply(row,(row["prompt"]+"\n"+example+" 연결 확인은 status").strip())
        if model=="status":
            status=self.call("hub_status",{})
            lines=[]
            for name in self.bot.models:
                item=status[name]
                check="꺼짐" if not item["configured"] else ("일시 정지" if item["paused"] else "설정됨")
                if name=="duet" and check=="설정됨":
                    check+=" · 전송 전 과금 정책 검사, 기본 차단"
                lines.append(name+" · "+check)
            return self.reply(row,"\n".join(lines)+"\n서버 설정 기준입니다. 로그인과 한도는 별도로 확인하세요.")
        require(model in self.bot.models,"discord_wrong_model")
        if self.bot.token in row["prompt"]:
            return self.reply(row,"인증 정보가 포함된 요청을 차단했습니다.")
        request={"model":model,"prompt":row["prompt"],"role":"worker","workspace":"none",
                 "ttl_seconds":1800}
        self.store.move(row,"submitting",fingerprint=fingerprint(request),prompt=None)
        try:
            job=self.call("hub_delegate",{"key":self.key(row["mid"]),**request})
        except Problem as exc:
            if exc.code in SAFE_ERRORS:
                return self.reply(row,SAFE_ERRORS[exc.code])
            return self.store.move(row,"held",prompt=None,error="hub_submission_unconfirmed")
        self.validate_job(row,job)
        self.store.move(row,"waiting",prompt=None,job=job["id"])

    @staticmethod
    def validate_job(row,job):
        require(isinstance(job,dict) and job.get("sender")=="owner" and job.get("role")=="worker"
                and job.get("model")==row["model"] and job.get("workspace")=="none"
                and isinstance(job.get("id"),str) and re.fullmatch(
                "[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",job["id"])
                and (not row["job"] or job["id"]==row["job"])
                and isinstance(job.get("state"),str)
                and job["state"] in FINAL | {"queued","sending","running"},"discord_job_mismatch")

    def poll(self,row):
        job=self.call("hub_result",{"id":row["job"],"wait":0})
        self.validate_job(row,job)
        if job["state"]=="completed":
            return self.reply(row,job.get("output"))
        if job["state"] in FINAL:
            return self.reply(row,"처리 중단 · "+job["state"]+" · 같은 요청을 다시 보내기 전에 상태를 확인하세요.")
        self.store.move(row,"waiting")

    def post(self,row):
        chunk=parts(row["model"],row["output"])[row["part"]]
        nonce=hashlib.sha256(f"{self.store.scope}/{row['mid']}/{row['part']}".encode()).hexdigest()[:24]
        self.store.move(row,"posting")
        try:
            receipt=self.http.post(self.channel,row["mid"],chunk,nonce)
        except DiscordError as exc:
            if exc.code=="discord_rate_limited" and not exc.uncertain:
                self.store.move(row,"reply")
            else:
                self.store.move(row,"held",error="unconfirmed_posting" if exc.uncertain else exc.code)
            raise
        if not isinstance(receipt,dict) or not ident(receipt.get("id")):
            return self.store.move(row,"held",error="unconfirmed_posting")
        self.store.move(row,"confirm",sent=receipt["id"])

    def confirm(self,row,mid=None):
        sent=mid or row["sent"]
        require(ident(sent),"discord_missing_receipt")
        result=self.http.message(self.channel,sent)
        chunks=parts(row["model"],row["output"])
        author=result.get("author") or {}
        origin=result.get("message_reference") or {}
        require(result.get("id")==sent and result.get("channel_id")==self.channel
                and author.get("id")==self.bot.bot_id and author.get("bot") is True
                and origin.get("message_id")==row["mid"] and origin.get("channel_id",self.channel)==self.channel
                and result.get("content")==chunks[row["part"]],"discord_receipt_mismatch")
        if row["part"]+1==len(chunks):
            self.store.move(row,"done",sent=sent,output=None,error=None)
        else:
            self.store.move(row,"reply",part=row["part"]+1,sent=None,error=None)

    def key(self,mid):
        return "discord."+self.bot.bot_id+"."+mid

    def recover(self,hub,mid):
        """Reattach one committed job without calling any network or inference endpoint."""
        require(ident(mid),"discord_invalid_id")
        with self.store.tx() as db:
            record=db.execute("SELECT * FROM events WHERE mid=? AND scope=?",(mid,self.store.scope)).fetchone()
        require(record and record["state"]=="held" and record["error"] in
                ("unconfirmed_submitting","hub_submission_unconfirmed"),"discord_not_an_uncertain_submission")
        row=dict(record)
        with hub.tx(write=False) as db:
            matched=db.execute("SELECT * FROM jobs WHERE sender='owner' AND idem=? AND fingerprint=?",
                               (digest(self.key(mid)),row["fingerprint"])).fetchone()
            require(matched,"discord_no_matching_job")
            job=visible(matched)
        self.validate_job(row,job)
        self.store.move(row,"waiting",error=None,job=job["id"])
        return {"recovered":True,"job":job["id"],"submitted":False}

    def reconcile(self,mid,sent):
        require(ident(mid) and ident(sent),"discord_invalid_id")
        with self.store.tx() as db:
            record=db.execute("SELECT * FROM events WHERE mid=? AND scope=?",(mid,self.store.scope)).fetchone()
        require(record and record["state"]=="held" and record["error"]=="unconfirmed_posting",
                "discord_not_an_uncertain_post")
        self.confirm(dict(record),sent)
        return {"verified":True,"message":mid,"receipt":sent}

    def process(self,stop=None):
        for row in self.store.pull():
            if stop is not None and stop.is_set():
                return
            try:
                if row["state"]=="queued":
                    self.submit(row)
                if stop is not None and stop.is_set():
                    return
                if row["state"]=="waiting":
                    self.poll(row)
                if stop is not None and stop.is_set():
                    return
                if row["state"]=="reply":
                    self.post(row)
                if row["state"]=="confirm":
                    if stop is not None and stop.is_set():
                        return
                    self.confirm(row)
                    break  # One Discord write per bot per cycle.
            except DiscordError as exc:
                if exc.code=="discord_not_found" and row["state"]=="confirm":
                    self.store.move(row,"held",error="reply_no_longer_visible")
                raise
            except Problem as exc:
                if exc.code=="connection_or_reply_unconfirmed" and row["state"] in ("queued","waiting"):
                    raise
                self.store.move(row,"held",prompt=None,error="discord_validation_failed")


def show(bot,event,**fields):
    # An event that is an error code carries its next step for the person reading the log.
    hint=HINTS.get(event)
    print(json.dumps({"bot":bot.bot_id,"event":event,**({"message":hint} if hint else {}),**fields},
                     ensure_ascii=False),file=sys.stderr,flush=True)


def listen(bridge,stop,interval):
    ready=False
    delay=interval
    while not stop.is_set():
        try:
            if not ready:
                bridge.begin()
                show(bridge.bot,"listening",models=bridge.bot.models)
                ready=True
            if stop.is_set():
                return
            bridge.scan()
            if not stop.is_set():
                bridge.process(stop)
            delay=interval
        except DiscordError as exc:
            if exc.code in ("discord_unauthorized","discord_forbidden","discord_invalid_token"):
                show(bridge.bot,exc.code)
                return
            delay=max(exc.retry_after,min(60,2*delay)) if exc.retry_after else min(60,2*delay)
            show(bridge.bot,exc.code,delay=delay)
        except Problem as exc:
            if exc.code!="connection_or_reply_unconfirmed":
                show(bridge.bot,exc.code)
                return
            delay=min(60,2*delay)
            show(bridge.bot,"hub_offline",delay=delay)
        except Exception:
            show(bridge.bot,"internal_error")
            return
        stop.wait(delay)


def register(commands):
    sub=commands.add_parser("discord",help="개인 Discord 봇 연결과 배달 확인")
    group=sub.add_subparsers(dest="action",required=True)
    for entry in ("setup","guide","doctor","status"):
        group.add_parser(entry)
    run=group.add_parser("run",help="허용한 채널에서 새 소유자 멘션을 받습니다.")
    run.add_argument("--interval",type=int,default=3,choices=range(2,61),metavar="SECONDS")
    recover=group.add_parser("recover",help="허브 기록에서 원본 요청을 찾아 결과 추적을 재개합니다.")
    recover.add_argument("bot_id")
    recover.add_argument("message_id")
    rec=group.add_parser("reconcile",help="재전송 없이 답변 ID를 확인합니다.")
    for name in ("bot_id","message_id","reply_id"):
        rec.add_argument(name)


def execute(api,home,action,**args):
    if action=="guide":
        return discord_setup.guide()
    if action=="setup":
        return discord_setup.setup(home)
    bots=discord_setup.load(home)
    folder=home/"discord"
    def call(command,values):
        return api.call(home,"owner",command,values)
    if action=="doctor":
        status=call("hub_status",{})
        result=[]
        for bot in bots:
            http=DiscordHTTP(bot.token)
            try:
                verify_bot(bot,http)
                messages=http.messages(bot.channel_id,limit=1)
                result.append({"bot":bot.bot_id,"identity_and_channel":True,"history_observed":bool(messages),
                               "configured_routes":[m for m in bot.models if status[m]["configured"]],
                               "write_tested":False,"inference_tested":False})
            except (Problem,DiscordError) as exc:
                result.append({"bot":bot.bot_id,"error":exc.code,
                               **({"message":HINTS[exc.code]} if exc.code in HINTS else {})})
        return {"bots":result,"discord_checks_ok":all("error" not in row for row in result)}
    if action=="status":
        return {"bots":{bot.bot_id:Journal(folder,bot,False).summary()
                if (folder/(bot.bot_id+".sqlite3")).exists() else {"started":False} for bot in bots}}
    with api.exclusive(folder,"discord_already_running"):
        if action in ("recover","reconcile"):
            bot=next((b for b in bots if b.bot_id==args["bot_id"]),None)
            require(bot is not None,"discord_unknown_bot")
            if action=="recover":
                hub,_,_=api.load(home)
                return Bridge(bot,None,Journal(folder,bot),call).recover(hub,args["message_id"])
            http=DiscordHTTP(bot.token)
            try:
                verify_bot(bot,http)
                return Bridge(bot,http,Journal(folder,bot),call).reconcile(args["message_id"],args["reply_id"])
            except DiscordError as exc:
                raise Problem(503,exc.code) from None
        call("hub_status",{})
        stop=threading.Event()
        threads=[]
        for bot in bots:
            bridge=Bridge(bot,DiscordHTTP(bot.token),Journal(folder,bot),call)
            threads.append(threading.Thread(target=listen,args=(bridge,stop,args["interval"]),daemon=True))
        try:
            for t in threads:
                t.start()
            while any(t.is_alive() for t in threads):
                time.sleep(.4)
            raise Problem(503,"discord_listeners_stopped")
        finally:
            stop.set()
            until=time.monotonic()+22
            for t in threads:
                if t.ident is not None:
                    t.join(max(0,until-time.monotonic()))
