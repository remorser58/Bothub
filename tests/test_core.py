"""Bothub state-machine tests. No socket, external tool or provider is used."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import os
from pathlib import Path
import re
import sqlite3
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import patch
import uuid

import core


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
        self.assertFalse(self.routes.gates)
        self.assertEqual(set(self.hub.status("dots")), {"muse"})
        self.assertEqual(self.submit(role="reviewer",workspace="read")[0]["workspace"], "read")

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
