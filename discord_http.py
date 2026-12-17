"""Small Discord REST v10 client. One HTTPS exchange per call, no redirects or retries."""
from concurrent.futures import Future, InvalidStateError, TimeoutError as FutureTimeout
from contextlib import closing, suppress
from functools import cache
import http.client
import json
import math
import os
import re
import ssl
import threading
import time
from urllib.parse import urlsplit

from providers import _deadline, unique_fields


_MAX_BYTES = 4 * 1024 * 1024
_DIAL_SECONDS = 8
_IO_SECONDS = 12
_DIALS = threading.BoundedSemaphore(4)
_AGENT = "DiscordBot (https://github.com/remorser58/Bothub, 1.0)"
_CODES = {401:"discord_unauthorized", 403:"discord_forbidden", 404:"discord_not_found"}


class DiscordError(Exception):
    """Safe for operational logs. An uncertain POST must never be automatically repeated."""

    def __init__(self, code: str, retry_after: float = 0.0, uncertain: bool = False):
        super().__init__(code)
        self.code = code
        self.retry_after = float(retry_after)
        self.uncertain = uncertain


@cache
def _tls_context() -> ssl.SSLContext:
    """Share a read-only trust store. Every exchange still dials a fresh socket."""
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    tls.minimum_version = ssl.TLSVersion.TLSv1_2
    tls.load_default_certs()
    tls.set_alpn_protocols(["http/1.1"])
    return tls


def _connect():
    # A socket timeout alone cannot bound getaddrinfo. Dial workers have no bot
    # token or request body, so even late DNS success cannot send a message.
    # Gateways and room scans start together. Queue within the original dial budget.
    deadline = time.monotonic() + _DIAL_SECONDS
    if not _DIALS.acquire(timeout=_DIAL_SECONDS):
        raise TimeoutError
    future = Future()

    def dial():
        conn = None
        try:
            tls = _tls_context()
            proxy = os.environ.get("BOTHUB_HTTPS_PROXY", "").strip()
            if proxy:
                parsed = urlsplit(proxy)
                conn = http.client.HTTPSConnection(parsed.hostname, parsed.port or 8080,
                                                   timeout=_DIAL_SECONDS, context=tls)
                conn.set_tunnel("discord.com", 443)
            else:
                conn = http.client.HTTPSConnection("discord.com", timeout=_DIAL_SECONDS, context=tls)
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
        conn = future.result(timeout=max(0, deadline - time.monotonic()))
    except (FutureTimeout, KeyboardInterrupt):
        if not future.cancel() and future.result() is not None:
            future.result().close()
        raise
    if conn is None:
        raise OSError
    return conn


def _snowflake(value):
    return (type(value) is str and 0 < len(value) <= 20 and value[0] != "0"
            and value.isascii() and value.isdecimal() and int(value) < 2**64)


def _input(ok):
    if not ok:
        raise DiscordError("discord_invalid_request")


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
    waits = []
    value = response.getheader("Retry-After", "")
    if re.fullmatch(r"[0-9]{1,10}(?:\.[0-9]+)?", value):
        waits.append(float(value))
    with suppress(OSError, http.client.HTTPException, ValueError, OverflowError, RecursionError):
        obj = _decode(response)
        delay = obj.get("retry_after") if isinstance(obj, dict) else None
        if type(delay) in (int, float) and delay > 0 and math.isfinite(delay):
            waits.append(float(delay))
    return max(waits, default=0.0) or 1.0


def _message(obj, channel_id):
    _check(isinstance(obj, dict) and _snowflake(obj.get("id"))
           and obj.get("channel_id") == channel_id and isinstance(obj.get("content"), str)
           and isinstance(obj.get("author"), dict) and _snowflake(obj["author"].get("id")))


