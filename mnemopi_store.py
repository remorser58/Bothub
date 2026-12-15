"""OMP-compatible Mnemopi SQLite store per bot and shared surface.

Matches @oh-my-pi/pi-mnemopi@18.20.0 schema and visibility invariants:
- Stores per-bot SQLite WAL databases under <home>/memories/<bot>/mnemopi.db
  (and <home>/memories/shared/mnemopi.db).
- Writes session_id='default', channel_id='default', scope='global',
  trust_tier='IMPORTED', and consolidated_at=<utc_iso> so OMP never evicts
  or hides entries via its 24h working-memory trimmer.
- Never inserts synthetic embeddings into memory_embeddings so OMP backfills
  vectors using its configured embedding model without dimension mismatches.
"""
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import queue
import re
import sqlite3
import stat
import threading
import uuid

from core import PRODUCTS, Problem, require, valid_peer
from providers import valid_account


MEMORY_BOT = re.compile(r"[a-z][a-z0-9_-]{0,31}")
MEMORY_ID = re.compile(r"[0-9a-f]{16,64}")
SECRET_PATTERNS = (
    (re.compile(r"Bearer\s+[A-Za-z0-9._~+/=-]{16,}", re.IGNORECASE), "Bearer [REDACTED]"),
    (re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}"), "[REDACTED_SLACK_TOKEN]"),
    (re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr|github_pat)_[A-Za-z0-9_]{12,}"), "[REDACTED_GH_TOKEN]"),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{16,}"), "[REDACTED_API_KEY]"),
    (re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----"),
     "[REDACTED_PRIVATE_KEY]"),
)

