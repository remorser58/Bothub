"""Pure stdlib RFC 6455 WebSocket client, Discord Gateway runner, and Slack Socket Mode client."""
from __future__ import annotations

import base64
from contextlib import suppress
import hashlib
import json
import os
import random
import socket
import ssl
import struct
import threading
import time
from typing import Any, Callable, Optional
from urllib.parse import urlsplit

from bothub_native import native
from core import Problem, require

_WS_GUID = b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
_MAX_WS_PAYLOAD = 1024 * 1024


def _loopback_host(host: str) -> bool:
    return host.lower() in ("127.0.0.1", "localhost", "::1")


def _mask_bytes(payload: bytes, key: bytes) -> bytes:
    if not payload:
        return b""
    if native is not None:
        return native.websocket_mask(payload, key)
    return bytes(b ^ key[i & 3] for i, b in enumerate(payload))


class WebSocketConnection:
    """Minimal RFC 6455 client supporting wss:// and loopback ws:// connections."""

    def __init__(self, sock: socket.socket, *, leftover: bytes = b""):
        self.sock = sock
        self._buf = bytearray(leftover)
        self._send_lock = threading.Lock()
        self.closed = False

    @classmethod
    def connect(
        cls,
        url: str,
        *,
        headers: Optional[dict[str, str]] = None,
        timeout: float = 15.0,
    ) -> "WebSocketConnection":
        try:
            parts = urlsplit(url)
        except ValueError:
            raise Problem(400, "ws_connection_failed") from None
        scheme = parts.scheme.lower()
        host = parts.hostname or ""
        require(scheme in ("wss", "ws") and bool(host), "ws_connection_failed")
        if scheme == "ws":
            require(_loopback_host(host), "ws_connection_failed")
        port = parts.port or (443 if scheme == "wss" else 80)
        path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")

        try:
            raw_sock = socket.create_connection((host, port), timeout=timeout)
            sock: socket.socket = raw_sock
            if scheme == "wss":
                ctx = ssl.create_default_context()
                sock = ctx.wrap_socket(raw_sock, server_hostname=host)
        except OSError:
            raise Problem(502, "ws_connection_failed") from None

        try:
            ws_key = base64.b64encode(os.urandom(16)).decode("ascii")
            expected = base64.b64encode(hashlib.sha1(ws_key.encode("ascii") + _WS_GUID).digest()).decode("ascii")
            host_header = host if (scheme == "wss" and port == 443) or (scheme == "ws" and port == 80) else f"{host}:{port}"
            req_lines = [
                f"GET {path} HTTP/1.1",
                f"Host: {host_header}",
                "Upgrade: websocket",
                "Connection: Upgrade",
                f"Sec-WebSocket-Key: {ws_key}",
                "Sec-WebSocket-Version: 13",
            ]
            for k, v in (headers or {}).items():
                req_lines.append(f"{k}: {v}")
            req_lines.extend(["", ""])
            sock.sendall("\r\n".join(req_lines).encode("ascii"))

            buf = bytearray()
            while b"\r\n\r\n" not in buf:
                chunk = sock.recv(4096)
                if not chunk:
                    raise Problem(502, "ws_connection_failed")
                buf.extend(chunk)
                require(len(buf) <= 65536, "ws_protocol_error", 502)
            idx = buf.index(b"\r\n\r\n")
            head = bytes(buf[:idx]).decode("latin-1")
            leftover = bytes(buf[idx + 4 :])
            lines = head.split("\r\n")
            require(lines and " 101 " in lines[0], "ws_connection_failed", 502)
            resp_headers = {}
            for line in lines[1:]:
                if ":" in line:
                    hk, hv = line.split(":", 1)
                    resp_headers[hk.strip().lower()] = hv.strip()
            require(resp_headers.get("sec-websocket-accept") == expected, "ws_protocol_error", 502)
            sock.settimeout(timeout)
            return cls(sock, leftover=leftover)
        except Problem:
            sock.close()
            raise
        except OSError:
            sock.close()
            raise Problem(502, "ws_connection_failed") from None

    def _read_exact(self, n: int) -> bytes:
        while len(self._buf) < n:
            chunk = self.sock.recv(max(4096, n - len(self._buf)))
            if not chunk:
                raise EOFError("websocket EOF")
            self._buf.extend(chunk)
        out = bytes(self._buf[:n])
        del self._buf[:n]
        return out

    def _send_frame(self, opcode: int, payload: bytes) -> None:
        mask = os.urandom(4)
        length = len(payload)
        header = bytearray([0x80 | (opcode & 0x0F)])
        if length < 126:
            header.append(0x80 | length)
        elif length < 65536:
            header.append(0x80 | 126)
            header.extend(struct.pack("!H", length))
        else:
            header.append(0x80 | 127)
            header.extend(struct.pack("!Q", length))
        frame = bytes(header) + mask + _mask_bytes(payload, mask)
        with self._send_lock:
            require(not self.closed, "ws_connection_failed", 502)
            self.sock.sendall(frame)

    def send_text(self, text: str) -> None:
        self._send_frame(0x1, text.encode("utf-8"))

    def send_json(self, obj: Any) -> None:
        self.send_text(json.dumps(obj, ensure_ascii=False, separators=(",", ":")))

    def send_pong(self, payload: bytes = b"") -> None:
        self._send_frame(0xA, payload[:125])

    def _recv_frame(self) -> tuple[bool, int, bytes]:
        b0, b1 = self._read_exact(2)
        fin = bool(b0 & 0x80)
        opcode = b0 & 0x0F
        masked = bool(b1 & 0x80)
        length = b1 & 0x7F
        if length == 126:
            length = struct.unpack("!H", self._read_exact(2))[0]
        elif length == 127:
            length = struct.unpack("!Q", self._read_exact(8))[0]
        require(length <= _MAX_WS_PAYLOAD, "ws_protocol_error", 502)
        mask = self._read_exact(4) if masked else b""
        payload = self._read_exact(length)
        if masked:
            payload = _mask_bytes(payload, mask)
        return fin, opcode, payload

    def recv_text(self, *, timeout: Optional[float] = None) -> Optional[str]:
        old_timeout = self.sock.gettimeout()
        if timeout is not None:
            self.sock.settimeout(timeout)
        try:
            chunks: list[bytes] = []
            msg_op: Optional[int] = None
            total = 0
            while True:
                fin, op, payload = self._recv_frame()
                if op == 0x8:
                    try:
                        self._send_frame(0x8, payload[:2])
                    except OSError:
                        pass
                    self.close()
                    return None
                if op == 0x9:
                    self.send_pong(payload)
                    continue
                if op == 0xA:
                    continue
                if op in (0x1, 0x2):
                    require(msg_op is None, "ws_protocol_error", 502)
                    msg_op = op
                    chunks = [payload]
                    total = len(payload)
                elif op == 0x0:
                    require(msg_op is not None, "ws_protocol_error", 502)
                    total += len(payload)
                    require(total <= _MAX_WS_PAYLOAD, "ws_protocol_error", 502)
                    chunks.append(payload)
                else:
                    raise Problem(502, "ws_protocol_error")
                if fin:
                    return b"".join(chunks).decode("utf-8", errors="replace")
        except socket.timeout:
            return None
        except EOFError:
            self.close()
            return None
        finally:
            try:
                if not self.closed and timeout is not None:
                    self.sock.settimeout(old_timeout)
            except OSError:
                pass

    def recv_json(self, *, timeout: Optional[float] = None) -> Optional[dict[str, Any]]:
        raw = self.recv_text(timeout=timeout)
        if raw is None:
            return None
        try:
            doc = json.loads(raw)
        except ValueError:
            raise Problem(502, "ws_protocol_error") from None
        require(isinstance(doc, dict), "ws_protocol_error", 502)
        return doc

    def interrupt(self) -> None:
        """Wake recv() without closing its descriptor under the reader's poll on macOS."""
        with suppress(OSError):
            self.sock.shutdown(socket.SHUT_RDWR)

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        with suppress(OSError):
            self.sock.close()


