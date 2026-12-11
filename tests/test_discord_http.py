"""Discord REST contract using fake HTTPS connections only."""
from email.message import Message
import json
import ssl
import threading
import unittest
from unittest.mock import patch

import discord_http as rest


TOKEN = "synthetic.discord-credential_for-tests"
CHANNEL, REFERENCE, RECEIPT = "100", "101", "102"
NONCE = "hub.42_nonce"
TEXT = "한글 👋 @everyone <@123>"
BOT = {"id":"123", "bot":True}
ROW = {"id":RECEIPT, "channel_id":CHANNEL, "content":TEXT, "author":BOT,
       "message_reference":{"channel_id":CHANNEL, "message_id":REFERENCE}, "nonce":NONCE}


class Reply:
    def __init__(self, obj=None, status=200, *, raw=None):
        self.status = status
        self.raw = json.dumps(obj).encode() if raw is None else raw
        self.headers = Message()
        self.headers["Content-Type"] = "application/json; charset=utf-8"
        self.headers["Content-Length"] = str(len(self.raw))

    def getheader(self, name, default=None):
        return self.headers.get(name, default)

    def read(self, n):
        return self.raw[:n]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        pass


class DiscordHTTPTests(unittest.TestCase):
    def setUp(self):
        fake = patch("discord_http.http.client.HTTPSConnection")
        self.https = fake.start()
        self.addCleanup(fake.stop)
        self.conn = self.https.return_value
        self.api = rest.DiscordHTTP(TOKEN)
        self.conn.getresponse.return_value = Reply(ROW)

    def post(self):
        return self.api.post(CHANNEL, REFERENCE, TEXT, NONCE)

    def error(self, operation, code, uncertain=False):
        with self.assertRaises(rest.DiscordError) as caught:
            operation()
        exc = caught.exception
        self.assertEqual(exc.code, code)
        self.assertIs(exc.uncertain, uncertain)
        self.assertIsInstance(exc.retry_after, float)
        self.assertNotIn(TOKEN, repr(exc))
        self.assertNotIn(TEXT, str(exc))
        self.assertIsNone(exc.__context__)
        return exc

    def test_identity_channel_list_and_receipt(self):
        channel = {"id":CHANNEL, "last_message_id":RECEIPT, "type":0, "guild_id":"222"}
        for operation, path, obj in (
                (self.api.me, "/users/@me", BOT),
                (lambda: self.api.channel(CHANNEL), "/channels/100", channel),
                (lambda: self.api.messages(CHANNEL), "/channels/100/messages?limit=50", []),
                (lambda: self.api.messages(CHANNEL, after=REFERENCE, limit=3),
                 "/channels/100/messages?limit=3&after=101", [ROW]),
                (lambda: self.api.message(CHANNEL, RECEIPT), "/channels/100/messages/102", ROW)):
            self.conn.getresponse.return_value = Reply(obj)
            self.assertEqual(operation(), obj)
            args, kwargs = self.conn.request.call_args
            self.assertEqual(args, ("GET", "/api/v10" + path))
            self.assertIsNone(kwargs["body"])
            self.assertEqual(kwargs["headers"]["Authorization"], "Bot " + TOKEN)
            self.assertTrue(kwargs["headers"]["User-Agent"].startswith("DiscordBot ("))
        self.assertEqual(self.https.call_args.args, ("discord.com",))
        context = self.https.call_args.kwargs["context"]
        self.assertTrue(context.check_hostname)
        self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
        self.assertGreaterEqual(context.minimum_version, ssl.TLSVersion.TLSv1_2)
        self.assertGreater(self.https.call_args.kwargs["timeout"], 0)
        self.assertEqual(self.conn.close.call_count, 5)

    def test_reply_is_single_scoped_and_silent(self):
        self.assertEqual(self.post(), ROW)
        self.conn.request.assert_called_once()
        args, kw = self.conn.request.call_args
        self.assertEqual(args, ("POST", "/api/v10/channels/100/messages"))
        self.assertNotIn(TOKEN.encode(), kw["body"])
        self.assertEqual(json.loads(kw["body"]), {
            "content":TEXT, "nonce":NONCE, "enforce_nonce":True, "flags":4,
            "message_reference":{"type":0,"message_id":REFERENCE, "channel_id":CHANNEL,
                                 "fail_if_not_exists":True},
            "allowed_mentions":{"parse":[], "replied_user":False}})
        self.assertNotIn(TOKEN, repr(self.api))

    def test_noncanonical_snowflakes_and_invalid_limits_never_dial(self):
        for bad in ("", "0", "-1", "01", "1\n", "12/3", "１２３", str(2**64), True, 1):
            self.error(lambda: self.api.channel(bad), "discord_invalid_request")
            self.error(lambda: self.api.message(CHANNEL, bad), "discord_invalid_request")
            self.error(lambda: self.api.messages(CHANNEL, after=bad), "discord_invalid_request")
            self.error(lambda: self.api.post(CHANNEL, bad, TEXT, NONCE), "discord_invalid_request")
        for bad in (-1, 0, 101, 1.0, True):
            self.error(lambda: self.api.messages(CHANNEL, limit=bad), "discord_invalid_request")
        self.https.assert_not_called()

    def test_tokens_nonces_and_utf16_limits(self):
        for token in ("", "Bot " + TOKEN, "mfa." + TOKEN, TOKEN + "\r\nX: bad", "abc🦆", None):
            self.error(lambda: rest.DiscordHTTP(token), "discord_invalid_token")
        for nonce in ("", "bad\n", "x"*26, None):
            self.error(lambda: self.api.post(CHANNEL, REFERENCE, TEXT, nonce), "discord_invalid_request")
        for text in ("", " \t", "x"*2001, "🚀"*1000 + "x", "\ud800", "x\0", TOKEN, True):
            self.error(lambda: self.api.post(CHANNEL, REFERENCE, text, NONCE), "discord_invalid_request")
        self.https.assert_not_called()
        for text in ("가"*2000, "🚀"*1000):
            self.conn.getresponse.return_value = Reply(dict(ROW, content=text))
            self.assertEqual(self.api.post(CHANNEL, REFERENCE, text, NONCE)["content"], text)

    def test_429_larger_delay_or_safe_fallback(self):
        for retry, raw, delay in (("65", b'{"retry_after":64.57}', 65.0),
                                  ("0.5", b'{"retry_after":1.75}', 1.75),
                                  (None, b'{"retry_after":0.25}', .25),
                                  ("2", b'not json', 2.0),
                                  ("-1", b'{"retry_after":1e999}', 1.0)):
            res = Reply(status=429, raw=raw)
            if retry is not None:
                res.headers["Retry-After"] = retry
            self.conn.getresponse.return_value = res
            err = self.error(self.post, "discord_rate_limited")
            self.assertEqual(err.retry_after, delay)
        self.assertEqual(self.conn.request.call_count, 5)

    def test_no_redirect_retry_or_server_details(self):
        for status, code, uncertain in ((302, "discord_protocol", True),
                                         (400, "discord_rejected", False),
                                         (401, "discord_unauthorized", False),
                                         (403, "discord_forbidden", False),
                                         (404, "discord_not_found", False),
                                         (408, "discord_rejected", True),
                                         (503, "discord_unavailable", True)):
            res = Reply({"message":TOKEN+TEXT}, status=status)
            res.headers["Location"] = "https://outside.invalid/"
            self.conn.getresponse.return_value = res
            self.error(self.post, code, uncertain)
            self.error(self.api.me, code)
        self.assertEqual(self.conn.request.call_count, 14)

    def test_post_errors_are_ambiguous_and_sanitized(self):
        self.conn.getresponse.side_effect = TimeoutError(TOKEN + TEXT)
        self.error(self.post, "discord_network", True)
        self.error(self.api.me, "discord_network")
        self.assertEqual(self.conn.request.call_count, 2)
        self.conn.connect.side_effect = ssl.SSLError(TOKEN)
        self.error(self.post, "discord_network", True)
        self.assertEqual(self.conn.request.call_count, 2)

    def test_wrong_reply_rejected(self):
        for changes in ({"id":"-1"}, {"content":"mismatch"}, {"author":{"id":1}},
                        {"channel_id":"111"}, {"author":{"id":"123","bot":False}},
                        {"nonce":"different"}, {"message_reference":{}},
                        {"message_reference":{"channel_id":"100", "message_id":"99"}},
                        {"extra":{"token":TOKEN}}):
            self.conn.getresponse.return_value = Reply(dict(ROW, **changes))
            self.error(self.post, "discord_protocol", True)

    def test_wrong_source_stale_and_duplicate_messages(self):
        for rows in ([ROW, ROW], [dict(ROW, channel_id="111")], [dict(ROW, id=REFERENCE)], [None]):
            self.conn.getresponse.return_value = Reply(rows)
            self.error(lambda: self.api.messages(CHANNEL, after=REFERENCE), "discord_protocol")
        self.conn.getresponse.return_value = Reply(ROW)
        self.error(lambda: self.api.message(CHANNEL, REFERENCE), "discord_protocol")
        self.error(lambda: self.api.channel(CHANNEL), "discord_protocol")
        self.conn.getresponse.return_value = Reply({"id":"123","bot":False})
        self.error(self.api.me, "discord_protocol")

    def test_invalid_encoding_framing_or_json(self):
        for raw in (b'{"id":7,"id":"123","bot":true}', b'\xff', b'{"id":"123","bot":true,"v":NaN}',
                    b'[]', b'{"id":"123","bot":true,"v":"\\ud800"}', b'{'*1200):
            self.conn.getresponse.return_value = Reply(raw=raw)
            self.error(self.api.me, "discord_protocol")
        for field, val in (("Content-Length", "10"), ("Transfer-Encoding", "chunked")):
            reply = Reply(BOT)
            reply.headers[field] = val
            self.conn.getresponse.return_value = reply
            self.error(self.api.me, "discord_protocol")
        self.conn.getresponse.return_value = Reply(BOT)
        with patch("discord_http._MAX_BYTES", 3):
            self.error(self.api.me, "discord_protocol")

    def test_slow_dial_never_sends_late(self):
        unblock, closed = threading.Event(), threading.Event()
        self.conn.connect.side_effect = lambda: unblock.wait(2)
        self.conn.close.side_effect = closed.set
        try:
            with patch("discord_http._DIAL_SECONDS", .05):
                self.error(self.post, "discord_network", True)
        finally:
            unblock.set()
        self.assertTrue(closed.wait(2))
        self.conn.request.assert_not_called()

    def test_slow_response_triggers_socket_shutdown(self):
        closed = threading.Event()
        self.conn.sock.shutdown.side_effect = lambda _: closed.set()
        def stalled():
            if closed.wait(2):
                raise OSError("closed")
            self.fail("deadline did not interrupt the read")
        self.conn.getresponse.side_effect = stalled
        with patch("discord_http._IO_SECONDS", .05):
            self.error(self.post, "discord_network", True)
        self.conn.request.assert_called_once()
