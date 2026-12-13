"""Route the real Hub into the two isolated local browser API fixtures."""
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import patch

import core
import protocol
from tests.live_pool_owner import Owner
import web


class BrowserRouting(unittest.TestCase):
    def serve(self, server: Owner | web.Endpoint) -> None:
        self.addCleanup(server.server_close)
        thread = threading.Thread(target=server.serve_forever, args=(0.01,))
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(server.shutdown)

    def make_hub(self, model: str, parties: int = 1) -> core.Hub:
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        folder = Path(tmp.name)
        self.api = Owner(model, parties)
        self.serve(self.api)
        key = folder / "local.key"
        key.touch(mode=0o600)
        key.write_text(self.api.token)
        route = {"key_file": str(key), "port": self.api.server_port, "enabled": True,
                 "accounts": ["default", "team-b"]}
        return core.Hub(folder / "hub", core.Routes({model: route}), edges=["dots>" + model], create=True)

    def test_parallel_receipts_stay_with_the_selected_account_and_preserve_consent(self) -> None:
        for model in ("duet", "muse"):
            with self.subTest(model=model):
                hub = self.make_hub(model, parties=2)
                tasks = [{"model": model, "account": name, "prompt": "answer " + name, "ttl_seconds": 60}
                         for name in ("team-b", "default")]
                jobs = [protocol.invoke(hub, "owner", "hub_delegate", {**task, "key": str(i)})
                        for i, task in enumerate(tasks)]
                self.assertEqual([j["account"] for j in jobs], ["team-b", "default"])
                with ThreadPoolExecutor(2) as pool:
                    list(pool.map(lambda j: hub.step(model, j["account"]), jobs))
                for i, job in enumerate(jobs):
                    hub.step(model, job["account"])
                    receipt, fresh = hub.submit("owner", str(i), tasks[i])
                    self.assertFalse(fresh)
                    self.assertEqual((receipt["id"], receipt["state"], receipt["output"]),
                                     (job["id"], "completed", tasks[i]["account"]))
                self.assertCountEqual(self.api.posts, ["bothub-" + job["id"] for job in jobs])
                with self.assertRaisesRegex(core.Problem, "idempotency_conflict"):
                    hub.submit("owner", "0", {**tasks[0], "account": "default"})
                self.assertEqual([m["dispatches_5h"] for m in hub.status("owner")[model]["accounts"]], [1, 1])

    def test_a_pin_never_falls_back_to_the_other_account(self) -> None:
        hub = self.make_hub("muse")
        task = {"model": "muse", "account": "team-b", "prompt": "work"}
        with self.assertRaisesRegex(core.Problem, "owner_only"):
            hub.submit("dots", "peer", task)
        with self.assertRaisesRegex(core.Problem, "unknown_account"):
            hub.submit("owner", "missing", {**task, "account": "outside"})
        hub.control("muse", True, "team-b")
        with self.assertRaisesRegex(core.Problem, "accounts_paused"):
            hub.submit("owner", "task", task)
        self.assertEqual(hub.jobs("owner")["jobs"], [])
        self.assertEqual(hub.submit("owner", "next", {"model": "muse", "prompt": "auto"})[0]["account"], "default")
        self.assertEqual(self.api.posts, [])

    def test_logged_out_profiles_are_never_selected_or_silently_replaced(self) -> None:
        for model in ("duet", "muse"):
            with self.subTest(model=model):
                hub = self.make_hub(model)
                task = {"model": model, "prompt": "verification", "ttl_seconds": 60}
                self.api.profiles["default"].update(ready=False, code="login_required")
                automatic, _ = hub.submit("owner", "auto", task)
                self.assertEqual(automatic["account"], "team-b")
                with self.assertRaisesRegex(core.Problem, "accounts_unavailable"):
                    hub.submit("owner", "pinned", {**task, "account": "default"})
                self.api.profiles["default"].update(ready=True, code="ready")
                self.api.profiles["team-b"].update(ready=False, code="login_required")
                hub.step(model, "team-b")
                self.assertEqual(hub.get("owner", automatic["id"])["state"], "blocked")
                self.assertEqual(self.api.posts, [])
                pinned, _ = hub.submit("owner", "pinned", {**task, "account": "default"})
                self.assertEqual(pinned["account"], "default")

    def test_temporarily_busy_worker_keeps_its_queued_pin_but_idle_gets_new_work(self) -> None:
        hub = self.make_hub("muse")
        task = {"model": "muse", "prompt": "test", "ttl_seconds": 60}
        self.api.profiles["default"].update(ready=False, code="provider_busy")
        automatic, _ = hub.submit("owner", "auto", task)
        self.assertEqual(automatic["account"], "team-b")
        self.api.info["ready"] = False
        self.api.profiles["team-b"].update(ready=False, code="provider_busy")
        hub.step("muse", "team-b")
        self.assertEqual(hub.get("owner", automatic["id"])["state"], "running")
        self.assertEqual([j["account"] for j in self.api.jobs.values()], ["team-b"])

    def test_deadline_requires_terminal_proof_of_non_delivery(self) -> None:
        for late_read in (False, True):
            for pickup in (False, True):
                with self.subTest(late_read=late_read, pickup=pickup):
                    hub = self.make_hub("muse")
                    self.api.profiles["default"].update(ready=False, code="browser_window_hidden")
                    self.api.fault = "pickup_on_cancel" if pickup else "queued"
                    task = dict(model="muse", account="default", prompt="test", ttl_seconds=60)
                    job, _ = hub.submit("owner", "deadline", task)
                    hub.step("muse", "default")
                    remote = next(iter(self.api.jobs.values()))
                    self.assertEqual(remote["state"], "queued")
                    read = hub._read
                    with patch("core.time.time", return_value=job["deadline"] - int(late_read)) as clock:
                        def finish_read(row):
                            result = read(row)
                            clock.return_value = job["deadline"]
                            return result

                        with patch.object(hub, "_read", side_effect=finish_read) as poll:
                            hub.step("muse", "default")
                            self.assertEqual(poll.call_count, int(late_read))
                    self.assertEqual(remote["state"], "cancelled")
                    self.assertEqual(hub.get("owner", job["id"])["state"], "uncertain" if pickup else "expired")
                    status = hub.status("owner")["muse"]
                    self.assertIsNone(status["paused"])
                    self.assertEqual([m["paused"] for m in status["accounts"]],
                                     ["uncertain" if pickup else None, None])
                    self.assertEqual(len(self.api.posts), 1)

    def test_a_member_whose_window_shows_nowhere_takes_work_only_when_no_free_one_can(self) -> None:
        hub = self.make_hub("muse")
        task = {"model": "muse", "prompt": "test", "ttl_seconds": 60}
        self.api.profiles["default"].update(ready=False, code="browser_window_hidden")
        free, _ = hub.submit("owner", "free", task)
        self.assertEqual(free["account"], "team-b")
        # The product puts a hidden window in sight when a job arrives. Nobody else can take this one.
        self.api.profiles["team-b"].update(ready=False, code="login_required")
        waiting, _ = hub.submit("owner", "hidden", {**task, "prompt": "other"})
        self.assertEqual(waiting["account"], "default")
        hub.step("muse", "default")
        self.assertEqual(hub.get("owner", waiting["id"])["state"], "running")
        self.assertEqual([j["account"] for j in self.api.jobs.values()], ["default"])
        # A window that never showed: the product ends the job unsent, and nothing is held for it.
        self.api.fault = "unseen"
        hub.step("muse", "default")
        self.assertEqual(hub.get("owner", waiting["id"])["state"], "expired")
        status = hub.status("owner")["muse"]
        self.assertEqual((status["paused"], [m["paused"] for m in status["accounts"]]), (None, [None, None]))
        # A member that waits for its owner is still left out, named or not.
        self.api.profiles["default"].update(ready=False, code="browser_human_check_required")
        for extra in ({}, {"account": "default"}):
            with self.assertRaisesRegex(core.Problem, "accounts_unavailable"):
                hub.submit("owner", "none", {**task, "prompt": "third", **extra})
        # In a Duet pool a hidden window has proved no account, and takes nothing.
        duet = self.make_hub("duet")
        for profile in self.api.profiles.values():
            profile.update(ready=False, code="browser_window_hidden", account_identity_verified=False)
        with self.assertRaisesRegex(core.Problem, "accounts_unavailable"):
            duet.submit("owner", "duet", {"model": "duet", "prompt": "test", "ttl_seconds": 60})

    def test_a_pool_on_an_already_signed_in_browser_is_served_and_an_unknown_session_kind_is_not(self) -> None:
        for model in ("duet", "muse"):
            with self.subTest(model=model):
                hub = self.make_hub(model)
                task = {"model": model, "account": "team-b", "prompt": "answer team-b", "ttl_seconds": 60}
                self.api.cap["api_product"]["browser_session"] = "existing_profile"
                job, _ = hub.submit("owner", "attached", task)
                hub.step(model, "team-b")
                hub.step(model, "team-b")
                self.assertEqual(hub.get("owner", job["id"])["state"], "completed")
                self.api.cap["api_product"]["browser_session"] = "copied_profile"
                with self.assertRaises(core.Problem) as refused:
                    hub.submit("owner", "unknown", {**task, "prompt": "answer again"})
                self.assertEqual(refused.exception.code, "wrong_provider")
                self.assertEqual(self.api.posts, ["bothub-" + job["id"]])

    def test_a_held_idle_member_does_not_hide_one_that_is_only_busy(self) -> None:
        for model in ("duet", "muse"):
            with self.subTest(model=model):
                hub = self.make_hub(model)
                task = {"model": model, "prompt": "test", "ttl_seconds": 60}
                hub.control(model, True, "default")
                # team-b has just answered. Its runner still shows the previous turn for a moment.
                self.api.profiles["team-b"].update(ready=False, code="provider_busy")
                job, _ = hub.submit("owner", "after-reply", task)
                self.assertEqual(job["account"], "team-b")
                hub.control(model, True, "team-b")
                with self.assertRaises(core.Problem) as refused:
                    hub.submit("owner", "all-held", {**task, "prompt": "other"})
                self.assertEqual(refused.exception.code, "accounts_paused")
                self.assertEqual(self.api.posts, [])

    def test_duet_pool_swapped_after_final_preflight_stores_no_job_and_is_not_retried(self) -> None:
        for original in ("browser", "connector"):
            with self.subTest(original=original):
                hub = self.make_hub("duet")
                if original == "connector":
                    self.api.transport = "connector"
                    self.api.cap["transport"][self.api.provider] = "connector"
                    del self.api.cap["api_product"]
                task = {"model": "duet", "account": "team-b", "prompt": "keep on original pool", "ttl_seconds": 60}
                job, _ = hub.submit("owner", "swap", task)
                self.api.fault = "replace_pool_on_post"
                hub.step("duet", "team-b")
                result, fresh = hub.submit("owner", "swap", task)
                self.assertEqual(self.api.jobs, {})
                self.assertFalse(fresh)
                self.assertEqual((result["id"], result["state"], result["error"]), (job["id"], "blocked", "route_changed"))
                self.assertFalse(hub.step("duet", "team-b"))
                self.assertEqual(self.api.posts, ["bothub-" + job["id"]])

    def test_profile_replacement_and_false_receipts_do_not_publish_an_answer(self) -> None:
        for model in ("duet", "muse"):
            with self.subTest(model=model):
                hub = self.make_hub(model)
                task = {"model": model, "prompt": "work", "account": "team-b", "ttl_seconds": 60}
                old, _ = hub.submit("owner", "old", task)
                binding = "e" * 64
                self.api.cap["api_product"]["browser_binding"] = binding
                self.api.transport = "browser:" + binding
                self.api.cap["transport"][self.api.provider] = self.api.transport
                hub.step(model, "team-b")
                self.assertEqual(hub.get("owner", old["id"])["state"], "blocked")
                self.assertEqual(self.api.posts, [])
                current, _ = hub.submit("owner", "current", task)
                hub.step(model, "team-b")
                self.api.fault = "route"
                hub.step(model, "team-b")
                result = hub.get("owner", current["id"])
                self.assertEqual(result["state"], "uncertain")
                self.assertNotIn("output", result)
                self.assertEqual(self.api.posts, ["bothub-" + current["id"]])

    def test_stock_chat_replay_distinguishes_account_headers(self) -> None:
        hub = self.make_hub("muse")
        endpoint = web.Endpoint(0, hub, {"owner": self.api.token}, True, chat_wait=0, keyless=True)
        self.serve(endpoint)
        jobs = []
        for name in ("team-b", "default", "team-b"):
            conn = HTTPConnection("127.0.0.1", endpoint.server_port, timeout=3)
            try:
                conn.request("POST", "/v1/chat/completions", json.dumps({"model": "muse2api",
                             "messages": [{"role": "user", "content": "same"}]}),
                             {"Authorization": "Bearer " + self.api.token, "X-Worker-Account": name,
                              "Content-Type": "application/json"})
                reply = conn.getresponse()
                self.assertEqual(reply.status, 504, reply.read())
                jobs.append(reply.getheader("X-Job-Id"))
            finally:
                conn.close()
        self.assertEqual(jobs[0], jobs[2])
        self.assertNotEqual(jobs[0], jobs[1])
        self.assertEqual([hub.get("owner", uid)["account"] for uid in jobs], ["team-b", "default", "team-b"])