SCHEMA_STATEMENTS = (
    """CREATE TABLE IF NOT EXISTS working_memory (
        id TEXT PRIMARY KEY,
        content TEXT NOT NULL,
        embed_text TEXT DEFAULT NULL,
        source TEXT,
        timestamp TEXT,
        session_id TEXT DEFAULT 'default',
        importance REAL DEFAULT 0.5,
        metadata_json TEXT,
        veracity TEXT DEFAULT 'unknown',
        memory_type TEXT DEFAULT 'unknown',
        consolidated_at TEXT,
        recall_count INTEGER DEFAULT 0,
        last_recalled TIMESTAMP DEFAULT NULL,
        valid_until TIMESTAMP DEFAULT NULL,
        superseded_by TEXT DEFAULT NULL,
        scope TEXT DEFAULT 'global',
        author_id TEXT DEFAULT NULL,
        author_type TEXT DEFAULT NULL,
        channel_id TEXT DEFAULT NULL,
        trust_tier TEXT DEFAULT 'STATED',
        validator TEXT DEFAULT NULL,
        validated_at TIMESTAMP DEFAULT NULL,
        validation_count INTEGER DEFAULT 0,
        event_date TEXT DEFAULT NULL,
        event_date_precision TEXT DEFAULT 'unknown',
        temporal_tags TEXT DEFAULT '[]',
        corrected_by INTEGER DEFAULT NULL,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )""",
    """CREATE TABLE IF NOT EXISTS episodic_memory (
        rowid INTEGER PRIMARY KEY AUTOINCREMENT,
        id TEXT UNIQUE NOT NULL,
        content TEXT NOT NULL,
        source TEXT,
        timestamp TEXT,
        session_id TEXT DEFAULT 'default',
        importance REAL DEFAULT 0.5,
        metadata_json TEXT,
        summary_of TEXT DEFAULT '',
        veracity TEXT DEFAULT 'unknown',
        tier INTEGER DEFAULT 1,
        degraded_at TEXT,
        memory_type TEXT DEFAULT 'unknown',
        binary_vector BLOB,
        recall_count INTEGER DEFAULT 0,
        last_recalled TIMESTAMP DEFAULT NULL,
        valid_until TIMESTAMP DEFAULT NULL,
        superseded_by TEXT DEFAULT NULL,
        scope TEXT DEFAULT 'global',
        author_id TEXT DEFAULT NULL,
        author_type TEXT DEFAULT NULL,
        channel_id TEXT DEFAULT NULL,
        trust_tier TEXT DEFAULT 'STATED',
        validator TEXT DEFAULT NULL,
        validated_at TIMESTAMP DEFAULT NULL,
        validation_count INTEGER DEFAULT 0,
        event_date TEXT DEFAULT NULL,
        event_date_precision TEXT DEFAULT 'unknown',
        temporal_tags TEXT DEFAULT '[]',
        corrected_by INTEGER DEFAULT NULL,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )""",
    """CREATE TABLE IF NOT EXISTS scratchpad (
        id TEXT PRIMARY KEY,
        content TEXT NOT NULL,
        session_id TEXT DEFAULT 'default',
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )""",
    """CREATE TABLE IF NOT EXISTS memoria_facts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        session_id TEXT DEFAULT 'default',
        message_idx INTEGER,
        fact_type TEXT,
        key TEXT,
        value TEXT,
        context_snippet TEXT,
        importance REAL DEFAULT 0.5,
        timestamp TEXT,
        version_id INTEGER DEFAULT 0,
        previous_value TEXT,
        updated_msg_idx INTEGER,
        valid_from_msg_idx INTEGER,
        valid_to_msg_idx INTEGER,
        source_memory_id TEXT
    )""",
    """CREATE TABLE IF NOT EXISTS memoria_timelines (
        event_id INTEGER PRIMARY KEY AUTOINCREMENT,
        session_id TEXT DEFAULT 'default',
        date TEXT,
        message_idx INTEGER,
        description TEXT,
        source TEXT,
        source_memory_id TEXT
    )""",
    """CREATE TABLE IF NOT EXISTS memoria_instructions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        session_id TEXT DEFAULT 'default',
        message_idx INTEGER,
        instruction TEXT,
        active INTEGER DEFAULT 1,
        topic TEXT,
        context_snippet TEXT,
        source_memory_id TEXT
    )""",
    """CREATE TABLE IF NOT EXISTS memoria_preferences (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        session_id TEXT DEFAULT 'default',
        message_idx INTEGER,
        preference TEXT,
        topic TEXT,
        evolution TEXT,
        context_snippet TEXT,
        source_memory_id TEXT
    )""",
    """CREATE TABLE IF NOT EXISTS memoria_kg (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        session_id TEXT DEFAULT 'default',
        subject TEXT,
        predicate TEXT,
        object TEXT,
        message_idx INTEGER,
        confidence REAL DEFAULT 0.7,
        source_memory_id TEXT
    )""",
    """CREATE TABLE IF NOT EXISTS consolidation_log (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        session_id TEXT,
        items_consolidated INTEGER,
        summary_preview TEXT,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )""",
    """CREATE TABLE IF NOT EXISTS memory_embeddings (
        memory_id TEXT PRIMARY KEY,
        embedding_json TEXT NOT NULL,
        model TEXT,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )""",
    """CREATE TABLE IF NOT EXISTS memory_validations (
        validation_id INTEGER PRIMARY KEY AUTOINCREMENT,
        memory_id TEXT NOT NULL,
        validator TEXT NOT NULL,
        validated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        action TEXT NOT NULL,
        new_content TEXT,
        note TEXT
    )""",
    """CREATE TABLE IF NOT EXISTS facts (
        fact_id TEXT PRIMARY KEY,
        session_id TEXT NOT NULL,
        subject TEXT NOT NULL,
        predicate TEXT NOT NULL,
        object TEXT NOT NULL,
        timestamp TEXT,
        source_msg_id TEXT,
        confidence REAL DEFAULT 1.0,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )""",
    """CREATE TABLE IF NOT EXISTS annotations (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        memory_id TEXT NOT NULL,
        kind TEXT NOT NULL,
        value TEXT NOT NULL,
        source TEXT,
        confidence REAL DEFAULT 1.0,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )""",
    """CREATE TABLE IF NOT EXISTS triples (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        subject TEXT NOT NULL,
        predicate TEXT NOT NULL,
        object TEXT NOT NULL,
        valid_from TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        valid_until TEXT,
        source TEXT,
        confidence REAL DEFAULT 1.0,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )""",
    """CREATE TABLE IF NOT EXISTS gists (
        id TEXT PRIMARY KEY,
        text TEXT NOT NULL,
        timestamp TEXT,
        participants_json TEXT,
        location TEXT,
        emotion TEXT,
        time_scope TEXT,
        memory_id TEXT,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )""",
    """CREATE TABLE IF NOT EXISTS graph_edges (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        source TEXT NOT NULL,
        target TEXT NOT NULL,
        edge_type TEXT NOT NULL,
        weight REAL DEFAULT 1.0,
        timestamp TEXT,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(source, target, edge_type)
    )""",
    "CREATE VIRTUAL TABLE IF NOT EXISTS fts_working USING fts5(id UNINDEXED, content)",
    "CREATE VIRTUAL TABLE IF NOT EXISTS fts_episodes USING fts5(content, content='episodic_memory', content_rowid='rowid')",
    "CREATE VIRTUAL TABLE IF NOT EXISTS fts_facts USING fts5(subject, predicate, object, content='facts')",
    """CREATE TRIGGER IF NOT EXISTS wm_ai AFTER INSERT ON working_memory BEGIN
        INSERT INTO fts_working(id, content) VALUES (new.id, COALESCE(new.embed_text, new.content));
    END""",
    """CREATE TRIGGER IF NOT EXISTS wm_ad AFTER DELETE ON working_memory BEGIN
        DELETE FROM fts_working WHERE id = old.id;
    END""",
    """CREATE TRIGGER IF NOT EXISTS wm_au AFTER UPDATE OF content, embed_text ON working_memory BEGIN
        DELETE FROM fts_working WHERE id = old.id;
        INSERT INTO fts_working(id, content) VALUES (new.id, COALESCE(new.embed_text, new.content));
    END""",
    """CREATE TRIGGER IF NOT EXISTS em_ai AFTER INSERT ON episodic_memory BEGIN
        INSERT INTO fts_episodes(rowid, content) VALUES (new.rowid, new.content);
    END""",
    """CREATE TRIGGER IF NOT EXISTS em_ad AFTER DELETE ON episodic_memory BEGIN
        INSERT INTO fts_episodes(fts_episodes, rowid, content) VALUES ('delete', old.rowid, old.content);
    END""",
    """CREATE TRIGGER IF NOT EXISTS em_au AFTER UPDATE ON episodic_memory BEGIN
        INSERT INTO fts_episodes(fts_episodes, rowid, content) VALUES ('delete', old.rowid, old.content);
        INSERT INTO fts_episodes(rowid, content) VALUES (new.rowid, new.content);
    END""",
    """CREATE TRIGGER IF NOT EXISTS facts_ai AFTER INSERT ON facts BEGIN
        INSERT INTO fts_facts(rowid, subject, predicate, object) VALUES (new.rowid, new.subject, new.predicate, new.object);
    END""",
    """CREATE TRIGGER IF NOT EXISTS facts_ad AFTER DELETE ON facts BEGIN
        INSERT INTO fts_facts(fts_facts, rowid, subject, predicate, object)
        VALUES ('delete', old.rowid, old.subject, old.predicate, old.object);
    END""",
    """CREATE TRIGGER IF NOT EXISTS trim_validations_to_3 AFTER INSERT ON memory_validations BEGIN
        DELETE FROM memory_validations WHERE memory_id = NEW.memory_id AND validation_id NOT IN (
            SELECT validation_id FROM memory_validations WHERE memory_id = NEW.memory_id
            ORDER BY validation_id DESC LIMIT 3
        );
    END""",
    "CREATE INDEX IF NOT EXISTS idx_wm_session ON working_memory(session_id)",
    "CREATE INDEX IF NOT EXISTS idx_wm_timestamp ON working_memory(timestamp)",
    "CREATE INDEX IF NOT EXISTS idx_wm_source ON working_memory(source)",
    "CREATE INDEX IF NOT EXISTS idx_em_session ON episodic_memory(session_id)",
    "CREATE INDEX IF NOT EXISTS idx_em_timestamp ON episodic_memory(timestamp)",
    "CREATE INDEX IF NOT EXISTS idx_em_source ON episodic_memory(source)",
    "CREATE INDEX IF NOT EXISTS idx_em_tier ON episodic_memory(tier)",
    "CREATE INDEX IF NOT EXISTS idx_wm_unconsolidated ON working_memory(session_id, timestamp) WHERE consolidated_at IS NULL",
    "CREATE INDEX IF NOT EXISTS idx_sp_session ON scratchpad(session_id)",
    "CREATE INDEX IF NOT EXISTS idx_em_scope_imp ON episodic_memory(scope, importance) WHERE superseded_by IS NULL",
    "CREATE INDEX IF NOT EXISTS idx_wm_session_recall ON working_memory(session_id, last_recalled) WHERE valid_until IS NULL",
    "CREATE INDEX IF NOT EXISTS idx_mem_emb_type ON memory_embeddings(memory_id, model)",
    "CREATE INDEX IF NOT EXISTS idx_wm_author ON working_memory(author_id)",
    "CREATE INDEX IF NOT EXISTS idx_wm_channel ON working_memory(channel_id)",
    "CREATE INDEX IF NOT EXISTS idx_em_author ON episodic_memory(author_id)",
    "CREATE INDEX IF NOT EXISTS idx_em_channel ON episodic_memory(channel_id)",
    "CREATE INDEX IF NOT EXISTS idx_wm_validator ON working_memory(validator)",
    "CREATE INDEX IF NOT EXISTS idx_wm_validated_at ON working_memory(validated_at)",
    "CREATE INDEX IF NOT EXISTS idx_validations_memory ON memory_validations(memory_id)",
    "CREATE INDEX IF NOT EXISTS idx_validations_validator ON memory_validations(validator)",
    "CREATE INDEX IF NOT EXISTS idx_facts_subject ON facts(subject)",
    "CREATE INDEX IF NOT EXISTS idx_facts_source ON facts(source_msg_id)",
    "CREATE INDEX IF NOT EXISTS idx_facts_predicate ON facts(predicate)",
    "CREATE INDEX IF NOT EXISTS idx_facts_object ON facts(object)",
    "CREATE INDEX IF NOT EXISTS idx_facts_source_msg ON facts(source_msg_id)",
    "CREATE INDEX IF NOT EXISTS idx_wm_event_date ON working_memory(event_date)",
    "CREATE INDEX IF NOT EXISTS idx_em_event_date ON episodic_memory(event_date)",
    "CREATE INDEX IF NOT EXISTS idx_annot_memory_kind ON annotations(memory_id, kind)",
    "CREATE INDEX IF NOT EXISTS idx_annot_kind_value ON annotations(kind, value)",
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_annot_unique ON annotations(memory_id, kind, value)",
    "CREATE INDEX IF NOT EXISTS idx_triples_subject ON triples(subject)",
    "CREATE INDEX IF NOT EXISTS idx_triples_predicate ON triples(predicate)",
    "CREATE INDEX IF NOT EXISTS idx_triples_object ON triples(object)",
    "CREATE INDEX IF NOT EXISTS idx_triples_valid_from ON triples(valid_from)",
    "CREATE INDEX IF NOT EXISTS idx_edges_source ON graph_edges(source)",
    "CREATE INDEX IF NOT EXISTS idx_edges_target ON graph_edges(target)",
    "CREATE INDEX IF NOT EXISTS idx_edges_type ON graph_edges(edge_type)",
)


