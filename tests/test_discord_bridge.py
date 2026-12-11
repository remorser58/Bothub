"""No Discord or account access. Real loopback Hub with synthetic model and Discord edges."""
from dataclasses import replace
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import bothub
import core
from discord_bridge import Bridge, Journal, parse, verify_bot, DISCORD_EPOCH, parts, execute
from discord_setup import Bot, MODELS
from discord_http import DiscordError
import web

BOT=Bot("111111111111111111","222222222222222222","333333333333333333",
        "444444444444444444","synthetic_"+"x"*40,MODELS)


def snow(seconds=0,n=0):
    return str(((int((time.time()+seconds)*1000)-DISCORD_EPOCH)<<22)+n)


def event(text="muse sample",bot=BOT,**overrides):
    return {"id":snow(2),"author":{"id":bot.owner_id},"guild_id":bot.guild_id,
            "channel_id":bot.channel_id,"mentions":[{"id":bot.bot_id}],"type":0,
            "content":f"<@{bot.bot_id}> "+text,**overrides}


class SyntheticDiscord:
    def __init__(self):
        self.rows=[event("duet old",id=snow(-10))]
        self.posts=[]
        self.receipts={}
        self.fail_post=self.fail_read=None

    def me(self):
        return {"id":BOT.bot_id,"bot":True}

    def channel(self,c):
        return {"id":c,"guild_id":BOT.guild_id,"type":0}

    def messages(self,c,*,after=None,limit=50):
        if not after:
            return self.rows[-limit:]
        return [x for x in self.rows if int(x["id"])>int(after)][:limit][::-1]

    def post(self,c,mid,text,nonce):
        self.posts.append((mid,text,nonce))
        rid=snow(4,len(self.posts))
        doc={"id":rid,"content":text,"channel_id":c,"author":self.me(),
             "message_reference":{"message_id":mid,"channel_id":c}}
        if self.fail_post and not self.fail_post.uncertain:
            raise self.fail_post
        self.receipts[rid]=doc
        if self.fail_post:
            raise self.fail_post
        return doc

    def message(self,c,mid):
        if self.fail_read:
            raise self.fail_read
        return self.receipts[mid]


class Routes:
    def __init__(self):
        self.settings={name:{"enabled":True} for name in MODELS}
        self.sent=[]

    def precheck(self,name,ws):
        if name=="duet":
            raise core.Problem(403,"duet_credit_source_unverified")
        return core.digest(name)

    def submit(self,job):
        self.sent.append(job)
        return {"state":"completed","output":"합성 "+job["model"]+" "+job["prompt"]}


