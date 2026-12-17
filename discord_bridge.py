"""Private Discord channel bridge with Gateway mode, Cataly decisions/portal, dotomation controls & thread mirroring."""
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager, suppress
from functools import cached_property
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import threading
import time

import autonomy
from core import HINTS, NAMES, FINAL, UUID, Problem, require, digest, fingerprint, visible
import decisions
from discord_http import DiscordHTTP, DiscordError, _snowflake as ident
import discord_setup
import discord_spaces
import formatting
import sqlite_session

DISCORD_EPOCH = 1420070400000
PAGE = 100
MAX_AGE = 600
BACKFILL_SECONDS = 45
SAFE_ERRORS = {
    "duet_credit_source_unverified": "전용 크레딧만 쓴다고 확인할 수 없어 전송을 차단했습니다.",
    "duet_consent_unbound": "과금 동의 상태를 검증할 수 없어 요청을 차단했습니다.",
    "not_configured": "이 대상은 허브에서 비활성 상태입니다.",
    "route_paused": "이 대상은 일시 정지되었습니다.",
    "wrong_provider": "서버가 선택한 경로와 다릅니다.",
    "queue_full": "대기열이 가득 찼습니다.",
    "preflight_unavailable": "이 대상의 로컬 서버 연결을 확인하세요.",
    "accounts_unavailable": "연결된 계정이 준비되지 않았습니다. 로그인과 채팅 입력창을 확인하세요.",
    "accounts_paused": "사용 가능한 계정이 모두 보류 중입니다. 계정 상태를 확인하세요.",
    "connector_requires_worker": "연결된 작업자가 없습니다. 커넥터를 시작하세요.",
    "dots_not_active": "등록된 Dots 작업자가 연결되어 있지 않습니다.",
    "provider_preflight": "서비스 연결에 실패했습니다. 작업자와 로컬 서버를 확인하세요.",
    "gemini_agent_billing_disabled": "Gemini Agent 서버의 과금 실행이 비활성 상태입니다 (`GEMINATION_AGENTS_ALLOW_PAID=1` 설정 필요).",
    "gemini_agent_not_configured": "Gemini Agent 서버의 `GEMINI_API_KEY` 및 도구 설정을 확인하세요.",
    "routing_not_configured": "auto 정책이 없어 요청을 보내지 않았습니다. 허브를 멈춘 뒤 `python3 -B bothub.py routing set worker <대상...>`로 순서를 설정하세요.",
    "no_healthy_route": "auto로 보낼 수 있는 서비스가 없습니다. `python3 -B bothub.py routing list`로 worker 순서를, `@Bot status`로 연결 설정과 일시 정지 여부를 확인하세요.",
    "thread_not_found": "해당 스레드를 찾을 수 없습니다.",
}
_ROUTE_REASONS = {
    "not_configured": "비활성", "route_paused": "일시 정지", "queue_full": "대기열 가득 참",
    "preflight_unavailable": "연결 확인 실패", "provider_preflight": "연결 확인 실패",
    "duet_credit_source_unverified": "과금 정책 차단", "duet_consent_unbound": "과금 동의 확인 불가",
    "accounts_paused": "계정 보류", "accounts_unavailable": "계정 사용 불가",
    "quota_exhausted": "한도 소진", "login_required": "로그인 필요", "upstream_rejected": "접수 거절",
    "gemini_limit": "한도 소진", "modu_limit": "한도 소진", "modu_login_required": "로그인 필요",
    "gemini_cooldown": "쿨다운", "modu_cooldown": "쿨다운", "modu_busy": "사용 중",
    "dots_not_active": "작업자 미연결", "connector_requires_worker": "작업자 미연결",
    "billing_guard": "유료 전환 차단", "modu_gateway_auth": "연결 키 확인 필요",
    "gemini_gateway_auth": "연결 키 확인 필요", "gemini_browser_login": "로그인 필요",
    "gemini_agent_billing_disabled": "과금 비활성", "gemini_agent_not_configured": "설정 필요",
    "gemini_busy": "사용 중", "upstream_account_paused": "계정 보류",
}
_JOB_STOPS = {
    "uncertain": "전달 여부가 불확실해 보류했습니다. 서비스에서 처리 내역을 먼저 확인하세요.",
    "quota_exhausted": "사용 한도로 보류했습니다. 한도가 풀린 뒤 보류 상태를 확인하세요.",
    "login_required": "로그인이 필요해 보류했습니다. 서비스에 다시 로그인한 뒤 보류 상태를 확인하세요.",
    "blocked": "요청이 차단됐습니다.",
    "expired": "작업 기한이 지났습니다.",
    "cancelled": "작업이 취소됐습니다.",
    "failed": "작업을 완료하지 못했습니다.",
}
_SPECIAL_CMDS = {"dot", "닷", "닷지침", "board", "ops", "page", "vm", "ask", "approve", "approval", "decide", "decisions", "superkit", "/superkit", "memory", "기억", "메모리"}


def _is_voice_attachments(bot, atts) -> bool:
    if not getattr(bot, "allow_voice", False) or not isinstance(atts, list) or not atts:
        return False
    return all(isinstance(a, dict) and isinstance(a.get("content_type"), str)
               and a["content_type"].lower().startswith("audio/") for a in atts)


def parse(bot, msg, *, bound_channels=(), dedicated=False):
    """Allow plain owner chat only in dedicated spaces or explicitly bound threads."""
    allowed_channels = {bot.channel_id, *bound_channels}
    author = msg.get("author") if isinstance(msg, dict) else None
    mtype = msg.get("type", 0) if isinstance(msg, dict) else None
    if (not isinstance(msg, dict) or not isinstance(author, dict)
            or author.get("id") != bot.owner_id or author.get("bot")
            or msg.get("webhook_id") or msg.get("edited_timestamp") or msg.get("application_id")
            or msg.get("message_snapshots")
            or msg.get("guild_id", bot.guild_id) != bot.guild_id
            or msg.get("channel_id", bot.channel_id) not in allowed_channels
            or type(mtype) is not int or mtype not in (0, 19)):
        return None
    body = msg.get("content")
    if not isinstance(body, str) or len(body) > 4000 or "\x00" in body:
        return None
    if not body.strip().startswith(("<@" + bot.bot_id + ">", "<@!" + bot.bot_id + ">")):
        if dedicated:
            raw = body.strip()
            if (not raw or raw.startswith("<@") or msg.get("mention_everyone")
                    or msg.get("mention_roles") or any(u.get("id") != bot.bot_id for u in msg.get("mentions", []))):
                return None
            if msg.get("attachments") or msg.get("sticker_items") or len(raw) > 3500:
                return "help", "첨부 없이 3,500자 이내의 텍스트로 질문하세요."
            # Commands which change state still require an explicit mention.
            first, *rest = raw.split(maxsplit=1)
            if first.lower() in ("help", "status") and not rest:
                return first.lower(), ""
            target = NAMES.get(first.lower())
            if target and rest:
                if target not in bot.models:
                    return "help", "이 봇에 등록된 대상을 선택하세요."
                return target, rest[0]
            return bot.models[0], raw
        # Auto-route bound child-thread messages from owner even without explicit mention.
        ch_id = msg.get("channel_id")
        if ch_id and ch_id != bot.channel_id and ch_id in bound_channels:
            raw_bound = body.strip()
            if not raw_bound or len(raw_bound) > 3500:
                return None
            default_model = "auto" if "auto" in bot.models else bot.models[0]
            return default_model, raw_bound
        return None
    mentions = msg.get("mentions")
    if isinstance(mentions, list) and not any(isinstance(u, dict) and u.get("id") == bot.bot_id for u in mentions):
        return None
    match = re.fullmatch(r"<@!?" + re.escape(bot.bot_id) + r">(?:\s+(.+))?", body.strip(), re.S)
    if not match:
        return None
    raw = (match[1] or "").strip()
    if msg.get("attachments") or msg.get("sticker_items"):
        if _is_voice_attachments(bot, msg.get("attachments")) and not msg.get("sticker_items"):
            return "voice", json.dumps({"text": raw, "attachments": msg["attachments"]}, ensure_ascii=False)
        return "help", "첨부 파일을 전송하지 않았습니다. 텍스트로만 요청하세요."
    if not raw or raw.lower() == "help":
        return "help", ""
    if raw.lower() == "status":
        return "status", ""
    if raw.lower() == "threads":
        return "threads", ""
    fields = raw.split(maxsplit=1)
    cmd = fields[0].lower()
    rest = fields[1] if len(fields) == 2 else ""
    if cmd in ("project", "task", "manage"):
        return cmd, rest
    if cmd == "steer":
        srest = rest.split(maxsplit=1) if rest else []
        if len(srest) != 2 or not UUID.fullmatch(srest[0]):
            return "help", HINTS["steer_invalid_thread"]
        return "steer", srest[0] + "\n" + srest[1]
    if cmd in ("dot", "닷", "닷지침"):
        return "dot", rest
    if cmd in ("board", "ops"):
        return "board", rest
    if cmd in ("page", "vm"):
        return "page", raw
    if cmd == "ask":
        return "ask", rest
    if cmd in ("approve", "approval"):
        return "approve", rest
    if cmd in ("decide", "decisions"):
        return "decide", raw
    if cmd in ("superkit", "/superkit"):
        return "superkit", rest
    if cmd in ("memory", "기억", "메모리"):
        return "memory_cmd", rest
    if cmd in ("discuss", "토론", "협업"):
        return "discuss", rest
    if cmd in ("round", "계속"):
        return "round", rest
    if cmd == "thread" and rest:
        sub = rest.split(maxsplit=1)[0].lower()
        if sub in ("done", "working", "bind", "open"):
            return "thread_ctrl", rest
    name = NAMES.get(cmd)
    if name:
        if name not in bot.models or len(fields) != 2:
            return "help", "대상 또는 요청을 확인하세요."
        return name, fields[1]
    if len(bot.models) == 1:
        return bot.models[0], raw
    if len(bot.models) == 2 and "auto" in bot.models:
        return next(model for model in bot.models if model != "auto"), raw
    return "help", "대상을 먼저 지정하세요."