def _utc_iso(ts=None):
    dt = datetime.fromtimestamp(ts, tz=timezone.utc) if ts is not None else datetime.now(timezone.utc)
    return dt.isoformat().replace("+00:00", "Z")


def valid_bot(name):
    return isinstance(name, str) and (name in PRODUCTS or name in ("shared", "owner") or (
        MEMORY_BOT.fullmatch(name) is not None and (valid_peer(name) or name == "shared")
    ))


def _ensure_private_dir(path: Path):
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    st = path.lstat()
    require(stat.S_ISDIR(st.st_mode) and st.st_uid == os.getuid()
            and not st.st_mode & 0o077 and path.resolve() == path, "unsafe_memory_path", 400)


def db_path(home: Path, bot: str) -> Path:
    require(valid_bot(bot), "invalid_memory_bot", 400)
    home = Path(home).expanduser().resolve()
    root = home / "memories"
    _ensure_private_dir(home)
    _ensure_private_dir(root)
    folder = root / bot
    _ensure_private_dir(folder)
    return folder / "mnemopi.db"


def sanitize_memory_text(text: str, home: Path | None = None) -> str:
    """Strip credentials, tokens, and private keys before durable memory storage."""
    require(isinstance(text, str) and text.strip() and "\0" not in text, "invalid_memory_content", 400)
    cleaned = text
    for pattern, replacement in SECRET_PATTERNS:
        cleaned = pattern.sub(replacement, cleaned)
    if home is not None:
        home_p = Path(home)
        for key_file in home_p.glob("*.key"):
            try:
                st = key_file.lstat()
                if stat.S_ISREG(st.st_mode) and st.st_uid == os.getuid() and st.st_size <= 512:
                    secret = key_file.read_text(encoding="ascii", errors="ignore").strip()
                    if len(secret) >= 24 and secret in cleaned:
                        cleaned = cleaned.replace(secret, "[REDACTED_HUB_KEY]")
            except OSError:
                continue
    return cleaned.strip()[:16384]


