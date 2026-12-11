"""Offline Duet manual observations. Every number here is synthetic."""
from decimal import localcontext
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from duet_usage import UsageError, record, status


KO = """Claude Duet 크레딧
(월) 오후 5:15에 초기화
US$13.41 / US$40 사용됨
24시간 한도
(일) 오전 11:36에 초기화
US$1.89 / US$8.10 사용됨
프로모션이 종료되면 구독 한도가 사용될 수 있습니다.
"""
EN = """Claude Duet credits
Resets Monday at 9:20 AM
$27.04 / $28 used
24-hour limit
Resets in 2h 15m
$0.03 / $6 used
Learn more
"""


class ManualUsage(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name) / "private"
        self.path = self.home / "duet-usage.json"

    def test_no_record_never_invents_credit_or_creates_files(self):
        for _ in range(2):
            result = status(self.home)
            self.assertTrue(result["stale"])
            for field in ("recorded_at", "weekly", "last_24h", "available_usd"):
                self.assertIsNone(result[field])
            self.home.mkdir(exist_ok=True, mode=0o700)
        self.assertFalse(self.path.exists())

    def test_ko_minimum_decimal_no_raw_text_or_reset_data(self):
        with localcontext() as ctx:
            ctx.prec = 2
            result = record(self.home, KO.replace(" / ", "\u00a0/\u00a0"))
        self.assertEqual(result, status(self.home))
        self.assertEqual(result["source"], "manual_observation_only")
        self.assertIs(result["billing_authority"], False)
        self.assertIs(result["gate_changed"], False)
        self.assertEqual(result["currency"], "USD")
        self.assertEqual(result["weekly"], {"used": "13.41", "limit": "40.00", "remaining": "26.59"})
        self.assertEqual(result["last_24h"]["remaining"], "6.21")
        self.assertEqual(result["available_usd"], "6.21")
        self.assertEqual(list(self.home.iterdir()), [self.path])
        self.assertEqual(self.home.stat().st_mode & 0o777, 0o700)
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(json.loads(self.path.read_bytes()), [result["recorded_at"], "13.41", "40", "1.89", "8.10"])

    def test_en_weekly_constraint_and_update(self):
        record(self.home, KO)
        value = record(self.home, EN.replace("\n", "\r\n"))
        self.assertEqual(value["available_usd"], "0.96")
        self.assertEqual(status(self.home), value)
        other = EN.replace("$27.04 / $28", "USD 1,213.4 of USD 1,217.20")
        self.assertEqual(record(self.home, other)["available_usd"], "3.80")

    def test_age_boundary_and_clock_reversal(self):
        with patch("duet_usage.time.time", return_value=2000):
            record(self.home, EN)
        for now, stale in [(2299, False), (2300, True), (1999, True)]:
            with patch("duet_usage.time.time", return_value=now):
                value = status(self.home)
                self.assertEqual(value["stale"], stale)
                self.assertEqual(value["recorded_at"], 2000)
                self.assertFalse(value["billing_authority"])

    def test_zero_and_overage_never_show_negative_credit(self):
        for used in ("6", "6.02"):
            result = record(self.home, EN.replace("$0.03", "$" + used))
            self.assertEqual(result["available_usd"], "0.00")
            self.assertEqual(result["last_24h"]["remaining"], "0.00")

    def test_bad_money_never_replaces_valid_observation(self):
        old = record(self.home, KO)
        for v in ("NaN", "Inf", "-1", "+4", "0.001", "1e2", "10,00", "００", "01", "9" * 70):
            with self.subTest(money=v), self.assertRaises(UsageError):
                record(self.home, KO.replace("13.41", v))
        for text in (EN.replace("$6", "$0"), KO.replace("US$40", "US$0.00"), EN.replace("$", "€")):
            with self.assertRaises(UsageError):
                record(self.home, text)
        self.assertEqual(status(self.home), old)

    def test_reject_unrelated_incomplete_duplicate_and_ambiguous(self):
        for bad in ("", "other\n" + KO, KO + KO, EN + "$0 / $1 used", EN + "24-hour limit",
                    KO.split("24시간")[0], KO.replace("24시간 한도", "전 계정 사용량"),
                    KO.replace("사용됨", "남음"), EN.replace("Claude Duet", "Claude Code"),
                    EN.replace("$27.04 / $28 used", ""), EN + "x" * 8200, KO + "\0",
                    EN + "Bearer not-a-real-token"):
            with self.assertRaises(UsageError) as exc:
                record(self.home, bad)
            self.assertNotIn("not-a-real-token", str(exc.exception))
        self.assertFalse(self.home.exists())

    def test_insecure_folder_file_links_and_fifo_rejected(self):
        record(self.home, EN)
        def denied(home):
            with self.assertRaises(UsageError):
                status(home)
            with self.assertRaises(UsageError):
                record(home, KO)
        for path in (self.home, self.path):
            mode = path.stat().st_mode
            path.chmod(mode | 0o040)
            denied(self.home)
            path.chmod(mode)
        alias = self.home.parent / "alias"
        alias.symlink_to(self.home)
        denied(alias)
        saved = self.home.parent / "original"
        self.path.rename(saved)
        self.path.symlink_to(saved)
        denied(self.home)
        self.path.unlink()
        os.link(saved, self.path)
        denied(self.home)
        self.path.unlink()
        os.mkfifo(self.path, 0o600)
        denied(self.home)

    def test_corrupt_state_rejected(self):
        record(self.home, EN)
        for raw in ("null", "[", "x" * 513, '[true,"0","5","4","7"]', '[1,NaN,"5","4","7"]',
                    '[1,"0","0","4","7"]', '[1,"0","4","4","7",true]', '{"gate_changed": true}'):
            self.path.write_text(raw)
            with self.assertRaises(UsageError):
                status(self.home)

    def test_interrupted_write_keeps_previous_and_no_temp_file(self):
        before = record(self.home, EN)
        with patch("duet_usage.os.replace", side_effect=OSError("interrupted")):
            with self.assertRaises(UsageError):
                record(self.home, KO)
        self.assertEqual(status(self.home), before)
        self.assertEqual(list(self.home.iterdir()), [self.path])
