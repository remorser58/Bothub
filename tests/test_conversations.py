"""Peer conversations through an actual foreground Hub, with no provider configured."""
from concurrent.futures import ThreadPoolExecutor
from itertools import permutations
import json
import select
import subprocess

import bothub
import core
from tests.loopback import ForegroundHub


class ConversationTests(ForegroundHub):
    bots = ("dots", "gemini", "gemini-agent", "modu", "duet", "muse", "cataly", "superagent", "openbot", "keyring", "pickle", "bird")

    def setUp(self) -> None:
        super().setUp()
        connected = self.cli("peers", "connect", *self.bots, "--title", "Review")
        self.clients = connected["clients"]
        self.room = connected["thread"]
        config = self.home / "config.json"
        data = json.loads(config.read_text())
        for bot in core.PRODUCTS:
            data[bot]["enabled"] = False
        config.write_text(json.dumps(data))
        self.serve(peers=True)

    def request(self, actor: str, tool: str, **args) -> tuple[int, dict]:
        return core.remote({"port": self.peer, "key_file": str(bothub.credential_path(self.home, actor))},
                           "/peer/hub_" + tool, args)

    def test_all_bots_receive_and_reply_without_delegating_a_model_job(self) -> None:
        for sender, target in permutations(self.bots, 2):
            with self.subTest(sender=sender, target=target):
                status, sent = self.request(sender, "thread_post", thread=self.room, to=target,
                                            key="request-" + target, text="question for " + target)
                self.assertEqual(status, 200, sent)
                _, inbox = self.request(target, "thread_read", inbox=True, after=sent["seq"] - 1)
                self.assertEqual([(p["thread"], p["author"], p["text"]) for p in inbox["posts"]],
                                 [(self.room, sender, "question for " + target)])
                status, reply = self.request(target, "thread_post", thread=self.room, key="answer-" + sender,
                                             reply_to=sent["seq"], text="answer by " + target)
                self.assertEqual(status, 200, reply)
                _, received = self.request(sender, "thread_read", inbox=True, after=sent["seq"])
                self.assertEqual([(p["author"], p["to"], p["reply_to"], p["text"]) for p in received["posts"]],
                                 [(target, sender, sent["seq"], "answer by " + target)])
        self.assertEqual(self.cli("thread", "read")["threads"][0]["posts"], 2 * len(self.bots) * (len(self.bots)-1))
        self.assertEqual(self.cli("jobs")["jobs"], [])
        self.assertEqual(self.request("openbot", "delegate", model="muse", prompt="no grant", key="x")[0], 403)

    def test_follow_delivers_only_new_addressed_notes_and_replies(self):
        def follow(actor, after):
            proc = subprocess.Popen([*self.command, "--as-peer", actor, "inbox", "--follow", "--after", str(after)],
                                    env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            self.addCleanup(proc.communicate, timeout=6)
            self.addCleanup(proc.terminate)
            return proc.stdout

        _, old = self.request("openbot", "thread_post", thread=self.room, to="cataly", key="old", text="old")
        questions = follow("cataly", old["seq"])
        answers = follow("superagent", old["seq"])
        self.request("pickle", "thread_post", thread=self.room, to="keyring", key="skip", text="other")
        _, sent = self.request("superagent", "thread_post", thread=self.room, to="cataly", key="send", text="a\nb")
        self.assertTrue(select.select([questions], [], [], 5)[0])
        note = json.loads(questions.readline())
        self.assertEqual((note["seq"], note["text"]), (sent["seq"], "a\nb"))
        self.request("cataly", "thread_post", thread=note["thread"], reply_to=note["seq"], key="answer", text="done")
        self.assertTrue(select.select([answers], [], [], 5)[0])
        reply = json.loads(answers.readline())
        self.assertEqual((reply["reply_to"], reply["text"]), (sent["seq"], "done"))

    def test_generated_clients_send_and_reply_in_the_selected_room(self):
        def invoke(actor, tool, **args):
            entry = self.clients[actor]["mcpServers"]["bothub"]
            request = {"jsonrpc":"2.0", "id":1, "method":"tools/call",
                       "params":{"name":"hub_thread_" + tool, "arguments":args}}
            result = subprocess.run([entry["command"], *entry["args"]], env=entry["env"],
                                    input=json.dumps(request) + "\n", text=True, capture_output=True,
                                    check=True, timeout=8)
            response = json.loads(result.stdout)["result"]
            self.assertFalse(response["isError"], response)
            return json.loads(response["content"][0]["text"])

        sent = invoke("cataly", "post", to="superagent", text="check", key="a")
        note, = invoke("superagent", "read", inbox=True)["posts"]
        self.assertEqual((sent["thread"], note["author"], note["seq"]), (self.room, "cataly", sent["seq"]))
        invoke("superagent", "post", reply_to=note["seq"], text="done", key="b")
        answer, = invoke("cataly", "read", inbox=True)["posts"]
        self.assertEqual((answer["text"], answer["author"], answer["reply_to"]), ("done", "superagent", sent["seq"]))
        self.assertEqual(invoke("pickle", "read", inbox=True)["posts"], [])

    def test_shared_text_is_visible_but_inbox_and_reply_rights_belong_to_the_recipient(self) -> None:
        note = self.cli("--as-peer", "cataly", "thread", "post", self.room, "리뷰", "--to", "openbot",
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
        self.assertEqual(self.cli("--as-peer", "cataly", "inbox")["posts"][0]["text"], "확인")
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
