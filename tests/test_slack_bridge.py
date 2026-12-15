"""Tests for Slack Web API client, outbound Slack bridge (steering & mirroring), and Discord thread commands."""
from dataclasses import replace
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import threading
import time
import unittest
from unittest.mock import patch

import bothub
import core
import discord_bridge
from discord_setup import Bot as DiscordBot
import protocol
import slack_bridge
import slack_http
from slack_http import SlackHTTP, SlackError
import slack_setup
from tests.loopback import Loopback, private_home


SL_BOT = slack_setup.Bot("U01BOTTEST", "U01OWNERTST", "C01CHANLST", "xoxb-test-token-1234567890-abcdef",
                         ("duet", "muse", "auto"))
DC_BOT = DiscordBot("100000000000000001", "100000000000000002", "100000000000000003",
                    "200000000000000004", "token-secret", ("duet", "muse", "auto"))


def ts(offset=0.0):
    return f"{time.time() + offset:.6f}"


def slack_event(text, *, user=SL_BOT.owner_id, msg_ts=None, mention=True, **extra):
    content = (f"<@{SL_BOT.bot_id}> " + text).strip() if mention else text
    return {"user": user, "ts": msg_ts or ts(-2), "text": content, "channel": SL_BOT.channel_id, **extra}


class SyntheticSlack:
    def __init__(self):
        self.rows = [slack_event("muse old", msg_ts=ts(-20))]
        self.posts = []
        self.receipts = {}
        self.fail_post = None

    def me(self):
        return {"ok": True, "user_id": SL_BOT.bot_id}

    def channel(self, ch):
        return {"id": ch}

    def messages(self, ch, *, after=None, limit=50):
        rows = [r for r in self.rows if after is None or float(r["ts"]) > float(after)]
        return rows[-limit:]

    def post(self, ch, thread_ts, text):
        self.posts.append((thread_ts, text))
        posted_ts = ts(len(self.posts) * 0.001)
        doc = {"ts": posted_ts, "channel": ch, "text": text,
               **({"thread_ts": thread_ts} if thread_ts else {}),
               "message": {"ts": posted_ts, "text": text, **({"thread_ts": thread_ts} if thread_ts else {})}}
        if self.fail_post and not self.fail_post.uncertain:
            raise self.fail_post
        self.receipts[posted_ts] = {"ts": posted_ts, "text": text,
                                    **({"thread_ts": thread_ts} if thread_ts else {})}
        if self.fail_post:
            raise self.fail_post
        return doc

    def message(self, ch, message_ts):
        return self.receipts[message_ts]


class StubRoutes:
    def __init__(self):
        self.settings = {name: {"enabled": True} for name in core.PRODUCTS}
        self.settings["routing"] = {"worker": ["muse", "duet"]}
        self.sent = []

    def precheck(self, name, ws):
        if name == "duet":
            raise core.Problem(403, "duet_credit_source_unverified")
        return core.digest(name)

    def submit(self, job):
        self.sent.append(job)
        return {"state": "completed", "output": "슬랙응답 " + job["model"] + " " + job["prompt"]}