class DiscordGateway:
    """Discord Gateway v10 WebSocket runner with heartbeat, identify/resume, and callbacks."""

    DEFAULT_INTENTS = 37377  # GUILDS (1) | GUILD_MESSAGES (512) | DIRECT_MESSAGES (4096) | MESSAGE_CONTENT (32768)

    def __init__(
        self,
        token: str,
        on_dispatch: Callable[[str, dict[str, Any]], None],
        *,
        gateway_url: Optional[str] = None,
        http_client: Any = None,
        intents: int = DEFAULT_INTENTS,
    ):
        self.token = token
        self.on_dispatch = on_dispatch
        self.gateway_url = gateway_url
        self.http_client = http_client
        self.intents = intents
        self.session_id: Optional[str] = None
        self.resume_url: Optional[str] = None
        self.seq: Optional[int] = None
        self._stop = threading.Event()
        self._ready = threading.Event()
        self._ws: Optional[WebSocketConnection] = None

    def _resolve_url(self) -> str:
        base = self.resume_url or self.gateway_url
        if not base and self.http_client is not None and hasattr(self.http_client, "gateway_bot"):
            info = self.http_client.gateway_bot()
            base = info.get("url")
        require(isinstance(base, str) and bool(base), "ws_connection_failed")
        sep = "&" if "?" in base else "?"
        return base if "v=" in base else f"{base}{sep}v=10&encoding=json"

    def run_once(self) -> None:
        ws = WebSocketConnection.connect(self._resolve_url(), timeout=10.0)
        self._ws = ws
        hb_stop = threading.Event()
        hb_thread: Optional[threading.Thread] = None
        try:
            hello = ws.recv_json(timeout=10.0)
            require(hello is not None and hello.get("op") == 10, "ws_protocol_error", 502)
            interval_ms = int((hello.get("d") or {}).get("heartbeat_interval") or 41250)
            interval = max(0.05, interval_ms / 1000.0)
            acknowledged = threading.Event()
            acknowledged.set()

            def heartbeat_loop() -> None:
                # First beat jittered cleanly for small test intervals too.
                if hb_stop.wait(min(interval, max(0.02, interval * random.uniform(0.1, 0.4)))):
                    return
                while not hb_stop.is_set() and not self._stop.is_set():
                    if not acknowledged.is_set():
                        ws.interrupt()
                        return
                    acknowledged.clear()
                    try:
                        ws.send_json({"op": 1, "d": self.seq})
                    except (OSError, Problem):
                        ws.interrupt()
                        return
                    if hb_stop.wait(interval):
                        return

            hb_thread = threading.Thread(target=heartbeat_loop, name="discord-hb", daemon=True)
            hb_thread.start()

            if self.session_id and self.seq is not None:
                ws.send_json({
                    "op": 6,
                    "d": {"token": self.token, "session_id": self.session_id, "seq": self.seq},
                })
            else:
                ws.send_json({
                    "op": 2,
                    "d": {
                        "token": self.token,
                        "intents": self.intents,
                        "properties": {"os": "darwin", "browser": "bothub", "device": "bothub"},
                    },
                })

            while not self._stop.is_set() and not ws.closed:
                msg = ws.recv_json()
                if msg is None:
                    continue
                if msg.get("s") is not None:
                    self.seq = msg["s"]
                op = msg.get("op")
                if op == 1:
                    ws.send_json({"op": 1, "d": self.seq})
                elif op == 11:
                    acknowledged.set()
                elif op in (7, 9):
                    if op == 9 and not msg.get("d"):
                        self.session_id = None
                        self.seq = None
                        self.resume_url = None
                    break
                elif op == 0:
                    ev_name = msg.get("t") or ""
                    data = msg.get("d") or {}
                    if ev_name == "READY" and isinstance(data, dict):
                        self.session_id = data.get("session_id") or self.session_id
                        if isinstance(data.get("resume_gateway_url"), str):
                            self.resume_url = data["resume_gateway_url"]
                        self._ready.set()
                    elif ev_name == "RESUMED":
                        self._ready.set()
                    if isinstance(data, dict):
                        self.on_dispatch(ev_name, data)
        except OSError:
            if not self._stop.is_set():
                raise
        finally:
            self._ready.clear()
            hb_stop.set()
            ws.close()
            self._ws = None
            if hb_thread is not None:
                hb_thread.join(timeout=1.0)

    def run_forever(self, backoff: float = 1.0) -> None:
        delay = backoff
        while not self._stop.is_set():
            try:
                self.run_once()
                delay = backoff
            except Exception:
                if self._stop.wait(min(30.0, delay)):
                    return
                delay = min(30.0, delay * 2)

    def stop(self) -> None:
        self._stop.set()
        ws = self._ws
        if ws is not None:
            ws.interrupt()

    def wait_ready(self, timeout: float = 5.0) -> bool:
        return self._ready.wait(timeout)