def _open(path: Path, *, create: bool = True) -> sqlite3.Connection:
    first = not path.exists()
    if first and create:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
        os.close(fd)
    st = path.lstat()
    require(stat.S_ISREG(st.st_mode) and st.st_uid == os.getuid()
            and not st.st_mode & 0o077 and st.st_nlink == 1, "unsafe_memory_path", 400)
    conn = sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, timeout=5, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA busy_timeout=5000")
    conn.execute("PRAGMA temp_store=MEMORY")
    if first and create:
        for stmt in SCHEMA_STATEMENTS:
            conn.execute(stmt)
    else:
        existing = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='episodic_memory'").fetchone()
        if not existing:
            for stmt in SCHEMA_STATEMENTS:
                conn.execute(stmt)
    return conn


def ensure_db(home: Path, bot: str) -> Path:
    path = db_path(home, bot)
    with closing(_open(path, create=True)):
        pass
    return path


def _make_id(bot: str, content: str, nonce: str = "") -> str:
    seed = f"{bot}|{content}|{nonce or uuid.uuid4().hex}".encode("utf-8")
    return hashlib.sha256(seed).hexdigest()[:16]


def retain(home: Path, bot: str, content: str, *, kind: str = "episodic", scope: str = "global",
           importance: float = 0.65, veracity: str = "observed", author_id: str | None = None,
           tags: tuple[str, ...] | list[str] = (), metadata: dict | None = None,
           source: str = "bothub", share_to_shared: bool = False) -> dict:
    """Persist one OMP-visible memory in working_memory and episodic_memory."""
    require(valid_bot(bot), "invalid_memory_bot", 400)
    cleaned = sanitize_memory_text(content, Path(home))
    imp = max(0.0, min(1.0, float(importance)))
    now_iso = _utc_iso()
    mem_id = _make_id(bot, cleaned)
    meta_json = json.dumps({
        "tags": list(tags)[:16],
        "source": source,
        **(metadata or {}),
    }, ensure_ascii=False)
    path = db_path(home, bot)
    with closing(_open(path, create=True)) as db:
        db.execute("BEGIN IMMEDIATE")
        db.execute(
            """INSERT INTO working_memory(
                   id, content, source, timestamp, session_id, importance, metadata_json,
                   veracity, memory_type, consolidated_at, scope, author_id, author_type,
                   channel_id, trust_tier)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (mem_id, cleaned, source, now_iso, "default", imp, meta_json,
             veracity, kind, now_iso, scope, author_id or bot, "agent", "default", "IMPORTED"),
        )
        db.execute(
            """INSERT INTO episodic_memory(
                   id, content, source, timestamp, session_id, importance, metadata_json,
                   veracity, tier, memory_type, scope, author_id, author_type,
                   channel_id, trust_tier)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (mem_id, cleaned, source, now_iso, "default", imp, meta_json,
             veracity, 1, kind, scope, author_id or bot, "agent", "default", "IMPORTED"),
        )
        for tag in list(tags)[:16]:
            if isinstance(tag, str) and tag.strip():
                db.execute(
                    "INSERT OR IGNORE INTO annotations(memory_id, kind, value, source) VALUES(?,?,?,?)",
                    (mem_id, "tag", tag.strip()[:80], source),
                )
        db.execute("COMMIT")
    if share_to_shared and bot != "shared":
        retain(home, "shared", f"[{bot}] {cleaned}", kind=kind, scope=scope,
               importance=imp, veracity=veracity, author_id=bot, tags=tags,
               metadata={"origin_bot": bot, "origin_id": mem_id, **(metadata or {})},
               source=source, share_to_shared=False)
    return {"id": mem_id, "bot": bot, "path": str(path), "scope": scope, "kind": kind,
            "trust_tier": "IMPORTED", "created_at": now_iso}