class SlackBridgeTests(Loopback):
    def setUp(self):
        self.routes = StubRoutes()
        self.start_hub(self.routes, set(), ())
        self.folder = self.home / "slack"
        self.folder.mkdir(mode=0o700)
        (self.folder / "config.json").write_text(json.dumps({
            "bots": [{"bot_id": SL_BOT.bot_id, "owner_id": SL_BOT.owner_id,
                      "channel_id": SL_BOT.channel_id, "models": list(SL_BOT.models)}]
        }))
        (self.folder / "config.json").chmod(0o600)
        key = self.folder / (SL_BOT.bot_id + ".key")
        key.write_text(SL_BOT.token + "\n")
        key.chmod(0o600)

    def test_slack_setup_load_and_parse(self):
        loaded = slack_setup.load(self.home)
        self.assertEqual(loaded, [SL_BOT])
        self.assertIsNone(slack_bridge.parse(SL_BOT, slack_event("muse hi", user="U99OTHER99")))
        self.assertIsNone(slack_bridge.parse(SL_BOT, slack_event("muse hi", bot_id="B01")))
        self.assertIsNone(slack_bridge.parse(SL_BOT, slack_event("muse hi", mention=False)))
        self.assertEqual(slack_bridge.parse(SL_BOT, slack_event("status")), ("status", ""))
        self.assertEqual(slack_bridge.parse(SL_BOT, slack_event("threads")), ("threads", ""))
        tid = "11111111-2222-3333-4444-555555555555"
        self.assertEqual(slack_bridge.parse(SL_BOT, slack_event(f"steer {tid} 집중해")),
                         ("steer", f"{tid}\n집중해"))
        self.assertEqual(slack_bridge.parse(SL_BOT, slack_event("steer bad 요청"))[0], "help")
        self.assertEqual(slack_bridge.parse(SL_BOT, slack_event("auto 요약해")), ("auto", "요약해"))

    def test_slack_http_roundtrip_and_rate_limit(self):
        posts = []

        class SlackMockHandler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                if self.path.startswith("/api/conversations.info"):
                    body = json.dumps({"ok": True, "channel": {"id": SL_BOT.channel_id}}).encode()
                elif self.path.startswith("/api/conversations.history"):
                    body = json.dumps({"ok": True, "messages": []}).encode()
                elif self.path.startswith("/api/conversations.replies"):
                    body = json.dumps({"ok": True, "messages": [
                        {"ts": "1700000000.000001", "text": "ok", "thread_ts": "1700000000.000000"}
                    ]}).encode()
                else:
                    body = json.dumps({"ok": False, "error": "not_found"}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                length = int(self.headers["Content-Length"])
                raw = json.loads(self.rfile.read(length))
                if self.path == "/api/auth.test":
                    body = json.dumps({"ok": True, "user_id": SL_BOT.bot_id}).encode()
                else:
                    posts.append(raw)
                    p_ts = "1700000000.000001"
                    body = json.dumps({"ok": True, "ts": p_ts, "channel": SL_BOT.channel_id,
                                       "message": {"ts": p_ts, "text": raw["text"]}}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        srv = ThreadingHTTPServer(("127.0.0.1", 0), SlackMockHandler)
        threading.Thread(target=srv.serve_forever, args=(.01,), daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        with patch.object(slack_http, "_connect", lambda: http.client.HTTPConnection("127.0.0.1", srv.server_port, timeout=5)):
            http_client = SlackHTTP(SL_BOT.token)
            self.assertEqual(http_client.me()["user_id"], SL_BOT.bot_id)
            self.assertEqual(http_client.channel(SL_BOT.channel_id)["channel"]["id"], SL_BOT.channel_id)
            receipt = http_client.post(SL_BOT.channel_id, None, "hello slack")
            self.assertEqual(receipt["ts"], "1700000000.000001")
            self.assertEqual(http_client.message(SL_BOT.channel_id, receipt["ts"])["text"], "ok")

    def test_slack_bridge_steer_auto_route_mirror_and_reconcile(self):
        fake = SyntheticSlack()
        store = slack_bridge.Journal(self.folder, SL_BOT)

        def call(cmd, values):
            if cmd == "hub_events":
                return self.http("/v1/events?" + "&".join(f"{k}={v}" for k, v in values.items() if v is not None))
            return self.http("/v1/quota") if cmd == "hub_status" else protocol.invoke(self.hub, "owner", cmd, values)

        bridge = slack_bridge.Bridge(SL_BOT, fake, store, call, mirror_threads=True)
        bridge.begin()

        # Open a thread and test @Bot threads + @Bot steer + agent reply mirrored without owner echo.
        room = self.http("/v1/threads", {"title": "slack mirror", "members": ["muse", "dots"]}, status=201)["id"]
        t_cmd = ts(0.01)
        s_cmd = ts(0.02)
        a_cmd = ts(0.03)
        fake.rows.extend([
            slack_event("threads", msg_ts=t_cmd),
            slack_event(f"steer {room} 핵심만 요약", msg_ts=s_cmd),
            slack_event("auto 작업 실행", msg_ts=a_cmd),
        ])
        bridge.scan()
        bridge.process()  # confirms threads
        bridge.process()  # confirms steer
        bridge.process()  # submits auto -> waiting
        self.hub.step("muse")
        bridge.process()  # polls + replies + posts + confirms auto
        texts = [text for _, text in fake.posts]
        self.assertTrue(any(room in t for t in texts))
        self.assertTrue(any("소유자 지침" in t for t in texts))
        self.assertTrue(any("슬랙응답 muse 작업 실행" in t for t in texts))

        # Now dots posts a reply (with redacted secret token) and mirror_threads posts it to Slack!
        self.hub.post("dots", room, f"secret={SL_BOT.token} finished")
        bridge.mirror()
        mirrored = [text for ref, text in fake.posts if ref is None]
        self.assertEqual(len(mirrored), 1)
        self.assertIn("[Thread " + room[:8], mirrored[0])
        self.assertNotIn(SL_BOT.token, mirrored[0])
        self.assertIn("[protected secret omitted]", mirrored[0])

        # Uncertain post holds message and reconciles safely without duplicate posting.
        fake.fail_post = SlackError("slack_unavailable", uncertain=True)
        u_cmd = ts(0.10)
        fake.rows.append(slack_event("status", msg_ts=u_cmd))
        bridge.scan()
        with self.assertRaises(SlackError):
            bridge.process()
        fake.fail_post = None
        sent_ts = fake.posts[-1] and list(fake.receipts)[-1]
        rec = bridge.reconcile(u_cmd, sent_ts)
        self.assertTrue(rec["verified"])

    def test_discord_bridge_threads_steer_auto_and_mirror(self):
        from tests.test_discord_bridge import BOT as ORIG_DC_BOT, Routes as DCRoutes, SyntheticDiscord, event as dc_event, snow
        dbot = replace(ORIG_DC_BOT, models=("duet", "muse", "auto"))
        self.hub.routes = DCRoutes()
        self.hub.routes.settings["routing"] = {"worker": ["muse"]}
        dc_dir = self.home / "discord"
        dc_dir.mkdir(mode=0o700)
        fake_dc = SyntheticDiscord()
        store = discord_bridge.Journal(dc_dir, dbot)

        bridge_dc_call = lambda cmd, values: (
            self.http("/v1/events?" + "&".join(f"{k}={v}" for k, v in values.items() if v is not None))
            if cmd == "hub_events"
            else (self.http("/v1/quota") if cmd == "hub_status" else protocol.invoke(self.hub, "owner", cmd, values))
        )
        bridge = discord_bridge.Bridge(dbot, fake_dc, store, bridge_dc_call, mirror_threads=True)
        bridge.begin()
        room = self.http("/v1/threads", {"title": "dc mirror", "members": ["muse", "dots"]}, status=201)["id"]
        self.assertEqual(discord_bridge.parse(dbot, dc_event("threads", bot=dbot)), ("threads", ""))
        self.assertEqual(discord_bridge.parse(dbot, dc_event(f"steer {room} 멈춰", bot=dbot)),
                         ("steer", f"{room}\n멈춰"))
        self.assertEqual(discord_bridge.parse(dbot, dc_event("auto 시작해", bot=dbot)), ("auto", "시작해"))

        fake_dc.rows.append(dc_event(f"steer {room} 집중", bot=dbot, id=snow(1, 5)))
        bridge.scan()
        bridge.process()
        self.hub.post("dots", room, "dots note")
        bridge.mirror()
        self.assertTrue(any(ref is None and "[Thread " + room[:8] in txt for ref, txt, _ in fake_dc.posts))


if __name__ == "__main__":
    unittest.main()
