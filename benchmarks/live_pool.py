#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = []
# ///
# How to run from the Bot Hub checkout for readiness only
# python3 -B benchmarks/live_pool.py --model muse --accounts default team
"""Check a 2API browser pool. Only --send consumes provider usage.
Verified replies prove profile delivery. Check distinct_accounts separately for account identity.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import http.client
import json
import os
from pathlib import Path
import re
import secrets
import sys
import threading
import time
from typing import TypeAlias

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import core

OwnerResponse: TypeAlias = dict[str, str | bool | int | None | dict | list]


class Refused(Exception):
    """Only local, fixed reason codes may enter the receipt."""

    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


class Probe:
    """Keep one owner credential and one preflight binding for the entire run."""

    def __init__(self, args: argparse.Namespace):
        self.model = args.model
        self.provider = core.PRODUCTS[self.model]
        self.names = args.accounts
        if len(set(self.names)) != len(self.names):
            raise Refused("duplicate_account")
        if len(self.names) > 32 or not all(core.ACCOUNT_ID.fullmatch(n) for n in self.names):
            raise Refused("invalid_account")
        port = args.port if args.port is not None else {"duet": 8087, "muse": 8089}[self.model]
        if not 1 <= port <= 65535:
            raise Refused("invalid_port")
        home = args.home or Path(os.getenv(self.provider.upper() + "_HOME") or Path.home() / ("." + self.provider))
        self.cfg = {"port": port, "key_file": str(home.expanduser().absolute() / "owner.key")}
        try:
            self.token = core._secret(self.cfg["key_file"])
        except (OSError, ValueError):
            raise Refused("owner_key_unavailable") from None
        self.epoch = None
        self.ttl = args.timeout
        self.sending = args.send
        self.account_groups: dict[str, str] = {}

    def get(self, path: str) -> OwnerResponse:
        code, body = core.remote(self.cfg, path, token=self.token)
        if code != 200 and not (path == "/v1/readiness" and code == 503 and body.get("ready") is False):
            raise Refused("owner_request_refused")
        return body

    def readiness(self) -> OwnerResponse:
        info = self.get("/v1/readiness")
        if (info["object"] != self.model + "2api.readiness" or info["provider"] != self.provider
                or info["transport"] != "browser"):
            raise Refused("wrong_product")
        # The single-runner server reports its sole default profile at the top level.
        if self.single_runner and "browser_accounts" not in info:
            return {**info, "browser_accounts": {"default": info}}
        profiles = info.get("browser_accounts")
        if not isinstance(profiles, dict) or profiles.keys() != self.members:
            raise Refused("invalid_receipt")
        if any(p["provider"] != self.provider or p["transport"] != "browser" for p in profiles.values()):
            raise Refused("wrong_product")
        return info

    def preflight(self) -> dict[str, int | None]:
        try:
            cap = core.Routes({self.model: self.cfg}).capabilities(self.model)
        except core.Problem:
            raise Refused("wrong_product") from None
        self.transport = cap["transport"][self.provider]
        # The capability check above already accepted the pool's session kind.
        if not core.BROWSER.fullmatch(self.transport):
            raise Refused("dedicated_browser_required")
        if cap.get("object") != self.provider + ".capabilities":
            raise Refused("wrong_product")
        if self.model == "duet":
            self.epoch = cap.get("duet_consent_epoch")
            if (cap.get("duet_billing") != "claude_plan_opt_in" or not isinstance(self.epoch, str)
                    or not re.fullmatch("[a-f0-9]{32}", self.epoch)):
                raise Refused("duet_consent_required")
        self.members = set(core.Routes.registered(cap))
        self.single_runner = self.members == {"default"} and "account_header" not in cap["api_product"]
        if not set(self.names) <= self.members:
            raise Refused("unknown_account")
        accounts = self.get("/v1/accounts")
        rows = {row["account"]: row for row in accounts["data"]}
        if accounts["object"] != "list" or len(rows) != len(accounts["data"]) or rows.keys() != self.members:
            raise Refused("invalid_account_list")
        info = self.readiness()
        previous = {}
        for name in self.names:
            profile = info["browser_accounts"][name]
            row = rows[name]
            if accounts["paused"] is not None or row["paused"] is not None:
                raise Refused("paused")
            if row["queued"] != 0 or row["in_flight"] != 0 or info["active_jobs"].get("queued", 0):
                raise Refused("busy")
            known = self.model != "duet" or profile.get("account_identity_verified") is True
            # The product puts a window that shows nowhere in sight when a job arrives, and sends
            # nothing until it shows. A send may go on. A readiness check says what it sees.
            waits = self.sending and known and self.hidden(profile)
            if not waits and (info["ready"] is not True or profile["ready"] is not True or profile["code"] != "ready"
                              or not known):
                if profile.get("code") in ("login_required", "browser_page_not_ready", "browser_human_check_required",
                                            "browser_channel_required", "browser_draft_present", "quota_exhausted",
                                            "browser_window_hidden"):
                    raise Refused(profile["code"])
                raise Refused("not_ready")
            previous[name] = profile["reply_seen_at"]
            if previous[name] is not None and type(previous[name]) is not int:
                raise Refused("invalid_receipt")
            if self.model == "duet" and len(self.names) > 1 and "account_group" in profile:
                group = profile["account_group"]
                if not isinstance(group, str) or not re.fullmatch(r"[a-f0-9]{32}", group):
                    raise Refused("invalid_receipt")
                self.account_groups[name] = group
        if len(set(self.account_groups.values())) != len(self.account_groups):
            raise Refused("duplicate_provider_account")
        return previous

    @staticmethod
    def hidden(profile: dict) -> bool:
        return profile.get("ready") is False and profile.get("code") == "browser_window_hidden"

    def stalled(self, names: set[str], code: str) -> str:
        """Why jobs the product never started got nowhere: a window still shows nowhere, when the
        profile's own status says so. Otherwise the code as it is."""
        if code in ("timeout", "job_expired") and names:
            profiles = self.readiness()["browser_accounts"]
            if any(self.hidden(profiles[name]) for name in names):
                return "browser_window_hidden"
        return code

    def validate(self, job: dict, name: str, uid: str | None = None) -> None:
        core.single_status(self.model, job, uid, name)
        if job["transport"] != self.transport or job["workspace"] != "none" or job["role"] != "worker":
            raise Refused("invalid_receipt")
        if job["state"] in ("completed", "running"):
            if job["dispatch_started"] is not True or type(job["accepted_at"]) is not int:
                raise Refused("invalid_receipt")
        if job["state"] in core.FINAL and job["state"] != "completed":
            raise Refused("job_" + job["state"])

    def send(self, previous: dict[str, int | None], receipt: dict) -> None:
        nonce = secrets.token_hex(10)
        answers = {name: f"{nonce}-{i}" for i, name in enumerate(self.names, 1)}
        barrier = threading.Barrier(len(self.names), timeout=5)
        deadline = time.monotonic() + self.ttl

        def submit(name: str) -> str:
            body = dict(model=self.provider, account=name, role="worker", workspace="none",
                        prompt="Reply with only this exact string, without quotes: " + answers[name],
                        ttl_seconds=self.ttl)
            if self.model == "duet":
                body["expected_transport"] = self.transport
            barrier.wait()
            code, job = core.remote(self.cfg, "/v1/jobs", body, "probe-" + answers[name], self.epoch,
                                    muse_transport=self.transport if self.model == "muse" else None,
                                    token=self.token)
            if code == 409 and job.get("error", {}).get("code") in ("duet_transport_changed", "muse_transport_changed"):
                raise Refused("transport_changed")
            if code != 201:
                raise Refused("submission_unconfirmed")
            self.validate(job, name)
            if job["state"] != "queued":
                raise Refused("invalid_receipt")
            return job["id"]

        untaken = set(self.names)  # accounts whose job the product holds and has not started

        def poll(name: str) -> OwnerResponse:
            uid = ids[name]
            job = self.get("/v1/jobs/" + uid)
            if job.get("dispatch_started") is not False:
                untaken.discard(name)
            try:
                self.validate(job, name, uid)
            except Refused as exc:
                raise Refused(self.stalled(untaken & {name}, exc.code)) from None
            return job

        receipt["status"] = "send_unconfirmed"
        with ThreadPoolExecutor(max_workers=len(self.names)) as pool:
            ids = dict(zip(self.names, pool.map(submit, self.names)))
            if len(set(ids.values())) != len(ids):
                raise Refused("duplicate_job")
            finished = {}
            while len(finished) < len(ids):
                if time.monotonic() >= deadline:
                    raise Refused(self.stalled(untaken, "timeout"))
                pending = ids.keys() - finished.keys()
                wave = list(pool.map(poll, pending))
                # Each job runs only once. Two complete waves bracket a common instant
                # even if all ledger timestamps round to the same second.
                if (receipt["overlap"] == "unverified" and not finished
                        and all(job["state"] == "running" for job in wave)):
                    wave = list(pool.map(poll, pending))
                    if all(job["state"] == "running" for job in wave):
                        receipt["overlap"] = "observed"
                for job in wave:
                    if job["state"] == "completed":
                        if type(job["ended_at"]) is not int or job["ended_at"] < job["accepted_at"]:
                            raise Refused("invalid_receipt")
                        finished[job["account"]] = job
                if len(finished) < len(ids):
                    time.sleep(0.2 if receipt["overlap"] == "unverified" else 0.5)

        outputs = {name: job["output"].strip() for name, job in finished.items()}
        if len(set(outputs.values())) != len(outputs):
            raise Refused("duplicate_output")
        if outputs != answers:
            raise Refused("incorrect_output")
        # The ledger can expose a completed job just before the runner publishes
        # its reply time. Recheck only readiness, using the original job deadline.
        delay = 0.05
        while time.monotonic() < deadline:
            info = self.readiness()
            confirmed = info["provider_live_verified"]
            if type(confirmed) is not bool:
                raise Refused("reply_unverified")
            for name, job in finished.items():
                profile = info["browser_accounts"][name]
                if name in self.account_groups and (profile.get("account_identity_verified") is not True
                                                    or profile.get("account_group") != self.account_groups[name]):
                    raise Refused("provider_account_changed")
                seen = profile["reply_seen_at"]
                if seen is not None and type(seen) is not int:
                    raise Refused("reply_unverified")
                if seen is None or seen < job["ended_at"] or previous[name] is not None and seen <= previous[name]:
                    confirmed = False
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise Refused("reply_unverified")
            if confirmed:
                break
            time.sleep(min(delay, remaining))
            delay = min(delay * 2, 0.5)
        else:
            raise Refused("reply_unverified")
        receipt["verified_replies"] = len(outputs)
        if receipt["overlap"] == "unverified":
            raise Refused("overlap_unverified")
        receipt["status"] = "verified"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--model", required=True, choices=core.SINGLES)
    parser.add_argument("--home", type=Path, help="Existing private 2API home containing owner.key")
    parser.add_argument("--port", type=int, help="Owner port on 127.0.0.1 (Duet 8087, Muse 8089)")
    parser.add_argument("--accounts", nargs="+", required=True, metavar="NAME")
    parser.add_argument("--timeout", type=int, default=180, help="Job lifetime and polling budget in seconds (5-600)")
    parser.add_argument("--send", action="store_true", help="Send one live, billable challenge per selected profile")
    args = parser.parse_args()
    if not 5 <= args.timeout <= 600:
        parser.error("--timeout must be between 5 and 600 seconds")
    receipt = dict(model=args.model, profiles=len(args.accounts), status="refused", verified_replies=0,
                   distinct_accounts="unverified" if len(args.accounts) > 1 else "not_applicable",
                   overlap="unverified" if args.send and len(args.accounts) > 1 else "not_applicable")
    try:
        probe = Probe(args)
        previous = probe.preflight()
        if args.send:
            probe.send(previous, receipt)
        else:
            receipt["status"] = "ready"
        if len(probe.account_groups) == len(args.accounts):
            receipt["distinct_accounts"] = "verified"
    except Refused as exc:
        if exc.code == "duplicate_provider_account":
            receipt["distinct_accounts"] = "duplicate"
        receipt["error"] = exc.code
    except (OSError, http.client.HTTPException, threading.BrokenBarrierError):
        receipt["error"] = "transport_unavailable"
    except (core.Problem, KeyError, TypeError, AttributeError, ValueError, RecursionError):
        receipt["error"] = "invalid_receipt"
    print(json.dumps(receipt))
    return int("error" in receipt)


if __name__ == "__main__":
    raise SystemExit(main())
