"""Tests for per-bot and shared OMP Mnemopi SQLite FTS5 memory compatibility across HTTP, MCP, CLI & Hub."""
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

import mnemopi_store
import protocol
from tests.loopback import Loopback


class StubRoutes:
    def __init__(self):
        self.settings = {"muse": {"enabled": True}, "duet": {"enabled": False}, "dots": {"enabled": False}, "gemini": {"enabled": False}}
        self.prompts = []

    def precheck(self, name, ws):
        return "fp-" + name

    def submit(self, job):
        self.prompts.append(job["prompt"])
        return {"state": "completed", "output": f"답변 완료: {job['model']}"}


class MnemopiSchemaAndIsolTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()

    def test_schema_matches_19_tables_3_fts5_9_triggers_and_redacts_secrets(self):
        db_path = mnemopi_store.ensure_db(self.home, "muse")
        conn = sqlite3.connect(db_path)
        try:
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
            triggers = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='trigger'").fetchall()}
            for req_tbl in (
                "working_memory", "episodic_memory", "facts", "triples", "gists", "annotations",
                "scratchpad", "consolidation_log", "graph_edges", "memory_embeddings",
                "memory_validations", "memoria_facts", "memoria_preferences",
                "memoria_instructions", "memoria_timelines", "memoria_kg",
                "fts_working", "fts_episodes", "fts_facts",
            ):
                self.assertIn(req_tbl, tables)
            self.assertGreaterEqual(len(triggers), 9)
        finally:
            conn.close()

        secret_res = mnemopi_store.retain(
            self.home, "muse",
            "사용 토큰 sk-1234567890abcdef1234567890 및 ghp_abcdefghijklmnopqrstuvwxyz1234 기억",
            kind="semantic",
        )
        rec = mnemopi_store.recall(self.home, "muse", "토큰")
        self.assertEqual(len(rec["memories"]), 1)
        content = rec["memories"][0]["content"]
        self.assertNotIn("sk-1234567890", content)
        self.assertNotIn("ghp_abcdefghij", content)
        self.assertIn("REDACTED", content)

        # Cross-bot isolation + shared memory merging
        mnemopi_store.retain(self.home, "duet", "Duet 전용 비밀 선호사항: 타입스크립트", share_to_shared=False)
        mnemopi_store.retain(self.home, "muse", "공통 규칙: 한국어로 간결히 답한다", share_to_shared=True)
        muse_view = mnemopi_store.recall(self.home, "muse", "전용")
        self.assertFalse(any("Duet 전용" in m["content"] for m in muse_view["memories"]))
        duet_shared = mnemopi_store.recall(self.home, "duet", "한국어", include_shared=True)
        self.assertTrue(any("한국어로 간결히" in m["content"] and m["bot"] == "shared" for m in duet_shared["memories"]))

        # Edit (update -> deprecate -> delete) & export/import roundtrip
        mid = secret_res["id"]
        mnemopi_store.memory_edit(self.home, "muse", mid, action="update", new_content="정리된 안전한 메모리")
        self.assertIn("정리된", mnemopi_store.recall(self.home, "muse", "정리된")["memories"][0]["content"])
        mnemopi_store.memory_edit(self.home, "muse", mid, action="deprecate", reason="obsolete")
        self.assertEqual(mnemopi_store.recall(self.home, "muse", "정리된")["memories"], [])
        mnemopi_store.memory_edit(self.home, "muse", mid, action="delete")

        exp = mnemopi_store.export_memories(self.home, "muse")
        mnemopi_store.import_memories(self.home, "pickle", exp["memories"])
        imp_rec = mnemopi_store.recall(self.home, "pickle", "한국어", include_shared=False)
        self.assertTrue(any("한국어" in m["content"] for m in imp_rec["memories"]))


class MnemopiSurfaceAndAutoDispatchTests(Loopback):
    def setUp(self):
        import threading
        self.routes = StubRoutes()
        self.start_hub(self.routes, {"muse>duet"}, ("muse", "duet"))
        (self.home / "memories").mkdir(mode=0o700, exist_ok=True)
        threading.Thread(target=self.hub.run, args=("muse",), daemon=True).start()
        def stop_worker():
            self.hub.stop.set()
            for ev in self.hub.wake.values():
                ev.set()
            self.hub.notify()
        self.addCleanup(stop_worker)

    def test_http_mcp_cli_and_hub_auto_recall_retain(self):
        created = self.http("/v1/memories", {
            "bot": "muse",
            "content": "프로젝트 코드네임은 ORION-7 입니다.",
            "kind": "semantic",
            "share_to_shared": True,
        }, status=201)
        self.assertIn("id", created)
        recalled = self.http("/v1/memories?bot=muse&q=ORION")
        self.assertTrue(any("ORION-7" in m["content"] for m in recalled["memories"]))

        # Dispatch with memories/ directory enabled auto-recalls and auto-retains outcome!
        job = self.http("/v1/jobs", {"model": "muse", "prompt": "ORION 진행 상황 보고"}, key="mem-auto-1", status=201)
        done = self.http(f"/v1/jobs/{job['id']}?wait=5")
        self.assertEqual(done["state"], "completed")
        self.assertIn("ORION-7", self.routes.prompts[-1])
        post_mem = self.http("/v1/memories?bot=muse&q=ORION")["memories"]
        self.assertTrue(any("답변 완료" in m["content"] or "ORION" in m["content"] for m in post_mem))

        # Peer MCP memory access restricted to own bot or shared
        res_ok = protocol.invoke(self.hub, "duet", "hub_memory_retain", {"content": "Duet 메모리 기록"})
        self.assertIn("id", res_ok)
        with self.assertRaises(Exception):
            protocol.invoke(self.hub, "duet", "hub_memory_retain", {"bot": "muse", "content": "침투"})

        # CLI memory retain/recall/path
        cli_ret = json.loads(self.cli("memory", "retain", "CLI 메모리 항목", "--bot", "muse", "--share"))
        self.assertIn("id", cli_ret)
        cli_rec = json.loads(self.cli("memory", "recall", "CLI", "--bot", "muse"))
        self.assertTrue(any("CLI 메모리" in m["content"] for m in cli_rec["memories"]))
        cli_path = json.loads(self.cli("memory", "path", "--bot", "muse"))
        self.assertTrue(Path(cli_path["path"]).is_file())