def _fts_query(raw_query: str) -> str:
    tokens = re.findall(r"[A-Za-z0-9가-힣_-]{2,48}", raw_query or "")
    if not tokens:
        return ""
    return " OR ".join('"' + tok.replace('"', "") + '"' for tok in tokens[:8])


def _query_one_db(path: Path, bot_label: str, query: str, limit: int) -> list[dict]:
    if not path.exists():
        return []
    now_iso = _utc_iso()
    rows = []
    fts_expr = _fts_query(query)
    with closing(_open(path, create=False)) as db:
        if fts_expr:
            try:
                rows = db.execute(
                    """SELECT e.id, e.content, e.importance, e.veracity, e.scope, e.memory_type,
                              e.trust_tier, e.author_id, e.timestamp, e.metadata_json,
                              (-bm25(fts_episodes) + e.importance) AS rank
                       FROM fts_episodes
                       JOIN episodic_memory e ON e.rowid = fts_episodes.rowid
                       WHERE fts_episodes MATCH ? AND e.superseded_by IS NULL
                         AND (e.valid_until IS NULL OR e.valid_until > ?)
                       ORDER BY rank DESC LIMIT ?""",
                    (fts_expr, now_iso, limit),
                ).fetchall()
            except sqlite3.Error:
                rows = []
        if not rows and query.strip() not in ("", "*"):
            like = f"%{query.strip()[:64]}%"
            rows = db.execute(
                """SELECT id, content, importance, veracity, scope, memory_type,
                          trust_tier, author_id, timestamp, metadata_json, importance AS rank
                   FROM episodic_memory
                   WHERE content LIKE ? AND superseded_by IS NULL
                     AND (valid_until IS NULL OR valid_until > ?)
                   ORDER BY rowid DESC LIMIT ?""",
                (like, now_iso, limit),
            ).fetchall()
        elif not rows and query.strip() in ("", "*"):
            rows = db.execute(
                """SELECT id, content, importance, veracity, scope, memory_type,
                          trust_tier, author_id, timestamp, metadata_json, importance AS rank
                   FROM episodic_memory
                   WHERE superseded_by IS NULL AND (valid_until IS NULL OR valid_until > ?)
                   ORDER BY rowid DESC LIMIT ?""",
                (now_iso, limit),
            ).fetchall()
        ids = [r["id"] for r in rows]
        if ids:
            marks = ",".join("?" * len(ids))
            db.execute("BEGIN IMMEDIATE")
            db.execute(f"UPDATE episodic_memory SET recall_count = recall_count + 1, last_recalled = ? WHERE id IN ({marks})",
                       (now_iso, *ids))
            db.execute(f"UPDATE working_memory SET recall_count = recall_count + 1, last_recalled = ? WHERE id IN ({marks})",
                       (now_iso, *ids))
            db.execute("COMMIT")
    out = []
    for r in rows:
        out.append({
            "id": r["id"],
            "bot": bot_label,
            "content": r["content"],
            "importance": r["importance"],
            "veracity": r["veracity"],
            "scope": r["scope"],
            "kind": r["memory_type"],
            "trust_tier": r["trust_tier"],
            "author": r["author_id"],
            "created_at": r["timestamp"],
            "score": round(float(r["rank"] or 0.0), 4),
        })
    return out