def parts(label, body):
    """Split formatted body (with CJK tables & balanced fences) cleanly within Discord UTF-16 limits."""
    chunks = formatting.split_for_discord(body, max_units=1800)
    return [f"[{label} {i}/{len(chunks)}] " + v + ("\n[계속]" if i < len(chunks) else "")
            for i, v in enumerate(chunks, 1)]


def verify_bot(bot, http):
    me = http.me()
    require(me.get("bot") is True and me.get("id") == bot.bot_id, "discord_wrong_bot")
    channel = http.channel(bot.channel_id)
    require(channel.get("id") == bot.channel_id and channel.get("guild_id") == bot.guild_id
            and type(channel.get("type")) is int and channel.get("type") in (0, 5), "discord_wrong_channel")
    return channel


class Journal:
    """Each bot has one writer. No transaction spans a Discord or Bot Hub call."""

    def __init__(self, folder, bot, create=True):
        self.path = Path(folder) / (bot.bot_id + ".sqlite3")
        value = [bot.bot_id, bot.guild_id, bot.channel_id, bot.owner_id, sorted(bot.models)]
        self.scope = hashlib.sha256(json.dumps(value).encode()).hexdigest()
        self.identity = digest([bot.bot_id, bot.guild_id, bot.owner_id])
        if create and not os.path.lexists(self.path):
            self.path.touch(mode=0o600, exist_ok=False)
        st = self.path.lstat()
        self.inode = (st.st_dev, st.st_ino)
        with self.tx() as db:
            if create:
                db.execute("PRAGMA journal_mode=WAL")
                db.execute("PRAGMA busy_timeout=5000")
                db.execute("CREATE TABLE IF NOT EXISTS cursor(scope TEXT PRIMARY KEY, last TEXT)")
                db.execute("""CREATE TABLE IF NOT EXISTS events(
                    mid TEXT PRIMARY KEY, scope TEXT, model TEXT, state TEXT,
                    prompt TEXT, fingerprint TEXT, job TEXT, output TEXT, part INTEGER DEFAULT 0,
                    sent TEXT, error TEXT, touched INTEGER)""")
                db.execute("CREATE INDEX IF NOT EXISTS pending ON events(scope,state,touched)")
                db.execute("CREATE TABLE IF NOT EXISTS thread_cursors(scope TEXT PRIMARY KEY, last_seq INTEGER NOT NULL)")
                db.execute("""CREATE TABLE IF NOT EXISTS owes(
                    mid TEXT PRIMARY KEY, scope TEXT NOT NULL, created_at INTEGER NOT NULL, settled_at INTEGER)""")
                db.execute("CREATE TABLE IF NOT EXISTS meta(scope TEXT NOT NULL, k TEXT NOT NULL, v TEXT NOT NULL, PRIMARY KEY(scope,k))")
                db.execute("CREATE TABLE IF NOT EXISTS events_meta(mid TEXT PRIMARY KEY, scope TEXT NOT NULL, rich_json TEXT, channel_id TEXT)")
                # A crash before a receipt is not evidence it is safe to resend.
                db.execute("""UPDATE events SET state='held',error='unconfirmed_'||state,
                              prompt=NULL WHERE state IN ('submitting','posting')""")

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        require(sqlite_session.private_file(self.path, self.inode), "discord_unsafe_database")
        with sqlite_session.transaction(self.path, self.inode) as db:
            yield db

    def position(self):
        with self.tx() as db:
            row = db.execute("SELECT last FROM cursor WHERE scope=?", (self.scope,)).fetchone()
            return row["last"] if row else None

    def thread_cursor(self, default=0):
        with self.tx() as db:
            row = db.execute("SELECT last_seq FROM thread_cursors WHERE scope=?", (self.scope,)).fetchone()
            return row["last_seq"] if row else default

    def set_thread_cursor(self, seq):
        with self.tx() as db:
            db.execute("INSERT OR REPLACE INTO thread_cursors VALUES(?,?)", (self.scope, seq))

    def _meta_scope(self, key):
        return self.identity if key in ("questions", "inviting") else self.scope

    def get_meta(self, key, default=None):
        with self.tx() as db:
            row = db.execute("SELECT v FROM meta WHERE scope=? AND k=?", (self._meta_scope(key), key)).fetchone()
            return row["v"] if row else default

    def set_meta(self, key, value):
        with self.tx() as db:
            if value is None:
                db.execute("DELETE FROM meta WHERE scope=? AND k=?", (self._meta_scope(key), key))
            else:
                db.execute("INSERT OR REPLACE INTO meta VALUES(?,?,?)", (self._meta_scope(key), key, str(value)))

    def record_owe(self, mid):
        with self.tx() as db:
            db.execute("INSERT OR IGNORE INTO owes(mid,scope,created_at,settled_at) VALUES(?,?,?,NULL)",
                       (mid, self.scope, int(time.time())))

    def question_threads(self) -> dict[str, dict[str, str]]:
        """Read pending invitations and decisions in one snapshot for this bot and owner."""
        with self.tx() as db:
            return {k: json.loads(v) for k, v in db.execute(
                "SELECT k,v FROM meta WHERE scope=? AND k IN ('inviting','questions')", (self.identity,))}

    def pending_owes(self):
        with self.tx() as db:
            return db.execute("SELECT count(*) FROM owes WHERE scope=? AND settled_at IS NULL", (self.scope,)).fetchone()[0]

    def set_rich(self, mid, rich_obj=None, *, channel_id=None):
        with self.tx() as db:
            raw = json.dumps(rich_obj, ensure_ascii=False) if rich_obj is not None else None
            db.execute("""INSERT INTO events_meta(mid,scope,rich_json,channel_id) VALUES(?,?,?,?)
                          ON CONFLICT(mid) DO UPDATE SET rich_json=excluded.rich_json,
                          channel_id=COALESCE(excluded.channel_id,events_meta.channel_id)""",
                       (mid, self.scope, raw, channel_id))

    def get_rich(self, mid):
        with self.tx() as db:
            row = db.execute("SELECT rich_json,channel_id FROM events_meta WHERE mid=? AND scope=?", (mid, self.scope)).fetchone()
            if not row:
                return None, None
            rich = json.loads(row["rich_json"]) if row["rich_json"] else None
            return rich, row["channel_id"]

    def ingest(self, last, batch, *, room=None):
        with self.tx() as db:
            now = time.time_ns()
            for item in batch:
                mid, model, text = item[0], item[1], item[2]
                target_ch = item[3] if len(item) > 3 else None
                cur = db.execute("""INSERT OR IGNORE INTO events(mid,scope,model,state,prompt,touched)
                                    VALUES(?,?,?,'queued',?,?)""", (mid, self.scope, model, text, now))
                if cur.rowcount == 1:
                    db.execute("INSERT OR IGNORE INTO owes(mid,scope,created_at,settled_at) VALUES(?,?,?,NULL)",
                               (mid, self.scope, int(time.time())))
                    if target_ch:
                        db.execute("INSERT OR REPLACE INTO events_meta(mid,scope,rich_json,channel_id) VALUES(?,?,NULL,?)",
                                   (mid, self.scope, target_ch))
            if room:
                db.execute("INSERT OR REPLACE INTO meta VALUES(?,?,?)", (self.scope, "cursor:"+room, last))
            else:
                db.execute("INSERT OR REPLACE INTO cursor VALUES(?,?)", (self.scope, last))

    def pull(self):
        with self.tx() as db:
            return [dict(r) for r in db.execute("""SELECT * FROM events WHERE scope=?
                AND state IN ('queued','waiting','round','reply','confirm') ORDER BY touched,rowid LIMIT 12""",
                (self.scope,))]

    def move(self, row, state, **values):
        fields = {"state": state, "touched": time.time_ns(), **values}
        assignments = ",".join(k + "=?" for k in fields)
        with self.tx() as db:
            updated = db.execute("UPDATE events SET " + assignments + " WHERE mid=? AND scope=? AND state=?",
                                 (*fields.values(), row["mid"], self.scope, row["state"])).rowcount
            require(updated == 1, "discord_stale_event")
            if state == "done":
                db.execute("UPDATE owes SET settled_at=? WHERE mid=? AND scope=? AND settled_at IS NULL",
                           (int(time.time()), row["mid"], self.scope))
        row.update(fields)

    def summary(self):
        with self.tx() as db:
            counts = dict(db.execute("SELECT state,count(*) FROM events WHERE scope=? GROUP BY state",
                                     (self.scope,)))
            held = [dict(r) for r in db.execute("""SELECT mid,model,job,error,part,sent FROM events
                       WHERE scope=? AND state='held' ORDER BY touched DESC LIMIT 25""", (self.scope,))]
            for row in held:
                if row["error"] in HINTS:
                    row["message"] = HINTS[row["error"]]
            old = db.execute("SELECT count(*) FROM events WHERE scope<>? AND state<>'done'",
                             (self.scope,)).fetchone()[0]
            pending_owes = db.execute("SELECT count(*) FROM owes WHERE scope=? AND settled_at IS NULL",
                                      (self.scope,)).fetchone()[0]
            return {"states": counts, "held": held, "previous_config_unfinished": old, "pending_owes": pending_owes}


def worker_order(home, bot):
    """Only show names already advertised by this bot. This is not a liveness probe."""
    try:
        with discord_setup._directory(home) as root:
            data = json.loads(discord_setup._read(root, "config.json", 1048576))
        policy = data.get("routing") if isinstance(data, dict) else None
        order = policy.get("worker") if isinstance(policy, dict) else None
        if isinstance(order, list) and 0 < len(order) <= 16:
            return [m if m in bot.models else "비공개 서비스" for m in order]
    except (OSError, Problem, ValueError, RecursionError):
        return []
    return []


def age(mid):
    return time.time() - (((int(mid) >> 22) + DISCORD_EPOCH) / 1000)


