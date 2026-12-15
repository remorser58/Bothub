"""Tests for Cataly parity: RFC6455 Gateway/SocketMode, CJK tables, Portal /p/<token>, Decisions, Autonomy & Bridges."""
import base64
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import socket
import struct
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import urllib.request

import autonomy
import core
import decisions
import discord_bridge
from discord_setup import Bot as DiscordBot, MODELS
import dotomation_bridge
import formatting
import portal
import slack_bridge
import slack_setup
from tests.loopback import Loopback
import ws_client


def _ws_handshake_accept(key: str) -> str:
    return base64.b64encode(hashlib.sha1(key.encode("ascii") + b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11").digest()).decode("ascii")


def _ws_send_server_text(conn: socket.socket, text: str) -> None:
    payload = text.encode("utf-8")
    hdr = bytearray([0x81])
    if len(payload) < 126:
        hdr.append(len(payload))
    else:
        hdr.append(126)
        hdr.extend(struct.pack("!H", len(payload)))
    conn.sendall(bytes(hdr) + payload)


def _ws_recv_client_text(conn: socket.socket) -> str:
    b0, b1 = conn.recv(2)
    ln = b1 & 0x7F
    if ln == 126:
        ln = struct.unpack("!H", conn.recv(2))[0]
    mask = conn.recv(4) if (b1 & 0x80) else b"\x00\x00\x00\x00"
    data = bytearray()
    while len(data) < ln:
        data.extend(conn.recv(ln - len(data)))
    return bytes(b ^ mask[i & 3] for i, b in enumerate(data)).decode("utf-8")


class CatalyUnitTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()

    def test_cjk_table_width_utf16_fence_splitter_and_voice_magic_bytes(self):
        self.assertEqual(formatting.east_asian_display_width("한글ab"), 6)
        md = (
            "| 이름 | 상태 | 메모 |\n"
            "| :--- | :---: | ---: |\n"
            "| 뮺동화 | 완료 | 100 |\n"
            "| 닷동화 | 대기 | 25 |\n"
        )
        rendered = formatting.render_gfm_tables(md)
        self.assertIn("```text", rendered)
        # Every line inside the aligned table block must have equal display width
        tbl_lines = [ln for ln in rendered.splitlines() if ln.startswith("| ")]
        self.assertEqual(len({formatting.east_asian_display_width(ln) for ln in tbl_lines}), 1)

        long_code = "```python\n" + "\n".join(f"print('🦄한글_{i}')" for i in range(260)) + "\n```"
        chunks = formatting.split_for_discord(long_code, max_units=600)
        self.assertGreater(len(chunks), 2)
        for ch in chunks[:-1]:
            self.assertTrue(ch.endswith("```"))
            self.assertLessEqual(len(ch.encode("utf-16-le")), 1200)
        for ch in chunks[1:]:
            self.assertTrue(ch.startswith("```python\n"))

        # Voice magic-byte validation
        self.assertEqual(formatting.validate_voice_bytes(b"OggS\x00\x02audio"), "ogg")
        self.assertEqual(formatting.validate_voice_bytes(b"RIFF\x24\x00\x00\x00WAVEfmt "), "wav")
        with self.assertRaisesRegex(core.Problem, "voice_unsupported_format"):
            formatting.validate_voice_bytes(b"#!/bin/sh\nrm -rf /\n")
        with self.assertRaisesRegex(core.Problem, "voice_too_large"):
            formatting.validate_voice_bytes(b"OggS" + b"\x00" * 100, max_bytes=20)

    def test_decisions_governance_60s_180s_and_live_http_proof(self):
        form = decisions.parse_ask_form(
            '<!--bothub-form {"title": "API 키 설정", "tier": "owner", '
            '"questions": [{"id": "tok", "label": "Secret Token", "type": "password", "secret": true}]}-->'
        )
        self.assertTrue(form["needs_portal"])

        store = decisions.DecisionStore(self.home)
        t0 = 1_700_000_000
        d_owner = store.create("배포 승인", [{"id": "choice", "label": "진행할까요?", "type": "choice", "options": ["Approve", "Reject"]}],
                               tier="owner", owner_id="OWNER1", now=t0)
        d_routine = store.create("정기 캐시 정리", [{"id": "choice", "label": "모드", "type": "choice", "options": ["Safe", "Full"]}],
                                 tier="routine", owner_id="OWNER1", default_option="Safe", now=t0)

        # Non-owner rejected atomically
        with self.assertRaisesRegex(core.Problem, "decision_owner_only"):
            store.answer(d_owner["id"], "Approve", actor_id="INTRUDER", owner_id="OWNER1")

        # 60s reminder + 180s routine auto-decision (owner stays pending!)
        t1 = store.tick(now=t0 + 65)
        self.assertEqual(len(t1["warned"]), 2)
        self.assertEqual(t1["auto_settled"], [])
        t2 = store.tick(now=t0 + 185)
        self.assertEqual([d["id"] for d in t2["auto_settled"]], [d_routine["id"]])
        self.assertEqual(t2["auto_settled"][0]["answers"], {"choice": "Safe"})
        self.assertEqual(store.get(d_owner["id"])["status"], "pending")

        # First-answer-wins on owner decision
        settled = store.answer(d_owner["id"], "Approve", actor_id="OWNER1", owner_id="OWNER1")
        self.assertEqual(settled["status"], "settled")
        with self.assertRaisesRegex(core.Problem, "decision_already_settled"):
            store.answer(d_owner["id"], "Reject", actor_id="OWNER1", owner_id="OWNER1")

        # Live loopback Done=url HTTP probe
        class H(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"ok")
            def log_message(self, *a): pass

        srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.shutdown)
        self.addCleanup(srv.server_close)
        url = decisions.extract_done_url(f"Done = url http://127.0.0.1:{srv.server_port}/health")
        proof = decisions.verify_proof_url(url)
        self.assertTrue(proof["verified"])
        self.assertEqual(proof["status_code"], 200)

    def test_loopback_ws_discord_gateway_and_slack_socket_mode(self):
        # Test DiscordGateway READY + INTERACTION_CREATE dispatch
        srv_sock = socket.create_server(("127.0.0.1", 0))
        port = srv_sock.getsockname()[1]
        dispatched = []

        def run_gw():
            conn, _ = srv_sock.accept()
            req = conn.recv(4096).decode("latin-1")
            m = re.search(r"Sec-WebSocket-Key:\s*(\S+)", req, re.I)
            acc = _ws_handshake_accept(m.group(1))
            conn.sendall(f"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: {acc}\r\n\r\n".encode("ascii"))
            _ws_send_server_text(conn, json.dumps({"op": 10, "d": {"heartbeat_interval": 200}}))
            ident_msg = json.loads(_ws_recv_client_text(conn))
            if ident_msg.get("op") == 1:  # optional immediate beat
                ident_msg = json.loads(_ws_recv_client_text(conn))
            assert ident_msg["op"] == 2
            _ws_send_server_text(conn, json.dumps({"op": 0, "s": 1, "t": "READY", "d": {"session_id": "s1"}}))
            _ws_send_server_text(conn, json.dumps({"op": 0, "s": 2, "t": "MESSAGE_CREATE", "d": {"id": "99"}}))
            time.sleep(0.1)
            conn.close()
            srv_sock.close()

        t = threading.Thread(target=run_gw, daemon=True)
        t.start()
        gw = ws_client.DiscordGateway("tok", lambda ev, d: dispatched.append((ev, d)), gateway_url=f"ws://127.0.0.1:{port}/gw")
        threading.Thread(target=gw.run_once, daemon=True).start()
        self.assertTrue(gw.wait_ready(3.0))
        time.sleep(0.08)
        gw.stop()
        self.assertTrue(any(ev == "MESSAGE_CREATE" for ev, _ in dispatched))

        # Test SlackSocketMode envelope ACK
        ssrv = socket.create_server(("127.0.0.1", 0))
        sport = ssrv.getsockname()[1]
        acked = []

        def run_sm():
            conn, _ = ssrv.accept()
            req = conn.recv(4096).decode("latin-1")
            m = re.search(r"Sec-WebSocket-Key:\s*(\S+)", req, re.I)
            acc = _ws_handshake_accept(m.group(1))
            conn.sendall(f"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: {acc}\r\n\r\n".encode("ascii"))
            _ws_send_server_text(conn, json.dumps({"type": "hello"}))
            _ws_send_server_text(conn, json.dumps({"type": "interactive", "envelope_id": "env-42", "payload": {"k": 1}}))
            acked.append(json.loads(_ws_recv_client_text(conn)))
            conn.close()
            ssrv.close()

        st = threading.Thread(target=run_sm, daemon=True)
        st.start()
        sm = ws_client.SlackSocketMode("xapp-test-12345678901234567890", lambda env: {"text": "ok"}, ws_url=f"ws://127.0.0.1:{sport}/sm")
        sm.run_once()
        self.assertEqual(acked[0]["envelope_id"], "env-42")
        self.assertEqual(acked[0]["payload"], {"text": "ok"})


class PortalHttpAndBridgesTests(Loopback):
    class _R:
        settings = {n: {"enabled": True} for n in MODELS}
        def precheck(self, name, ws): return core.digest(name)
        def submit(self, job):
            if "delegate-step" in job["prompt"]:
                return {"state": "completed", "output": '<bothub-delegate model="muse">하위 점검</bothub-delegate>'}
            return {"state": "completed", "output": "단계 완료: " + job["prompt"]}

    def setUp(self):
        self.start_hub(self._R(), set(), ())
        for m in ("muse", "dots"):
            threading.Thread(target=self.hub.run, args=(m,), daemon=True).start()
        def stop_worker():
            self.hub.stop.set()
            for ev in self.hub.wake.values():
                ev.set()
            self.hub.notify()
        self.addCleanup(stop_worker)

    def test_portal_capability_page_secret_form_and_csrf_over_http(self):
        dec = self.http("/v1/decisions", {
            "title": "비밀 키 입력",
            "questions": [{"id": "api_key", "label": "Secret API Key", "type": "password", "secret": True}],
            "owner_id": "OWNER1",
        }, status=201)
        self.assertTrue(dec["portal_url"].startswith("http://127.0.0.1:"))

        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        # Open /p/<token> WITHOUT Bearer header (browser flow!)
        with opener.open(dec["portal_url"], timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            self.assertIn("default-src 'none'", resp.headers.get("Content-Security-Policy", ""))
            html_body = resp.read().decode("utf-8")
        m_csrf = re.search(r"name='csrf_token' value='([^']+)'", html_body)
        self.assertTrue(m_csrf)

        # Bad CSRF rejected
        bad_req = urllib.request.Request(
            dec["portal_url"],
            data=b"csrf_token=wrong&api_key=supersecret99",
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            method="POST",
        )
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            opener.open(bad_req, timeout=5)
        self.assertEqual(ctx.exception.code, 403)
        ctx.exception.close()

        # Valid CSRF settles decision while masking secret value!
        ok_req = urllib.request.Request(
            dec["portal_url"],
            data=f"csrf_token={m_csrf.group(1)}&api_key=supersecret99".encode(),
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            method="POST",
        )
        with opener.open(ok_req, timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            self.assertIn("제출 완료", resp.read().decode("utf-8"))
        fetched = decisions.DecisionStore(self.home).get(dec["id"])
        self.assertEqual(fetched["status"], "settled")
        self.assertEqual(fetched["answers"], {"api_key": "[REDACTED]"})

    def test_autonomy_superkit_and_discord_slack_cataly_commands(self):
        # /superkit multi-step delegation
        res = autonomy.run_autonomous_step(
            self.home,
            lambda c, a: (
                self.http("/v1/jobs", {k: v for k, v in a.items() if k != "key"}, key=a["key"], status=201)
                if c == "hub_delegate" else self.http(f"/v1/jobs/{a['id']}?wait=5")
            ),
            model="muse", prompt="delegate-step 시작", key_prefix="auto-k", max_steps=3,
        )
        self.assertEqual(len(res["steps"]), 2)
        self.assertIn("하위 점검", res["output"])

        # Rich Synthetic Discord verifying @Bot dot Undo button, #ops single-message PATCH board, thread title ✅, reactions & owes
        dc_bot = DiscordBot("111111111111111111", "222222222222222222", "333333333333333333", "444444444444444444", "tok_" + "x" * 44, MODELS)
        (self.home / "discord").mkdir(mode=0o700, exist_ok=True)
        store = discord_bridge.Journal(self.home / "discord", dc_bot)

        class RichDiscord:
            def __init__(self):
                self.rows = []
                self.msgs = {}
                self.edits = []
                self.reactions = []
                self.ch_mods = []
                self.callbacks = []
                self.ch_name = "work-thread"
            def me(self): return {"id": dc_bot.bot_id, "bot": True}
            def channel(self, cid): return {"id": cid, "guild_id": dc_bot.guild_id, "type": 0, "name": self.ch_name, "topic": "테스트 채널 규칙"}
            def messages(self, cid, *, after=None, limit=50):
                return [m for m in self.rows if not after or int(m["id"]) > int(after)][:limit]
            def add_reaction(self, cid, mid, emoji): self.reactions.append((mid, emoji))
            def typing(self, cid): pass
            def modify_channel(self, cid, **fields):
                self.ch_name = fields.get("name", self.ch_name)
                self.ch_mods.append((cid, fields))
                return {"id": cid, **fields}
            def post(self, cid, ref, text, nonce):
                rid = str(int(time.time() * 1000) + len(self.msgs) + 500) + "000000"
                doc = {"id": rid, "channel_id": cid, "content": text, "author": self.me(),
                       **({"message_reference": {"message_id": ref, "channel_id": cid}} if ref else {})}
                self.msgs[rid] = doc
                return doc
            def post_rich(self, cid, ref, text, nonce, *, components=None, embeds=None):
                doc = self.post(cid, ref, text, nonce)
                doc["components"] = components
                return doc
            def edit_message(self, cid, mid, text, *, components=None, embeds=None):
                self.edits.append((mid, text, components))
                self.msgs[mid]["content"] = text
                return self.msgs[mid]
            def interaction_callback(self, iid, tok, payload): self.callbacks.append(payload)
            def message(self, cid, mid): return self.msgs[mid]

        http = RichDiscord()
        def call(cmd, args):
            import bothub
            with patch.object(bothub, "ports", return_value=[self.o.server_port, 1]):
                return bothub.call(self.home, "owner", cmd, args)

        bridge = discord_bridge.Bridge(dc_bot, http, store, call, home=self.home)
        bridge.begin()
        base_id = (int(time.time() * 1000) - discord_bridge.DISCORD_EPOCH) << 22
        http.rows = [
            {"id": str(base_id + 100), "author": {"id": dc_bot.owner_id}, "guild_id": dc_bot.guild_id, "channel_id": dc_bot.channel_id,
             "mentions": [{"id": dc_bot.bot_id}], "type": 0, "content": f"<@{dc_bot.bot_id}> dot main set 디코로 바꾼 지침"},
            {"id": str(base_id + 200), "author": {"id": dc_bot.owner_id}, "guild_id": dc_bot.guild_id, "channel_id": dc_bot.channel_id,
             "mentions": [{"id": dc_bot.bot_id}], "type": 0, "content": f"<@{dc_bot.bot_id}> board"},
            {"id": str(base_id + 300), "author": {"id": dc_bot.owner_id}, "guild_id": dc_bot.guild_id, "channel_id": dc_bot.channel_id,
             "mentions": [{"id": dc_bot.bot_id}], "type": 0, "content": f"<@{dc_bot.bot_id}> thread done"},
        ]
        bridge.scan()
        for _ in range(10):
            bridge.process()
        # Reactions: 👀 on intake and ✅ on confirm!
        self.assertTrue(any(e == "👀" for _, e in http.reactions))
        self.assertTrue(any(e == "✅" for _, e in http.reactions))
        self.assertEqual(store.pending_owes(), 0)
        # Dot instructions saved + Undo button posted
        self.assertEqual(dotomation_bridge.get_dot_instructions(self.home, "main")["personal_text"], "디코로 바꾼 지침")
        undo_msgs = [m for m in http.msgs.values() if m.get("components") and "bh_dot_undo:" in json.dumps(m["components"])]
        self.assertTrue(undo_msgs)
        # Non-owner clicking Undo receives flags:64 ephemeral rejection
        undo_cid = undo_msgs[0]["components"][0]["components"][0]["custom_id"]
        rej = bridge.handle_interaction({"id": "999", "token": "t", "member": {"user": {"id": "888888888888888888"}}, "data": {"custom_id": undo_cid}, "message": undo_msgs[0]})
        self.assertEqual(rej["data"]["flags"], 64)
        # Calling board a second time PATCHes the exact same #ops message in place!
        bridge.update_ops_board()
        self.assertTrue(http.edits)
        # @Bot thread done prefixed title with ✅
        self.assertTrue(any(f.get("name", "").startswith("✅ ") for _, f in http.ch_mods))

        # @Bot discuss muse,dots opens a shared thread and chains both bots in order
        http.rows.append({
            "id": str(base_id + 400), "author": {"id": dc_bot.owner_id}, "guild_id": dc_bot.guild_id,
            "channel_id": dc_bot.channel_id, "mentions": [{"id": dc_bot.bot_id}], "type": 0,
            "content": f"<@{dc_bot.bot_id}> discuss muse,dots 아키텍처 장단점 비교",
        })
        bridge.scan()
        for _ in range(6):
            bridge.process()
        discuss_replies = [m["content"] for m in http.msgs.values() if "공유 스레드 토론" in m["content"]]
        self.assertTrue(discuss_replies)
        self.assertIn("**[muse]**", discuss_replies[-1])
        self.assertIn("**[dots]**", discuss_replies[-1])
        # Verify both bots actually posted into the shared Hub thread (so dots received muse's post!)
        threads = self.http("/v1/threads")["threads"]
        self.assertTrue(any(set(t["members"]) == {"muse", "dots"} and t["posts"] >= 3 for t in threads))
