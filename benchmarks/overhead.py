"""Orchestration overhead through real local servers. No model, account or network.

A synthetic worker answers at once, so the measured time is the cost that the
hub, the sibling queue and the two listeners add to every delegated request.
Run from the repository root with a trusted sibling checkout of Musemation:

    python3 -B benchmarks/overhead.py --jobs 30
"""
import argparse
import json
import os
from pathlib import Path
import select
import socket
import statistics
import subprocess
import sys
from tempfile import TemporaryDirectory
import threading
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import core  # noqa: E402


def free_ports():
    with socket.socket() as owner, socket.socket() as worker:
        owner.bind(("127.0.0.1", 0))
        worker.bind(("127.0.0.1", 0))
        return owner.getsockname()[1], worker.getsockname()[1]


def synthetic_worker(agent, stop, poll):
    """Reserve, receive and report as fast as a connected app could (long-poll when supported)."""
    use_wait = True
    while not stop.is_set():
        payload = {"wait": 5} if use_wait else {}
        code, offer = core.remote(agent, "/work/reserve", payload, wait=5 if use_wait else 0)
        if use_wait and code == 400 and (offer.get("error") or {}).get("code") == "invalid_arguments":
            use_wait = False
            continue
        if code != 200 or not offer.get("available"):
            stop.wait(poll)
            continue
        proof = {k: offer[k] for k in ("id", "ticket")}
        core.remote(agent, "/work/receive", proof)
        core.remote(agent, "/work/report", {**proof, "outcome": "completed", "output": "ok"})


def measure(sibling, jobs, poll):
    name = sibling.name.lower()
    model = "bird" if "bird" in name or "birdomation" in name else "pickle" if "pickle" in name or "picklimation" in name else "keyring" if "keyring" in name or "keyrimation" in name else "duet" if "duet" in name else "muse"
    env_prefix = {"muse": "MUSEMATION", "duet": "DUETOMATION", "pickle": "PICKLIMATION", "keyring": "KEYRIMATION", "bird": "BIRDOMATION"}[model]
    prod = {"muse": "musemation", "duet": "duetomation", "pickle": "picklimation", "keyring": "keyrimation", "bird": "birdomation"}[model]
    with TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        state = root / "state"
        env = {"HOME": str(root), f"{env_prefix}_HOME": str(state), "LC_ALL": "C.UTF-8"}
        cmd = [sys.executable, "-B", "-E", "-s", str(sibling / "server.py")]
        subprocess.run(cmd + ["init"], cwd=root, env=env, check=True, capture_output=True, timeout=10)
        owner_port, worker_port = free_ports()
        proc = subprocess.Popen(cmd + ["serve", "--port", str(owner_port), "--worker-port", str(worker_port)],
                                cwd=root, env=env, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        stop = threading.Event()
        try:
            if not select.select([proc.stdout], [], [], 10)[0]:
                raise SystemExit(f"{sibling.name} did not start within ten seconds")
            proc.stdout.readline()
            owner = {"port": owner_port, "enabled": True, "key_file": str(state / "owner.key")}
            agent = {"port": worker_port, "key_file": str(state / f"{prod}.key")}
            # The benchmark's synthetic messages must never enter a user's archive.
            from unittest.mock import patch
            with patch.dict(os.environ, HOME=str(root)):
                hub = core.Hub(root / "hub.sqlite3", core.Routes({model: owner}), cap=10000, create=True)
            for target, extra in ((hub.run, (model,)), (synthetic_worker, (agent, stop, poll))):
                threading.Thread(target=target, args=extra, daemon=True).start()
            samples = []
            started = time.perf_counter()
            with hub.session():
                for number in range(jobs):
                    begin = time.perf_counter()
                    job, _ = hub.submit("owner", f"bench-{number}", {"model": model, "prompt": "synthetic"})
                    done = hub.get("owner", job["id"], 30)
                    if done["state"] != "completed" or done.get("output") != "ok":
                        raise SystemExit("Unexpected job state: " + done["state"])
                    samples.append(time.perf_counter() - begin)
            total = time.perf_counter() - started
            if not hub.conversations.drain(timeout=10):
                raise SystemExit("Memory delivery still pending")
        finally:
            stop.set()
            proc.terminate()
            proc.communicate(timeout=5)
    ordered = sorted(samples)
    return {"jobs": jobs, "worker_poll_ms": round(poll * 1000, 1),
            "p50_ms": round(statistics.median(ordered) * 1000, 1),
            "p95_ms": round(ordered[min(len(ordered) - 1, int(len(ordered) * .95))] * 1000, 1),
            "max_ms": round(ordered[-1] * 1000, 1),
            "jobs_per_second": round(jobs / total, 2)}


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--jobs", type=int, default=30)
    parser.add_argument("--sibling", default=str(ROOT.parent / "Musemation"))
    parser.add_argument("--worker-poll", type=float, default=0.01,
                        help="Seconds between empty reserve calls of the synthetic worker.")
    args = parser.parse_args()
    if not 1 <= args.jobs <= 1000 or not 0 < args.worker_poll <= 1:
        parser.error("Use 1 to 1000 jobs and a worker poll between 0 and 1 second.")
    sibling = Path(args.sibling).resolve()
    if not (sibling / "server.py").is_file():
        parser.error("Pass --sibling with a Musemation checkout.")
    print(json.dumps(measure(sibling, args.jobs, args.worker_poll)))


if __name__ == "__main__":
    os.umask(0o077)
    main()