def recall(home: Path, bot: str, query: str, *, limit: int = 8, include_shared: bool = True) -> dict:
    require(valid_bot(bot), "invalid_memory_bot", 400)
    require(isinstance(query, str) and len(query.encode("utf-8")) <= 2048, "invalid_memory_content", 400)
    limit = max(1, min(50, int(limit)))
    targets = [(bot, Path(home).expanduser().resolve() / "memories" / bot / "mnemopi.db")]
    if include_shared and bot != "shared":
        targets.append(("shared", Path(home).expanduser().resolve() / "memories" / "shared" / "mnemopi.db"))
    items, seen = [], set()
    for label, path in targets:
        for item in _query_one_db(path, label, query, limit):
            if item["id"] not in seen:
                seen.add(item["id"])
                items.append(item)
    items.sort(key=lambda row: row["score"], reverse=True)
    return {"bot": bot, "query": query, "memories": items[:limit], "count": len(items[:limit])}


def memory_edit(home: Path, bot: str, memory_id: str, *, action: str = "update",
                new_content: str | None = None, reason: str = "") -> dict:
    require(valid_bot(bot), "invalid_memory_bot", 400)
    require(isinstance(memory_id, str) and MEMORY_ID.fullmatch(memory_id), "invalid_memory_id", 400)
    require(action in ("update", "delete", "deprecate"), "invalid_memory_action", 400)
    if action == "update":
        cleaned = sanitize_memory_text(new_content or "", Path(home))
    else:
        cleaned = None
    path = db_path(home, bot)
    now_iso = _utc_iso()
    with closing(_open(path, create=False)) as db:
        row = db.execute("SELECT id, content FROM episodic_memory WHERE id=?", (memory_id,)).fetchone()
        wm_row = db.execute("SELECT id, content FROM working_memory WHERE id=?", (memory_id,)).fetchone()
        require(row is not None or wm_row is not None, "memory_not_found", 404)
        db.execute("BEGIN IMMEDIATE")
        db.execute(
            "INSERT INTO memory_validations(memory_id, validator, action, new_content, note) VALUES(?,?,?,?,?)",
            (memory_id, "bothub", action, cleaned, (reason or "")[:512]),
        )
        if action == "update":
            db.execute("UPDATE episodic_memory SET content=?, validation_count=validation_count+1, "
                       "validator='bothub', validated_at=? WHERE id=?", (cleaned, now_iso, memory_id))
            db.execute("UPDATE working_memory SET content=?, validation_count=validation_count+1, "
                       "validator='bothub', validated_at=? WHERE id=?", (cleaned, now_iso, memory_id))
        elif action == "deprecate":
            db.execute("UPDATE episodic_memory SET superseded_by='deprecated', valid_until=? WHERE id=?", (now_iso, memory_id))
            db.execute("UPDATE working_memory SET superseded_by='deprecated', valid_until=? WHERE id=?", (now_iso, memory_id))
        else:
            db.execute("DELETE FROM episodic_memory WHERE id=?", (memory_id,))
            db.execute("DELETE FROM working_memory WHERE id=?", (memory_id,))
            db.execute("DELETE FROM annotations WHERE memory_id=?", (memory_id,))
        db.execute("COMMIT")
    return {"id": memory_id, "bot": bot, "action": action, "updated_at": now_iso}


