"""Loopback Hub fixtures shared by the HTTP, thread and chat contracts."""
import http.client
import json
import os
from pathlib import Path
import select
import socket
import subprocess
import sys
import tempfile
import threading
import unittest

import bothub
import core
import web


class Recorder:
    """Records the exact prompt each provider would receive."""

    def __init__(self):
        self.settings = {m: {"enabled": True} for m in core.PRODUCTS}
        self.prompts = []
        self.reply = lambda row: {"state": "completed", "output": "answer from " + row["model"]}

    def binding(self, model):
        return core.digest(model)

    def precheck(self, model, ws):
        return self.binding(model)

    def submit(self, row):
        self.prompts.append(row["prompt"])
        return self.reply(row)


def private_home(case):
    temp = tempfile.TemporaryDirectory()
    case.addCleanup(temp.cleanup)
    home = Path(temp.name)
    mode = os.umask(0o077)
    try:
        bothub.init(home)
    finally:
        os.umask(mode)
    return home


def local_ports():
    with socket.socket() as owner, socket.socket() as worker:
        owner.bind(("127.0.0.1", 0))
        worker.bind(("127.0.0.1", 0))
        return owner.getsockname()[1], worker.getsockname()[1]


class ForegroundHub(unittest.TestCase):
    command = [sys.executable, "-B", "-s", str(Path(bothub.__file__).resolve())]

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.owner, self.peer = local_ports()
        self.env = {"HOME": tmp.name, "BOTHUB_HOME": tmp.name, "LC_ALL": "C.UTF-8",
                    "BOTHUB_PORT": str(self.owner), "BOTHUB_PEER_PORT": str(self.peer)}
        self.cli("init")

    def cli(self, *args, payload="", expected=0):
        result = subprocess.run([*self.command, *args], input=payload, text=True, capture_output=True,
                                env=self.env, timeout=8)
        self.assertEqual(result.returncode, expected, result.stderr)
        return json.loads(result.stderr if expected else result.stdout)

    def serve(self, *args, peers=False):
        process = subprocess.Popen([*self.command, "serve", *args], env=self.env, stdin=subprocess.DEVNULL,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        def stop():
            process.terminate()
            out, err = process.communicate(timeout=6)
            self.assertEqual((out, err), (b"", b""))
        self.addCleanup(stop)
        self.assertTrue(select.select([process.stdout], [], [], 6)[0], "Hub startup timed out")
        ports = (self.owner, self.peer) if peers else (self.owner,)
        self.assertEqual(json.loads(process.stdout.readline())["listening"], [["127.0.0.1", p] for p in ports])


class Loopback(unittest.TestCase):
    def start_hub(self, routes, edges, peers):
        self.home = private_home(self)
        self.hub, self.auth, _ = bothub.load(self.home)
        self.hub.edges = edges
        self.hub.routes = routes
        self.o = web.Endpoint(0, self.hub, {"owner": self.auth["owner"]}, True, chat_wait=0)
        self.p = web.Endpoint(0, self.hub, {n: self.auth[n] for n in peers}, False)
        for srv in (self.o, self.p):
            threading.Thread(target=srv.serve_forever, args=(.01,), daemon=True).start()
            self.addCleanup(srv.server_close)
            self.addCleanup(srv.shutdown)
        self.env = {"HOME": str(self.home), "BOTHUB_HOME": str(self.home), "LC_ALL": "C.UTF-8",
                    "BOTHUB_PORT": str(self.o.server_port), "BOTHUB_PEER_PORT": str(self.p.server_port)}

    def http(self,path,data=None,actor="owner",status=200,*,server=None,key=None,extra=None):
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
        result=subprocess.run([sys.executable,"-B",str(Path(bothub.__file__).resolve()),*args],input=data.encode(),
                              capture_output=True,env=self.env,timeout=12)
        self.assertEqual(result.returncode,expected,result.stderr)
        for key in self.auth.values():
            self.assertNotIn(key.encode(),result.stdout+result.stderr)
        return result.stdout.decode()