class DiscordHTTP:
    def __init__(self, token: str):
        if (type(token) is not str or not re.fullmatch(r"[A-Za-z0-9_.-]{1,256}", token)
                or token.lower().startswith("mfa.")):
            raise DiscordError("discord_invalid_token")
        self._token = token

    def _request(self, path, validate, payload=None, *, method=None, empty_ok=False):
        if method is None:
            method = "POST" if payload is not None else "GET"
        post = method in ("POST", "PUT", "PATCH")
        body = None
        headers = {"Authorization":"Bot " + self._token, "User-Agent":_AGENT,
                   "Accept":"application/json", "Connection":"close"}
        if payload is not None:
            headers["Content-Type"] = "application/json"
            body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()
            _input(self._token.encode() not in body)
        try:
            with closing(_connect()) as conn, _deadline(conn.sock, _IO_SECONDS):
                conn.request(method, "/api/v10" + path, body=body, headers=headers)
                with conn.getresponse() as reply:
                    status = reply.status
                    if status == 429:
                        raise DiscordError("discord_rate_limited", _rate_delay(reply))
                    if 400 <= status < 500:
                        raise DiscordError(_CODES.get(status, "discord_rejected"),
                                           uncertain=post and status == 408)
                    if status >= 500:
                        raise DiscordError("discord_unavailable", uncertain=post)
                    _check(status in ((200, 201, 204) if empty_ok else ((200, 201) if post else (200,))))
                    if status == 204 or empty_ok and not reply.getheader("Content-Length", "").strip("0"):
                        if status == 204:
                            validate({})
                            return {}
                    result = _decode(reply)
                    # Detect reflected secrets even if JSON-escaped. Reject
                    # non-finite numbers and unpaired Unicode surrogates too.
                    normalized = json.dumps(result, ensure_ascii=False, allow_nan=False).encode()
                    _check(self._token.encode() not in normalized)
                    validate(result)
                    return result
        except (OSError, FutureTimeout, http.client.HTTPException):
            code = "discord_network"
        except (ValueError, OverflowError, RecursionError, TypeError, KeyError):
            code = "discord_protocol"
        # Never attach an upstream exception or its raw headers to the safe error.
        raise DiscordError(code, uncertain=post)

    def me(self) -> dict:
        def validate(user):
            _check(isinstance(user, dict) and _snowflake(user.get("id")) and user.get("bot") is True)
        return self._request("/users/@me", validate)

    def channel(self, channel_id: str) -> dict:
        _input(_snowflake(channel_id))

        def validate(channel):
            _check(isinstance(channel, dict) and channel.get("id") == channel_id)
            for key in ("guild_id", "last_message_id", "parent_id"):
                if channel.get(key) is not None:
                    _check(_snowflake(channel[key]))
        return self._request(f"/channels/{channel_id}", validate)

    def messages(self, channel_id: str, *, after: str | None = None, limit: int = 50) -> list[dict]:
        _input(_snowflake(channel_id) and (after is None or _snowflake(after)))
        _input(type(limit) is int and 1 <= limit <= 100)
        path = f"/channels/{channel_id}/messages?limit={limit}"
        if after is not None:
            path += "&after=" + after

        def validate(rows):
            _check(isinstance(rows, list) and len(rows) <= limit)
            ids = set()
            for row in rows:
                _message(row, channel_id)
                mid = row["id"]
                _check(mid not in ids and (after is None or int(mid) > int(after)))
                ids.add(mid)
        return self._request(path, validate)

    def message(self, channel_id: str, message_id: str) -> dict:
        _input(_snowflake(channel_id) and _snowflake(message_id))

        def validate(row):
            _message(row, channel_id)
            _check(row["id"] == message_id)
        return self._request(f"/channels/{channel_id}/messages/{message_id}", validate)

    def post(self, channel_id: str, reference_id: str | None, text: str, nonce: str) -> dict:
        _input(_snowflake(channel_id) and (reference_id is None or _snowflake(reference_id)))
        _input(type(nonce) is str and re.fullmatch(r"[A-Za-z0-9._:-]{1,25}", nonce))
        _input(type(text) is str and 0 < len(text) <= 2000 and text.strip()
               and "\x00" not in text and not re.search(r"[\ud800-\udfff]", text)
               and len(text.encode("utf-16-le")) <= 4000)
        payload = {"content":text, "nonce":nonce, "enforce_nonce":True, "flags":4,
                   "allowed_mentions":{"parse":[], "replied_user":False}}
        if reference_id is not None:
            payload["message_reference"] = {"type":0, "channel_id":channel_id,
                                            "message_id":reference_id, "fail_if_not_exists":True}

        def validate(row):
            _message(row, channel_id)
            ref = row.get("message_reference")
            if reference_id is not None:
                _check(isinstance(ref, dict) and ref.get("message_id") == reference_id
                       and ref.get("channel_id") == channel_id)
            _check(row["author"].get("bot") is True and row["content"] == text
                   and (row.get("nonce") is None or str(row["nonce"]) == nonce))
        return self._request(f"/channels/{channel_id}/messages", validate, payload)

    def post_rich(self, channel_id: str, reference_id: str | None, text: str, nonce: str, *,
                  components: list[dict] | None = None, embeds: list[dict] | None = None) -> dict:
        _input(_snowflake(channel_id) and (reference_id is None or _snowflake(reference_id)))
        _input(type(nonce) is str and re.fullmatch(r"[A-Za-z0-9._:-]{1,25}", nonce))
        _input(type(text) is str and len(text) <= 2000 and "\x00" not in text
               and not re.search(r"[\ud800-\udfff]", text) and len(text.encode("utf-16-le")) <= 4000)
        payload = {"content":text, "nonce":nonce, "enforce_nonce":True,
                   "allowed_mentions":{"parse":[], "replied_user":False}}
        if components is not None:
            payload["components"] = components
        if embeds is not None:
            payload["embeds"] = embeds
        if reference_id is not None:
            payload["message_reference"] = {"type":0, "channel_id":channel_id,
                                            "message_id":reference_id, "fail_if_not_exists":False}
        def validate(row):
            _message(row, channel_id)
            _check(row["author"].get("bot") is True)
        return self._request(f"/channels/{channel_id}/messages", validate, payload)

    def edit_message(self, channel_id: str, message_id: str, text: str, *,
                     components: list[dict] | None = None, embeds: list[dict] | None = None) -> dict:
        _input(_snowflake(channel_id) and _snowflake(message_id))
        _input(type(text) is str and len(text) <= 2000 and "\x00" not in text
               and not re.search(r"[\ud800-\udfff]", text) and len(text.encode("utf-16-le")) <= 4000)
        payload = {"content":text, "allowed_mentions":{"parse":[], "replied_user":False}}
        if components is not None:
            payload["components"] = components
        if embeds is not None:
            payload["embeds"] = embeds
        def validate(row):
            _message(row, channel_id)
            _check(row["id"] == message_id)
        return self._request(f"/channels/{channel_id}/messages/{message_id}", validate, payload, method="PATCH")

    def add_reaction(self, channel_id: str, message_id: str, emoji: str) -> dict:
        from urllib.parse import quote
        _input(_snowflake(channel_id) and _snowflake(message_id) and isinstance(emoji, str) and bool(emoji.strip()))
        return self._request(f"/channels/{channel_id}/messages/{message_id}/reactions/{quote(emoji.strip())}/@me",
                             lambda _: None, None, method="PUT", empty_ok=True)

    def remove_reaction(self, channel_id: str, message_id: str, emoji: str) -> dict:
        from urllib.parse import quote
        _input(_snowflake(channel_id) and _snowflake(message_id) and isinstance(emoji, str) and bool(emoji.strip()))
        return self._request(f"/channels/{channel_id}/messages/{message_id}/reactions/{quote(emoji.strip())}/@me",
                             lambda _: None, None, method="DELETE", empty_ok=True)

    def typing(self, channel_id: str) -> dict:
        _input(_snowflake(channel_id))
        return self._request(f"/channels/{channel_id}/typing", lambda _: None, {}, method="POST", empty_ok=True)

    def modify_channel(self, channel_id: str, **fields) -> dict:
        _input(_snowflake(channel_id) and bool(fields))
        def validate(ch):
            _check(isinstance(ch, dict) and ch.get("id") == channel_id)
        return self._request(f"/channels/{channel_id}", validate, fields, method="PATCH")

    def active_threads(self, guild_id: str) -> list[dict]:
        _input(_snowflake(guild_id))
        def validate(data):
            _check(isinstance(data, dict) and isinstance(data.get("threads"), list))
        return self._request(f"/guilds/{guild_id}/threads/active", validate).get("threads", [])

    def interaction_callback(self, interaction_id: str, token: str, payload: dict) -> dict:
        from urllib.parse import quote
        _input(_snowflake(interaction_id) and isinstance(token, str) and bool(token) and isinstance(payload, dict))
        return self._request(f"/interactions/{interaction_id}/{quote(token, safe='')}/callback",
                             lambda _: None, payload, method="POST", empty_ok=True)

    def gateway_bot(self) -> dict:
        def validate(data):
            _check(isinstance(data, dict) and isinstance(data.get("url"), str))
        return self._request("/gateway/bot", validate)