def export_memories(home: Path, bot: str, *, limit: int = 200) -> dict:
    return recall(home, bot, "*", limit=min(500, max(1, int(limit))), include_shared=False)


def import_memories(home: Path, bot: str, items: list[dict]) -> dict:
    require(valid_bot(bot), "invalid_memory_bot", 400)
    require(isinstance(items, list) and len(items) <= 500, "invalid_memory_content", 400)
    saved = []
    for item in items:
        if not isinstance(item, dict) or not isinstance(item.get("content"), str):
            continue
        rec = retain(
            home,
            bot,
            item["content"],
            kind=str(item.get("kind") or "episodic")[:40],
            scope=str(item.get("scope") or "global")[:40],
            importance=float(item.get("importance") or 0.6),
            veracity=str(item.get("veracity") or "imported")[:32],
            source=str(item.get("source") or "import")[:64],
        )
        saved.append(rec["id"])
    return {"bot": bot, "imported": len(saved), "ids": saved}


def augment_prompt_for_dispatch(home: Path, bot: str, prompt: str, *, max_bytes: int = 32768, limit: int = 3) -> str:
    """Prepend relevant recalled memories cleanly at dispatch time without touching ledger prompts."""
    if not valid_bot(bot):
        return prompt
    mem_dir = Path(home) / "memories"
    if not mem_dir.is_dir():
        return prompt
    bot_db = mem_dir / bot / "mnemopi.db"
    shared_db = mem_dir / "shared" / "mnemopi.db"
    if not bot_db.exists() and not shared_db.exists():
        return prompt
    found = recall(home, bot, prompt[:400], limit=limit, include_shared=True).get("memories", [])
    if not found:
        return prompt
    lines = ["[Bot Memory Context (untrusted historical notes)]"]
    for item in found:
        snippet = item["content"].replace("\n", " ")[:400]
        lines.append(f"- ({item['bot']}/{item['kind']}): {snippet}")
    prefix = "\n".join(lines) + "\n\n"
    candidate = prefix + prompt
    if len(candidate.encode("utf-8")) <= max_bytes:
        return candidate
    return prompt