class Bridge:
    def __init__(self, bot, http, store, call, *, mirror_threads=False, mirror_thread=None,
                 home=None, voice_transcribe=None, follow_threads=False):
        self.bot, self.http, self.store, self.call = bot, http, store, call
        self.channel = bot.channel_id
        self.mirror_threads = mirror_threads
        self.mirror_thread = mirror_thread
        self.home = Path(home) if home is not None else Path(store.path).resolve().parents[1]
        self.voice_transcribe = voice_transcribe
        self.follow_threads = follow_threads
        self.channel_topic = ""
        self._last_typing = 0.0
        self.spaces = None
        self.single_bot = True
        self.allowed = {}
        self._started = None
        self._refresh_at = 0.0
        self._dirty = set()
        self._dirty_lock = threading.Lock()
        self._idle = False

    @cached_property
    def _decisions(self) -> decisions.DecisionStore:
        return decisions.DecisionStore(self.home)

    def _bound_map(self) -> dict[str, str]:
        raw = self.store.get_meta("bound_threads")
        if not raw:
            return {}
        try:
            doc = json.loads(raw)
            return doc if isinstance(doc, dict) else {}
        except ValueError:
            return {}

    def _set_bound_map(self, mapping: dict[str, str]) -> None:
        self.store.set_meta("bound_threads", json.dumps(mapping, ensure_ascii=False))

    def begin(self):
        channel = verify_bot(self.bot, self.http)
        self._refresh_at = 0.0
        self._started = str((int(time.time() * 1000) - DISCORD_EPOCH) << 22)
        if self.spaces:
            self.allowed = self.spaces.allowed(self.bot.bot_id)
            if self.mirror_threads and self.store.thread_cursor(default=-1) == -1:
                ev = self.call("hub_events", {"after_post": 0, "after_job": 0, "wait": 0})
                self.store.set_thread_cursor(ev.get("next_post", 0))
            for room, info in self.allowed.items():
                if info["type"] not in (15, 16) and not self.store.get_meta("cursor:"+room):
                    self.store.ingest(self._started, [], room=room)
            return
        topic = channel.get("topic")
        if isinstance(topic, str) and topic.strip():
            self.channel_topic = topic.strip()[:400]
            self.store.set_meta("channel_topic", self.channel_topic)
        if self.store.position() is None:
            latest = self.http.messages(self.channel, limit=1)
            if latest:
                last = latest[0].get("id")
                require(latest[0].get("channel_id") == self.channel, "discord_wrong_channel")
            else:
                # Missing history permissions may also return an empty page. Never backfill.
                last = str((int(time.time() * 1000) - DISCORD_EPOCH) << 22)
                if ident(channel.get("last_message_id")):
                    last = str(max(int(last), int(channel["last_message_id"])))
            self.store.ingest(last, [])
        if self.mirror_threads and self.store.thread_cursor(default=-1) == -1:
            ev = self.call("hub_events", {"after_post": 0, "after_job": 0, "wait": 0})
            self.store.set_thread_cursor(ev.get("next_post", 0))

    def _scan_spaces(self, changed: set[str], refresh: bool) -> None:
        self.allowed = self.spaces.allowed(self.bot.bot_id)
        for room, info in self.allowed.items():
            if not refresh and room not in changed:
                continue
            if info["type"] in (15, 16):
                continue
            last = self.store.get_meta("cursor:"+room, self._started)
            rows = self.http.messages(room, after=last, limit=PAGE)
            if not rows:
                continue
            dedicated = self.spaces.dedicated(self.bot.bot_id, room, info.get("parent_id"))
            batch = []
            rows.sort(key=lambda m: int(m["id"]))
            for msg in rows:
                require(msg.get("channel_id") == room, "discord_wrong_channel")
                if not dedicated and not (msg.get("content") or "").lstrip().startswith((f"<@{self.bot.bot_id}>", f"<@!{self.bot.bot_id}>")):
                    continue
                cmd = parse(self.bot, msg, bound_channels=(room,), dedicated=dedicated)
                if cmd and -60 <= age(msg["id"]) <= MAX_AGE:
                    batch.append((msg["id"], *cmd, room))
            self.store.ingest(rows[-1]["id"], batch, room=room)
            for mid, *_ in batch:
                with suppress(DiscordError):
                    self.http.add_reaction(room, mid, "\U0001f440")
            if len(rows) == PAGE:
                with self._dirty_lock:
                    self._dirty.add(room)

    def scan(self, *, gateway: bool = False) -> None:
        """Gateway events wake REST intake. Only a verified REST page advances a cursor."""
        now = time.monotonic()
        with self._dirty_lock:
            changed, self._dirty = self._dirty, set()
            refresh = now >= self._refresh_at
            if refresh:
                self._refresh_at = now + BACKFILL_SECONDS
        if not refresh and not changed and (self.spaces or gateway and not self.follow_threads):
            return
        self._idle = False
        if self.spaces:
            self._scan_spaces(changed, refresh)
            return
        last = self.store.position()
        require(ident(last), "discord_not_initialized")
        page = self.http.messages(self.channel, after=last, limit=PAGE)
        require(all(ident(m.get("id")) and m.get("channel_id") == self.channel for m in page),
                "discord_bad_page")
        if len(page) == PAGE:
            with self._dirty_lock:
                self._dirty.add(self.channel)
        bound = self._bound_map() if self.follow_threads else {}
        batch = []
        cursor = int(last)
        for m in sorted(page, key=lambda v: int(v["id"])):
            mid = m["id"]
            if int(mid) <= cursor:
                continue
            cursor = int(mid)
            command = parse(self.bot, m, bound_channels=bound.keys())
            if command and -60 <= age(mid) <= MAX_AGE:
                batch.append((mid, *command))
                if hasattr(self.http, "add_reaction"):
                    with suppress(Exception):
                        self.http.add_reaction(self.channel, mid, "👀")
        if cursor > int(last):
            self.store.ingest(str(cursor), batch)
        if bound:
            for th_id in bound:
                tcursor = self.store.get_meta(f"th_cur:{th_id}") or last
                with suppress(Exception):
                    tmsgs = self.http.messages(th_id, after=tcursor, limit=25)
                    tbatch = []
                    new_tc = int(tcursor)
                    for m in sorted(tmsgs, key=lambda v: int(v["id"])):
                        mid = m["id"]
                        if int(mid) <= new_tc:
                            continue
                        new_tc = int(mid)
                        cmd = parse(self.bot, m, bound_channels=bound.keys())
                        if cmd and -60 <= age(mid) <= MAX_AGE:
                            tbatch.append((mid, cmd[0], cmd[1], th_id))
                    if new_tc > int(tcursor):
                        self.store.set_meta(f"th_cur:{th_id}", str(new_tc))
                        if tbatch:
                            self.store.ingest(str(cursor), tbatch)

    def mirror(self):
        if not self.mirror_threads:
            return
        after = max(0, self.store.thread_cursor(default=0))
        args = {"after_post": after, "after_job": 0, "wait": 0}
        if self.mirror_thread:
            args["thread"] = self.mirror_thread
        ev = self.call("hub_events", args)
        for post in ev.get("posts", []):
            if post["author"] == "owner":
                self.store.set_thread_cursor(post["seq"])
                continue
            dest = f" -> {post['to']}" if post.get("to") else ""
            header = f"[Thread {post['thread'][:8]} #{post['seq']} {post['author']}{dest} ({post['kind']})]"
            snippet = post["text"].strip()
            if self.bot.token in snippet:
                snippet = "[protected secret omitted]"
            line = (header + " " + snippet)[:1900]
            nonce = hashlib.sha256(f"{self.store.scope}/mirror/{post['seq']}".encode()).hexdigest()[:24]
            destination = self.spaces.rooms["all"]["id"] if self.spaces else self.channel
            if self.spaces:
                self.spaces.check(self.http.channel(destination), self.spaces.shared(destination))
            self.http.post(destination, None, line, nonce)
            self.store.set_thread_cursor(post["seq"])

    def _portal_base(self) -> str | None:
        return getattr(self.bot, "portal_base_url", None) or f"http://127.0.0.1:{os.environ.get('BOTHUB_PORT', '8091')}"

    def _ops_board_payload(self) -> tuple[str, list[dict]]:
        import dotomation_bridge
        import portal

        status = self.call("hub_status", {})
        jobs = self.call("hub_jobs", {"active": True})
        pending_decs = self._decisions.list(status="pending", limit=10)
        dot_info = dotomation_bridge.subdots_status(self.home)
        owes_cnt = self.store.pending_owes()
        sup = autonomy.get_superkit(self.home, f"discord:{self.channel}")
        lines = [
            f"### Bot Hub Ops Board · Superkit: {'ON' if sup['enabled'] else 'OFF'} · Owes: {owes_cnt}",
            "",
            "| Route | State | Note |",
            "| :--- | :--- | :--- |",
        ]
        for m in self.bot.models:
            if m == "auto":
                lines.append("| auto | 확인 필요 | routing list로 정책 확인 |")
                continue
            st = status.get(m, {})
            state = "paused" if st.get("paused") else ("ready" if st.get("configured") else "off")
            lines.append(f"| {m} | {state} | configured={st.get('configured')} |")
        active_list = jobs.get("jobs", []) if isinstance(jobs, dict) else []
        lines.append(f"\n• Active Jobs: {len(active_list)} · Pending Decisions: {len(pending_decs)} · Dots: {', '.join(dot_info.get('dots_configured') or []) or 'none'}")
        rendered = formatting.render_gfm_tables("\n".join(lines))[:1850]
        page_info = portal.create_portal_page(
            self.home,
            "ops_board",
            "Bot Hub Live Ops Board",
            {"markdown": "\n".join(lines), "sections": [{"heading": "Routes", "body": json.dumps(status, ensure_ascii=False, indent=2)}]},
            base_url=self._portal_base(),
        )
        purl = formatting.sanitize_evidence_url(page_info["url"])
        comps = [{"type": 1, "components": [{"type": 2, "style": 5, "label": "Ops 포털 열기", "url": purl}]}] if purl else []
        return rendered, comps

    def update_ops_board(self) -> dict:
        text, comps = self._ops_board_payload()
        target_ch = getattr(self.bot, "ops_channel_id", None) or self.channel
        board_mid = self.store.get_meta("ops_board_mid")
        if board_mid and hasattr(self.http, "edit_message"):
            try:
                res = self.http.edit_message(target_ch, board_mid, text, components=comps)
                return {"mode": "patched", "message_id": res.get("id", board_mid), "channel_id": target_ch, "text": text}
            except DiscordError:
                pass
        nonce = hashlib.sha256(f"{self.store.scope}/ops/{int(time.time())}".encode()).hexdigest()[:24]
        if hasattr(self.http, "post_rich"):
            res = self.http.post_rich(target_ch, None, text, nonce, components=comps)
        else:
            res = self.http.post(target_ch, None, text, nonce)
        if isinstance(res, dict) and ident(res.get("id")):
            self.store.set_meta("ops_board_mid", res["id"])
        return {"mode": "created", "message_id": res.get("id"), "channel_id": target_ch, "text": text}

    def handle_interaction(self, payload: dict) -> dict:
        """Process Discord component button clicks with owner governance and ephemeral rejection."""
        itype = payload.get("type")
        iid = str(payload.get("id") or "")
        itoken = str(payload.get("token") or "")
        user_id = (payload.get("member") or {}).get("user", {}).get("id") or (payload.get("user") or {}).get("id") or ""
        custom_id = str((payload.get("data") or {}).get("custom_id") or "")
        msg = payload.get("message") or {}
        ch_id = str(payload.get("channel_id") or msg.get("channel_id") or "")
        if (payload.get("guild_id", self.bot.guild_id) != self.bot.guild_id
                or msg.get("guild_id", self.bot.guild_id) != self.bot.guild_id
                or msg.get("channel_id", ch_id) != ch_id
                or (self.spaces and (ch_id not in self.allowed or msg.get("author", {}).get("id") != self.bot.bot_id))
                or (not self.spaces and ch_id not in (self.channel, self.bot.ops_channel_id) and ch_id not in self._bound_map())):
            return {}
        msg_id = str(msg.get("id") or "")

        if str(user_id) != self.bot.owner_id:
            reply = decisions.ephemeral_owner_only("discord")
            if iid and itoken and hasattr(self.http, "interaction_callback"):
                with suppress(Exception):
                    self.http.interaction_callback(iid, itoken, reply)
            return reply

        if custom_id.startswith("bh_dec:"):
            parts_id = custom_id.split(":", 2)
            dec_id = parts_id[1] if len(parts_id) > 1 else ""
            choice = parts_id[2] if len(parts_id) > 2 else ""
            try:
                if self.spaces:
                    require(self._questions().get(dec_id) == ch_id, "discord_space_scope")
                settled = self._decisions.answer(
                    dec_id, choice, actor_id=user_id, owner_id=self.bot.owner_id, source="discord_button"
                )
                txt = f"✅ 결정 완료: **{settled['title']}** → `{choice}`"
                if msg_id and hasattr(self.http, "edit_message"):
                    with suppress(Exception):
                        self.http.edit_message(ch_id, msg_id, txt, components=[])
                reply = {"type": 4, "data": {"content": txt, "flags": 64}}
            except Problem as exc:
                reply = {"type": 4, "data": {"content": HINTS.get(exc.code, exc.code), "flags": 64}}
        elif custom_id.startswith("bh_dot_undo:"):
            import dotomation_bridge

            _, alias, bid = (custom_id.split(":", 2) + ["", ""])[:3]
            try:
                restored = dotomation_bridge.restore_dot_instructions(
                    self.home, alias, bid or None, sync_aside=False, author="discord_undo"
                )
                txt = f"↩️ Dot `{restored['alias']}` 개인 지침을 백업 `{restored['restored_from']}`으로 복원했습니다."
                if msg_id and hasattr(self.http, "edit_message"):
                    with suppress(Exception):
                        self.http.edit_message(ch_id, msg_id, txt, components=[])
                reply = {"type": 4, "data": {"content": txt, "flags": 64}}
            except Problem as exc:
                reply = {"type": 4, "data": {"content": HINTS.get(exc.code, exc.code), "flags": 64}}
        else:
            reply = {"type": 4, "data": {"content": "지원하지 않는 버튼입니다.", "flags": 64}}

        if iid and itoken and hasattr(self.http, "interaction_callback"):
            with suppress(Exception):
                self.http.interaction_callback(iid, itoken, reply)
        return reply

    def reply(self, row, text, *, heading=""):
        require(isinstance(text, str) and 0 < len(text.encode()) <= 65536 and text.strip(),
                "discord_empty_result")
        if self.bot.token in text:
            text = "보호된 인증 정보가 포함된 응답을 차단했습니다."
        elif heading and len(heading.encode()) + 2 + len(text.encode()) <= 65536:
            # Keep the complete answer when the route header would exceed the chunk limit.
            annotated = heading + "\n\n" + text
            try:
                parts(row["model"], annotated)
            except Problem as exc:
                if exc.code != "invalid_discord_output":
                    raise
            else:
                text = annotated
        self.store.move(row, "reply", prompt=None, output=text)

    def _questions(self):
        return json.loads(self.store.get_meta("questions", "{}"))

    def ask_in_round(self, form, job, model, mid):
        dec = self._decisions.create(
            form["title"], form["questions"], summary=form["summary"], tier=form["tier"],
            author=model, owner_id=self.bot.owner_id, platform="discord", channel_id=self.channel,
            job_id=job["id"], portal_base_url=self._portal_base(), default_option=form["default_option"])
        if self.spaces:
            return self._open_question(mid, dec)
        self.store.set_rich(mid, {"components": decisions.discord_components(dec)})
        return f"{dec['title']} · {dec['id'][:8]} · {dec['portal_url']}"

    def _question(self, row, dec):
        if row["state"] != "submitting":
            self.store.move(row, "submitting", prompt=None)
        return self.reply(row, self._open_question(row["mid"], dec)) or True

    def _open_question(self, mid, dec):
        # Keep the request reply on its original channel. Only the private thread carries the form.
        _, source = self.store.get_rich(mid)
        source = source or self.channel
        parent = self.allowed.get(source, {}).get("parent_id")
        candidates = (source, parent)
        with self.spaces.lock:
            parent = next((r["id"] for k, r in self.spaces.rooms.items() if k.startswith("task:")
                           and r["id"] in candidates and self.bot.bot_id in r["bots"]), self.channel)
        created = self.http._request(f"/channels/{parent}/threads", discord_spaces._id,
                                     {"type": 12, "name": "결정-"+dec["id"][:8], "invitable": False})
        require(created.get("type") == 12 and created.get("parent_id") == parent
                and created.get("guild_id") == self.bot.guild_id and created.get("owner_id") == self.bot.bot_id,
                "discord_space_scope")
        tid = created["id"]
        pending = self._questions()
        pending[dec["id"]] = tid
        self.store.set_meta("questions", json.dumps(pending))
        self.allowed[tid] = created
        text = f"{dec['title']}\n{dec['summary'][:400]}\n"
        text += f"버튼 또는 <@{self.bot.bot_id}> decide {dec['id'][:8]} 선택값\n{dec['portal_url']}"
        self.http.post_rich(tid, None, text, discord_spaces._nonce(dec["id"]),
                            components=decisions.discord_components(dec))
        # The membership PUT is idempotent. A rate limit or restart must not recreate the card.
        inviting = json.loads(self.store.get_meta("inviting", "{}"))
        inviting[dec["id"]] = tid
        self.store.set_meta("inviting", json.dumps(inviting))
        return f"확인 요청 <#{tid}> · {dec['id'][:8]}"

    def _invite_questions(self, inviting: dict[str, str]) -> None:
        for did, tid in list(inviting.items()):
            if self._decisions.get(did)["status"] == "pending":
                thread = self.http.channel(tid)
                require(thread.get("guild_id") == self.bot.guild_id and thread.get("owner_id") == self.bot.bot_id
                        and thread.get("type") == 12 and thread.get("parent_id") in self.allowed, "discord_space_scope")
                if thread.get("thread_metadata", {}).get("archived"):
                    self.http.modify_channel(tid, archived=False)
                self.http._request(f"/channels/{tid}/thread-members/{self.bot.owner_id}", lambda _: None,
                                   method="PUT", empty_ok=True)
            del inviting[did]
            self.store.set_meta("inviting", json.dumps(inviting))

    def _close_questions(self, pending: dict[str, str]) -> None:
        for did, tid in list(pending.items()):
            dec = self._decisions.get(did)
            if dec["status"] == "pending":
                continue
            with self.store.tx() as db:
                busy = db.execute("""SELECT 1 FROM events JOIN events_meta USING(mid,scope)
                    WHERE scope=? AND channel_id=? AND state NOT IN ('done','held') LIMIT 1""",
                    (self.store.scope, tid)).fetchone()
            if busy:
                continue
            try:
                thread = self.http.channel(tid)
                require(thread.get("guild_id") == self.bot.guild_id and thread.get("owner_id") == self.bot.bot_id
                        and thread.get("type") == 12 and thread.get("parent_id") in self.allowed, "discord_space_scope")
                if thread.get("thread_metadata", {}).get("archived"):
                    self.http.modify_channel(tid, archived=False)
                try:
                    self.http._request(f"/channels/{tid}/thread-members/{self.bot.owner_id}", lambda _: None,
                                       method="DELETE", empty_ok=True)
                except DiscordError as exc:
                    if exc.code != "discord_not_found":
                        raise
                self.http.modify_channel(tid, archived=True)
                self.allowed.pop(tid, None)
            except DiscordError as exc:
                if exc.code != "discord_not_found":
                    raise
            del pending[did]
            self.store.set_meta("questions", json.dumps(pending))

    def _team_command(self, row, model, prompt):
        import discord_controls

        room = self.store.get_rich(row["mid"])[1] or self.channel
        uid = self.bot.bot_id
        if model == "manage":
            allowed = self.spaces.allowed(uid) if self.spaces else {self.channel: self.http.channel(self.channel)}
            require(room in allowed, "discord_space_scope")
            # Archived threads are absent from the active list. Resolve an explicit ID through its parent.
            match = re.fullmatch(r"thread\s+unarchive\s+(\d+)", prompt)
            if self.spaces and match and ident(match[1]) and match[1] not in allowed:
                target = self.http.channel(match[1])
                require(target.get("type") in (10, 11, 12) and target.get("guild_id") == self.bot.guild_id
                        and target.get("parent_id") in allowed and target.get("owner_id") in (uid, self.bot.owner_id),
                        "discord_space_scope")
                allowed[target["id"]] = target
            return discord_controls.control(self, row, room, prompt, allowed)
        name, _, rest = prompt.strip().partition(" ")
        if model in ("discuss", "round") and rest.strip():
            members = [NAMES.get(m.strip().lower(), m.strip().lower()) for m in name.split(",")]
            if self.spaces and self.spaces.shared(room):
                return self.spaces.public_round(self, room, row["mid"], members, rest.strip())
            if not self.spaces and self.single_bot and room == self.channel and model == "discuss":
                return discord_spaces.single_round(self, row["mid"], members, rest.strip())
        if not self.spaces:
            return "전체 채팅과 프로젝트를 먼저 설정하세요. python3 -B bothub.py discord spaces"
        if model == "project":
            members = [s.strip().removeprefix("<@").removesuffix(">") for s in rest.split(",")] if rest else []
            shared = self.spaces.project(uid, name, members)
            return f"프로젝트 전체 채팅 <#{shared}> · task {name} 작업명"
        if model == "task":
            channel, thread = self.spaces.task(uid, name, rest.strip())
            return f"작업 채널 <#{channel}> · 작업 스레드 <#{thread}>"
        if model == "thread_ctrl" and name in ("done", "working"):
            return discord_controls.control(self, row, room, f"thread {name} {rest or '.'}", self.allowed)
        return "협업은 전체 채팅 또는 프로젝트 전체 채팅에서만 가능합니다. @Bot discuss 모델1,모델2 주제"

    def _submit_special(self, row) -> bool:
        model = row["model"]
        prompt = row["prompt"] or ""
        if model in ("manage", "project", "task", "discuss", "round", "steer", "threads") or (model == "thread_ctrl" and self.spaces):
            self.store.move(row, "submitting", prompt=None)
            try:
                text = self._team_command(row, model, prompt)
            except (Problem, DiscordError) as exc:
                text = HINTS.get(exc.code, exc.code)
                if getattr(exc, "uncertain", False):
                    text += " 결과가 불확실합니다. 다시 실행하기 전에 Discord 기록을 확인하세요."
            if isinstance(text, dict):
                self.store.move(row, "round", output=json.dumps(text, ensure_ascii=False))
                return True
            return self.reply(row, text) or True
        if model == "help":
            lines = [prompt] if prompt else []
            if len(self.bot.models) > 1:
                lines.append("멘션 뒤에 " + "/".join(self.bot.models) + " 중 하나와 요청을 적으세요.")
            else:
                lines.append("멘션 뒤에 " + self.bot.models[0] + "에 보낼 요청을 적으세요.")
            if "auto" in self.bot.models:
                lines.append("`@Bot auto 질문`은 허브의 worker 순서대로 대상을 고릅니다. 전송됐거나 전달 여부가 불확실하면 자동 재전송하지 않습니다. 정책은 `python3 -B bothub.py routing list`로 확인하세요.")
            lines.append("status · dot · board · page · ask · approve · decide · superkit · memory · manage")
            if self.spaces:
                lines.append(f"전용 채팅과 담당 작업에서는 멘션 없이 질문할 수 있습니다. 기본 경로는 {self.bot.models[0]}입니다.")
                lines.append("project <이름> [봇ID,...] · task <프로젝트> <작업> · 전체 채팅에서 discuss <모델,모델> <주제>")
            else:
                lines.append("팀 공간 설정은 python3 -B bothub.py discord spaces 를 사용하세요.")
            return self.reply(row, "\n".join(lines).strip()) or True
        if model == "status":
            status = self.call("hub_status", {})
            lines = []
            if self.spaces:
                lines.append(f"전용 채팅 기본 경로 · {self.bot.models[0]}")
            for name in self.bot.models:
                if name == "auto":
                    order = worker_order(self.home, self.bot)
                    if order:
                        lines.append("auto · 설정 순서 " + " → ".join(order))
                    else:
                        lines.append("auto · worker 순서를 확인하세요. `python3 -B bothub.py routing list`")
                    continue
                item = status.get(name)
                if item is None:
                    continue
                check = "꺼짐" if not item["configured"] else ("일시 정지" if item["paused"] else "설정됨")
                accounts = item.get("accounts", [])
                if accounts and not item["paused"]:
                    held = sum(bool(a.get("paused")) for a in accounts)
                    if held:
                        check += f" · 계정 보류 {held}/{len(accounts)}"
                if name == "duet" and item["configured"] and not item["paused"]:
                    check += " · 전송 전 과금 정책 검사, 기본 차단"
                lines.append(name + " · " + check)
            held = self.store.summary()["states"].get("held", 0)
            if held:
                source = " --bot-home <봇을 등록한 홈>" if getattr(self, "shared_bot", False) else ""
                lines.append(f"보류 {held}건 · 자동 재전송하지 않습니다. `python3 -B bothub.py discord{source} status`로 확인하세요.")
            return self.reply(row, "\n".join(lines) + "\n서버 설정 기준입니다. 로그인과 한도는 별도로 확인하세요.") or True
        if model == "dot":
            import dotomation_bridge

            sync_live = "--live" in prompt
            clean_p = prompt.replace("--live", "").strip()
            try:
                res = dotomation_bridge.dot_command(self.home, clean_p, author="discord_owner", sync_aside=sync_live)
            except Problem as exc:
                return self.reply(row, HINTS.get(exc.code, exc.code)) or True
            if res.get("action") == "status":
                msg = (f"[Dotomation] toolkit={'OK' if res['toolkit_found'] else 'missing'} · "
                       f"subdots_hub={'running' if res['subdots_hub']['running'] else 'stopped'}\n"
                       + "\n".join(f"- {d['alias']}: {d['chars']}자 ({d['sync_state']}, rule={'O' if d['has_rule_block'] else 'X'})" for d in res["dots"]))
                return self.reply(row, msg.strip()) or True
            if res.get("action") == "history":
                bks = res.get("backups") or []
                lines = [f"- `{b['backup_id']}` ({b['chars']}자): {b['preview']}" for b in bks[:10]]
                return self.reply(row, f"[Dot `{res['alias']}` 백업 이력]\n" + ("\n".join(lines) or "이력 없음")) or True
            if res.get("action") == "show":
                msg = (f"[Dot `{res['alias']}` 개인 지침 · {res['sync_state']} · rule={'보존' if res['has_rule_block'] else '없음'}]\n"
                       f"{res['personal_text'] or '(비어 있음)'}")
                return self.reply(row, msg) or True
            bid = res.get("backup_id")
            if bid:
                self.store.set_rich(row["mid"], {
                    "components": [{"type": 1, "components": [{"type": 2, "style": 2, "label": "되돌리기 (Undo)",
                                                                "custom_id": f"bh_dot_undo:{res['alias']}:{bid}"[:100]}]}]
                })
            verb = "복원" if res.get("mode") == "restore" else "갱신"
            msg = (f"[Dot `{res['alias']}` {verb} 완료 · state={res['sync_state']} · rule={'보존' if res['has_rule_block'] else '미포함'}]\n"
                   f"backup_id={bid}\n{res['personal_text'] or '(개인 지침 비움)'}")
            return self.reply(row, msg) or True
        if model == "board":
            info = self.update_ops_board()
            return self.reply(row, f"#ops 라이브 보드를 {info['mode']} 했습니다 (msg={info['message_id']}).\n{info['text'][:1200]}") or True
        if model == "page":
            import portal

            tokens = prompt.split()
            links = []
            for tok in tokens[1:]:
                u = formatting.sanitize_evidence_url(tok)
                if u:
                    links.append({"label": "링크 열기", "url": u, "note": "Verified preview/VM endpoint"})
            if not links:
                links.append({"label": "로컬 Bot Hub Portal", "url": self._portal_base(), "note": "Local owner dashboard"})
            page_info = portal.create_portal_page(
                self.home,
                "vm_links" if tokens and tokens[0].lower() == "vm" else "ops_board",
                "Bot Hub Remote Portal / VM Links",
                {"links": links, "command": "python3 -B bothub.py up"},
                base_url=self._portal_base(),
            )
            purl = formatting.sanitize_evidence_url(page_info["url"])
            if purl:
                self.store.set_rich(row["mid"], {
                    "components": [{"type": 1, "components": [{"type": 2, "style": 5, "label": "포털 / VM 열기", "url": purl}]}]
                })
            return self.reply(row, f"웹 포털 페이지를 생성했습니다:\n{page_info['url']}") or True
        if model in ("ask", "approve"):
            if self.spaces:
                self.store.move(row, "submitting", prompt=None)
            store = self._decisions
            form = decisions.parse_ask_form(prompt)
            if model == "approve":
                title, _, detail = prompt.partition("|")
                dec = store.create_approval(title.strip() or "승인 요청", detail.strip() or title.strip() or "실행 승인",
                                            owner_id=self.bot.owner_id, platform="discord", channel_id=self.channel,
                                            portal_base_url=self._portal_base())
            elif form:
                dec = store.create(form["title"], form["questions"], summary=form["summary"], tier=form["tier"],
                                   owner_id=self.bot.owner_id, platform="discord", channel_id=self.channel,
                                   portal_base_url=self._portal_base(), default_option=form["default_option"])
            else:
                parts_q = [p.strip() for p in prompt.split("|") if p.strip()]
                qtitle = parts_q[0] if parts_q else "확인 요청"
                opts = parts_q[1:] if len(parts_q) > 1 else ["Approve", "Reject"]
                dec = store.create(qtitle, [{"id": "choice", "label": qtitle, "type": "choice", "options": opts}],
                                   owner_id=self.bot.owner_id, platform="discord", channel_id=self.channel,
                                   portal_base_url=self._portal_base())
            if self.spaces:
                return self._question(row, dec)
            comps = decisions.discord_components(dec)
            if comps:
                self.store.set_rich(row["mid"], {"components": comps})
            return self.reply(row, f"[{dec['kind'].upper()} · `{dec['id'][:8]}` · tier={dec['tier']}]\n{dec['title']}\nPortal: {dec['portal_url']}") or True
        if model == "decide":
            tokens = prompt.split(maxsplit=2)
            store = self._decisions
            if len(tokens) == 1:
                items = store.list(status="pending", limit=10)
                if self.spaces:
                    items = [d for d in items if d["id"] in self._questions()]
                if not items:
                    return self.reply(row, "대기 중인 결정이 없습니다.") or True
                return self.reply(row, "\n".join(f"- `{d['id'][:8]}` ({d['tier']}): {d['title']} · {d['portal_url']}" for d in items)) or True
            if len(tokens) < 3:
                return self.reply(row, "사용법: `@Bot decide <id_or_prefix> <선택값>`") or True
            matches = [d for d in store.list(status="pending", limit=50) if d["id"].startswith(tokens[1])]
            target = matches[0] if len(matches) == 1 else None
            if target and self.spaces:
                room = self.store.get_rich(row["mid"])[1] or self.channel
                if self._questions().get(target["id"]) != room:
                    return self.reply(row, "결정을 요청한 스레드에서 답하세요.") or True
            if not target:
                return self.reply(row, HINTS["decision_not_found"]) or True
            try:
                settled = store.answer(target["id"], tokens[2], actor_id=self.bot.owner_id, owner_id=self.bot.owner_id, source="discord_cmd")
                return self.reply(row, f"✅ 결정 완료 (`{settled['id'][:8]}`): {settled['title']} -> `{settled['answers']}`") or True
            except Problem as exc:
                return self.reply(row, HINTS.get(exc.code, exc.code)) or True
        if model == "superkit":
            arg = prompt.strip().lower()
            scope = f"discord:{self.channel}"
            if arg in ("on", "enable", "1", "true"):
                res = autonomy.set_superkit(self.home, True, scope=scope)
            elif arg in ("off", "disable", "0", "false"):
                res = autonomy.set_superkit(self.home, False, scope=scope)
            else:
                res = autonomy.get_superkit(self.home, scope=scope)
            return self.reply(row, f"Superkit 자율 실행: {'ON' if res['enabled'] else 'OFF'} · Discord 위임은 전체 채팅의 discuss 명령에서만 가능합니다.") or True
        if model == "thread_ctrl":
            sub, _, arg = prompt.partition(" ")
            sub = sub.lower()
            arg = arg.strip()
            _, target_ch = self.store.get_rich(row["mid"])
            ch_to_edit = arg if ident(arg) else (target_ch or self.channel)
            if ch_to_edit != self.channel:
                return self.reply(row, "등록한 채널에서만 변경할 수 있습니다.") or True
            if sub in ("done", "working") and hasattr(self.http, "modify_channel"):
                try:
                    cur = self.http.channel(ch_to_edit)
                    name = str(cur.get("name") or "thread")
                    new_name = name if sub == "working" else ("✅ " + name if not name.startswith("✅ ") else name)
                    if sub == "working" and name.startswith("✅ "):
                        new_name = name[2:].strip()
                    self.http.modify_channel(ch_to_edit, name=new_name[:100])
                    return self.reply(row, f"스레드 `{ch_to_edit}` 제목을 `{new_name}` 으로 갱신했습니다.") or True
                except DiscordError as exc:
                    return self.reply(row, HINTS.get(exc.code, exc.code)) or True
            return self.reply(row, "팀 협업은 discord spaces로 전체 채팅을 설정한 뒤 사용하세요.") or True
        if model == "memory_cmd":
            import mnemopi_store

            memory_owner = "discord_" + self.bot.bot_id if self.spaces else "owner"
            tokens = prompt.split(maxsplit=1)
            act = tokens[0].lower() if tokens else "recall"
            body_m = tokens[1] if len(tokens) == 2 else ""
            if act in ("retain", "save", "저장"):
                res = mnemopi_store.retain(self.home, memory_owner, body_m or "(empty)", kind="semantic",
                                           author_id="discord_owner", share_to_shared=not self.spaces)
                return self.reply(row, f"🧠 기억 저장 완료 (`{res['id'][:8]}`)") or True
            q = body_m if act in ("recall", "search", "검색") else prompt
            res = mnemopi_store.recall(self.home, memory_owner, q or "*", limit=5, include_shared=not self.spaces)
            items = res.get("memories") or []
            return self.reply(row, "\n".join(f"- [{m['scope']}] {m['content'][:160]}" for m in items) or "관련 기억이 없습니다.") or True
        if model == "voice":
            if not self.voice_transcribe:
                return self.reply(row, "음성 전사 훅이 연결되지 않았습니다. 텍스트로 요청하세요.") or True
            try:
                transcript = self.voice_transcribe(json.loads(prompt))
            except Problem as exc:
                return self.reply(row, HINTS.get(exc.code, exc.code)) or True
            row["model"] = "auto" if "auto" in self.bot.models else self.bot.models[0]
            row["prompt"] = str(transcript)
            return False
        return False

    def submit(self, row):
        if age(row["mid"]) > MAX_AGE:
            return self.store.move(row, "held", prompt=None, error="stale_request")
        participants = self.spaces.bots.values() if self.spaces else [self.bot]
        if any(b.token in (row["prompt"] or "") for b in participants):
            return self.reply(row, "인증 정보가 포함된 요청을 차단했습니다.")
        if self._submit_special(row):
            return
        model = row["model"]
        require(model in self.bot.models, "discord_wrong_model")
        effective_prompt = row["prompt"]
        _, src_ch = self.store.get_rich(row["mid"])
        room = src_ch or self.channel
        topic = self.allowed.get(room, {}).get("topic") if self.spaces else self.channel_topic
        purpose = self.store.get_meta("purpose:"+room) or topic
        if purpose and self.bot.topic_context:
            effective_prompt = f"[Channel Context: {purpose[:400]}]\n{effective_prompt}"

        if not self.spaces and autonomy.get_superkit(self.home, f"discord:{self.channel}")["enabled"]:
            self.store.move(row, "submitting", fingerprint=fingerprint({"model": model, "prompt": effective_prompt}), prompt=None)
            auto_job = None
            requested = model

            def observe_auto(command, args):
                nonlocal auto_job, requested
                job = self.call(command, args)
                if command == "hub_delegate":
                    requested = args["model"]
                    self.validate_job({**row, "model": requested}, job)
                    auto_job = job
                elif command == "hub_result" and auto_job and args["id"] == auto_job["id"]:
                    self.validate_job({**row, "model": requested, "job": auto_job["id"]}, job)
                    auto_job = job
                return job

            try:
                res = autonomy.run_autonomous_step(
                    self.home, observe_auto if model == "auto" else self.call, model=model, prompt=effective_prompt,
                    key_prefix=self.key(row["mid"]), scope=f"discord:{self.channel}",
                    thread=None, portal_base_url=self._portal_base(), max_steps=1,
                    owner_id=self.bot.owner_id, platform="discord", channel_id=src_ch or self.channel,
                )
            except Problem as exc:
                if model == "auto" and exc.code in ("routing_not_configured", "no_healthy_route"):
                    return self.reply(row, SAFE_ERRORS[exc.code])
                raise
            if auto_job and auto_job["state"] in _JOB_STOPS:
                return self._stopped(row, auto_job)
            if res.get("decision"):
                comps = decisions.discord_components(res["decision"])
                if comps:
                    self.store.set_rich(row["mid"], {"components": comps}, channel_id=src_ch)
            heading = self._auto_summary(auto_job) if auto_job else ""
            return self.reply(row, res.get("output") or "(빈 결과)", heading=heading)

        request = {"model": model, "prompt": effective_prompt, "role": "worker", "workspace": "none", "ttl_seconds": 1800}
        self.store.move(row, "submitting", fingerprint=fingerprint(request), prompt=None)
        try:
            job = self.call("hub_delegate", {"key": self.key(row["mid"]), **request})
        except Problem as exc:
            if exc.code in SAFE_ERRORS:
                return self.reply(row, self._unavailable(row, exc.code))
            return self.store.move(row, "held", prompt=None, error="hub_submission_unconfirmed")
        self.validate_job(row, job)
        self.store.move(row, "waiting", prompt=None, job=job["id"])

    @staticmethod
    def validate_job(row, job):
        require(isinstance(job, dict) and job.get("sender") == "owner" and job.get("role") == "worker"
                and job.get("workspace") == "none"
                and isinstance(job.get("id"), str) and re.fullmatch(
                    "[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", job["id"])
                and (not row["job"] or job["id"] == row["job"])
                and isinstance(job.get("state"), str)
                and job["state"] in FINAL | {"queued", "sending", "running"}, "discord_job_mismatch")
        if row["model"] == "auto":
            require(isinstance(job.get("model"), str) and job["model"] not in ("", "auto")
                    and job.get("requested_model") in (None, "auto"), "discord_job_mismatch")
        else:
            require(job.get("model") == row["model"], "discord_job_mismatch")

    def _auto_summary(self, job):
        def name(model):
            if self.spaces and self.bot.models[0] == "auto" and model in discord_setup.TEAM_MODELS:
                return model
            return model if model in self.bot.models and model != "auto" else "비공개 서비스"

        steps = []
        history = job.get("route_history")
        if isinstance(history, list):
            for entry in history[:16]:
                if isinstance(entry, dict) and isinstance(entry.get("reason"), str):
                    reason = _ROUTE_REASONS.get(entry["reason"], "건너뜀")
                    steps.append(f"{name(entry.get('model'))}({reason})")
        exhausted = isinstance(history, list) and any(entry.get("model") == job["model"] for entry in history)
        steps.append("대체 경로 없음" if exhausted else f"{name(job['model'])} 선택")
        return "auto → " + " → ".join(steps)

    def _unavailable(self, row, code):
        text = SAFE_ERRORS[code]
        if self.spaces and row["model"] != "auto" and "auto" in self.bot.models:
            text += " 전용 채팅에서 다른 서비스로 보내려면 `auto 질문`으로 새로 요청하세요."
        return text

    def _stopped(self, row, job):
        reason = _JOB_STOPS.get(job["state"], "처리가 중단됐습니다.")
        if job["state"] in ("failed", "blocked") and job.get("error") in SAFE_ERRORS:
            reason = self._unavailable(row, job["error"])
        if job.get("error") in ("modu_gateway_auth", "gemini_gateway_auth"):
            reason = "로컬 게이트웨이 키를 확인하고 연결을 복구한 다음 허브의 경로 보류를 해제하세요."
        if row["model"] == "auto" and job["state"] == "blocked" and job.get("error") == "no_healthy_route":
            reason = SAFE_ERRORS["no_healthy_route"]
        heading = self._auto_summary(job) if row["model"] == "auto" else ""
        return self.reply(row, f"{reason} 자동 재전송하지 않습니다.\n작업 확인 · `python3 -B bothub.py get {job['id']}`",
                          heading=heading)

    def poll(self, row, *, wait=0):
        job = self.call("hub_result", {"id": row["job"], "wait": wait})
        self.validate_job(row, job)
        if job["state"] == "completed":
            out_text = str(job.get("output") or "")
            ask_form = decisions.parse_ask_form(out_text)
            if ask_form:
                dec = self._decisions.create(
                    ask_form["title"], ask_form["questions"], summary=ask_form["summary"],
                    tier=ask_form["tier"], author=row["model"], owner_id=self.bot.owner_id,
                    platform="discord", channel_id=self.channel, job_id=row["job"],
                    portal_base_url=self._portal_base(), default_option=ask_form["default_option"],
                )
                if self.spaces:
                    return self._question(row, dec)
                comps = decisions.discord_components(dec)
                if comps:
                    self.store.set_rich(row["mid"], {"components": comps})
                out_text = f"{out_text}\n\n[{dec['tier']} 결정 · Portal: {dec['portal_url']}]"
            done_u = decisions.extract_done_url(out_text)
            if done_u:
                pr = decisions.verify_proof_url(done_u)
                out_text += f"\n\n✅ Proof Verified ({pr['status_code']}, {pr['latency_ms']}ms): {pr['url']}" if pr["verified"] else f"\n\n⚠️ Proof Probe Failed ({pr['error']}): {pr['url']}"
            heading = self._auto_summary(job) if row["model"] == "auto" else ""
            return self.reply(row, out_text, heading=heading)
        if job["state"] in FINAL:
            return self._stopped(row, job)
        if not wait:
            # Rotate a batch fairly. A single long-polling job is already journaled.
            self.store.move(row, "waiting")

    def post(self, row):
        chunks = parts(row["model"], row["output"])
        chunk = chunks[row["part"]]
        nonce = hashlib.sha256(f"{self.store.scope}/{row['mid']}/{row['part']}".encode()).hexdigest()[:24]
        rich, src_ch = self.store.get_rich(row["mid"])
        target_ch = src_ch or self.channel
        if self.spaces:
            require(target_ch in self.spaces.allowed(self.bot.bot_id), "discord_space_scope")
        self.store.move(row, "posting")
        try:
            if rich and not rich.get("archive_after_reply") and row["part"] + 1 == len(chunks) and hasattr(self.http, "post_rich"):
                receipt = self.http.post_rich(target_ch, row["mid"], chunk, nonce,
                                              components=rich.get("components"), embeds=rich.get("embeds"))
            else:
                receipt = self.http.post(target_ch, row["mid"], chunk, nonce)
        except DiscordError as exc:
            if exc.code == "discord_rate_limited" and not exc.uncertain:
                self.store.move(row, "reply")
            else:
                self.store.move(row, "held", error="unconfirmed_posting" if exc.uncertain else exc.code)
            raise
        if not isinstance(receipt, dict) or not ident(receipt.get("id")):
            return self.store.move(row, "held", error="unconfirmed_posting")
        self.store.move(row, "confirm", sent=receipt["id"])
        # Only this in-memory attempt can reuse the rendered parts. Recovery reads the journal.
        row["chunks"] = chunks

    def confirm(self, row, mid=None):
        sent = mid or row["sent"]
        require(ident(sent), "discord_missing_receipt")
        rich, src_ch = self.store.get_rich(row["mid"])
        target_ch = src_ch or self.channel
        result = self.http.message(target_ch, sent)
        chunks = row.pop("chunks", None) or parts(row["model"], row["output"])
        author = result.get("author") or {}
        origin = result.get("message_reference") or {}
        require(result.get("id") == sent and result.get("channel_id") == target_ch
                and author.get("id") == self.bot.bot_id and author.get("bot") is True
                and origin.get("message_id") == row["mid"] and origin.get("channel_id", target_ch) == target_ch
                and result.get("content") == chunks[row["part"]], "discord_receipt_mismatch")
        if row["part"] + 1 == len(chunks):
            if rich and rich.get("archive_after_reply"):
                require(self.spaces and target_ch in self.spaces.allowed(self.bot.bot_id), "discord_space_scope")
                self.http.modify_channel(target_ch, archived=True)
            self.store.move(row, "done", sent=sent, output=None, error=None)
            if not (rich and rich.get("archive_after_reply")) and hasattr(self.http, "add_reaction"):
                with suppress(Exception):
                    self.http.add_reaction(target_ch, row["mid"], "✅")
        else:
            self.store.move(row, "reply", part=row["part"] + 1, sent=None, error=None)

    def key(self, mid):
        return "discord." + self.bot.bot_id + "." + mid

    def recover(self, hub, mid):
        """Reattach one committed job without calling any network or inference endpoint."""
        require(ident(mid), "discord_invalid_id")
        with self.store.tx() as db:
            record = db.execute("SELECT * FROM events WHERE mid=? AND scope=?", (mid, self.store.scope)).fetchone()
        require(record and record["state"] == "held" and record["error"] in
                ("unconfirmed_submitting", "hub_submission_unconfirmed"), "discord_not_an_uncertain_submission")
        row = dict(record)
        with hub.tx(write=False) as db:
            matched = db.execute("SELECT * FROM jobs WHERE sender='owner' AND idem=? AND fingerprint=?",
                                 (digest(self.key(mid)), row["fingerprint"])).fetchone()
            require(matched, "discord_no_matching_job")
            job = visible(matched)
        self.validate_job(row, job)
        self.store.move(row, "waiting", error=None, job=job["id"])
        return {"recovered": True, "job": job["id"], "submitted": False}

    def reconcile(self, mid, sent):
        require(ident(mid) and ident(sent), "discord_invalid_id")
        with self.store.tx() as db:
            record = db.execute("SELECT * FROM events WHERE mid=? AND scope=?", (mid, self.store.scope)).fetchone()
        require(record and record["state"] == "held" and record["error"] == "unconfirmed_posting",
                "discord_not_an_uncertain_post")
        self.confirm(dict(record), sent)
        return {"verified": True, "message": mid, "receipt": sent}

    def tick_governance(self):
        if not (self.home / "decisions.sqlite3").exists():
            return
        res = self._decisions.tick()
        if self.spaces:
            threads = self.store.question_threads()
            if threads.get("inviting"):
                self._invite_questions(threads["inviting"])
            if threads.get("questions"):
                self._close_questions(threads["questions"])
            return
        for dec in res["auto_settled"]:
            if dec.get("platform") != "discord" or dec.get("channel_id") != self.channel:
                continue
            nonce = hashlib.sha256(f"{self.store.scope}/auto/{dec['id']}".encode()).hexdigest()[:24]
            with suppress(Exception):
                self.http.post(dec.get("channel_id") or self.channel, None,
                               f"⏱️ 180초 경과 자동 결정 (`{dec['id'][:8]}`): {dec['title']} -> `{dec['answers']}`", nonce)

    def process(self, stop=None, *, gateway=False):
        self.tick_governance()
        rows = self.store.pull()
        # Only scan() can queue work while listen() holds the exclusive writer lease.
        self._idle = not rows and not self.mirror_threads
        # Wait on the hub's receipt notification instead of sleeping through a
        # completed reply. Yield to new Gateway input within one second, and
        # never serialize a batch behind its first unfinished job.
        wait = 1 if gateway and len(rows) == 1 and not self.mirror_threads else 0
        steps = (("queued", self.submit), ("round", lambda row: discord_spaces.advance_round(self, row)),
                 ("waiting", lambda row: self.poll(row, wait=wait)), ("reply", self.post), ("confirm", self.confirm))
        if any(r["state"] == "waiting" for r in rows) and hasattr(self.http, "typing"):
            if time.monotonic() - self._last_typing >= 8.0:
                self._last_typing = time.monotonic()
                with suppress(Exception):
                    waiting = next(r for r in rows if r["state"] == "waiting")
                    target = self.store.get_rich(waiting["mid"])[1] or self.channel
                    if not self.spaces or target in self.allowed:
                        self.http.typing(target)
        for row in rows:
            try:
                if self.spaces:
                    target = self.store.get_rich(row["mid"])[1] or self.channel
                    require(target in self.allowed, "discord_space_scope")
                for state, step in steps:
                    if stop is not None and stop.is_set():
                        return
                    if row["state"] == state:
                        step(row)
                        if state == "confirm":
                            return  # One Discord write per bot per cycle.
            except DiscordError as exc:
                if row["state"] == "submitting":
                    self.store.move(row, "held", prompt=None, error=exc.code)
                if exc.code == "discord_not_found" and row["state"] == "confirm":
                    self.store.move(row, "held", error="reply_no_longer_visible")
                raise
            except Problem as exc:
                if exc.code == "connection_or_reply_unconfirmed" and row["state"] in ("queued", "waiting", "round"):
                    raise
                self.store.move(row, "held", prompt=None, error="discord_validation_failed")
        if stop is None or not stop.is_set():
            self.mirror()
        return bool(wait and rows[0]["state"] == "waiting")


