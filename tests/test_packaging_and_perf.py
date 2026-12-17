"""Tests for product packaging (`init --all`, `up --check`, `render-service`, `build_release.py`) & low-latency perf."""
import hashlib
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import zipfile

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import bothub
import bothub_product
import core
import protocol

_spec = importlib.util.spec_from_file_location("build_release", ROOT / "tools" / "build_release.py")
build_release = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(build_release)


class PackagingAndPerfTests(unittest.TestCase):
    def setUp(self):
        import os
        old_umask = os.umask(0o077)
        self.addCleanup(os.umask, old_umask)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve() / "hub"

    def test_bare_init_keeps_defaults_disabled_while_init_all_enables_stack(self):
        bare_home = self.home / "bare"
        bothub.init(bare_home)
        bare_doc = bothub.doctor(bare_home)
        self.assertEqual(bare_doc["dots"]["state"], "disabled")

        all_home = self.home / "full"
        res = bothub_product.init_all(all_home)
        self.assertTrue(res["ready"])
        self.assertEqual(res["mode"], "all")
        self.assertTrue((all_home / "memories" / "owner" / "mnemopi.db").is_file())
        self.assertTrue((all_home / "memories" / "shared" / "mnemopi.db").is_file())
        self.assertTrue((all_home / "portal").is_dir())
        self.assertTrue((all_home / "dots").is_dir())

        plan = bothub_product.up(bothub, all_home, check=True)
        self.assertTrue(plan["ready"])
        self.assertTrue(plan["keyless_chat"])

    def test_render_service_launchd_and_systemd(self):
        ld = bothub_product.render_service(self.home, "launchd")
        self.assertIn("ai.bothub.supervisor", ld["content"])
        self.assertIn("<string>up</string>", ld["content"])
        sd = bothub_product.render_service(self.home, "systemd")
        self.assertIn("Restart=always", sd["content"])
        self.assertIn("NoNewPrivileges=true", sd["content"])
        with self.assertRaisesRegex(core.Problem, "invalid_service_target"):
            bothub_product.render_service(self.home, "windows")

    def test_deterministic_release_builder(self):
        out1 = self.home / "dist1"
        out2 = self.home / "dist2"
        r1 = build_release.build_release(out1, version=protocol.VERSION)
        r2 = build_release.build_release(out2, version=protocol.VERSION)
        self.assertEqual(r1["zip_sha256"], r2["zip_sha256"])
        sums = (out1 / "SHA256SUMS").read_text(encoding="utf-8")
        self.assertIn(r1["zip_sha256"], sums)
        with zipfile.ZipFile(r1["zip"], "r") as zf:
            names = set(zf.namelist())
        for mod in ("bothub_product.py", "mnemopi_store.py", "dotomation_bridge.py", "portal.py", "decisions.py", "autonomy.py"):
            self.assertIn(f"bothub-{protocol.VERSION}/{mod}", names)

    def test_low_latency_overhead_benchmark_on_musemation(self):
        muse_dir = ROOT.parent / "Musemation"
        if not (muse_dir / "server.py").is_file():
            self.skipTest("Optional Musemation sibling absent")
        proc = subprocess.run(
            [sys.executable, "-B", str(ROOT / "benchmarks" / "overhead.py"), "--jobs", "12"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=30,
            check=True,
        )
        metrics = json.loads(proc.stdout)
        self.assertLess(metrics["p50_ms"], 30.0)

    def test_sibling_supervisor_spawns_monitors_and_shuts_down_cleanly(self):
        import socket, threading, time
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        stub_dir = self.home / "stub_repo"
        stub_dir.mkdir(parents=True)
        srv_script = stub_dir / "stub_srv.py"
        srv_script.write_text(
            "import http.server, sys\n"
            "class H(http.server.BaseHTTPRequestHandler):\n"
            "    def do_GET(self): self.send_response(200); self.end_headers(); self.wfile.write(b'ok')\n"
            "    def log_message(self, *a): pass\n"
            "http.server.HTTPServer(('127.0.0.1', int(sys.argv[1])), H).serve_forever()\n",
            encoding="utf-8",
        )
        stop = threading.Event()
        plans = [{
            "name": "muse",
            "repo": str(stub_dir),
            "state_dir": str(stub_dir),
            "home_env": "MUSEMATION_HOME",
            "port": port,
            "mode": "server",
            "already_listening": False,
            "ready_to_spawn": True,
            "argv": [sys.executable, "-B", str(srv_script), str(port)],
        }]
        sup = bothub_product.SiblingSupervisor(plans, stop)
        sup.start()
        try:
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline and not bothub_product._port_open(port):
                time.sleep(0.05)
            self.assertTrue(bothub_product._port_open(port))
        finally:
            sup.shutdown()
        self.assertFalse(bothub_product._port_open(port))

    def test_re_init_backfills_missing_optional_route_keys_for_existing_home(self):
        import os, stat
        bothub.init(self.home)
        owner_before = (self.home / "owner.key").read_text(encoding="utf-8")
        agent_key = self.home / "gemini-agent.key"
        agent_key.unlink()
        bothub.load(self.home)

        bothub.init(self.home)
        self.assertTrue(agent_key.is_file())
        self.assertEqual(os.stat(agent_key).st_mode & 0o777, 0o600)
        self.assertEqual(len(agent_key.read_text(encoding="utf-8").strip()), 43)
        self.assertEqual((self.home / "owner.key").read_text(encoding="utf-8"), owner_before)

        cfg = json.loads((self.home / "config.json").read_text(encoding="utf-8"))
        cfg["gemini-agent"]["enabled"] = True
        (self.home / "config.json").write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
        _, tokens, _ = bothub.load(self.home)
        self.assertEqual(tokens["gemini-agent"], agent_key.read_text(encoding="utf-8").strip())