class SlackSocketMode:
    """Slack Socket Mode WebSocket runner with immediate envelope ACKs."""

    def __init__(
        self,
        app_token: str,
        on_envelope: Callable[[dict[str, Any]], Optional[dict[str, Any]]],
        *,
        ws_url: Optional[str] = None,
        http_client: Any = None,
    ):
        self.app_token = app_token
        self.on_envelope = on_envelope
        self.ws_url = ws_url
        self.http_client = http_client
        self._stop = threading.Event()
        self._ready = threading.Event()
        self._ws: Optional[WebSocketConnection] = None

    def _resolve_url(self) -> str:
        if self.ws_url:
            return self.ws_url
        require(self.http_client is not None and hasattr(self.http_client, "open_socket_url"), "ws_connection_failed")
        url = self.http_client.open_socket_url(self.app_token)
        require(isinstance(url, str) and bool(url), "ws_connection_failed")
        return url

    def run_once(self) -> None:
        ws = WebSocketConnection.connect(self._resolve_url(), timeout=10.0)
        self._ws = ws
        try:
            while not self._stop.is_set() and not ws.closed:
                msg = ws.recv_json(timeout=0.5)
                if msg is None:
                    continue
                mtype = msg.get("type")
                if mtype == "hello":
                    self._ready.set()
                    continue
                if mtype == "disconnect":
                    break
                eid = msg.get("envelope_id")
                ack_payload: Optional[dict[str, Any]] = None
                try:
                    ack_payload = self.on_envelope(msg)
                finally:
                    if isinstance(eid, str) and eid:
                        ack: dict[str, Any] = {"envelope_id": eid}
                        if isinstance(ack_payload, dict) and ack_payload:
                            ack["payload"] = ack_payload
                        try:
                            ws.send_json(ack)
                        except Exception:
                            pass
        finally:
            ws.close()

    def run_forever(self, backoff: float = 1.0) -> None:
        delay = backoff
        while not self._stop.is_set():
            try:
                self.run_once()
                delay = backoff
            except Exception:
                if self._stop.wait(min(30.0, delay)):
                    return
                delay = min(30.0, delay * 2)

    def stop(self) -> None:
        self._stop.set()
        if self._ws is not None:
            self._ws.close()

    def wait_ready(self, timeout: float = 5.0) -> bool:
        return self._ready.wait(timeout)