class DurableSessionTests(unittest.TestCase):
    def test_failed_write_rolls_back_before_the_next_read_and_rechecks_permissions(self) -> None:
        with TemporaryDirectory() as root:
            path = Path(root) / "hub.db"
            hub = core.Hub(path, core.Routes({}), create=True)
            with hub.session():
                with self.assertRaisesRegex(core.Problem, "invalid_request"), hub.tx() as db:
                    db.execute("INSERT INTO holds VALUES('muse','manual')")
                    raise core.Problem(400, "invalid_request")
                self.assertIsNone(hub.status("owner")["muse"]["paused"])
                hub.control("muse", True)
                self.assertEqual(core.Hub(path, core.Routes({})).status("owner")["muse"]["paused"], "manual")
                path.chmod(0o644)
                with self.assertRaisesRegex(core.Problem, "database_changed"):
                    hub.status("owner")

    def test_external_peer_delegation_requires_a_grant_and_posts_the_outcome(self) -> None:
        with TemporaryDirectory() as root:
            path = Path(root) / "hub.db"
            hub = core.Hub(path, core.Routes({"peers": ["catalina-sa", "openbot"],
                                             "dots": {"enabled": True}}), edges=["openbot>dots"], create=True)
            room = hub.open_thread("owner", "coordination", ["dots", "catalina-sa", "openbot"])["id"]
            hub.post("catalina-sa", room, "context", to="openbot", key="request")
            data = {"thread": room, "prompt": "review", "model": "dots"}
            with self.assertRaisesRegex(core.Problem, "peer_denied"):
                hub.submit("catalina-sa", "work", data)
            task, _ = hub.submit("openbot", "work", data)
            with hub.tx(write=False) as db:
                prompt = db.execute("SELECT prompt FROM jobs WHERE id=?", (task["id"],)).fetchone()[0]
            self.assertEqual([json.loads(s) for s in prompt.splitlines() if s.startswith("{")], [
                {"seq": 1, "from": "catalina-sa", "to": "openbot", "kind": "note", "text": "context"}])
            self.assertEqual(hub.read("catalina-sa", room)["waiting"][0]["from"], "openbot")
            hub.cancel("openbot", task["id"])
            self.assertEqual(hub.read("catalina-sa", room)["posts"][-1]["text"], "cancelled")
