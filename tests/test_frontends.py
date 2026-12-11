"""Check HTTP, peer bindings, CLI and MCP using only temporary local endpoints."""
import http.client
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import bothub
import core
import web

ROOT=Path(__file__).resolve().parents[1]


class Stub:
    def __init__(self):
        self.settings={m:{"enabled":True} for m in core.PRODUCTS}
        self.sent=[]

    def binding(self,model):
        return core.digest(model)

    def precheck(self,model,ws):
        return self.binding(model)

    def submit(self,row):
        self.sent.append(row["model"])
        return {"state":"completed","output":"OK "+row["model"]}


class FrontEnds(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home=Path(temp.name)
        mode=os.umask(0o077)
        try:
            bothub.init(self.home)
        finally:
            os.umask(mode)
        self.hub,self.auth,_=bothub.load(self.home)
        self.hub.edges={"dots>muse","muse>duet","duet>dots"}
        self.hub.routes=Stub()
        self.o=web.Endpoint(0,self.hub,{"owner":self.auth["owner"]},True,chat_wait=0)
        self.p=web.Endpoint(0,self.hub,{n:self.auth[n] for n in ("dots","duet","muse")},False)
        for srv in (self.o,self.p):
            threading.Thread(target=srv.serve_forever,args=(.01,),daemon=True).start()
            self.addCleanup(srv.server_close)
            self.addCleanup(srv.shutdown)
        self.env={"HOME":str(self.home),"BOTHUB_HOME":str(self.home),"BOTHUB_PORT":str(self.o.server_port),
                  "BOTHUB_PEER_PORT":str(self.p.server_port),"LC_ALL":"C.UTF-8"}

    def http(self,path,data=None,actor="owner",server=None,status=200,key=None,extra=None):
        port=(server or (self.o if actor=="owner" else self.p)).server_port
        conn=http.client.HTTPConnection("127.0.0.1",port,timeout=5)
        headers={"Authorization":"Bearer "+self.auth[actor],"Content-Type":"application/json"}
        if key is not None:
            headers["Idempotency-Key"]=key
        headers.update(extra or {})
        try:
            conn.request("GET" if data is None else "POST",path,
                         data if data is None or type(data) is bytes else json.dumps(data).encode(),headers)
            response=conn.getresponse()
            raw=response.read()
            self.assertEqual(response.status,status,raw)
            if status>=400 or status==202:
                self.assertEqual(response.getheader("X-Should-Retry"),"false")
            return raw if raw.startswith(b"data:") else json.loads(raw) if raw else None
        finally:
            conn.close()

    def cli(self,*args,data="",expected=0):
        result=subprocess.run([sys.executable,"-B",str(ROOT/"bothub.py"),*args],input=data.encode(),
                              capture_output=True,env=self.env,timeout=12)
        self.assertEqual(result.returncode,expected,result.stderr)
        for key in self.auth.values():
            self.assertNotIn(key.encode(),result.stdout+result.stderr)
        return result.stdout.decode()

    def test_each_product_via_chat_with_buffered_replay(self):
        for m,alias in core.PRODUCTS.items():
            req={"model":alias,"messages":[{"role":"user","content":"안녕"}]}
            waiting=self.http("/v1/chat/completions",req,key=m,status=202)
            self.assertEqual(waiting["state"],"queued")
            self.hub.step(m)
            answer=self.http("/v1/chat/completions",req,key=m)
            self.assertEqual(answer["choices"][0]["message"]["content"],"OK "+m)
            data=self.http("/v1/chat/completions",{**req,"stream":True},key=m)
            self.assertTrue(data.endswith(b"data: [DONE]\n\n"))
        self.assertEqual(self.hub.routes.sent,list(core.PRODUCTS))

    def test_no_peer_to_owner_or_cross_peer_read(self):
        self.http("/v1/jobs",{},server=self.p,status=401)
        self.http("/v1/quota",actor="muse",server=self.o,status=401)
        self.http("/v1/quota",actor="muse",status=404)
        self.http("/v1/quota",extra={"Origin":"null"},status=403)
        self.http("/v1/quota",extra={"Host":"evil.test"},status=403)
        self.http("/v1/jobs",b'{"model":"duet","model":"muse"}',key="evil",status=400)
        req={"model":"muse","key":"k","prompt":"hello"}
        task=self.http("/peer/hub_delegate",req,"dots")
        self.http("/peer/hub_delegate",req,"duet",status=403)
        self.http("/peer/hub_delegate",{**req,"workspace":"read"},"dots",status=403)
        self.http("/peer/hub_delegate",{**req,"sender":"owner"},"dots",status=400)
        self.hub.step("muse")
        self.http("/peer/hub_result",{"id":task["id"]},"duet",status=404)
        self.assertEqual(self.http("/peer/hub_result",{"id":task["id"]},"dots")["output"],"OK muse")

    def test_peer_ring_via_stdio_and_cli(self):
        for src,dst in (("duet","dots"),("dots","muse"),("muse","duet")):
            cli=("--as-peer",src)
            job=json.loads(self.cli(*cli,"submit",dst,"요청","--key","k1"))
            self.assertEqual(job["sender"],src)
            self.hub.step(dst)
            reqs=[{"id":1,"method":"initialize","params":{"protocolVersion":"2025-11-25"}},
                  {"id":2,"method":"tools/list"},
                  {"id":3,"method":"tools/call",
                   "params":{"name":"hub_result","arguments":{"id":job["id"]}}}]
            payload="".join(json.dumps({**x,"jsonrpc":"2.0"})+"\n" for x in reqs)
            answer=self.cli(*cli,"mcp",data=payload).splitlines()
            self.assertEqual(len(answer),3)
            self.assertEqual(json.loads(json.loads(answer[-1])["result"]["content"][0]["text"])["output"],
                             "OK "+dst)
        self.assertEqual(self.hub.routes.sent,["dots","muse","duet"])

    def test_http_mcp_discards_call_notifications(self):
        msg={"jsonrpc":"2.0","method":"tools/call","params":{"name":"hub_delegate",
             "arguments":{"model":"muse","prompt":"text","key":"once"}}}
        self.http("/mcp",msg,"dots",status=202)
        self.assertFalse(self.hub.step("muse"))
        answer=self.http("/mcp",{**msg,"id":1},"dots")
        self.assertFalse(answer["result"]["isError"])
        self.hub.step("muse")
        self.assertEqual(self.hub.routes.sent,["muse"])
        self.http("/mcp",actor="dots",status=405)

    def test_cli_subagent_ask_and_caps(self):
        self.assertIsNone(self.hub.next_delay("muse"))
        t=threading.Thread(target=self.hub.run,args=("muse",),daemon=True)
        t.start()
        try:
            a=json.loads(self.cli("ask","muse","-","--wait","5","--key","key1",data="확인"))
            self.assertEqual(a["output"],"OK muse")
            self.assertEqual(a["id"],json.loads(self.cli("get",a["id"]))["id"])
            self.assertEqual(json.loads(self.cli("status"))["muse"]["dispatches_5h"],1)
            self.assertEqual(json.loads(self.cli("pause","muse"))["paused"],"manual")
            self.assertIsNone(json.loads(self.cli("resume","muse"))["paused"])
        finally:
            self.hub.stop.set()
            self.hub.wake["muse"].set()
            t.join(2)
        self.assertFalse(t.is_alive())

    def test_the_job_board_over_http_mcp_and_cli(self):
        mine=self.http("/v1/jobs",{"model":"muse","prompt":"a"},key="a",status=201)
        peer=self.http("/peer/hub_delegate",{"model":"muse","key":"b","prompt":"b"},"dots")
        self.hub.step("muse")
        board=self.http("/v1/jobs")
        self.assertEqual([(j["id"],j["sender"],j["state"]) for j in board["jobs"]],
                         [(peer["id"],"dots","queued"),(mine["id"],"owner","completed")])
        self.assertEqual([j["id"] for j in self.http("/v1/jobs?active=1")["jobs"]],[peer["id"]])
        self.assertEqual([j["id"] for j in self.http(f"/v1/jobs?after={board['next_after']}")["jobs"]],[])
        self.assertEqual(json.loads(self.cli("jobs","--after",str(board["next_after"])))["jobs"],[])
        for bad in ("/v1/jobs?active=2","/v1/jobs?active=true","/v1/jobs?wait=1","/v1/jobs?after=1&after=2"):
            self.assertEqual(self.http(bad,status=400)["error"]["code"],"invalid_query")
        # An agent lists its own requests on the agents' listener, by tool call or plain POST.
        self.assertEqual([j["id"] for j in self.http("/peer/hub_jobs",{},"dots")["jobs"]],[peer["id"]])
        self.assertEqual(self.http("/peer/hub_jobs",{"active":True},"duet")["jobs"],[])
        call={"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"hub_jobs","arguments":{"active":True}}}
        listed=json.loads(self.http("/mcp",call)["result"]["content"][0]["text"])
        self.assertEqual([j["id"] for j in listed["jobs"]],[peer["id"]])
        wrong=self.http("/mcp",{**call,"params":{"name":"hub_jobs","arguments":{"active":"yes"}}})["result"]
        self.assertEqual((wrong["isError"],json.loads(wrong["content"][0]["text"])["error"]["code"]),
                         (True,"invalid_tool_arguments"))
        self.assertEqual([j["id"] for j in json.loads(self.cli("jobs","--active"))["jobs"]],[peer["id"]])
        self.assertEqual([j["id"] for j in json.loads(self.cli("--as-peer","dots","jobs"))["jobs"]],[peer["id"]])
        status=json.loads(self.cli("status"))["muse"]
        self.assertEqual((status["queued"],status["in_flight"]),(1,0))

    def test_cli_and_mcp_errors_name_the_next_step(self):
        result=subprocess.run([sys.executable,"-B",str(ROOT/"bothub.py"),"get","0"*8+"-0000-0000-0000-"+"0"*12],
                              capture_output=True,env=self.env,timeout=12)
        shown=json.loads(result.stderr)
        self.assertEqual((result.returncode,shown["error"]),(1,"not_found"))
        self.assertEqual(shown["message"],core.HINTS["not_found"])
        # Nothing answers on this port: the first thing a new user meets.
        with socket.socket() as probe:
            probe.bind(("127.0.0.1",0))
            closed=str(probe.getsockname()[1])
        offline=subprocess.run([sys.executable,"-B",str(ROOT/"bothub.py"),"status"],capture_output=True,
                               env={**self.env,"BOTHUB_PORT":closed},timeout=12)
        shown=json.loads(offline.stderr)
        self.assertEqual((offline.returncode,shown["error"]),(1,"connection_or_reply_unconfirmed"))
        self.assertEqual(shown["message"],core.HINTS["connection_or_reply_unconfirmed"])
        # No home yet.
        fresh=subprocess.run([sys.executable,"-B",str(ROOT/"bothub.py"),"status"],capture_output=True,
                             env={**self.env,"BOTHUB_HOME":str(self.home/"none")},timeout=12)
        shown=json.loads(fresh.stderr)
        self.assertEqual((fresh.returncode,shown["error"]),(1,"invalid_or_unavailable_local_config"))
        self.assertEqual(shown["message"],core.HINTS["invalid_or_unavailable_local_config"])
        # The same guidance reaches a model through a stdio tool call.
        reqs=[{"id":1,"method":"initialize","params":{"protocolVersion":"2025-11-25"}},
              {"id":2,"method":"tools/call","params":{"name":"hub_delegate","arguments":
                  {"model":"muse","prompt":"x","key":"k","share":True}}}]
        answer=self.cli("mcp",data="".join(json.dumps({**x,"jsonrpc":"2.0"})+"\n" for x in reqs)).splitlines()
        failed=json.loads(answer[-1])["result"]
        self.assertTrue(failed["isError"])
        self.assertEqual(json.loads(failed["content"][0]["text"]),core.error_body(400,"invalid_share"))

    def test_a_cause_with_its_own_name_is_not_reported_as_a_broken_home(self):
        def failed(*args,data=b"",**env):
            result=subprocess.run([sys.executable,"-B",str(ROOT/"bothub.py"),*args],input=data,
                                  capture_output=True,env={**self.env,**env},timeout=12)
            shown=json.loads(result.stderr)
            self.assertEqual(shown["message"],core.HINTS[shown["error"]])
            return result.returncode,shown["error"]
        self.assertEqual(failed("status",BOTHUB_PORT="abc"),(1,"invalid_ports"))
        self.assertEqual(failed("submit","muse","-","--key","k1",data=b"\xff\xfe"),(1,"invalid_text"))
        self.assertEqual(failed("ask","muse","hi","--key","k2","--wait","4000"),(1,"invalid_wait"))
        # This test's own listener holds the owner port.
        self.assertEqual(failed("serve"),(1,"port_unavailable"))
        self.assertFalse(self.hub.routes.sent)

    def test_a_wait_out_of_range_is_named_on_the_job_path(self):
        job=self.http("/v1/jobs",{"model":"muse","prompt":"a"},key="a",status=201)
        for wait in ("26","100","999999999999999"):
            answer=self.http(f"/v1/jobs/{job['id']}?wait={wait}",status=400)["error"]
            self.assertEqual((answer["code"],answer["message"]),("invalid_wait",core.HINTS["invalid_wait"]))
        for bad in ("?wait=x","?wait=1&wait=2","?after=1","?wait="):
            self.assertEqual(self.http(f"/v1/jobs/{job['id']}{bad}",status=400)["error"]["code"],"invalid_query")
        self.assertEqual(self.http(f"/v1/jobs/{job['id']}?wait=0")["id"],job["id"])
        self.assertEqual(self.http(f"/v1/jobs/{job['id']}")["id"],job["id"])

    def test_doctor_on_fresh_local_settings(self):
        info=json.loads(self.cli("doctor"))
        self.assertEqual(info["duet"]["state"],"blocked")
        self.assertEqual(info["duet"]["message"],core.HINTS[info["duet"]["error"]])
        self.assertEqual(info["dots"]["state"],"disabled")
        self.assertFalse(self.hub.routes.sent)

    def test_safe_configuration(self):
        spec=json.loads(self.cli("peer-spec","Peer.Example.com"))
        self.assertEqual(spec["servers"],[{"url":"https://peer.example.com"}])
        paths=spec["paths"]
        self.assertEqual(set(paths),{"/peer/hub_"+n for n in
                         ("delegate","result","cancel","status","jobs","thread_post","thread_read")})
        self.assertIn("bothub",json.loads(self.cli("omp"))["mcpServers"])
        path=self.home/"config.json"
        cfg=json.loads(path.read_text())
        for k,value in [("edges",["muse>muse"]),("edges",["dots>owner"]),("dispatch_cap_5h",False)]:
            path.write_text(json.dumps({**cfg,k:value}))
            with self.assertRaises(core.Problem):
                bothub.load(self.home)
        self.cli("--as-peer","duet","resume","duet",expected=1)
        (self.home/"ledger.sqlite3").unlink()
        with self.assertRaisesRegex(core.Problem,"missing_ledger"):
            bothub.init(self.home)

    def test_real_foreground_boot_without_live_providers(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1",0))
            port=s.getsockname()[1]
        env={**self.env,"BOTHUB_PORT":str(port)}
        cmd=[sys.executable,"-B",str(ROOT/"bothub.py")]
        proc=subprocess.Popen(cmd+["serve"],env=env,stdout=subprocess.PIPE,stderr=subprocess.PIPE)
        try:
            for _ in range(150):
                try:
                    with socket.create_connection(("127.0.0.1",port),timeout=.05):
                        break
                except OSError:
                    time.sleep(.02)
            result=subprocess.check_output(cmd+["status"],env=env,timeout=5)
            self.assertEqual(set(json.loads(result)),set(core.PRODUCTS))
        finally:
            proc.terminate()
            out,err=proc.communicate(timeout=6)
            self.assertEqual(err,b"")
            self.assertEqual(json.loads(out)["listening"],[["127.0.0.1",port]])