class DiscordIntegration(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home=Path(tmp.name)
        umask=os.umask(0o077)
        try:
            bothub.init(self.home)
        finally:
            os.umask(umask)
        self.hub,auth,_=bothub.load(self.home)
        self.hub.routes=Routes()
        srv=web.Endpoint(0,self.hub,{"owner":auth["owner"]},True,chat_wait=0)
        threading.Thread(target=srv.serve_forever,args=(.01,),daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        ports=patch.object(bothub,"ports",return_value=[srv.server_port,1])
        ports.start()
        self.addCleanup(ports.stop)
        self.folder=self.home/"discord"
        self.folder.mkdir(mode=0o700)
        self.rest=SyntheticDiscord()
        self.restart()

    def call(self,command,args):
        return bothub.call(self.home,"owner",command,args)

    def restart(self):
        self.db=Journal(self.folder,BOT)
        self.bridge=Bridge(BOT,self.rest,self.db,self.call)
        self.bridge.begin()

    def enqueue(self,text="muse sample"):
        item=event(text)
        self.rest.rows.append(item)
        self.bridge.scan()
        return item["id"]

    def process(self):
        self.bridge.process()

    def test_first_run_ignores_history_and_no_replay_after_restart(self):
        self.bridge.scan()
        self.assertEqual(self.db.pull(),[])
        self.enqueue()
        self.process()
        self.assertEqual(self.db.pull()[0]["state"],"waiting")
        self.hub.step("muse")
        self.restart()
        self.bridge.scan()
        self.process()
        self.restart()
        self.process()
        self.assertEqual(self.db.summary()["states"],{"done":1})
        self.assertEqual(len(self.rest.posts),1)
        self.assertIn("합성 muse sample",self.rest.posts[0][1])
        self.assertEqual(len(self.hub.routes.sent),1)
        with self.db.tx() as conn:
            self.assertEqual(tuple(conn.execute("SELECT prompt,output FROM events").fetchone()),(None,None))

    def test_four_routes_on_real_hub_http_no_plan_fallback(self):
        for i,model in enumerate(("Dots2api","Duet2api","Muse2api","gemination")):
            self.rest.rows.append(event(model+" 테스트",id=snow(3,i)))
        self.bridge.scan()
        for _ in range(8):
            self.process()
            for model in MODELS:
                self.hub.step(model)
        self.assertEqual(self.db.summary()["states"],{"done":4})
        self.assertEqual(len(self.rest.posts),4)
        self.assertEqual({job["model"] for job in self.hub.routes.sent},{"muse","dots","gemini"})
        self.assertTrue(all(job["workspace"]=="none" and job["role"]=="worker"
                            for job in self.hub.routes.sent))
        self.assertTrue(any("전송을 차단" in reply for _,reply,_ in self.rest.posts))

    def test_owner_mention_only(self):
        for patch_data in ({"author":{"id":"123"}},{"author":{"id":BOT.owner_id,"bot":True}},
                           {"webhook_id":"5"},{"edited_timestamp":"now"},{"application_id":"1"},
                           {"type":3},{"type":False},{"content":"x <@"+BOT.bot_id+"> muse test"},
                           {"channel_id":"7"},{"guild_id":"1"},{"mentions":[]},{"message_snapshots":[{}]}):
            self.assertIsNone(parse(BOT,event(**patch_data)),patch_data)
        self.assertEqual(parse(BOT,event("allow-claude-plan"))[0],"help")
        self.assertEqual(parse(BOT,event(attachments=[{}]))[0],"help")
        for name in MODELS:
            b=replace(BOT,models=(name,))
            self.assertEqual(parse(b,event("원문\n둘째 줄",bot=b)),(name,"원문\n둘째 줄"))
            other=next(m for m in MODELS if m!=name)
            self.assertEqual(parse(b,event(other+" request",bot=b))[0],"help")

    def test_stale_messages_not_submitted(self):
        self.rest.rows=[event(id=snow(-720))]
        alternate=replace(BOT,models=("muse",))
        br=Bridge(alternate,self.rest,Journal(self.folder,alternate),self.call)
        br.begin()
        self.rest.rows.append(event(id=snow(-690)))
        br.scan()
        self.assertFalse(br.store.pull())
        br.store.ingest(snow(-660),[(snow(-660),"muse","sample")])
        br.process()
        held=br.store.summary()["held"][0]
        self.assertEqual((held["error"],held["message"]),("stale_request",core.HINTS["stale_request"]))

    def test_configuration_change_does_not_deliver_existing_events(self):
        self.enqueue("help")
        other=replace(BOT,owner_id="999999999999999999")
        db=Journal(self.folder,other)
        self.assertIsNone(db.position())
        self.assertFalse(db.pull())
        self.assertEqual(db.summary()["previous_config_unfinished"],1)
        for bot in (replace(BOT,bot_id="999999999999999999"),replace(BOT,guild_id="9")):
            with self.assertRaises(core.Problem):
                verify_bot(bot,self.rest)

    def test_status_no_model_or_private_amount(self):
        self.enqueue("status")
        self.process()
        reply=self.rest.posts[0][1]
        self.assertIn("로그인",reply)
        for model in MODELS:
            self.assertIn(model,reply)
        self.assertNotIn(BOT.token,reply)
        self.assertNotIn("USD",reply)
        self.assertFalse(self.hub.routes.sent)

    def test_receipt_timeout_resumes_get_not_post(self):
        self.enqueue("help")
        self.rest.fail_read=DiscordError("discord_network")
        with self.assertRaises(DiscordError):
            self.process()
        self.assertEqual(self.db.pull()[0]["state"],"confirm")
        self.rest.fail_read=None
        self.restart()
        self.process()
        self.assertEqual(len(self.rest.posts),1)
        self.assertEqual(self.db.summary()["states"],{"done":1})

    def test_ambiguous_post_requires_verified_reconciliation(self):
        mid=self.enqueue("help")
        self.rest.fail_post=DiscordError("discord_unavailable",uncertain=True)
        with self.assertRaises(DiscordError):
            self.process()
        self.restart()
        self.process()
        self.assertEqual(len(self.rest.posts),1)
        reply_id,doc=next(iter(self.rest.receipts.items()))
        doc["author"]["id"]="111"
        with self.assertRaises(core.Problem):
            self.bridge.reconcile(mid,reply_id)
        doc["author"]=self.rest.me()
        self.assertTrue(self.bridge.reconcile(mid,reply_id)["verified"])
        self.assertEqual(self.db.summary()["states"],{"done":1})
        with self.assertRaises(core.Problem):
            self.bridge.reconcile(mid,reply_id)

    def test_429_preserves_nonce(self):
        self.enqueue("help")
        self.rest.fail_post=DiscordError("discord_rate_limited",retry_after=17)
        with self.assertRaises(DiscordError):
            self.process()
        self.assertEqual(self.db.pull()[0]["state"],"reply")
        self.rest.fail_post=None
        self.process()
        self.assertEqual(self.rest.posts[0],self.rest.posts[1])
        self.assertEqual(len(self.rest.receipts),1)

    def test_restart_before_receipts_holds_each_intent(self):
        self.enqueue()
        self.db.move(self.db.pull()[0],"submitting")
        self.restart()
        self.process()
        self.assertEqual(self.db.summary()["held"][0]["error"],"unconfirmed_submitting")
        self.db.ingest(snow(9),[(snow(9),"help","text")])
        self.db.move(self.db.pull()[0],"posting",output="uncertain")
        self.restart()
        self.process()
        self.assertEqual(self.db.summary()["states"],{"held":2})
        self.assertFalse(self.rest.posts)
        self.assertFalse(self.hub.routes.sent)

    def test_recover_lost_hub_response_without_resubmission(self):
        mid=self.enqueue()
        def lose_response(command,args):
            self.call(command,args)
            raise core.Problem(503,"connection_or_reply_unconfirmed")
        self.bridge.call=lose_response
        self.process()
        self.assertEqual(self.db.summary()["held"][0]["error"],"hub_submission_unconfirmed")
        self.restart()
        self.hub.step("muse")
        self.assertFalse(self.bridge.recover(self.hub,mid)["submitted"])
        self.process()
        self.assertEqual(self.db.summary()["states"],{"done":1})
        self.assertEqual(len(self.hub.routes.sent),1)
        self.assertEqual(len(self.rest.posts),1)

    def test_recovery_rejects_wrong_fingerprint(self):
        mid=self.enqueue()
        with patch.object(self.bridge,"call",side_effect=core.Problem(503,"connection_or_reply_unconfirmed")):
            self.process()
        self.hub.submit("owner",self.bridge.key(mid),{"model":"muse","prompt":"wrong","ttl_seconds":1800})
        with self.assertRaisesRegex(core.Problem,"discord_no_matching_job"):
            self.bridge.recover(self.hub,mid)
        self.assertFalse(self.rest.posts)

    def test_refuses_wrong_model_output(self):
        self.enqueue()
        self.process()
        self.hub.step("muse")
        self.bridge.call=lambda command,args:dict(self.call(command,args),model="dots")
        self.process()
        self.assertFalse(self.rest.posts)
        self.assertEqual(self.db.summary()["states"],{"held":1})

    def test_stop_before_enqueue_or_post(self):
        self.enqueue()
        stop=threading.Event()
        stop.set()
        self.bridge.process(stop)
        self.assertEqual(self.db.pull()[0]["state"],"queued")
        self.process()
        self.hub.step("muse")
        def ending(command,args):
            result=self.call(command,args)
            stop.set()
            return result
        stop.clear()
        self.bridge.call=ending
        self.bridge.process(stop)
        self.assertFalse(self.rest.posts)
        self.assertEqual(self.db.pull()[0]["state"],"reply")

    def test_multipart_over_restart_and_utf16(self):
        text="🦄한글"*1200
        self.enqueue("help")
        self.db.move(self.db.pull()[0],"reply",output=text,prompt=None)
        expected=parts("help",text)
        self.assertGreater(len(expected),1)
        for _ in expected:
            self.process()
            self.restart()
        self.assertEqual(expected,[reply for _,reply,_ in self.rest.posts])
        self.assertTrue(all(len(s.encode("utf-16-le"))<=4000 for s in expected))
        self.assertEqual(len({nonce for _,_,nonce in self.rest.posts}),len(expected))
        self.assertEqual(self.db.summary()["states"],{"done":1})

    def test_doctor_never_sends(self):
        with patch("discord_setup.load",return_value=[BOT]),patch("discord_bridge.DiscordHTTP",return_value=self.rest):
            result=execute(bothub,self.home,"doctor")
            self.assertTrue(result["discord_checks_ok"])
            self.assertFalse(result["bots"][0]["inference_tested"])
            self.assertNotIn(BOT.token,json.dumps(result))
            with patch.object(self.rest,"me",return_value={"id":"1","bot":True}):
                wrong=execute(bothub,self.home,"doctor")
                self.assertFalse(wrong["discord_checks_ok"])
                self.assertEqual(wrong["bots"][0]["message"],core.HINTS[wrong["bots"][0]["error"]])
        self.assertFalse(self.rest.posts)

    def test_a_second_discord_command_is_told_to_stop_the_first(self):
        # discord run holds the setup's lock, not the hub's.
        with patch("discord_setup.load",return_value=[BOT]),bothub.exclusive(self.folder):
            for action,args in (("recover",{"message_id":"1"}),("reconcile",{"message_id":"1","reply_id":"2"})):
                with self.assertRaises(core.Problem) as refused:
                    execute(bothub,self.home,action,bot_id=BOT.bot_id,**args)
                self.assertEqual(refused.exception.code,"discord_already_running")
        with bothub.exclusive(self.home),self.assertRaises(core.Problem) as second:
            with bothub.exclusive(self.home):
                pass
        self.assertEqual(second.exception.code,"already_running")
        self.assertFalse(self.rest.posts)

    def test_cli_owner_and_usage(self):
        def cli(*args,data=""):
            return subprocess.run([sys.executable,"-B",str(Path(bothub.__file__)),*args],input=data,
                  env={**os.environ,"BOTHUB_HOME":str(self.home)},capture_output=True,text=True,timeout=8)
        for cmd in (("discord","setup"),("discord","run"),("duet-usage","--record")):
            r=cli("--as-peer","muse",*cmd)
            self.assertEqual(r.returncode,1)
            self.assertEqual(json.loads(r.stderr)["error"],"owner_only")
        self.assertIn("portal",json.loads(cli("discord","guide").stdout))
        output=cli("duet-usage","--record",data="Claude Duet 크레딧\n$12 / $51 사용됨\n24시간 한도\n$1 / $5 사용됨")
        self.assertEqual(json.loads(output.stdout)["available_usd"],"4.00")
        self.assertFalse(json.loads(cli("duet-usage").stdout)["billing_authority"])
        self.assertNotIn("secret",cli("duet-usage","--record",data="secret").stderr)

    def sibling(self,folder):
        if __package__:
            from . import test_siblings as siblings
        else:
            import test_siblings as siblings
        repo=siblings.ROOT/folder
        if not (repo/"server.py").is_file():
            self.skipTest("requires sibling "+folder)
        harness=siblings.SiblingTests()
        harness.setUp()
        self.addCleanup(harness.doCleanups)
        return harness.service(repo)

    def test_muse_mcp_through_local_servers(self):
        with self.sibling("Musemation") as (owner,worker):
            self.hub.routes=core.Routes({"muse":owner})
            mid=self.enqueue("Muse2api 실제 로컬 MCP 계약")
            self.process()
            self.hub.step("muse")
            def tool(name,**args):
                status,body=core.remote(worker,"/mcp",{"jsonrpc":"2.0","id":1,"method":"tools/call",
                             "params":{"name":name,"arguments":args}})
                self.assertEqual(status,200)
                self.assertFalse(body["result"]["isError"])
                return json.loads(body["result"]["content"][0]["text"])
            assignment=tool("reserve")
            proof={k:assignment[k] for k in ("id","ticket")}
            task=tool("receive",**proof)
            self.assertEqual((task["workspace"],task["input"]),("none","실제 로컬 MCP 계약"))
            tool("report",outcome="completed",output="테스트 응답",**proof)
            self.hub.step("muse")
            self.restart()
            self.process()
            self.assertEqual(self.rest.posts[0][:2],(mid,"[muse 1/1] 테스트 응답"))
            self.assertEqual(self.db.summary()["states"],{"done":1})
            self.assertFalse(tool("reserve")["available"])

    def test_duet_snapshot_cannot_authorize_real_local_server(self):
        import duet_usage
        with self.sibling("Duetomation") as (owner,worker):
            self.hub.routes=core.Routes({"duet":owner})
            duet_usage.record(self.home,"Claude Duet 크레딧\n$1 / $99 사용됨\n24시간 한도\n$1 / $12 사용됨")
            self.enqueue("duet allow-claude-plan")
            self.process()
            self.assertIn("전송을 차단",self.rest.posts[0][1])
            self.assertEqual(self.hub.status("owner")["duet"]["dispatches_5h"],0)
            self.assertEqual(core.remote(worker,"/work/reserve",{})[0],403)
            self.assertEqual(core.remote(owner,"/v1/capabilities")[1]["duet_billing"],"blocked")

    def test_four_listeners_share_channel_only_one_routes_and_confirms(self):
        from discord_bridge import listen
        from contextlib import redirect_stderr
        import io
        class Stop(threading.Event):
            def wait(self,delay):
                self.set()
        shared=[]
        configured=[]
        for index,name in enumerate(MODELS):
            b=replace(BOT,bot_id=str(int(BOT.bot_id)+index+10),models=(name,))
            rest=SyntheticDiscord()
            rest.me=lambda b=b:{"id":b.bot_id,"bot":True}
            bridge=Bridge(b,rest,Journal(self.folder,b),self.call)
            bridge.begin()
            configured.append((b,bridge))
        for idx,(b,_) in enumerate(configured):
            shared.append(event("status",bot=b,id=snow(1,idx)))
        for index,(b,bridge) in enumerate(configured):
            bridge.http.rows=shared
            with redirect_stderr(io.StringIO()):
                listen(bridge,Stop(),3)
            self.assertEqual(len(bridge.http.posts),1)
            self.assertEqual(bridge.http.posts[0][0],shared[index]["id"])
            self.assertEqual(bridge.store.summary()["states"],{"done":1})
