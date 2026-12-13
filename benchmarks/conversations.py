#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = []
# ///
# Run python3 -B benchmarks/conversations.py from either checkout with the same interpreter.
"""Measure complete owner HTTP reads against temporary, populated SQLite ledgers."""
from __future__ import annotations

import json
import os
from pathlib import Path
import secrets
import statistics
import sys
from tempfile import TemporaryDirectory
import threading
import time
import uuid

sys.path.insert(0, str(Path.cwd()))
import core
import web


def populate(hub: core.Hub, rooms: list[str], names: list[str]) -> None:
    """Keep fixture loading outside the timer. Include a pending request in every room."""
    now = int(time.time())
    with hub.tx() as db:
        db.executemany("INSERT INTO threads VALUES(?,?,?,?,?)",
                       [(t, "discuss", '["muse","dots"]', now, now) for t in rooms])
        db.executemany("INSERT INTO posts(thread,author,kind,body,created_at) VALUES(?,?,?,?,?)",
                       ((t, "dots", "note", "meeting " * 12, now) for t in rooms for _ in range(500)))
        db.executemany("""INSERT INTO jobs(id,sender,model,state,account,sent_at,created_at,deadline)
                          VALUES(?,?,?,?,?,?,?,?)""",
                       ((str(i), "owner", "muse", "completed", names[i % 32], now - 100 - i, now - 100 - i, now)
                        for i in range(8000)))
        for i, room in enumerate(rooms):
            db.execute("""INSERT INTO jobs(id,sender,model,state,account,created_at,deadline)
                          VALUES(?,'owner','muse','queued',?,?,?)""", (room, names[i % 32], now, now + 3600))
            db.execute("INSERT INTO thread_jobs VALUES(?,?,0)", (room, room))
            db.execute("""INSERT INTO posts(thread,author,kind,model,job,body,created_at)
                          VALUES(?,?,?,?,?,?,?)""", (room, "owner", "request", "muse", room, "text", now))


def measure(folder: Path) -> dict[str, float]:
    """Fail on missing replies, old counts, dropped accounts or changed ordering."""
    accounts = ["worker" + str(i) for i in range(32)]
    hub = core.Hub(folder / "ledger", core.Routes({"muse": {"enabled": True, "accounts": accounts}}),
                   cap=10000, create=True)
    rooms = [str(uuid.UUID(int=i + 1)) for i in range(80)]
    populate(hub, rooms, accounts)
    token = secrets.token_urlsafe(32)
    with web.Endpoint(0, hub, {"owner": token}, True) as server:
        thread = threading.Thread(target=server.serve_forever, args=(0.02,))
        thread.start()
        try:
            def request(path: str) -> None:
                code, data = core.remote({"port": server.server_port}, path, token=token)
                if code != 200:
                    raise SystemExit(f"{path} returned HTTP {code}")
                if path == "/v1/threads":
                    rows = data["threads"]
                    if [row["id"] for row in rows] != rooms[::-1] or not all(
                        row["posts"] == 501 and row["pending"] == 1 and row["last_seq"] == 40001 + i
                        for i, row in enumerate(reversed(rows))
                    ):
                        raise SystemExit("Incorrect thread summaries")
                else:
                    route = data["muse"]
                    if route["queued"] != 80 or route["dispatches_5h"] != 8000 or [
                        (r["account"], r["queued"], r["dispatches_5h"]) for r in route["accounts"]
                    ] != [(name, 3 if i < 16 else 2, 250) for i, name in enumerate(accounts)]:
                        raise SystemExit("Incorrect pool counts")

            results = {}
            for path in ("/v1/threads", "/v1/quota"):
                request(path)
                samples = []
                for _ in range(10):
                    start = time.perf_counter()
                    request(path)
                    samples.append((time.perf_counter() - start) * 1000)
                results[path] = round(statistics.median(samples), 3)
            return results
        finally:
            server.shutdown()
            thread.join()


if __name__ == "__main__":
    os.umask(0o077)
    with TemporaryDirectory() as tmp:
        print(json.dumps(measure(Path(tmp))))
