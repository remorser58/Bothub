"""Small Slack Web API client. One HTTPS exchange per call, no redirects or retries."""
from concurrent.futures import Future, InvalidStateError, TimeoutError as FutureTimeout
from contextlib import closing, suppress
from decimal import Decimal, InvalidOperation
import http.client
import json
import math
import os
import re
import ssl
import threading
from urllib.parse import urlencode, urlsplit

from providers import _deadline, unique_fields


_MAX_BYTES = 4 * 1024 * 1024
_DIAL_SECONDS = 8
_IO_SECONDS = 12
_DIALS = threading.BoundedSemaphore(4)
_AGENT = "BothubSlackBot (https://github.com/remorser58/Bothub, 1.0)"
_CODES = {401: "slack_unauthorized", 403: "slack_forbidden", 404: "slack_not_found"}


class SlackError(Exception):
    """Safe for operational logs. An uncertain POST must never be automatically repeated."""

    def __init__(self, code: str, retry_after: float = 0.0, uncertain: bool = False):
        super().__init__(code)
        self.code = code
        self.retry_after = float(retry_after)
        self.uncertain = uncertain


def _connect():
    if not _DIALS.acquire(blocking=False):
        raise TimeoutError
    future = Future()

    def dial():
        conn = None
        try:
            tls = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            tls.minimum_version = ssl.TLSVersion.TLSv1_2
            tls.load_default_certs()
            tls.set_alpn_protocols(["http/1.1"])
            proxy = os.environ.get("BOTHUB_HTTPS_PROXY", "").strip()
            if proxy:
                parsed = urlsplit(proxy)
                conn = http.client.HTTPSConnection(parsed.hostname, parsed.port or 8080,
                                                   timeout=_DIAL_SECONDS, context=tls)
                conn.set_tunnel("slack.com", 443)
            else:
                conn = http.client.HTTPSConnection("slack.com", timeout=_DIAL_SECONDS, context=tls)
            conn.connect()
        except Exception:
            if conn is not None:
                with suppress(OSError):
                    conn.close()
            conn = None
        finally:
            _DIALS.release()
        try:
            future.set_result(conn)
        except InvalidStateError:
            if conn is not None:
                conn.close()

    try:
        threading.Thread(target=dial, daemon=True).start()
    except RuntimeError:
        _DIALS.release()
        raise OSError from None
    try:
        conn = future.result(timeout=_DIAL_SECONDS)
    except (FutureTimeout, KeyboardInterrupt):
        if not future.cancel() and future.result() is not None:
            future.result().close()
        raise
    if conn is None:
        raise OSError
    return conn


def _user_id(value):
    return type(value) is str and re.fullmatch(r"[UW][A-Z0-9]{8,14}", value) is not None


def _channel_id(value):
    return type(value) is str and re.fullmatch(r"[CGD][A-Z0-9]{8,14}", value) is not None


def _ts(value):
    return type(value) is str and re.fullmatch(r"[0-9]{10}\.[0-9]{6}", value) is not None


def _ts_val(value):
    try:
        return Decimal(value)
    except (InvalidOperation, ValueError):
        raise ValueError from None


def _input(ok):
    if not ok:
        raise SlackError("slack_invalid_request")


def _check(ok):
    if not ok:
        raise ValueError


def _decode(response):
    headers = response.headers
    _check(len(headers.get_all("Content-Type", [])) == 1
           and headers.get_content_type() == "application/json")
    lengths = headers.get_all("Content-Length", [])
    encodings = headers.get_all("Transfer-Encoding", [])
    _check(not encodings or (len(encodings) == 1 and encodings[0].lower() == "chunked" and not lengths))
    if lengths:
        _check(len(lengths) == 1 and re.fullmatch("[0-9]{1,10}", lengths[0])
               and int(lengths[0]) <= _MAX_BYTES)
    raw = response.read(_MAX_BYTES + 1)
    _check(len(raw) <= _MAX_BYTES and (not lengths or len(raw) == int(lengths[0])))
    return json.loads(raw.decode("utf-8"), object_pairs_hook=unique_fields)


def _rate_delay(response):
    value = response.getheader("Retry-After", "")
    if re.fullmatch(r"[0-9]{1,10}(?:\.[0-9]+)?", value):
        val = float(value)
        if math.isfinite(val) and val > 0:
            return val
    return 1.0


