"""Tests for native dotomation toolkit resolution, per-Dot personal custom instructions, backups & Aside sync."""
import json
from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import patch

import dotomation_bridge
import mnemopi_store
import sources
from tests.loopback import Loopback


class DotomationInstructionsUnitTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        (self.home / "memories").mkdir(mode=0o700, exist_ok=True)

    def test_toolkit_resolver_against_sibling_dotomation(self):
        sib = Path(__file__).resolve().parents[2]
        if not (sib / "dotomation" / "tools" / "subdots.py").is_file():
            self.skipTest("Optional dotomation checkout absent")
        root = sources.resolve_toolkit(sib, "dots")
        self.assertEqual(root.name, "dotomation")

    def test_preserve_assignment_rule_backups_and_undo_restore(self):
        # 1. Seed canonical assignment rule + initial personal text (offline mode)
        r0 = dotomation_bridge.update_dot_instructions(
            self.home, "main", "sync_rules", "", sync_aside=False, author="tester"
        )
        self.assertTrue(r0["has_rule_block"])
        self.assertIn(dotomation_bridge.DOT_RULES_BEGIN, r0["text"])

        r1 = dotomation_bridge.update_dot_instructions(
            self.home, "main", "set", "한국어로 간결하게 답하고 테스트를 먼저 돌려라.",
            sync_aside=False, author="tester",
        )
        self.assertTrue(r1["has_rule_block"])
        self.assertIn("한국어로 간결하게", r1["personal_text"])
        self.assertEqual(r1["sync_state"], "staged_offline")
        self.assertTrue(r1["pending_sync"])

        # Append preserves existing personal text and rule block byte-for-byte
        r2 = dotomation_bridge.update_dot_instructions(
            self.home, "main", "append", "변경 전 diff를 꼭 확인해라.",
            sync_aside=False, author="tester",
        )
        self.assertIn("한국어로 간결하게", r2["personal_text"])
        self.assertIn("변경 전 diff를 꼭 확인해라.", r2["personal_text"])
        self.assertEqual(r1["rule_block"], r2["rule_block"])

        # Clear removes only personal instructions while preserving rule block
        r3 = dotomation_bridge.update_dot_instructions(
            self.home, "main", "clear_personal", "", sync_aside=False, author="tester"
        )
        self.assertEqual(r3["personal_text"], "")
        self.assertTrue(r3["has_rule_block"])

        # Backups stored 0600; restore restores exact r2 personal text
        backups = dotomation_bridge.list_dot_backups(self.home, "main")
        self.assertGreaterEqual(len(backups), 3)
        inst_file = self.home / "dots" / "main" / "instructions.txt"
        self.assertEqual(stat.S_IMODE(inst_file.lstat().st_mode), 0o600)

        restored = dotomation_bridge.restore_dot_instructions(self.home, "main", backups[0]["backup_id"], sync_aside=False)
        self.assertIn("변경 전 diff를 꼭 확인해라.", restored["personal_text"])

        # Mnemopi recorded the updates automatically
        mems = mnemopi_store.recall(self.home, "main", "custom instructions")
        self.assertTrue(mems["memories"])

    def test_mocked_live_aside_sync_with_dot_account_match(self):
        dots_cfg = self.home / "dots" / "dots.json"
        dots_cfg.parent.mkdir(mode=0o700, exist_ok=True)
        dots_cfg.write_text(json.dumps({
            "dots": [{
                "id": "rev",
                "url": "https://chatgpt.com/dots/11111111-2222-3333-4444-555555555555",
                "aside_profile": "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
            }]
        }))
        fake_remote = {"text": "기존 개인 지침\n\n" + dotomation_bridge.canonical_rule_block()["text"] + "\n"}

        def fake_aside_run(aside, args, script=None, timeout=90):
            if args[:2] == ["host", "profiles"]:
                return 0, json.dumps({"profiles": [{"profileId": "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee", "connected": True}]}), ""
            if script and script.startswith("const REQ = "):
                req_line = script.splitlines()[0]
                req = json.loads(req_line[len("const REQ = "):-1])
                if req.get("op") == "read":
                    return 0, "DOT_RULES_RESULT " + json.dumps({"op": "read", "dot": "match", "text": fake_remote["text"]}), ""
                if req.get("op") == "write":
                    fake_remote["text"] = req["text"]
                    return 0, "DOT_RULES_RESULT " + json.dumps({"op": "write", "status": "saved", "readback": req["text"]}), ""
            return 1, "", "unknown"

        with patch.object(dotomation_bridge, "_aside_bin", return_value="/usr/local/bin/aside"), \
                patch.object(dotomation_bridge, "_aside_run", side_effect=fake_aside_run):
            res = dotomation_bridge.update_dot_instructions(
                self.home, "rev", "set", "새 라이브 지침", sync_aside=True, dots_config=dots_cfg
            )
        self.assertEqual(res["sync_state"], "synced")
        self.assertFalse(res["pending_sync"])
        self.assertIn("새 라이브 지침", fake_remote["text"])
        self.assertIn(dotomation_bridge.DOT_RULES_BEGIN, fake_remote["text"])


class DotomationHttpAndCliTests(Loopback):
    class _R:
        settings = {n: {"enabled": False} for n in ("duet", "muse", "dots", "gemini")}
        def precheck(self, name, ws): return "fp"
        def submit(self, job): return {"state": "completed", "output": "ok"}

    def setUp(self):
        self.start_hub(self._R(), set(), ())

    def test_http_and_cli_dot_endpoints(self):
        updated = self.http("/v1/dots/instructions", {
            "alias": "main",
            "mode": "set",
            "text": "HTTP로 설정한 지침",
            "sync_aside": False,
        })
        self.assertEqual(updated["personal_text"], "HTTP로 설정한 지침")
        fetched = self.http("/v1/dots?alias=main")
        self.assertEqual(fetched["personal_text"], "HTTP로 설정한 지침")

        cli_app = json.loads(self.cli("dot", "append", "main", "CLI 추가 규칙", "--no-sync"))
        self.assertIn("HTTP로 설정한 지침", cli_app["personal_text"])
        self.assertIn("CLI 추가 규칙", cli_app["personal_text"])
        hist = json.loads(self.cli("dot", "history", "main"))
        self.assertGreaterEqual(len(hist["backups"]), 1)
        rst = json.loads(self.cli("dot", "restore", "main", "--no-sync"))
        self.assertEqual(rst["personal_text"], "HTTP로 설정한 지침")