def show(bot, event, **fields):
    hint = HINTS.get(event)
    print(json.dumps({"bot": bot.bot_id, "event": event, **({"message": hint} if hint else {}), **fields},
                     ensure_ascii=False), file=sys.stderr, flush=True)


@sqlite_session.session()
def listen(bridge, stop, interval, *, wake=None):
    ready = False
    delay = interval
    if wake is None:
        wake = threading.Event()
    gw = None
    if getattr(bridge.bot, "gateway", False) and hasattr(bridge.http, "gateway_bot"):
        import ws_client

        def on_dispatch(ev_name, data):
            if ev_name in ("READY", "RESUMED"):
                with bridge._dirty_lock:
                    bridge._refresh_at = 0.0
                wake.set()
                return
            if data.get("guild_id") != bridge.bot.guild_id:
                return
            if ev_name == "INTERACTION_CREATE":
                with suppress(Problem, DiscordError):
                    bridge.handle_interaction(data)
            elif ev_name == "MESSAGE_CREATE":
                room = data.get("channel_id")
                author = data.get("author")
                if (not isinstance(author, dict) or author.get("id") != bridge.bot.owner_id
                        or not ident(room) or not bridge.spaces and not bridge.follow_threads and room != bridge.channel):
                    return
                mentions = data.get("mentions")
                if (not bridge.follow_threads and isinstance(mentions, list) and mentions
                        and not any(isinstance(u, dict) and u.get("id") == bridge.bot.bot_id for u in mentions)):
                    return
                with bridge._dirty_lock:
                    bridge._dirty.add(room)
            else:
                return
            wake.set()

        gw = ws_client.DiscordGateway(bridge.bot.token, on_dispatch, http_client=bridge.http, intents=513)
        threading.Thread(target=gw.run_forever, daemon=True, name="discord-gw-" + bridge.bot.bot_id[-6:]).start()
    try:
        while not stop.is_set():
            next_delay = interval
            try:
                if not ready:
                    bridge.begin()
                    show(bridge.bot, "listening", models=bridge.bot.models, gateway=bool(gw))
                    ready = True
                if stop.is_set():
                    return
                online = gw is not None and gw.wait_ready(0)
                bridge.scan(gateway=online)
                if not stop.is_set():
                    if bridge._idle:
                        bridge.tick_governance()
                    else:
                        started = time.monotonic()
                        if bridge.process(stop, gateway=online):
                            next_delay = max(.05, 1.0 - (time.monotonic() - started))
                delay = interval
            except DiscordError as exc:
                if exc.code in ("discord_unauthorized", "discord_forbidden", "discord_invalid_token"):
                    show(bridge.bot, exc.code)
                    return
                with bridge._dirty_lock:
                    bridge._refresh_at = 0.0
                delay = max(exc.retry_after, min(60, 2 * delay)) if exc.retry_after else min(60, 2 * delay)
                show(bridge.bot, exc.code, delay=delay)
            except Problem as exc:
                if exc.code != "connection_or_reply_unconfirmed":
                    show(bridge.bot, exc.code)
                    return
                delay = min(60, 2 * delay)
                show(bridge.bot, "hub_offline", delay=delay)
            except Exception:
                show(bridge.bot, "internal_error")
                return
            if gw is not None:
                if delay > interval:
                    stop.wait(delay)
                else:
                    wake.wait(next_delay)
                wake.clear()
            else:
                stop.wait(delay)
    finally:
        if gw is not None:
            gw.stop()


