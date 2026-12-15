"""Owner management through the actual parser, a disposable home, and loopback discovery."""
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

import bothub
import core
from providers import account_configs


class Management(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.config = self.home / "config.json"
        self.addCleanup(os.umask, os.umask(0o077))
        bothub.init(self.home)
        self.configure("dots", socket=str(self.home / "workers.sock"))

    def cli(self, *args: str) -> dict[str, bool | list | dict]:
        with patch.dict(os.environ, BOTHUB_HOME=str(self.home)), patch.object(sys, "argv", ["bothub", *args]):
            return bothub.main()

    def refused(self, code: str, *args: str) -> None:
        before = self.config.read_bytes()
        with self.assertRaises(core.Problem) as error:
            self.cli(*args)
        self.assertEqual(error.exception.code, code)
        self.assertEqual(self.config.read_bytes(), before)

    def configure(self, model: str, **options: str | int | list[str]) -> None:
        data = json.loads(self.config.read_text())
        data[model].update(options)
        self.config.write_text(json.dumps(data))

    def provider(self, model: str, aliases: list[str]) -> list[tuple[str, str]]:
        calls = []
        replies = {
            "/v1/capabilities": {"fallback": False, "transport": {core.PRODUCTS[model]: "connector"},
                                 "worker_accounts": aliases},
            "/v1/accounts": {"object": "list", "data": [{"account": a} for a in aliases]},
            "/v1/pool": {"object": "gemination.pool", "id": "local", "accounts": [{"id": a} for a in aliases]},
        }

        class Discovery(BaseHTTPRequestHandler):
            def log_message(self, *args: str) -> None:
                pass

            def do_GET(self) -> None:
                calls.append((self.command, self.path))
                payload = json.dumps(replies[self.path]).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            do_POST = do_GET

        server = HTTPServer(("127.0.0.1", 0), Discovery)
        self.addCleanup(server.server_close)
        thread = threading.Thread(target=server.serve_forever, args=(.01,))
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        key = self.home / "fixture.key"
        key.write_text("loopback-only")
        self.configure(model, port=server.server_port, key_file=str(key))
        return calls

    def test_sync_appends_in_provider_order_without_sends_or_changing_holds(self) -> None:
        for model in ("duet", "muse", "gemini"):
            with self.subTest(model=model):
                new = "Alt-7" if model == "gemini" else "alt-7"
                calls = self.provider(model, [new, "green", "blue"])
                self.configure(model, accounts=["blue", "absent"])
                bothub.load(self.home)[0].control(model, True, "absent")
                self.cli("accounts", "sync", model)
                self.assertFalse(self.cli("accounts", "sync", model)["changed"])
                self.assertEqual(calls, [("GET", "/v1/pool" if model == "gemini" else "/v1/capabilities")] * 2)
                result = self.cli("accounts", "list", model)["accounts"]
                self.assertEqual(list(result), [model])
                self.assertEqual([(r["account"], r["paused"]) for r in result[model]["members"]],
                                 [("blue", None), ("absent", "manual"), (new, None), ("green", None)])
                self.assertEqual(result[model]["enabled"], model != "gemini")

    def test_sync_rejects_invalid_discovery_and_oversize_union(self) -> None:
        aliases = ["red", "red"]
        self.provider("muse", aliases)
        self.refused("unknown_account", "accounts", "sync", "muse")
        self.configure("muse", accounts=["keep"])
        aliases[:] = [f"a{i}" for i in range(32)]
        self.refused("invalid_account_pool", "accounts", "sync", "muse")

    def test_no_implicit_fallback_or_silent_hold_removal(self) -> None:
        self.cli("accounts", "add", "muse", "blue")
        self.refused("account_pool_last", "accounts", "remove", "muse", "blue")
        self.cli("accounts", "add", "muse", "green")
        hub = bothub.load(self.home)[0]
        hub.control("muse", True, "blue")
        self.refused("account_pool_held", "accounts", "remove", "muse", "blue")
        hub.control("muse", False, "blue")
        self.cli("accounts", "remove", "muse", "blue")
        self.assertEqual(bothub.load(self.home)[0].routes.accounts("muse"), ("green",))
        self.assertEqual(self.config.stat().st_mode & 0o777, 0o600)

    def test_fixed_member_cannot_be_changed_by_an_add_or_sync(self) -> None:
        self.configure("gemini", account="Fixed-1", key_file=str(self.home / "unused"))
        self.refused("account_pool_fixed", "accounts", "sync", "gemini")
        self.refused("account_pool_fixed", "accounts", "add", "gemini", "other")
        self.configure("dots", enabled=True)
        self.refused("account_pool_fixed", "accounts", "add", "dots", "two", "--agent", "other", "--dot", "REV")
        worker = bothub.DEFAULTS["dots"]
        self.cli("accounts", "add", "dots", "same", "--agent", worker["agent"], "--dot", worker["dot"])
        self.assertEqual(bothub.load(self.home)[0].routes.accounts("dots"), ("same",))

    def test_dots_members_retain_physical_worker_identity(self) -> None:
        sock = str(self.home / "agent.sock")
        options = ("--agent", "Worker.1", "--dot", "X", "--socket", sock, "--project", "lab")
        self.cli("accounts", "add", "dots", "team", *options)
        self.refused("invalid_account_pool", "accounts", "add", "dots", "second", *options)
        self.refused("invalid_account_pool", "accounts", "add", "dots", "team", "--agent", "moved", "--dot", "Y")
        self.refused("invalid_account_pool", "accounts", "add", "dots", "missing", "--agent", "solo")
        self.refused("invalid_options", "accounts", "add", "muse", "team", *options)
        self.cli("accounts", "add", "dots", "other", "--agent", "solo", "--dot", "Y")
        self.cli("accounts", "remove", "dots", "other")
        members = account_configs("dots", bothub.load(self.home)[0].routes.settings["dots"])
        self.assertEqual(members, {"team": {"enabled": False, "agent": "Worker.1", "dot": "X",
                                            "socket": str(self.home.resolve() / "agent.sock"), "project": "lab"}})

    def test_active_jobs_protect_implicit_and_named_routes_and_their_sender(self) -> None:
        self.provider("muse", ["a", "b"])
        self.cli("peers", "add", "lead")
        self.cli("peers", "link", "lead", "muse")
        hub = bothub.load(self.home)[0]
        request = {"model": "muse", "prompt": "local"}
        old, _ = hub.submit("lead", "implicit", request)
        self.refused("account_pool_busy", "accounts", "add", "muse", "a")
        self.refused("peer_busy", "peers", "remove", "lead")
        hub.cancel("lead", old["id"])
        self.cli("accounts", "add", "muse", "a")
        job, _ = bothub.load(self.home)[0].submit("owner", "pooled", request)
        self.cli("accounts", "add", "muse", "b")
        self.refused("account_pool_busy", "accounts", "remove", "muse", "a")
        fresh = bothub.load(self.home)[0]
        fresh.recover()
        self.assertEqual(fresh.get("owner", job["id"])["account"], "a")
        self.assertEqual(fresh.get("owner", job["id"])["state"], "queued")

    def test_only_owner_can_manage_and_only_lists_work_while_locked(self) -> None:
        for command in ("accounts", "peers"):
            self.refused("owner_only", "--as-peer", "muse", command, "list")
        with bothub.exclusive(self.home):
            self.refused("already_running", "accounts", "add", "muse", "a")
            self.refused("already_running", "peers", "add", "lead")
            self.assertEqual(set(self.cli("accounts", "list")["accounts"]), set(core.PRODUCTS))
            self.assertEqual(self.cli("peers", "list")["peers"], [])

    def test_failed_config_publish_does_not_reserve_an_unused_identity(self) -> None:
        before = self.config.read_bytes()
        with patch("os.replace", side_effect=OSError), self.assertRaises(OSError):
            self.cli("peers", "add", "newcomer")
        self.assertEqual(self.config.read_bytes(), before)
        self.assertEqual(self.cli("peers", "add", "newcomer")["peers"], ["newcomer"])

    def test_connect_reuses_room_and_credentials_without_granting_delegation(self):
        first = self.cli("peers", "connect", "Cataly", "SuperAgent", "dots", "custom-bot")
        self.assertTrue(first["changed"])
        hub, keys, _ = bothub.load(self.home)
        self.assertEqual(hub.edges, set())
        self.assertEqual(set(first["clients"]), {"cataly", "superagent", "dots", "custom-bot"})
        for name, config in first["clients"].items():
            expected = self.cli("--as-peer", name, "omp")
            expected["mcpServers"]["bothub"]["args"].extend(["--room", first["thread"]])
            self.assertEqual(config, expected)
            self.assertNotIn(keys[name], json.dumps(first))
            self.assertEqual(hub.read(name, first["thread"])["thread"]["members"], sorted(first["clients"]))
        again = self.cli("peers", "connect", *reversed(first["clients"]))
        self.assertEqual(again, {**first, "changed": False})
        self.assertEqual(bothub.load(self.home)[1], keys)
        self.refused("invalid_members", "peers", "connect", "Cataly", "cataly")
        self.refused("invalid_peer", "peers", "connect", "owner", "fresh")
        self.refused("owner_only", "--as-peer", "cataly", "peers", "connect", "other")

    def test_batch_registration_failure_keeps_retired_key_and_rolls_back_new_keys(self):
        self.cli("peers", "add", "retired")
        self.cli("peers", "remove", "retired")
        reserved = self.home / "peer-retired.key"
        before = reserved.read_bytes()
        self.refused("peer_identity_used", "peers", "connect", "fresh", "retired")
        self.assertFalse((self.home / "peer-fresh.key").exists())
        self.assertEqual(reserved.read_bytes(), before)

    def test_peer_key_stays_private_and_grants_are_directional(self) -> None:
        first = self.cli("peers", "add", "catalog")
        path = self.home / "peer-catalog.key"
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        token = bothub.load(self.home)[1]["catalog"]
        self.assertFalse(self.cli("peers", "add", "catalog")["changed"])
        self.assertEqual(bothub.load(self.home)[1]["catalog"], token)
        self.assertNotIn(token, json.dumps([first, self.cli("peers", "list")]))
        self.cli("peers", "link", "catalog", "muse")
        self.cli("peers", "link", "dots", "duet")
        self.assertFalse(self.cli("peers", "link", "dots", "duet")["changed"])
        self.assertEqual(bothub.load(self.home)[0].edges, {"catalog>muse", "dots>duet"})
        self.cli("peers", "unlink", "dots", "duet")
        self.assertEqual(bothub.load(self.home)[0].edges, {"catalog>muse"})
        self.cli("peers", "remove", "catalog")
        hub, tokens, _ = bothub.load(self.home)
        self.assertEqual(hub.edges, set())
        self.assertNotIn("catalog", tokens)
        self.refused("peer_identity_used", "peers", "add", "catalog")

    def test_missing_retired_key_does_not_restore_access_to_an_old_thread(self) -> None:
        self.cli("peers", "add", "archived")
        hub = bothub.load(self.home)[0]
        hub.open_thread("owner", "private", ["archived", "dots"])
        self.cli("peers", "remove", "archived")
        (self.home / "peer-archived.key").unlink()
        self.refused("peer_identity_used", "peers", "add", "archived")

    def test_invalid_names_edges_and_preexisting_key_leave_configuration_intact(self) -> None:
        for name in ("owner", "muse", "gemination", "duet2api", "a" * 33, "../x", "OpenBot"):
            self.refused("invalid_peer", "peers", "add", name)
        self.refused("invalid_peer_route", "peers", "link", "unknown", "dots")
        self.refused("invalid_peer_route", "peers", "link", "dots", "dots")
        key = self.home / "peer-reserved.key"
        key.symlink_to(self.home / "owner.key")
        self.refused("peer_identity_used", "peers", "add", "reserved")
        self.assertTrue(key.is_symlink())

    def test_peer_capacity_checked_before_creating_a_key(self) -> None:
        for n in range(32):
            self.cli("peers", "add", f"p{n}")
        self.refused("invalid_peer", "peers", "add", "extra")
        self.assertFalse((self.home / "peer-extra.key").exists())
