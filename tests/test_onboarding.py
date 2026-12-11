"""No real tokens, login, git server, browser, model or personal directories."""
from contextlib import ExitStack
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import bothub
import core
import onboarding

ROOT=Path(__file__).resolve().parents[1]
CMD=[sys.executable,"-B",str(ROOT/"bothub.py")]


class Probes(unittest.TestCase):
    def setUp(self):
        self.routes=core.Routes({k:{"enabled":True,"port":12121,"key_file":"/unused"}
                                 for k in ("duet","muse")})
        self.cap={"fallback":False,"transport":{"musemation":"connector"}}
        self.auth=patch("core._secret",return_value="fixture")
        self.auth.start()
        self.addCleanup(self.auth.stop)

    def test_guide_collects_only_domains_and_normalizes(self):
        opts=dict(duet_host=None,muse_host=None,muse_gadget=None)
        answers=["1","2","http://insecure","https://u:p@bad.test","https://M.example.org/","2","d.example.org"]
        with patch("sys.stdin.isatty",return_value=True),patch("builtins.print"), \
                patch("builtins.input",side_effect=answers),patch("shutil.which",return_value=None):
            self.assertIsNone(onboarding.guide(None,opts))
        self.assertEqual(opts,dict(duet_host="d.example.org",muse_host="m.example.org",muse_gadget=None))

    def test_wizard_rejects_redirected_input(self):
        with patch("sys.stdin.isatty",return_value=False),self.assertRaises(SystemExit):
            onboarding.guide(None,{})

    def test_guide_can_start_just_muse_without_a_device(self):
        opts=dict(duet_host=None,muse_host=None,muse_gadget=None)
        with patch("sys.stdin.isatty",return_value=True),patch("builtins.print"), \
                patch("builtins.input",side_effect=["2",""]),patch("shutil.which",return_value=None):
            self.assertEqual(onboarding.guide(None,opts),"muse")
        self.assertFalse(any(opts.values()))

    def test_real_names_and_shortcuts(self):
        for label,canonical in [("dots2api","dots"),("Duet2api","duet"),("Muse2api","muse"),
                                ("muse2api","muse"),("gemini2api","gemini")]:
            self.assertEqual(core.normalize({"model":label,"prompt":"text"})[0],canonical)
        with self.assertRaises(core.Problem):
            core.normalize({"model":"other","prompt":"text"})

    def test_status_does_not_equate_local_api_to_account(self):
        for evidence,expected in [
           ({},"owner_api_only"),
           ({"worker_seen_at":True,"reply_seen_at":2},"owner_api_only"),
           ({"worker_seen_at":2,"reply_seen_at":3},"worker_seen"),
           ({"worker_seen_at":4,"reply_seen_at":3},"reply_seen"),
        ]:
            cap={**self.cap,"connection":{"transport":"connector",**evidence}}
            with patch("core.remote",return_value=(200,cap)) as call:
                info=onboarding.inspect_route(self.routes,"muse")
                self.assertEqual(info["state"],expected)
                self.assertTrue(info["owner_api"])
                self.assertEqual(call.call_args.args[1:],("/v1/capabilities",))

    def test_unknown_transport_never_sends(self):
        for name,t in [("duet",{"duetomation":"gadget"}),("muse",["musemation"]),
                       ("muse",{"musemation":"browser"}),("muse",{}),("muse",None)]:
            with patch("core.remote",return_value=(200,{"fallback":False,"transport":t})):
                self.assertEqual(onboarding.inspect_route(self.routes,name)["error"],"wrong_provider")

    def test_account_diagnostics_export_only_requested_aliases_and_typed_state(self):
        members=["red","blue"]
        sample={"object":"list","data":[{"account":"red","paused":"login_required","in_flight":1,
                                          "dispatches_5h":2,"key":"private-value"},
                                         {"account":"other","job":{"id":"private-job"}}]}
        with patch("onboarding.remote",return_value=(200,sample)) as read:
            state=onboarding.account_evidence(self.routes,"muse",members)
        self.assertEqual(state,{"red":{"state":"paused","reason":"login_required","dispatches_5h":2,"in_flight":1},
                                "blue":{"state":"unregistered"}})
        read.assert_called_once_with(self.routes.settings["muse"],"/v1/accounts")
        self.routes.settings["gemini"]={"enabled":True}
        sample={"object":"gemination.pool","accounts":[{"id":"red","state":"cooldown","retry_after_seconds":90,
                                                      "email":"private-value"},{"id":"blue","state":"ready"}]}
        with patch("onboarding.remote",return_value=(200,sample)) as read:
            state=onboarding.account_evidence(self.routes,"gemini",members)
        self.assertEqual(state,{"red":{"state":"cooldown","retry_after_seconds":90},"blue":{"state":"ready"}})
        read.assert_called_once_with(self.routes.settings["gemini"],"/v1/pool")
        sample["accounts"].append(sample["accounts"][0])
        with patch("onboarding.remote",return_value=(200,sample)):
            unknown=onboarding.account_evidence(self.routes,"gemini",members)
        self.assertEqual([unknown[m]["state"] for m in members],["unknown","unknown"])

    def test_switch_from_connector_to_gadget_never_dispatched(self):
        with tempfile.TemporaryDirectory() as tmp,patch("core.remote") as http:
            hub=core.Hub(Path(tmp)/"test.sqlite",self.routes,create=True)
            http.return_value=(200,self.cap)
            row,_=hub.submit("owner","test",{"model":"muse","prompt":"test"})
            http.return_value=(200,{"fallback":False,"transport":{"musemation":"gadget"}})
            hub.step("muse")
            self.assertEqual(hub.get("owner",row["id"])["state"],"blocked")
            self.assertTrue(all(c.args[1]=="/v1/capabilities" for c in http.call_args_list))

    def test_switch_during_send_is_blocked(self):
        with tempfile.TemporaryDirectory() as tmp,patch("core.remote") as http:
            hub=core.Hub(Path(tmp)/"test.sqlite",self.routes,create=True)
            http.side_effect=[(200,self.cap),(200,self.cap),(409,{"error":{"code":"muse_transport_changed"}})]
            row,_=hub.submit("owner","test",{"model":"muse","prompt":"test"})
            hub.step("muse")
            self.assertEqual(hub.get("owner",row["id"])["state"],"blocked")
            self.assertEqual(http.call_args.kwargs["muse_transport"],"connector")

    def test_challenge_needs_exact_reply_and_job(self):
        prompt,answer=onboarding.challenge("muse","abc")
        self.assertNotIn(answer,prompt)
        for state,out,want in [("queued",answer,"pending"),("completed","old","mismatch"),
                               ("completed",answer,"matched"),("cancelled","","failed")]:
            item={"id":"abc","model":"muse","sender":"owner","state":state,"output":out}
            api=SimpleNamespace(call=lambda *a:item)
            result=onboarding.verify(api,None,"muse","abc",0)
            self.assertEqual(result["verification"],want)
            self.assertFalse(result["billing_verified"])
            self.assertFalse(result["account_identity_verified"])
            with self.assertRaises(core.Problem):
                onboarding.verify(api,None,"duet","abc",0)