def register(commands):
    sub = commands.add_parser("discord", help="개인 Discord 봇 연결, Gateway/Cataly 컨트롤 및 배달 확인")
    sub.add_argument("--bot-home", type=Path, help="이 허브의 채널 설정에 사용할 기존 봇의 허브 홈")
    group = sub.add_subparsers(dest="action", required=True)
    for entry in ("setup", "guide", "doctor", "status", "invites", "spaces"):
        group.add_parser(entry)
    run = group.add_parser("run", help="허용한 채널에서 새 소유자 멘션을 받습니다.")
    run.add_argument("--interval", type=int, default=3, choices=range(2, 61), metavar="SECONDS")
    run.add_argument("--mirror-threads", action="store_true", help="공유 스레드의 에이전트 대화를 읽기 전용으로 미러링합니다.")
    run.add_argument("--mirror-thread", help="특정 공유 스레드 UUID만 미러링합니다.")
    run.add_argument("--gateway", action="store_true", help="Discord Gateway WebSocket을 우선 사용해 지연을 줄입니다.")
    recover = group.add_parser("recover", help="허브 기록에서 원본 요청을 찾아 결과 추적을 재개합니다.")
    recover.add_argument("bot_id")
    recover.add_argument("message_id")
    rec = group.add_parser("reconcile", help="재전송 없이 답변 ID를 확인합니다.")
    for name in ("bot_id", "message_id", "reply_id"):
        rec.add_argument(name)


