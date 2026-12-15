"""Headless peer wake runner for horon, claude, codex, or any stdin-accepting local harness."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import signal
import stat
import subprocess
import tempfile
import threading
import time

from core import Problem, require, valid_peer, valid_text


PRESETS = {
    "horon": ["horon", "run", "--stdin-json"],
    "claude": ["claude", "-p", "--output-format", "text"],
    "codex": ["codex", "exec", "-"],
}
MAX_OUTPUT = 65536
MAX_NOTE = 8192


def _cursor_path(home: Path, peer: str) -> Path:
    return home / f"wake-{peer}.json"


def _read_cursor(path: Path) -> int:
    if not os.path.lexists(path):
        return 0
    st = path.lstat()
    require(stat.S_ISREG(st.st_mode) and st.st_uid == os.getuid() and not (st.st_mode & 0o077) and st.st_nlink == 1,
            "wake_unsafe_state")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        after = data.get("after", 0)
        return after if type(after) is int and after >= 0 else 0
    except (OSError, ValueError, TypeError):
        raise Problem(400, "wake_unsafe_state") from None


def _write_cursor(path: Path, after: int) -> None:
    payload = (json.dumps({"after": after}, separators=(",", ":")) + "\n").encode("utf-8")
    fd, tmp = tempfile.mkstemp(prefix=".wake-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as fp:
            fp.write(payload)
            fp.flush()
            os.fsync(fp.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def resolve_command(preset: str, cmd: str | None, args: list[str] | None) -> list[str]:
    if preset == "command":
        require(isinstance(cmd, str) and bool(cmd.strip()) and "\x00" not in cmd, "wake_invalid_command")
        exe = cmd if os.path.isabs(cmd) else shutil.which(cmd)
        require(exe is not None and os.path.isfile(exe), "wake_invalid_command")
        return [exe, *(args or ())]
    base = list(PRESETS[preset])
    if cmd:
        exe = cmd if os.path.isabs(cmd) else shutil.which(cmd)
        require(exe is not None and os.path.isfile(exe), "wake_invalid_command")
        base[0] = exe
    else:
        exe = shutil.which(base[0])
        require(exe is not None and os.path.isfile(exe), "wake_invalid_command")
        base[0] = exe
    if args:
        base.extend(args)
    return base


def _invoke_harness(command: list[str], payload: dict, timeout: int) -> tuple[int, str]:
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    try:
        proc = subprocess.run(command, input=raw, capture_output=True, timeout=timeout, shell=False)
    except subprocess.TimeoutExpired:
        return 124, ""
    except OSError:
        raise Problem(400, "wake_invalid_command") from None
    out = proc.stdout.decode("utf-8", "replace").strip()
    return proc.returncode, out


def register(cmds) -> None:
    wake = cmds.add_parser("wake-run", help="Wake an external CLI harness (--preset horon|claude|codex|command) on inbox notes and peer jobs.")
    wake.add_argument("--preset", choices=(*PRESETS, "command"), default="horon")
    wake.add_argument("--cmd", help="Executable path or name overriding the preset binary.")
    wake.add_argument("--arg", dest="extra_args", action="append", default=[], help="Extra static argument passed to the harness.")
    wake.add_argument("--after", type=int, help="Starting inbox sequence number (defaults to saved cursor).")
    wake.add_argument("--auto-reply", action="store_true", help="Post harness stdout back via reply_to when auto_wake_allowed is true.")
    wake.add_argument("--handle-jobs", action="store_true", help="Also reserve, execute and report hub_delegate jobs routed to this peer.")
    wake.add_argument("--interval", type=float, default=1.0)
    wake.add_argument("--timeout", type=int, default=120)
    wake.add_argument("--once", action="store_true", help="Process one inbox/job pass and exit.")


def _cycle(call, peer: str, cursor_path: Path, after: int, command: list[str], *,
           auto_reply: bool, handle_jobs: bool, wait: int, timeout: int) -> dict:
    notes_done, jobs_done = 0, 0
    batch = call("hub_thread_read", {"inbox": True, "after": after, "wait": wait})
    for note in batch.get("posts", []):
        seq = note["seq"]
        if not note.get("auto_wake_allowed", True):
            after = seq
            _write_cursor(cursor_path, after)
            continue
        payload = {"kind": "inbox_note", "peer": peer, "thread": note["thread"], "seq": seq,
                   "author": note["author"], "hops": note.get("hops", 0), "text": note["text"]}
        rc, out = _invoke_harness(command, payload, timeout)
        if rc == 0 and auto_reply and out:
            reply_text = out if len(out.encode("utf-8")) <= MAX_NOTE else out.encode("utf-8")[:MAX_NOTE].decode("utf-8", "ignore").strip()
            if reply_text:
                try:
                    call("hub_thread_post", {
                        "thread": note["thread"],
                        "reply_to": seq,
                        "text": reply_text,
                        "key": f"wake.{peer}.{seq}",
                    })
                except Problem as exc:
                    if exc.code != "bot_hop_limit_reached":
                        raise
        notes_done += 1
        after = seq
        _write_cursor(cursor_path, after)
    after = max(after, batch.get("next_after", after))
    _write_cursor(cursor_path, after)

    if handle_jobs:
        while True:
            offer = call("hub_work_reserve", {"wait": 0})
            if not offer.get("available"):
                break
            proof = {"id": offer["id"], "ticket": offer["ticket"]}
            task = call("hub_work_receive", proof)
            payload = {"kind": "peer_job", "peer": peer, **task}
            rc, out = _invoke_harness(command, payload, timeout)
            if rc == 0 and out.strip():
                try:
                    text = valid_text(out, MAX_OUTPUT)
                    call("hub_work_report", {**proof, "outcome": "completed", "output": text})
                except Problem:
                    call("hub_work_report", {**proof, "outcome": "failed"})
            else:
                call("hub_work_report", {**proof, "outcome": "failed"})
            jobs_done += 1
    return {"peer": peer, "after": after, "processed_notes": notes_done, "processed_jobs": jobs_done}


def execute(api, home: Path, user: str, *, preset: str, cmd: str | None = None,
            extra_args: list[str] | None = None, after: int | None = None,
            auto_reply: bool = False, handle_jobs: bool = False, interval: float = 1.0,
            timeout: int = 120, once: bool = False) -> dict | None:
    require(valid_peer(user, existing=True), "peer_worker_only", 403)
    require(1 <= timeout <= 3600, "invalid_wait")
    command = resolve_command(preset, cmd, extra_args)
    cursor_path = _cursor_path(home, user)
    cursor = after if after is not None else _read_cursor(cursor_path)
    require(type(cursor) is int and cursor >= 0, "invalid_after")

    def call(tool_name, tool_args):
        return api.call(home, user, tool_name, tool_args)

    if once:
        return _cycle(call, user, cursor_path, cursor, command,
                      auto_reply=auto_reply, handle_jobs=handle_jobs, wait=0, timeout=timeout)

    stop = threading.Event()

    def _stop(*_):
        stop.set()

    signal.signal(signal.SIGINT, _stop)
    signal.signal(signal.SIGTERM, _stop)
    while not stop.is_set():
        try:
            summary = _cycle(call, user, cursor_path, cursor, command,
                             auto_reply=auto_reply, handle_jobs=handle_jobs,
                             wait=0 if handle_jobs else 25, timeout=timeout)
            cursor = summary["after"]
        except Problem as exc:
            if exc.code != "connection_or_reply_unconfirmed":
                raise
        stop.wait(max(0.2, interval))
    return None
