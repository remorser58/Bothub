"""Offline HTTP contracts for the opt-in dedicated browser probe."""
from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import threading
import unittest

from tests.live_pool_owner import Owner


SCRIPT = Path(__file__).resolve().parents[1] / "benchmarks" / "live_pool.py"


class LivePoolTests(unittest.TestCase):
    def owner(self, model: str = "muse", count: int = 1) -> Owner:
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        server = Owner(model, count)
        self.addCleanup(server.server_close)
        key = self.home / "owner.key"
        key.touch(mode=0o600)
        key.write_text(server.token)
        thread = threading.Thread(target=server.serve_forever, args=(0.02,))
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(server.shutdown)
        return server

    def invoke(self, server: Owner, *args: str, error: str = "") -> dict[str, str | int]:
        result = subprocess.run([sys.executable, "-B", "-E", "-s", str(SCRIPT), "--model", server.model,
                                 "--home", str(self.home), "--port", str(server.server_port), "--accounts", *args],
                                capture_output=True, text=True, timeout=7, env={"HOME": str(self.home)})
        self.assertEqual(result.returncode, int(bool(error)), result.stdout + result.stderr)
        self.assertEqual(result.stderr, "")
        for secret in (server.token, server.transport, server.epoch, "team-b", "private-wrong-answer",
                       str(self.home), *server.answers.values()):
            self.assertNotIn(secret, result.stdout)
        receipt = json.loads(result.stdout)
        self.assertEqual(receipt.get("error", ""), error)
        return receipt

    def test_readiness_never_sends_even_with_older_replies(self) -> None:
        server = self.owner()
        info = self.invoke(server, "default", "team-b")
        self.assertEqual((info["status"], info["verified_replies"], server.posts), ("ready", 0, []))

    def test_single_runner_reports_page_state_and_verifies_a_fresh_default_reply(self) -> None:
        server = self.owner()
        server.cap["worker_accounts"].remove("team-b")
        server.rows.pop()
        del server.info["browser_accounts"]
        server.info.update(ready=False, code="browser_page_not_ready", reply_seen_at=90)
        server.profiles = {"default": server.info}
        self.invoke(server, "default", "--send", error="browser_page_not_ready")
        self.assertEqual(server.posts, [])
        server.info.update(ready=True, code="ready")
        self.assertEqual(self.invoke(server, "default", "--send")["verified_replies"], 1)
        self.assertEqual(len(server.posts), 1)

    def test_pool_never_substitutes_global_readiness_for_missing_or_signed_out_profiles(self) -> None:
        server = self.owner()
        server.profiles["team-b"].update(ready=False, code="login_required")
        self.invoke(server, "default", "team-b", "--send", error="login_required")
        server.profiles["team-b"]["code"] = "private-wrong-answer"
        self.invoke(server, "team-b", "--send", error="not_ready")
        del server.profiles["team-b"]
        self.invoke(server, "default", "--send", error="invalid_receipt")
        del server.info["browser_accounts"]
        self.invoke(server, "default", "--send", error="invalid_receipt")
        server.cap["worker_accounts"].remove("team-b")
        server.rows.pop()
        server.cap["api_product"]["account_header"] = "X-Worker-Account"
        self.invoke(server, "default", "--send", error="invalid_receipt")
        self.assertEqual(server.posts, [])

    def test_refusals_prevent_the_entire_batch(self) -> None:
        server = self.owner("duet")
        for target, field, value, reason in (
            (server.cap, "duet_billing", "blocked", "duet_consent_required"),
            (server.cap, "duet_consent_epoch", None, "duet_consent_required"),
            (server.cap, "transport", {server.provider: "connector"}, "dedicated_browser_required"),
            (server.cap["api_product"], "name", "Muse2api", "wrong_product"),
            (server.cap["api_product"], "browser_session", "copied_profile", "wrong_product"),
            (server.rows[1], "in_flight", 1, "busy"), (server.rows[1], "queued", 1, "busy"),
            (server.rows[1], "paused", "manual", "paused"),
            (server.profiles["team-b"], "ready", False, "not_ready"),
            (server.profiles["team-b"], "account_identity_verified", False, "not_ready"),
            (server.info, "ready", False, "not_ready"),
        ):
            with self.subTest(field=field):
                original, target[field] = target[field], value
                self.invoke(server, "default", "team-b", "--send", error=reason)
                target[field] = original
        self.invoke(server, "default", "default", "--send", error="duplicate_account")
        self.invoke(server, "default", "absent", "--send", error="unknown_account")
        for profile in server.profiles.values():
            profile["account_group"] = "a" * 32
        duplicate = self.invoke(server, "default", "team-b", "--send", error="duplicate_provider_account")
        self.assertEqual(duplicate["distinct_accounts"], "duplicate")
        server.profiles["team-b"]["account_group"] = "b" * 32
        self.assertEqual(self.invoke(server, "default", "team-b")["distinct_accounts"], "verified")
        self.assertEqual(server.posts, [])

    def test_concurrent_muse_jobs_must_share_a_running_interval(self) -> None:
        server = self.owner(count=2)
        server.running_reads = 4
        result = self.invoke(server, "default", "team-b", "--send")
        self.assertEqual((result["status"], result["verified_replies"], result["overlap"]), ("verified", 2, "observed"))
        self.assertEqual(result["distinct_accounts"], "unverified")
        self.assertCountEqual([job["account"] for job in server.jobs.values()], ["default", "team-b"])
        self.assertEqual(len(set(server.posts)), 2)

    def test_a_pool_on_an_already_signed_in_browser_is_probed_like_a_dedicated_one(self) -> None:
        server = self.owner(count=2)
        server.running_reads = 4
        server.cap["api_product"]["browser_session"] = "existing_profile"
        result = self.invoke(server, "default", "team-b", "--send")
        self.assertEqual((result["status"], result["verified_replies"], result["overlap"]), ("verified", 2, "observed"))

    def test_a_window_that_shows_nowhere_stops_a_readiness_check_and_not_a_send(self) -> None:
        server = self.owner(count=2)
        server.running_reads = 4
        server.profiles["team-b"].update(ready=False, code="browser_window_hidden")
        # A readiness check says what it sees and sends nothing.
        self.invoke(server, "default", "team-b", error="browser_window_hidden")
        self.assertEqual(server.posts, [])
        # The product puts that window in sight when a job arrives, so a send goes on.
        result = self.invoke(server, "default", "team-b", "--send")
        self.assertEqual((result["status"], result["verified_replies"], result["overlap"]), ("verified", 2, "observed"))
        # A hidden Duet window proves no account, and nothing is sent to an account nobody named.
        duet = self.owner("duet")
        duet.profiles["team-b"].update(ready=False, code="browser_window_hidden", account_identity_verified=False)
        self.invoke(duet, "default", "team-b", "--send", error="browser_window_hidden")
        self.assertEqual(duet.posts, [])

    def test_a_job_the_product_never_started_names_the_window_that_stayed_hidden(self) -> None:
        server = self.owner()
        server.fault = "unseen"
        server.profiles["default"].update(ready=False, code="browser_window_hidden")
        info = self.invoke(server, "default", "--send", "--timeout", "5", error="browser_window_hidden")
        self.assertEqual((info["status"], info["verified_replies"], len(server.posts)), ("send_unconfirmed", 0, 1))
        # With the window in sight the same end is the job's own.
        server.profiles["default"].update(ready=True, code="ready")
        self.invoke(server, "default", "--send", "--timeout", "5", error="job_expired")

    def test_waits_for_each_published_reply_without_resubmitting(self) -> None:
        for model in ("duet", "muse"):
            with self.subTest(model=model):
                server = self.owner(model, count=2)
                server.running_reads = 4
                partial = deepcopy(server.info)
                partial["browser_accounts"]["default"]["reply_seen_at"] = 100
                partial["browser_accounts"]["team-b"].update(ready=False, code="provider_busy")
                unpublished = deepcopy(partial)
                unpublished.update(ready=False, provider_live_verified=False)
                for profile in unpublished["browser_accounts"].values():
                    profile.update(ready=False, code="provider_busy", reply_seen_at=None)
                server.pending_readiness = [unpublished, partial]

                info = self.invoke(server, "default", "team-b", "--send", "--timeout", "5")

                self.assertEqual((info["status"], info["verified_replies"], info["overlap"]), ("verified", 2, "observed"))
                self.assertEqual(len(server.posts), 2)
                self.assertCountEqual([job["account"] for job in server.jobs.values()], ["default", "team-b"])

    def test_a_changed_owner_while_waiting_cannot_prove_the_reply(self) -> None:
        server = self.owner("duet", count=2)
        server.running_reads = 4
        server.profiles["default"]["account_group"] = "a" * 32
        server.profiles["team-b"]["account_group"] = "b" * 32
        pending = deepcopy(server.info)
        changed = deepcopy(pending)
        changed["browser_accounts"]["team-b"]["account_group"] = "c" * 32
        server.pending_readiness = [pending, changed]

        info = self.invoke(server, "default", "team-b", "--send", "--timeout", "5", error="provider_account_changed")

        self.assertEqual((len(server.posts), info["verified_replies"]), (2, 0))

    def test_one_running_sample_each_and_tied_timestamps_do_not_prove_overlap(self) -> None:
        server = self.owner(count=2)
        server.running_reads = 2
        info = self.invoke(server, "default", "team-b", "--send", error="overlap_unverified")
        self.assertEqual((info["verified_replies"], info["overlap"]), (2, "unverified"))

    def test_single_duet_pins_epoch_and_uses_fresh_challenges(self) -> None:
        server = self.owner("duet")
        for _ in range(2):
            server.profiles["team-b"]["reply_seen_at"] = 90
            result = self.invoke(server, "team-b", "--send")
            self.assertEqual((result["verified_replies"], result["overlap"]), (1, "not_applicable"))
        self.assertEqual(len(set(server.answers.values())), 2)
        self.assertEqual(len(set(server.posts)), 2)

    def test_duet_probe_refuses_a_pool_replaced_during_post(self) -> None:
        server = self.owner("duet")
        server.fault = "replace_pool_on_post"
        self.invoke(server, "team-b", "--send", error="transport_changed")
        self.assertEqual(server.jobs, {})
        self.assertEqual(len(server.posts), 1)

    def test_duplicate_answers_are_distinguished_from_wrong_answers(self) -> None:
        server = self.owner(count=2)
        server.fault = "duplicate"
        self.invoke(server, "default", "team-b", "--send", error="duplicate_output")

    def test_unconfirmed_jobs_are_never_resent_or_verified(self) -> None:
        server = self.owner()
        for fault, reason in (("incorrect", "incorrect_output"), ("account", "invalid_receipt"),
                              ("id", "invalid_receipt"), ("route", "invalid_receipt"), ("stale", "reply_unverified"),
                              ("uncertain", "job_uncertain"), ("lost_ack", "transport_unavailable")):
            with self.subTest(fault=fault):
                server.fault = fault
                server.profiles["default"]["reply_seen_at"] = 90
                server.posts.clear()
                info = self.invoke(server, "default", "--send", "--timeout", "5", error=reason)
                self.assertEqual((len(server.posts), info["verified_replies"]), (1, 0))
