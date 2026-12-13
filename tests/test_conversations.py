"""Peer conversations through an actual foreground Hub, with no provider configured."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import select
import socket
import subprocess
import sys
import tempfile
import unittest

import bothub
import core


class ConversationTests(unittest.TestCase):
    bots = ("dots", "gemini", "duet", "muse", "catalina-sa", "openbot")

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.command = [sys.executable, "-B", "-s", str(Path(bothub.__file__).resolve())]
        with socket.socket() as first, socket.socket() as second:
            first.bind(("127.0.0.1", 0))
            second.bind(("127.0.0.1", 0))
            self.owner, self.peer = first.getsockname()[1], second.getsockname()[1]
        self.env = {"HOME": str(self.home), "BOTHUB_HOME": str(self.home), "LC_ALL": "C.UTF-8",
                    "BOTHUB_PORT": str(self.owner), "BOTHUB_PEER_PORT": str(self.peer)}
        self.cli("init")
        for bot in self.bots[-2:]:
            self.cli("peers", "add", bot)
        config = self.home / "config.json"
        data = json.loads(config.read_text())
        for bot in core.PRODUCTS:
            data[bot]["enabled"] = False
        config.write_text(json.dumps(data))
        service = subprocess.Popen([*self.command, "serve"], env=self.env, stdin=subprocess.DEVNULL,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.addCleanup(service.communicate, timeout=6)
        self.addCleanup(service.terminate)
        self.assertTrue(select.select([service.stdout], [], [], 6)[0], "Hub startup timed out")
        self.assertIn(["127.0.0.1", self.peer], json.loads(service.stdout.readline())["listening"])
        self.room = self.cli("thread", "open", "Review", "--members", ",".join(self.bots))["id"]

    def cli(self, *args: str, payload: str = "") -> dict[str, str | int | list | dict]:
        run = subprocess.run([*self.command, *args], input=payload, text=True, capture_output=True,
                             env=self.env, timeout=8)
        self.assertEqual(run.returncode, 0, run.stderr)
        return json.loads(run.stdout)

    def request(self, actor: str, tool: str, **args) -> tuple[int, dict]:
        return core.remote({"port": self.peer, "key_file": str(bothub.credential_path(self.home, actor))},
                           "/peer/hub_" + tool, args)

    def test_six_bots_receive_and_reply_without_delegating_a_model_job(self) -> None:
        for sender, target in zip(self.bots, self.bots[1:] + self.bots[:1]):
            with self.subTest(sender=sender, target=target):
                status, sent = self.request(sender, "thread_post", thread=self.room, to=target,
                                            key="request", text="question for " + target)
                self.assertEqual(status, 200, sent)
                _, inbox = self.request(target, "thread_read", inbox=True, after=sent["seq"] - 1)
                self.assertEqual([(p["thread"], p["author"], p["text"]) for p in inbox["posts"]],
                                 [(self.room, sender, "question for " + target)])
                status, reply = self.request(target, "thread_post", thread=self.room, key="answer",
                                             reply_to=sent["seq"], text="answer by " + target)
                self.assertEqual(status, 200, reply)
                _, received = self.request(sender, "thread_read", inbox=True, after=sent["seq"])
                self.assertEqual([(p["author"], p["to"], p["reply_to"], p["text"]) for p in received["posts"]],
                                 [(target, sender, sent["seq"], "answer by " + target)])
        self.assertEqual(self.cli("thread", "read")["threads"][0]["posts"], 12)
        self.assertEqual(self.cli("jobs")["jobs"], [])
        self.assertEqual(self.request("openbot", "delegate", model="muse", prompt="no grant", key="x")[0], 403)

    def test_shared_text_is_visible_but_inbox_and_reply_rights_belong_to_the_recipient(self) -> None:
        note = self.cli("--as-peer", "catalina-sa", "thread", "post", self.room, "리뷰", "--to", "openbot",
                        "--key", "review")
        self.assertEqual(self.cli("--as-peer", "dots", "inbox")["posts"], [])
        public = self.cli("--as-peer", "dots", "thread", "read", self.room)
        self.assertEqual(public["posts"][0]["to"], "openbot")
        call = {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {
            "name": "hub_thread_read", "arguments": {"inbox": True}}}
        result = self.cli("--as-peer", "openbot", "mcp", payload=json.dumps(call) + "\n")
        inbox = json.loads(result["result"]["content"][0]["text"])
        self.assertEqual(inbox["posts"][0]["text"], "리뷰")
        self.assertEqual(self.request("dots", "thread_post", thread=self.room, key="x", text="spoof",
                                      reply_to=note["seq"])[0], 404)
        self.assertEqual(self.request("openbot", "thread_post", thread=self.room, text="spoof", sender="owner")[0], 400)
        other = self.cli("thread", "open", "Other", "--members", "dots,openbot")["id"]
        self.assertEqual(self.request("openbot", "thread_post", thread=other, key="x", text="wrong room",
                                      reply_to=note["seq"])[0], 404)
        self.assertEqual(self.request("dots", "thread_post", thread=other, key="x", text="wrong member",
                                      to="duet")[0], 400)
        self.assertEqual(self.request("muse", "thread_read", thread=other)[0], 404)
        self.cli("--as-peer", "openbot", "thread", "post", self.room, "확인", "--reply-to", str(note["seq"]),
                 "--key", "ok")
        self.assertEqual(self.cli("--as-peer", "catalina-sa", "inbox")["posts"][0]["text"], "확인")
        self.cli("thread", "delete", self.room)
        self.assertEqual(self.cli("--as-peer", "openbot", "inbox")["posts"], [])

    def test_racing_retries_create_one_post_and_cannot_change_the_recipient(self) -> None:
        def send(key: str) -> tuple[int, dict]:
            return self.request("muse", "thread_post", thread=self.room, to="duet", text="update", key=key)

        with ThreadPoolExecutor(6) as workers:
            reads = workers.submit(self.request, "duet", "thread_read", inbox=True, wait=3)
            results = list(workers.map(send, ["same"] * 12))
            self.assertEqual(reads.result(timeout=5)[1]["posts"][0]["text"], "update")
        self.assertEqual({(code, result["seq"]) for code, result in results}, {(200, 1)})
        self.assertEqual(self.request("muse", "thread_post", thread=self.room, to="dots", text="update",
                                      key="same")[0], 409)
        self.assertEqual(send("different")[1]["seq"], 2)
        self.assertEqual(self.cli("--as-peer", "duet", "inbox", "--after", "1")["next_after"], 2)
        self.assertEqual(self.cli("thread", "read")["threads"][0]["posts"], 2)