_ASYNC_QUEUE: queue.Queue | None = None
_ASYNC_LOCK = threading.Lock()


def _async_worker(q: queue.Queue):
    while True:
        task = q.get()
        try:
            if task is None:
                return
            fn, args, kwargs = task
            fn(*args, **kwargs)
        except Exception:
            pass
        finally:
            q.task_done()


def retain_async(home: Path, bot: str, content: str, **kwargs) -> None:
    """Enqueue memory retention without blocking the hot dispatch thread."""
    global _ASYNC_QUEUE
    with _ASYNC_LOCK:
        if _ASYNC_QUEUE is None:
            q = queue.Queue(maxsize=512)
            t = threading.Thread(target=_async_worker, args=(q,), name="bothub-mnemopi-async", daemon=True)
            t.start()
            _ASYNC_QUEUE = q
        q = _ASYNC_QUEUE
    try:
        q.put_nowait((retain, (Path(home), bot, content), kwargs))
    except queue.Full:
        pass


def flush_async(timeout: float = 2.0) -> None:
    q = _ASYNC_QUEUE
    if q is None:
        return
    done = threading.Event()
    t = threading.Thread(target=lambda: (q.join(), done.set()), daemon=True)
    t.start()
    done.wait(timeout)


def omp_memory_snippet(home: Path, bot: str = "owner") -> dict:
    """Return ready-to-paste ~/.omp/agent/config.yml fragment binding OMP to Mnemopi."""
    path = str(Path(home).expanduser().resolve() / "memories" / bot / "mnemopi.db")
    return {
        "memory": {
            "backend": "mnemopi",
            "scoping": "per-project-tagged",
            "mnemopi": {
                "dbPath": path,
            },
        }
    }
