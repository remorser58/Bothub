"""Offline contract with a checksum-verified adjacent Dotomation v1.7 checkout."""
import hashlib
import importlib.util
import os
from pathlib import Path
import socket
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import uuid

import providers

SOURCE=Path(os.environ.get("BOTHUB_TEST_SUBDOTS") or
            Path(__file__).resolve().parents[2]/"dotomation/tools/subdots.py")
# tools/subdots.py as Git stores it, at the versions this hub was checked against.
PINS={"79dd05bfd6b190d62fc890f59d538dcfc6ab6ec6":"1.7.0","36977f4bfab04a89b31425c391983cadd0ceb25a":"1.7.1","fc656c5652f93268ef56f57f5f769b8f78455ccb":"1.7.1"}


@unittest.skipUnless(SOURCE.is_file(),"Optional Dotomation checkout absent")
class OriginalDotTests(unittest.TestCase):
    def test_registered_subagent_ack_result_and_late_progress(self):
        code=SOURCE.read_bytes()
        if hashlib.sha1(b"blob "+str(len(code)).encode()+b"\0"+code).hexdigest() not in PINS:
            self.skipTest("Test requires pinned Dotomation v1.7 source")
        spec=importlib.util.spec_from_file_location("subdots_for_contract",SOURCE)
        module=importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules,{spec.name:module}):
            exec(compile(code,str(SOURCE),"exec"),module.__dict__)
        with tempfile.TemporaryDirectory() as tmp:
            root=module.HubCore(tmp)
            self.addCleanup(root.close)
            name="offline-worker"
            context={"agent_id":name,"dot":"TEST","project":"offline","role":"worker"}
            regs=root.agent_register(context)
            auth={k:regs[k] for k in ("agent_id","epoch","session_token")}
            job_id=str(uuid.uuid4())
            work=providers.Providers({"dots":{}})
            # The production parser, socket bytes, HubCore and SQLite run unchanged.
            # Inject a connected socket pair instead of binding a filesystem socket.
            class Pair:
                def __init__(self,*args):
                    self.client,self.server=socket.socketpair()
                def __enter__(self):
                    return self
                def __exit__(self,*args):
                    self.client.close()
                    self.t.join(2)
                def __getattr__(self,key):
                    return getattr(self.client,key)
                def connect(self,_):
                    def run():
                        with self.server:
                            module.ControlSocketHandler(self.server,"local",SimpleNamespace(core=root))
                    self.t=threading.Thread(target=run,daemon=True)
                    self.t.start()
            transport=SimpleNamespace(socket=Pair,AF_UNIX=socket.AF_UNIX,SOCK_STREAM=socket.SOCK_STREAM,
                                      SHUT_RDWR=socket.SHUT_RDWR)
            with patch("providers.socket",transport),patch("providers._dots_route",
                    return_value=("fixture",name,"TEST","offline")):
                receipt=work.submit("dots",job_id,"테스트","reviewer")
                self.assertEqual(receipt["state"],"running",receipt)
                handle=receipt["handle"]
                self.assertEqual(work.poll("dots",job_id,handle)["state"],"running")
                reply={**auth,"task":"bothub-"+job_id,"re_id":handle.split("/")[0]}
                root.agent_reply({**reply,"kind":"result","text":"done"})
                self.assertEqual(work.poll("dots",job_id,handle),{"state":"completed","output":"done"})
                root.agent_reply({**reply,"kind":"note","text":"progress"})
                self.assertEqual(work.poll("dots",job_id,handle),{"state":"completed","output":"done"})