def _slack_error_code(err: str | None) -> str:
    if err in ("invalid_auth", "not_authed", "token_revoked", "account_inactive"):
        return "slack_unauthorized"
    if err in ("missing_scope", "not_in_channel", "channel_not_found", "restricted_action"):
        return "slack_forbidden" if err in ("missing_scope", "restricted_action") else "slack_not_found"
    if err == "ratelimited":
        return "slack_rate_limited"
    return "slack_rejected"


class SlackHTTP:
    def __init__(self, token: str):
        if type(token) is not str or not re.fullmatch(r"xoxb-[A-Za-z0-9-]{20,256}", token):
            raise SlackError("slack_invalid_token")
        self._token = token

    def _request(self, method_path, validate, payload=None):
        post = payload is not None
        body = None
        headers = {"Authorization": "Bearer " + self._token, "User-Agent": _AGENT,
                   "Accept": "application/json", "Connection": "close"}
        if post:
            headers["Content-Type"] = "application/json; charset=utf-8"
            body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()
            _input(self._token.encode() not in body)
        try:
            with closing(_connect()) as conn, _deadline(conn.sock, _IO_SECONDS):
                conn.request("POST" if post else "GET", "/api/" + method_path, body=body, headers=headers)
                with conn.getresponse() as reply:
                    status = reply.status
                    if status == 429:
                        raise SlackError("slack_rate_limited", _rate_delay(reply))
                    if 400 <= status < 500:
                        raise SlackError(_CODES.get(status, "slack_rejected"), uncertain=post and status == 408)
                    if status >= 500:
                        raise SlackError("slack_unavailable", uncertain=post)
                    _check(status == 200)
                    result = _decode(reply)
                    normalized = json.dumps(result, ensure_ascii=False, allow_nan=False).encode()
                    _check(self._token.encode() not in normalized and isinstance(result, dict))
                    if not result.get("ok"):
                        err_name = result.get("error")
                        raise SlackError(_slack_error_code(err_name), uncertain=False)
                    validate(result)
                    return result
        except SlackError:
            raise
        except (OSError, FutureTimeout, http.client.HTTPException):
            code = "slack_network"
        except (ValueError, OverflowError, RecursionError, TypeError, KeyError):
            code = "slack_protocol"
        raise SlackError(code, uncertain=post)

    def me(self) -> dict:
        def validate(data):
            _check(_user_id(data.get("user_id")))
        return self._request("auth.test", validate, {})

    def channel(self, channel_id: str) -> dict:
        _input(_channel_id(channel_id))

        def validate(data):
            ch = data.get("channel")
            _check(isinstance(ch, dict) and ch.get("id") == channel_id)
        return self._request("conversations.info?" + urlencode({"channel": channel_id}), validate)

    def messages(self, channel_id: str, *, after: str | None = None, limit: int = 50) -> list[dict]:
        _input(_channel_id(channel_id) and (after is None or _ts(after)))
        _input(type(limit) is int and 1 <= limit <= 100)
        params = {"channel": channel_id, "limit": str(limit)}
        if after is not None:
            params["oldest"] = after
            params["inclusive"] = "false"

        def validate(data):
            rows = data.get("messages")
            _check(isinstance(rows, list) and len(rows) <= limit)
            seen = set()
            for row in rows:
                _check(isinstance(row, dict) and _ts(row.get("ts")) and isinstance(row.get("text", ""), str))
                ts = row["ts"]
                _check(ts not in seen and (after is None or _ts_val(ts) > _ts_val(after)))
                seen.add(ts)
        return self._request("conversations.history?" + urlencode(params), validate).get("messages", [])

    def message(self, channel_id: str, message_ts: str) -> dict:
        _input(_channel_id(channel_id) and _ts(message_ts))
        params = {"channel": channel_id, "ts": message_ts, "limit": "1", "inclusive": "true"}

        def validate(data):
            rows = data.get("messages")
            _check(isinstance(rows, list) and len(rows) >= 1 and isinstance(rows[0], dict)
                   and rows[0].get("ts") == message_ts)
        rows = self._request("conversations.replies?" + urlencode(params), validate)["messages"]
        return rows[0]

    def post(self, channel_id: str, thread_ts: str | None, text: str) -> dict:
        _input(_channel_id(channel_id) and (thread_ts is None or _ts(thread_ts)))
        _input(type(text) is str and 0 < len(text) <= 3500 and text.strip()
               and "\x00" not in text and not re.search(r"[\ud800-\udfff]", text))
        payload = {"channel": channel_id, "text": text}
        if thread_ts is not None:
            payload["thread_ts"] = thread_ts

        def validate(data):
            msg = data.get("message") or {}
            _check(_ts(data.get("ts")) and data.get("channel") == channel_id
                   and isinstance(msg, dict) and msg.get("text") == text
                   and (thread_ts is None or msg.get("thread_ts") == thread_ts))
        return self._request("chat.postMessage", validate, payload)

    def post_rich(self, channel_id: str, thread_ts: str | None, text: str, *, blocks: list[dict] | None = None) -> dict:
        _input(_channel_id(channel_id) and (thread_ts is None or _ts(thread_ts)))
        _input(type(text) is str and 0 < len(text) <= 3500 and "\x00" not in text
               and not re.search(r"[\ud800-\udfff]", text))
        payload: dict = {"channel": channel_id, "text": text}
        if thread_ts is not None:
            payload["thread_ts"] = thread_ts
        if blocks is not None:
            payload["blocks"] = blocks
        def validate(data):
            _check(_ts(data.get("ts")) and data.get("channel") == channel_id)
        return self._request("chat.postMessage", validate, payload)

    def edit_message(self, channel_id: str, message_ts: str, text: str, *, blocks: list[dict] | None = None) -> dict:
        _input(_channel_id(channel_id) and _ts(message_ts))
        _input(type(text) is str and 0 < len(text) <= 3500 and "\x00" not in text)
        payload: dict = {"channel": channel_id, "ts": message_ts, "text": text}
        if blocks is not None:
            payload["blocks"] = blocks
        def validate(data):
            _check(_ts(data.get("ts")) and data.get("channel") == channel_id)
        return self._request("chat.update", validate, payload)

    def add_reaction(self, channel_id: str, message_ts: str, name: str) -> dict:
        _input(_channel_id(channel_id) and _ts(message_ts) and isinstance(name, str) and bool(name.strip()))
        return self._request("reactions.add", lambda d: None, {"channel": channel_id, "timestamp": message_ts, "name": name.strip()})

    def remove_reaction(self, channel_id: str, message_ts: str, name: str) -> dict:
        _input(_channel_id(channel_id) and _ts(message_ts) and isinstance(name, str) and bool(name.strip()))
        return self._request("reactions.remove", lambda d: None, {"channel": channel_id, "timestamp": message_ts, "name": name.strip()})

    def post_ephemeral(self, channel_id: str, user_id: str, text: str, *, thread_ts: str | None = None,
                       blocks: list[dict] | None = None) -> dict:
        _input(_channel_id(channel_id) and _user_id(user_id) and isinstance(text, str) and bool(text.strip()))
        payload: dict = {"channel": channel_id, "user": user_id, "text": text}
        if thread_ts is not None:
            payload["thread_ts"] = thread_ts
        if blocks is not None:
            payload["blocks"] = blocks
        return self._request("chat.postEphemeral", lambda d: None, payload)

    def set_topic(self, channel_id: str, topic: str) -> dict:
        _input(_channel_id(channel_id) and isinstance(topic, str))
        return self._request("conversations.setTopic", lambda d: None, {"channel": channel_id, "topic": topic[:250]})

    def open_socket_url(self, app_token: str) -> str:
        _input(isinstance(app_token, str) and re.fullmatch(r"xapp-[A-Za-z0-9-]{20,256}", app_token) is not None)
        body = b"{}"
        headers = {"Authorization": "Bearer " + app_token, "User-Agent": _AGENT,
                   "Content-Type": "application/json; charset=utf-8", "Connection": "close"}
        try:
            with closing(_connect()) as conn, _deadline(conn.sock, _IO_SECONDS):
                conn.request("POST", "/api/apps.connections.open", body=body, headers=headers)
                with conn.getresponse() as reply:
                    _check(reply.status == 200)
                    data = _decode(reply)
                    _check(isinstance(data, dict) and data.get("ok") is True and isinstance(data.get("url"), str))
                    return data["url"]
        except (OSError, FutureTimeout, http.client.HTTPException):
            raise SlackError("slack_network") from None
        except (ValueError, OverflowError, RecursionError, TypeError, KeyError):
            raise SlackError("slack_protocol") from None