@unittest.skipUnless(all((ROOT.parent/r/"connect.py").exists() for r in ("Duetomation","Musemation")),
                     "requires pinned provider checkouts")
class RealBootstrap(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name).resolve()
        with ExitStack() as stack:
            sockets=[stack.enter_context(socket.socket()) for _ in range(6)]
            for s in sockets:
                s.bind(("127.0.0.1",0))
            self.ports=[s.getsockname()[1] for s in sockets]
        d,dw,m,mw,h,p=self.ports
        self.env={"HOME":str(self.root),"BOTHUB_PORT":str(h),"BOTHUB_PEER_PORT":str(p),"LC_ALL":"C.UTF-8"}
        self.flags=["connect","--duet-worker-port",str(dw),"--muse-worker-port",str(mw)]
        self.cli("init")
        self.home=self.root/".bothub"
        path=self.home/"config.json"
        cfg=json.loads(path.read_text())
        cfg["duet"]["port"],cfg["muse"]["port"]=d,m
        cfg["edges"]=["dots>muse"]
        path.write_text(json.dumps(cfg))
        self.worker={"port":mw,"key_file":str(self.root/".musemation"/"musemation.key")}

    def cli(self,*args,rc=0):
        out=subprocess.run(CMD+list(args),cwd=self.root,env=self.env,
                           capture_output=True,timeout=15,stdin=subprocess.DEVNULL)
        self.assertEqual(out.returncode,rc,out.stdout+out.stderr)
        return (out.stdout+out.stderr).decode()

    def test_no_empty_reconfiguration_or_peer_setup(self):
        self.assertIn("owner_only",self.cli("--as-peer","dots","connect",rc=1))
        self.assertIn("connect_port_collision",self.cli("connect","--duet-worker-port",
                      str(self.ports[4]),rc=1))
        self.assertFalse((self.root/".duetomation").exists())
        self.cli("connect","--muse-host","m.example.org","--duet-host","M.example.org",rc=1)
        self.cli(*self.flags,"--prepare","--only","duet")
        self.assertTrue((self.root/".duetomation"/"owner.key").is_file())
        self.assertFalse((self.root/".musemation").exists())

    def test_preserves_configuration_and_private_key(self):
        cfg=(self.home/"config.json").read_bytes()
        self.cli(*self.flags,"--prepare")
        key=(self.root/".musemation"/"owner.key").read_text().strip()
        self.assertNotIn(key,self.cli(*self.flags,"--prepare"))
        self.assertEqual(key,(self.root/".musemation"/"owner.key").read_text().strip())
        self.assertEqual(cfg,(self.home/"config.json").read_bytes())
        fragment=(self.home/"bothub.omp.json")
        self.assertEqual(json.loads(fragment.read_text()),json.loads(self.cli("omp")))
        fragment.write_bytes(b"existing user file")
        self.cli(*self.flags,"--prepare",rc=1)
        self.assertEqual(fragment.read_bytes(),b"existing user file")

    def test_full_launch_and_challenge_using_disposable_worker(self):
        proc=subprocess.Popen(CMD+self.flags,cwd=self.root,env=self.env,stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE,stderr=subprocess.PIPE)
        try:
            for _ in range(300):
                if proc.poll() is not None:
                    break
                try:
                    with socket.create_connection(("127.0.0.1",self.ports[4]),timeout=.1):
                        break
                except OSError:
                    time.sleep(.03)
            self.assertIsNone(proc.poll())
            with self.assertRaises(OSError):
                socket.create_connection(("127.0.0.1",self.ports[5]),timeout=.2).close()
            start=json.loads(self.cli("doctor"))
            self.assertEqual(start["muse"]["state"],"owner_api_only")
            self.assertEqual(start["duet"]["billing"],"blocked")
            self.assertTrue(start["duet"]["owner_api"])
            self.assertIn("duet_credit_source_unverified",
                          self.cli("verify","duet","--key","d0","--wait","0",rc=1))
            self.assertEqual(0,json.loads(self.cli("status"))["duet"]["dispatches_5h"])
            def command(action,args):
                status,result=core.remote(self.worker,"/work/"+action,args)
                self.assertEqual(status,200)
                return result
            self.assertFalse(command("reserve",{})["available"])
            self.assertEqual(json.loads(self.cli("doctor"))["muse"]["state"],"worker_seen")
            args=("verify","muse","--key","m0")
            pending=json.loads(self.cli(*args,"--wait","0",rc=3))
            for _ in range(50):
                ticket=command("reserve",{})
                if ticket["available"]:
                    break
                time.sleep(.04)
            proof={k:ticket[k] for k in ("id","ticket")}
            task=command("receive",proof)
            prompt,answer=onboarding.challenge("muse","m0")
            self.assertEqual(task["input"],prompt)
            command("report",{**proof,"outcome":"completed","output":answer})
            verified=json.loads(self.cli(*args,"--wait","6"))
            self.assertEqual(pending["id"],verified["id"])
            self.assertEqual(verified["verification"],"matched")
            self.assertEqual(json.loads(self.cli("doctor"))["muse"]["check"],"reply_seen")
            self.assertFalse(command("reserve",{})["available"])
            self.assertEqual(1,json.loads(self.cli("status"))["muse"]["dispatches_5h"])
        finally:
            if proc.poll() is None:
                proc.terminate()
            out,err=proc.communicate(timeout=12)
            self.assertEqual(proc.returncode,0,out+err)
        for port in self.ports:
            with self.assertRaises(OSError):
                socket.create_connection(("127.0.0.1",port),timeout=.15).close()