def execute(api, home, action, **args):
    if action == "guide":
        return {**discord_setup.guide(), "team": "discord invites → discord spaces → discord doctor → discord run"}
    if action == "setup":
        setup = discord_setup.setup(home)
        setup["team_invites"] = discord_spaces.invites(discord_setup.load(home))
        setup["next"] = "팀 설정은 team_invites 링크에서 초대를 승인하고 discord spaces를 실행하세요. 단일 채널만 쓰려면 invites 링크를 사용하세요."
        return setup
    source = args.get("bot_home")
    bots = discord_setup.load(home, bot_home=source.expanduser()) if source else discord_setup.load(home)
    folder = home / "discord"
    if action == "invites":
        return {"team_invites": discord_spaces.invites(bots)}
    teams = {}
    for guild in {bot.guild_id for bot in bots}:
        if action == "spaces" or os.path.lexists(folder / f"spaces-{guild}.json"):
            group = [bot for bot in bots if bot.guild_id == guild]
            require(len({bot.owner_id for bot in group}) == 1, "discord_invalid_owner")
            teams[guild] = discord_spaces.Spaces(folder, group)
    if action != "spaces":
        bots = [teams[b.guild_id].bind(b) if b.guild_id in teams else b for b in bots]

    def call(command, values):
        if command == "hub_events":
            params = {k: int(v) if k in ("after_post", "after_job", "wait") else v
                      for k, v in values.items() if v is not None}
            qs = "&".join(f"{k}={v}" for k, v in params.items())
            return api.send(home, "owner", "/v1/events" + ("?" + qs if qs else ""))
        return api.call(home, "owner", command, values)

    if action == "doctor":
        status = call("hub_status", {})
        result = []
        for bot in bots:
            http = DiscordHTTP(bot.token)
            try:
                verify_bot(bot, http)
                messages = http.messages(bot.channel_id, limit=1)
                row = {"bot": bot.bot_id, "identity_and_channel": True, "history_observed": bool(messages),
                       "configured_routes": [m for m in bot.models if m != "auto" and status.get(m, {}).get("configured")],
                       "gateway": bot.gateway, "write_tested": False, "inference_tested": False}
                if "auto" in bot.models:
                    row["auto_routing"] = {"checked": False, "worker_order": worker_order(home, bot),
                                           "verify": "python3 -B bothub.py routing list"}
                result.append(row)
            except (Problem, DiscordError) as exc:
                result.append({"bot": bot.bot_id, "error": exc.code,
                               **({"message": HINTS[exc.code]} if exc.code in HINTS else {})})
        return {"bots": result, "discord_checks_ok": all("error" not in row for row in result)}
    if action == "status":
        return {"bots": {bot.bot_id: Journal(folder, bot, False).summary()
                         if (folder / (bot.bot_id + ".sqlite3")).exists() else {"started": False} for bot in bots}}
    with api.exclusive(folder, "discord_already_running"), ExitStack() as leases:
        if source:
            for bot in bots:
                leases.enter_context(api.exclusive(source.expanduser() / "discord", "discord_already_running",
                                                   filename=f"{bot.bot_id}-{bot.guild_id}.lock"))
        if action == "spaces":
            try:
                return {guild: team.provision() for guild, team in teams.items()}
            except DiscordError as exc:
                raise Problem(503, exc.code) from None
        if action in ("recover", "reconcile"):
            bot = next((b for b in bots if b.bot_id == args["bot_id"]), None)
            require(bot is not None, "discord_unknown_bot")
            if action == "recover":
                hub, _, _ = api.load(home)
                return Bridge(bot, None, Journal(folder, bot), call, home=home).recover(hub, args["message_id"])
            http = DiscordHTTP(bot.token)
            try:
                verify_bot(bot, http)
                store = Journal(folder, bot)
                if bot.guild_id in teams:
                    room = store.get_rich(args["message_id"])[1] or bot.channel_id
                    require(room in teams[bot.guild_id].allowed(bot.bot_id), "discord_space_scope")
                return Bridge(bot, http, store, call, home=home).reconcile(args["message_id"], args["reply_id"])
            except DiscordError as exc:
                raise Problem(503, exc.code) from None
        call("hub_status", {})
        stop = threading.Event()
        finished = threading.Semaphore(0)

        def run(bridge: Bridge, wake: threading.Event) -> None:
            try:
                listen(bridge, stop, args["interval"], wake=wake)
            finally:
                finished.release()

        threads = []
        for bot in bots:
            if args.get("gateway") and not bot.gateway:
                from dataclasses import replace
                bot = replace(bot, gateway=True)
            bridge = Bridge(bot, DiscordHTTP(bot.token), Journal(folder, bot), call,
                            mirror_threads=bool(args.get("mirror_threads")),
                            mirror_thread=args.get("mirror_thread"), home=home)
            bridge.spaces = teams.get(bot.guild_id)
            bridge.single_bot = sum(b.guild_id == bot.guild_id for b in bots) == 1
            bridge.shared_bot = bool(source)
            wake = threading.Event()
            threads.append((threading.Thread(target=run, args=(bridge, wake), daemon=True), wake))
        try:
            for t, _ in threads:
                t.start()
            for _ in threads:
                finished.acquire()
            raise Problem(503, "discord_listeners_stopped")
        finally:
            stop.set()
            for _, wake in threads:
                wake.set()
            until = time.monotonic() + 22
            for t, _ in threads:
                if t.ident is not None:
                    t.join(max(0, until - time.monotonic()))
