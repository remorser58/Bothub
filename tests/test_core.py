"""Bothub state-machine tests. No socket, external tool or provider is used."""
import ast
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import os
from pathlib import Path
import re
import sqlite3
from tempfile import TemporaryDirectory
import threading
import time
import unittest
from unittest.mock import patch
import uuid

import core


RUN = {"command": "python3 -m unittest", "cwd": ".", "outcome": "exited", "started_at": 5, "ended_at": 9,
       "timeout_seconds": 60, "exit_code": 1, "output_bytes": 2048, "output_sha256": "0f" * 32}


class FakeRoutes:
    def __init__(self):
        self.settings = {name: {"enabled": True} for name in core.PRODUCTS}
        self.sent, self.polled, self.gates = [], [], []
        self.revision = "a"
        self.handle = str(uuid.uuid4())
        self.on_send = lambda: {"state": "running", "handle": self.handle}
        self.on_poll = lambda: {"state": "completed", "output": "검증 완료"}

    def binding(self, model):
        return model + "." + self.revision

    def precheck(self, model, ws):
        self.gates.append((model, ws))
        return self.binding(model)

    def submit(self, row):
        self.sent.append(row["id"])
        return self.on_send()

    def poll(self, row, cancel=False, wait=core.POLL_WAIT):
        self.polled.append((row["id"], row["handle"], cancel))
        return {"state": "cancelled"} if cancel else self.on_poll()

    def runs(self, row, after=0):
        return {"runs": [dict(RUN, cwd=row["handle"])] if after < 7 else [], "next_after": 7, "more": False}


class CoreTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "test.db"
        self.routes = FakeRoutes()
        self.edges = ("dots>muse", "duet>muse", "muse>duet")
        self.hub = self.open(create=True)

    def open(self, **kwargs):
        return core.Hub(self.path, self.routes, edges=self.edges, **kwargs)

    def submit(self, sender="owner", key="one", **changes):
        return self.hub.submit(sender, key, {"model": "muse", "prompt": "private", **changes})

    def test_64_concurrent_requests_one_id_and_one_send(self):
        def repeat(i):
            return self.submit("dots", model="musemation" if i%2 else "muse")
        with ThreadPoolExecutor(16) as pool:
            receipts = list(pool.map(repeat, range(64)))
            ids = {row["id"] for row, _ in receipts}
            self.assertEqual(len(ids), 1)
            self.assertEqual(sum(bool(fresh) for _, fresh in receipts), 1)
            list(pool.map(self.hub.step, ["muse"]*16))
        uid = ids.pop()
        self.assertEqual(self.routes.sent, [uid])
        self.assertEqual(self.hub.status("owner")["muse"]["dispatches_5h"], 1)
        self.assertEqual(self.hub.get("dots", uid)["state"], "completed")
        self.hub = self.open()
        self.hub.recover()
        self.assertEqual(self.submit("dots")[0]["id"], uid)
        self.assertFalse(self.submit("dots")[1])
        with self.assertRaisesRegex(core.Problem,"idempotency_conflict"):
            self.submit("dots", prompt="changed")

    def test_key_namespace_and_private_results(self):
        uid = self.submit("dots")[0]["id"]
        second = self.submit("duet")[0]["id"]
        self.assertNotEqual(uid, second)
        self.hub.step("muse")
        self.hub.step("muse")
        for actor in ("muse", "duet", "gemini"):
            for fn in (self.hub.get, self.hub.cancel):
                with self.assertRaisesRegex(core.Problem, "not_found") as ctx:
                    fn(actor, uid)
                self.assertEqual(ctx.exception.status, 404)
        out = self.hub.get("dots", uid)
        self.assertEqual(out["output"], "검증 완료")
        self.assertEqual(out, self.hub.get("owner", uid))
        self.assertFalse(out.keys() & {"handle","route","fingerprint","prompt","idem"})

    def test_peer_edges_and_workspace_constraints_run_before_preflight(self):
        for peer, model, scope in (("muse","muse","none"), ("muse","dots","none"),
                                   ("dots","duet","none"), ("dots","muse","read"),
                                   ("duet","muse","write"), ("unknown","muse","none")):
            with self.subTest(peer=peer,model=model,scope=scope):
                with self.assertRaisesRegex(core.Problem, "peer_denied"):
                    self.submit(peer, model=model, workspace=scope)
        for role in ("reviewer","researcher"):
            with self.assertRaisesRegex(core.Problem,"write_scope_denied"):
                self.submit(role=role,workspace="write")
        for model in ("gemini","dots"):
            with self.assertRaisesRegex(core.Problem,"workspace_unsupported"):
                self.submit(model=model,workspace="read")
        for role in ("reviewer","researcher"):
            with self.assertRaisesRegex(core.Problem,"write_scope_denied"):
                self.submit(role=role,workspace="exec")
        with self.assertRaisesRegex(core.Problem,"workspace_unsupported"):
            self.submit(model="dots",workspace="exec")
        with self.assertRaisesRegex(core.Problem,"peer_denied"):
            self.submit("dots",model="muse",workspace="exec")
        with self.assertRaisesRegex(core.Problem,"invalid_request"):
            self.submit(workspace="shell")
        self.assertFalse(self.routes.gates)
        self.assertEqual(set(self.hub.status("dots")), {"muse"})
        self.assertEqual(self.submit(role="reviewer",workspace="read")[0]["workspace"], "read")

    def test_a_job_asks_a_server_only_for_what_it_allows(self):
        routes = core.Routes({"muse": {"enabled": True, "port": 1, "key_file": "unused"}})
        for allowed in core.GRANTS:
            cap = {"workspace": allowed, "transport": {"musemation": "connector"}}
            with patch.object(core.Routes, "binding", return_value="b"), \
                    patch.object(core.Routes, "capabilities", return_value=cap):
                for asked in core.GRANTS:
                    with self.subTest(server=allowed, job=asked):
                        if core.GRANTS.index(asked) <= core.GRANTS.index(allowed):
                            self.assertEqual(routes.precheck("muse", asked), "b:connector")
                        else:
                            with self.assertRaises(core.Problem) as refused:
                                routes.precheck("muse", asked)
                            self.assertEqual(refused.exception.code, "workspace_disabled")

    def test_usage_counts_by_local_day_route_and_state(self):
        noon = int(time.mktime((2026, 6, 15, 12, 0, 0, 0, 0, -1)))
        with patch.object(core.time, "time", return_value=noon):
            jobs = [self.submit(key=f"k{n}")[0]["id"] for n in range(5)] + \
                   [self.submit("dots", key="peer")[0]["id"]]
            ages = (0, 0, 86400, 86400 * 2, 86400 * 9, 0)       # days ago
            ends = ("completed", "failed", "completed", "queued", "completed", "completed")
            raw = sqlite3.connect(self.hub.path, isolation_level=None)
            self.addCleanup(raw.close)
            for job, age, state in zip(jobs, ages, ends):
                sent = None if state == "queued" else noon - age + 2
                raw.execute("UPDATE jobs SET created_at=?,sent_at=?,ended_at=?,state=? WHERE id=?",
                            (noon - age, sent, None if state == "queued" else noon - age + 10, state, job))
            week = self.hub.usage("owner")
            self.assertEqual((week["days"], week["since"]), (7, int(time.mktime((2026, 6, 9, 0, 0, 0, 0, 0, -1)))))
            self.assertEqual([d["day"] for d in week["by_day"]],
                             [f"2026-06-{n:02d}" for n in range(15, 8, -1)])
            self.assertEqual(week["routes"]["muse"], {"asked": 5, "sent": 4, "avg_seconds": 10.0,
                                                      "states": {"completed": 3, "failed": 1, "queued": 1}})
            self.assertEqual(week["routes"]["duet"], {"asked": 0, "sent": 0, "states": {}, "avg_seconds": None})
            self.assertEqual(week["by_day"][0]["routes"]["muse"]["states"], {"completed": 2, "failed": 1})
            self.assertEqual(week["by_day"][2]["routes"]["muse"]["states"], {"queued": 1})
            self.assertEqual(week["by_day"][3]["routes"], {})
            self.assertEqual(self.hub.usage("owner", 1)["routes"]["muse"]["asked"], 3)
            self.assertEqual(self.hub.usage("owner", 10)["routes"]["muse"]["asked"], 6)
            # An agent counts only what it asked, on the routes it may reach.
            self.assertEqual(self.hub.usage("dots"), {
                "days": 7, "since": week["since"],
                "routes": {"muse": {"asked": 1, "sent": 1, "states": {"completed": 1}, "avg_seconds": 10.0}},
                "by_day": [{"day": d["day"], "routes": {"muse": {"asked": 1, "sent": 1, "states": {"completed": 1},
                                                                "avg_seconds": 10.0}} if n == 0 else {}}
                           for n, d in enumerate(week["by_day"])]})
            # A job asked just after local midnight belongs to that local day.
            raw.execute("UPDATE jobs SET created_at=? WHERE id=?",
                        (int(time.mktime((2026, 6, 15, 0, 30, 0, 0, 0, -1))), jobs[2]))
            self.assertEqual(self.hub.usage("owner")["by_day"][0]["routes"]["muse"]["states"],
                             {"completed": 3, "failed": 1})
            for bad in (0, 91, "7", True, 1.0):
                with self.assertRaises(core.Problem) as refused:
                    self.hub.usage("owner", bad)
                self.assertEqual(refused.exception.code, "invalid_days")

    def test_the_run_record_is_read_from_the_provider_as_typed_fields_only(self):
        first, _ = self.submit(workspace="exec", role="worker")
        plain, _ = self.submit(key="plain")
        self.assertEqual(self.hub.runs("owner", first["id"]),
                         {"id": first["id"], "runs": [], "next_after": 0, "more": False})  # not sent yet
        self.hub.step("muse")
        self.hub.step("muse")
        self.assertEqual(self.hub.runs("owner", first["id"]), {"id": first["id"], "next_after": 7, "more": False,
                                                               "runs": [dict(RUN, cwd=self.routes.handle)]})
        self.assertEqual(self.hub.runs("owner", first["id"], 7)["runs"], [])
        for bad in (-1, "7", True):
            with self.assertRaises(core.Problem) as refused:
                self.hub.runs("owner", first["id"], bad)
            self.assertEqual(refused.exception.code, "invalid_after")
        self.assertEqual(self.hub.runs("owner", plain["id"])["runs"], [])
        for sender, job in (("dots", first["id"]), ("muse", plain["id"])):
            with self.assertRaises(core.Problem) as refused:
                self.hub.runs(sender, job)
            self.assertEqual(refused.exception.code, "owner_only")
        routes = core.Routes({"muse": {"enabled": True, "port": 1, "key_file": "unused"}})
        row = {"model": "muse", "handle": self.routes.handle}
        leaked = dict(RUN, output="never shown", server_note="free text")
        def page(*items):  # a page that is valid apart from its records
            return {"object": "list", "data": list(items), "next_after": 9, "more": False}
        with patch.object(core, "remote", return_value=(200, {**page(leaked), "more": True})) as sent:
            self.assertEqual(routes.runs(row, 3), {"runs": [RUN], "next_after": 9, "more": True})
            sent.assert_called_once_with(routes.settings["muse"], f"/v1/jobs/{self.routes.handle}/runs?after=3")
        for answer, code in (((404, {"error": {"code": "not_found"}}), "run_record_unavailable"),
                             ((200, {"data": "text"}), "invalid_run_record"),
                             ((200, {"data": [RUN] * 51, "next_after": 9, "more": True}), "invalid_run_record"),
                             ((200, {"data": [], "next_after": -1, "more": False}), "invalid_run_record"),
                             ((200, {"data": [], "next_after": 9, "more": 1}), "invalid_run_record"),
                             ((200, page(dict(RUN, command=""))), "invalid_run_record"),
                             ((200, page(dict(RUN, exit_code="0"))), "invalid_run_record"),
                             ((200, page(dict(RUN, outcome="ok"))), "invalid_run_record"),
                             ((200, page(dict(RUN, output_sha256="xyz"))), "invalid_run_record"),
                             ((200, page("text")), "invalid_run_record")):
            with self.subTest(answer=answer), patch.object(core, "remote", return_value=answer), \
                    self.assertRaises(core.Problem) as refused:
                routes.runs(row)
            self.assertEqual(refused.exception.code, code)
        for failure in (OSError("down"), ValueError("bad"), core.Problem(502, "upstream_protocol")):
            with patch.object(core, "remote", side_effect=failure), self.assertRaises(core.Problem) as refused:
                routes.runs(row)
            self.assertEqual(refused.exception.code, "run_record_unavailable")
        unfinished = dict(RUN, outcome=None, ended_at=None, exit_code=None, output_bytes=None, output_sha256=None)
        with patch.object(core, "remote", return_value=(200, {"data": [unfinished], "next_after": 1, "more": False})):
            self.assertEqual(routes.runs(row)["runs"], [unfinished])

    def test_revoked_peer_permission_and_changed_binding_block_dispatch(self):
        peer = self.submit("dots")[0]["id"]
        owner = self.submit("owner")[0]["id"]
        self.hub.edges.clear()
        self.hub.step("muse")
        self.assertEqual(self.hub.get("owner",peer)["state"], "blocked")
        self.routes.revision = "new"
        self.hub.step("muse")
        self.assertEqual(self.hub.get("owner",owner)["state"], "blocked")
        self.assertFalse(self.routes.sent)

    def test_process_loss_after_post_without_receipt_never_resends(self):
        uid = self.submit("dots")[0]["id"]
        def crash():
            raise SystemExit("synthetic loss")
        self.routes.on_send = crash
        with self.assertRaises(SystemExit):
            self.hub.step("muse")
        self.assertEqual(self.hub.get("owner",uid)["state"],"sending")
        self.hub = self.open()
        self.hub.recover()
        self.hub.recover()
        self.assertEqual(self.hub.get("owner",uid)["state"],"uncertain")
        self.assertEqual(self.hub.status("owner")["muse"]["paused"], "uncertain")
        self.assertFalse(self.submit("dots")[1])
        with self.assertRaisesRegex(core.Problem,"route_paused"):
            self.submit("dots","two")
        self.hub.control("muse",False)
        self.hub.step("muse")
        self.assertEqual(self.routes.sent,[uid])

    def test_restart_with_handle_only_polls_existing_work(self):
        uid = self.submit()[0]["id"]
        self.hub.step("muse")
        self.hub = self.open()
        self.hub.recover()
        self.hub.step("muse")
        self.assertEqual(self.routes.sent, [uid])
        self.assertEqual(self.routes.polled, [(uid,self.routes.handle,False)])
        self.assertEqual(self.hub.get("owner",uid)["state"], "completed")

    def test_cancel_queued_is_final_without_consumption(self):
        uid = self.submit("dots")[0]["id"]
        cancelled = self.hub.cancel("dots",uid)
        self.assertEqual(cancelled["state"],"cancelled")
        self.assertEqual(cancelled,self.hub.cancel("dots",uid))
        self.hub.step("muse")
        self.assertFalse(self.routes.sent)
        self.assertIsNone(self.hub.status("owner")["muse"]["paused"])

    def test_cancel_while_sending_late_handle_gets_one_cancel(self):
        uid = self.submit()[0]["id"]
        def delayed():
            self.hub.cancel("owner",uid)
            return {"state":"running","handle":self.routes.handle}
        self.routes.on_send = delayed
        self.hub.step("muse")
        self.assertEqual(self.routes.polled,[(uid,self.routes.handle,True)])
        self.assertEqual(self.hub.get("owner",uid)["state"], "cancelled")
        self.assertEqual(self.hub.status("owner")["muse"]["paused"],"uncertain")

    def test_cancel_during_poll_ignores_late_answer(self):
        uid = self.submit("dots")[0]["id"]
        self.hub.step("muse")
        def delayed():
            self.hub.cancel("dots",uid)
            return {"state":"completed","output":"ignore this"}
        self.routes.on_poll = delayed
        self.hub.step("muse")
        self.hub.step("muse")
        result = self.hub.get("owner",uid)
        self.assertEqual(result["state"],"cancelled")
        self.assertNotIn("output",result)
        self.assertEqual(sum(cancel for _,_,cancel in self.routes.polled),1)

    def test_late_receipt_while_waiting_for_sql_lock_is_discarded(self):
        now = [1000]
        original = self.hub.tx
        returned = threading.Event()
        @contextmanager
        def delayed_transaction(*args, **kwargs):
            with original(*args, **kwargs) as db:
                if returned.is_set() and kwargs.get("write",True):
                    now[0] = 1011
                yield db
        def reply():
            returned.set()
            return {"state":"completed","output":"too late"}
        with patch("core.time.time", side_effect=lambda:now[0]):
            uid = self.submit(ttl_seconds=10)[0]["id"]
            self.routes.on_send = reply
            with patch.object(self.hub,"tx",delayed_transaction):
                self.hub.step("muse")
            result = self.hub.get("owner",uid)
            self.assertEqual(result["state"],"uncertain")
            self.assertNotIn("output",result)

    def test_expiry_before_dispatch_and_delayed_handle(self):
        with patch("core.time.time",return_value=1000):
            older=self.submit(ttl_seconds=10)[0]["id"]
        with patch("core.time.time",return_value=1010) as clock:
            self.hub.step("muse")
            self.assertEqual(self.hub.get("owner",older)["state"],"expired")
            self.assertFalse(self.routes.sent)
            uid=self.submit(key="next",ttl_seconds=10)[0]["id"]
            def delayed():
                clock.return_value=1020
                return {"state":"running","handle":self.routes.handle}
            self.routes.on_send=delayed
            self.hub.step("muse")
            self.assertEqual(self.hub.get("owner",uid)["state"],"uncertain")
            self.assertEqual(self.routes.polled,[(uid,self.routes.handle,True)])

    def test_provider_limit_and_local_cap_do_not_fallback(self):
        self.hub.cap = 1
        uid = self.submit()[0]["id"]
        self.submit(key="other")
        self.routes.on_send = lambda: {"state":"quota_exhausted","error":"quota_exhausted"}
        self.hub.step("muse")
        self.assertEqual(self.hub.status("owner")["muse"]["paused"],"quota_exhausted")
        self.hub.control("muse",False)
        self.hub.step("muse")
        self.assertEqual(self.routes.sent,[uid])
        self.assertIsNone(self.hub.status("owner")["duet"]["paused"])

    def test_db_missing_replaced_or_invalid_version(self):
        self.submit()
        old = self.path.with_suffix(".old")
        os.replace(self.path,old)
        with self.assertRaises((OSError,core.Problem)):
            self.open()
        self.assertFalse(self.path.exists())
        self.path.touch(mode=0o600)
        with self.assertRaises(core.Problem):
            self.hub.step("muse")
        with self.assertRaises((core.Problem,sqlite3.DatabaseError)):
            self.open()
        os.replace(old,self.path)
        with self.hub.tx() as db:
            db.execute("PRAGMA user_version=98")
        with self.assertRaises(core.Problem):
            self.open()
        self.assertFalse(self.routes.sent)

    def test_database_privacy_is_rechecked_after_startup(self):
        self.submit()
        self.path.chmod(0o644)
        with self.assertRaises(core.Problem):
            self.hub.step("muse")
        self.path.chmod(0o600)
        os.link(self.path, self.path.with_suffix(".exposed"))
        with self.assertRaises(core.Problem):
            self.hub.step("muse")
        self.assertFalse(self.routes.sent)

    def test_every_job_outcome_names_a_next_step(self):
        # Every error a finished job can carry, read from where the code assigns it.
        root = Path(core.__file__).parent
        source = (root / "core.py").read_text() + (root / "providers.py").read_text()
        codes = set(re.findall(r'"error"\s*:\s*"([a-z_]+)"', source))
        codes |= set(re.findall(r"""error\s*=\s*["']([a-z_]+)["']""", source))
        for pair in re.findall(r'reason = "([a-z_]+)" if [^\n]* else "([a-z_]+)"', source):
            codes |= set(pair)  # an error chosen first and returned on the next line
        codes |= core.FINAL - {"completed"}
        # A job blocked at its last check carries the code of that check.
        codes |= {"route_unavailable", "route_changed", "peer_denied", "not_configured", "wrong_provider",
                  "preflight_unavailable", "workspace_disabled", "duet_credit_source_unverified",
                  "duet_consent_unbound"}
        self.assertGreater(len(codes), 30)
        silent = sorted(code for code in codes if core.error_body(409, code)["error"]["message"] == code)
        self.assertEqual(silent, [])

    def test_every_error_code_names_a_next_step(self):
        # Read from the syntax tree: the code argument of each require, Problem and valid_text call.
        root, codes = Path(core.__file__).parent, {"invalid_or_unavailable_local_config", "upstream_error"}
        position = {"require": 1, "Problem": 1, "valid_text": 2, "error_body": 1, "exclusive": 1, "_hold": 2}
        default = {"require": "invalid_request", "valid_text": "invalid_text", "exclusive": "already_running"}
        computed = []
        for path in sorted(root.glob("*.py")):
            tree = ast.parse(path.read_text())
            for node in ast.walk(tree):
                if path.name == "discord_http.py" and isinstance(node, ast.Constant) and \
                        isinstance(node.value, str) and re.fullmatch("discord_[a-z_]+", node.value):
                    codes.add(node.value)
                # Reasons stored with a record: error="..." arguments and {"error": "..."} entries.
                if isinstance(node, ast.keyword) and node.arg == "error" and isinstance(node.value, ast.Constant):
                    codes.add(node.value.value)
                if isinstance(node, ast.Dict):
                    codes |= {value.value for key, value in zip(node.keys, node.values)
                              if isinstance(key, ast.Constant) and key.value == "error"
                              and isinstance(value, ast.Constant) and isinstance(value.value, str)}
                name = isinstance(node, ast.Call) and getattr(node.func, "id", getattr(node.func, "attr", None))
                if name not in position:
                    continue
                index = position[name]
                arg = node.args[index] if len(node.args) > index else next(
                    (k.value for k in node.keywords if k.arg == "code"), None)
                if arg is None:
                    codes.add(default.get(name))
                elif isinstance(arg, ast.Constant):
                    codes.add(arg.value)
                else:
                    computed.append(ast.unparse(arg))
        codes.discard(None)
        self.assertGreater(len(codes), 130)
        # Codes built at run time. Each family is listed here with the names it can take.
        self.assertEqual(sorted(set(computed)), sorted({
            "code", "exc.code", "str(exc)", "job.get('error', job['state'])", "state",
            "name + '_disabled'", "name + '_local_check_failed'",
            "name + '_server_stopped'",
            "code if isinstance(code, str) and re.fullmatch('[a-z0-9_]{1,80}', code) else 'upstream_error'"}))
        codes |= {name + tail for name in core.SINGLES
                  for tail in ("_disabled", "_local_check_failed", "_server_stopped")}
        codes |= set(core.HOLDS)  # the state that pauses a route is shown as the reason of the pause
        # Events of the Discord run log that are not raised codes.
        log = ast.parse((root / "discord_bridge.py").read_text())
        codes |= {node.args[1].value for node in ast.walk(log) if isinstance(node, ast.Call)
                  and getattr(node.func, "id", None) == "show" and isinstance(node.args[1], ast.Constant)} - {"listening"}
        codes.add("unconfirmed_submitting")  # "unconfirmed_" + the state a restart found the message in
        self.assertLessEqual({"hub_offline", "internal_error", "service_error", "still_running",
                              "stale_request", "unknown_transport", "discord_already_running", "manual"}, codes)
        silent = sorted(code for code in codes if core.error_body(400, code)["error"]["message"] == code)
        self.assertEqual(silent, [])

    def test_the_job_board_shows_what_was_asked_without_prompts_or_answers(self):
        first, _ = self.submit("owner", "one")
        mine, _ = self.submit("dots", "two")
        other, _ = self.submit("duet", "three")
        board = self.hub.jobs("owner")
        self.assertEqual([j["id"] for j in board["jobs"]], [other["id"], mine["id"], first["id"]])
        self.assertEqual(board["more"], False)
        # An agent sees its own requests only, and counts only those.
        self.assertEqual([(j["id"], j["sender"]) for j in self.hub.jobs("dots")["jobs"]], [(mine["id"], "dots")])
        self.assertEqual((self.hub.status("owner")["muse"]["queued"], self.hub.status("dots")["muse"]["queued"]), (3, 1))
        self.hub.step("muse")
        self.hub.step("muse")
        done = self.hub.get("owner", first["id"])
        self.assertEqual((done["state"], done["output"]), ("completed", "검증 완료"))
        listed = {j["id"]: j for j in self.hub.jobs("owner")["jobs"]}
        self.assertEqual(listed[first["id"]]["state"], "completed")
        self.assertTrue(all(not {"output", "prompt", "handle", "idem", "fingerprint"} & set(j) for j in listed.values()))
        self.assertEqual([j["id"] for j in self.hub.jobs("owner", active=True)["jobs"]], [other["id"], mine["id"]])
        self.assertEqual([j["id"] for j in self.hub.jobs("duet", active=True)["jobs"]], [other["id"]])
        status = self.hub.status("owner")["muse"]
        self.assertEqual((status["queued"], status["in_flight"]), (2, 0))
        self.routes.on_poll = lambda: {"state": "running", "handle": self.routes.handle}
        self.hub.step("muse")
        status = self.hub.status("owner")["muse"]
        self.assertEqual((status["queued"], status["in_flight"]), (1, 1))
        room = self.hub.open_thread("owner", "방", ["muse", "dots"])["id"]
        threaded, _ = self.hub.submit("dots", "four", {"model": "muse", "prompt": "p", "thread": room})
        self.assertEqual(self.hub.jobs("dots")["jobs"][0], {
            "id": threaded["id"], "sender": "dots", "model": "muse", "role": "worker", "workspace": "none",
            "state": "queued", "created_at": threaded["created_at"], "deadline": threaded["deadline"],
            "thread": room})
        for bad, code in (({"active": 1}, "invalid_request"), ({"after": -1}, "invalid_after"),
                          ({"after": "0"}, "invalid_after"), ({"after": 2**62}, "invalid_after")):
            with self.assertRaisesRegex(core.Problem, code):
                self.hub.jobs("owner", **bad)

    def test_the_job_board_pages_newest_first(self):
        ids = [self.submit("owner", f"k{n}", prompt=f"p{n}")[0]["id"] for n in range(core.LIST_JOBS + 3)]
        page = self.hub.jobs("owner")
        self.assertEqual(([j["id"] for j in page["jobs"]], page["more"]), (ids[::-1][:core.LIST_JOBS], True))
        rest = self.hub.jobs("owner", after=page["next_after"])
        self.assertEqual(([j["id"] for j in rest["jobs"]], rest["more"]), (ids[::-1][core.LIST_JOBS:], False))
        self.assertEqual(self.hub.jobs("owner", after=rest["next_after"]),
                         {"jobs": [], "next_after": rest["next_after"], "more": False})

    def test_a_job_that_ends_or_arrives_between_two_pages_hides_no_other(self):
        ids = [self.submit("owner", f"k{n}", prompt=f"p{n}")[0]["id"] for n in range(core.LIST_JOBS + 10)]
        first = self.hub.jobs("owner", active=True)
        # One job of the first page ends and a new one arrives before the second page is read.
        self.hub.cancel("owner", first["jobs"][3]["id"])
        late = self.submit("owner", "late", prompt="late")[0]["id"]
        second = self.hub.jobs("owner", active=True, after=first["next_after"])
        seen = [j["id"] for j in first["jobs"] + second["jobs"]]
        self.assertEqual((seen, second["more"]), (ids[::-1], False))
        self.assertNotIn(late, seen)  # newer than the first page: a read from the start shows it
        self.assertEqual(self.hub.jobs("owner", active=True)["jobs"][0]["id"], late)
        # An agent pages through its own jobs the same way. Another route: a queue holds 100.
        mine = [self.submit("muse", f"d{n}", model="duet", prompt=f"d{n}")[0]["id"]
                for n in range(core.LIST_JOBS + 2)]
        page = self.hub.jobs("muse", active=True)
        rest = self.hub.jobs("muse", active=True, after=page["next_after"])
        self.assertEqual([j["id"] for j in page["jobs"] + rest["jobs"]], mine[::-1])

    def test_identity_mismatch_and_invalid_completed_payload(self):
        job={"id":str(uuid.uuid4()),"model":"musemation","state":"completed","output":"ok"}
        for model,patches,expected in (
            ("duet",{},None), ("muse",{"output":" "},None), ("muse",{},str(uuid.uuid4())),
        ):
            with self.assertRaises(core.Problem):
                core.single_status(model,{**job,**patches},expected)

    def test_failed_duet_attestation_never_sends_prompt(self):
        settings = {"duet": {"enabled": True, "key_file": "/unused", "port": 8001}}
        self.routes = core.Routes(settings)
        self.hub = self.open()
        base = {"fallback": False, "transport":{"duetomation":"connector"}}
        with patch("core._secret",return_value="dummy"), patch("core.remote") as request:
            for bad in ({}, {"duet_billing":"unverified"}, {"duet_billing":"pay_as_you_go"},
                        {"duet_billing":"duet_credits_only_verified","fallback":True},
                        {"duet_billing":"duet_credits_only_verified","transport":{"musemation":"connector"}}):
                request.return_value = 200, {**base, **bad}
                with self.assertRaises(core.Problem):
                    self.submit(model="duet")
            self.assertFalse(self.hub.step("duet"))
            self.assertTrue(all(call.args[1] == "/v1/capabilities" and len(call.args)==2
                                for call in request.call_args_list))