class ManualCheck(unittest.TestCase):
    def test_unsupported_model_or_stdin_rejected_before_fetch(self):
        with patch("sources.resolve_sources") as resolve,patch("sys.stdin.isatty",return_value=False):
            with self.assertRaises(core.Problem):
                onboarding.manual_check("duet",ROOT.parent,True,False)
            with self.assertRaises(SystemExit):
                onboarding.manual_check("muse",ROOT.parent,True,False)
            resolve.assert_not_called()

    @unittest.skipUnless((ROOT.parent/"Musemation"/"connect.py").is_file(),"requires Musemation")
    def test_fresh_manual_bridge_pty(self):
        import pty,re,select
        with tempfile.TemporaryDirectory() as tmp:
            master,slave=pty.openpty()
            self.addCleanup(os.close,master)
            proc=subprocess.Popen(CMD+["web-check","muse"],stdin=slave,stdout=slave,
                                  stderr=subprocess.PIPE,cwd=tmp,env={"HOME":tmp,"LC_ALL":"C.UTF-8"})
            os.close(slave)

            def more():
                self.assertTrue(select.select([master],[],[],10)[0])
                try:
                    chunk=os.read(master,4096)
                except OSError:
                    chunk=b""
                if not chunk:
                    # A closed terminal reads empty forever. Fail instead of spinning;
                    # the cleanup below reports the exit code and stderr.
                    self.fail("web-check closed its terminal early")
                return chunk
            try:
                data=b""
                needle=rb"Connection check ([A-F0-9]+)\..*?Add (\d+) and (\d+)\."
                while not (found:=re.search(needle,data)):
                    data+=more()
                    self.assertLess(len(data),8000)
                tag,a,b=found.groups()
                os.write(master,b"BH-"+tag+b"-"+str(int(a)+int(b)).encode()+b"\n")
                while b'"billing_verified": false' not in data:
                    data+=more()
                    self.assertLess(len(data),14000)
                self.assertIn(b'"verification": "matched"',data)
                self.assertIn(b'"automatic_connection": false',data)
                self.assertIn(b'"method": "manual_web_relay"',data)
            finally:
                try:
                    _,err=proc.communicate(timeout=8)
                except subprocess.TimeoutExpired:
                    proc.terminate()
                    _,err=proc.communicate(timeout=8)
                self.assertEqual(proc.returncode,0,err)
            self.assertEqual(list(Path(tmp).iterdir()),[])
