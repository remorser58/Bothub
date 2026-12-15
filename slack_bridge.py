"""Private Slack channel bridge with Socket Mode, Cataly decisions/portal, dotomation controls & thread mirroring."""
from contextlib import contextmanager, suppress
from decimal import Decimal
import hashlib
import html
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import sys
import threading
import time

import autonomy
from core import HINTS, NAMES, FINAL, UUID, Problem, require, digest, fingerprint, visible
import decisions
import dotomation_bridge
import formatting
import mnemopi_store
import portal
from slack_http import SlackHTTP, SlackError, _ts as ident
import slack_setup

PAGE = 100
MAX_AGE = 600
SAFE_ERRORS = {
    "duet_credit_source_unverified": "Duet 전용 크레딧만 쓴다고 확인할 수 없어 전송을 차단했습니다.",
    "duet_consent_unbound": "Duet 과금 동의 상태를 검증할 수 없어 요청을 차단했습니다.",
    "not_configured": "이 대상은 허브에서 비활성 상태입니다.",
    "route_paused": "이 대상은 일시 정지되었습니다.",
    "wrong_provider": "서버가 선택한 경로와 다릅니다.",
    "queue_full": "대기열이 가득 찼습니다.",
    "preflight_unavailable": "이 대상의 로컬 서버 연결을 확인하세요.",
    "routing_not_configured": "auto 라우팅 정책이 설정되지 않았습니다.",
    "no_healthy_route": "auto 라우팅에 현재 사용 가능한 건강한 경로가 없습니다.",
    "thread_not_found": "해당 스레드를 찾을 수 없습니다.",
}


def _is_voice_files(bot, files) -> bool:
    if not getattr(bot, "allow_voice", False) or not isinstance(files, list) or not files:
        return False
    return all(isinstance(f, dict) and str(f.get("mimetype") or "").lower().startswith("audio/") for f in files)


def parse(bot, msg, *, bound_threads=()):
    """Ignore non-owner messages before reading text. Require a leading <@BOT_ID> mention."""
    if (not isinstance(msg, dict) or msg.get("user") != bot.owner_id or msg.get("bot_id")
            or msg.get("subtype") or msg.get("edited") or msg.get("channel", bot.channel_id) != bot.channel_id):
        return None
    body = msg.get("text")
    if not isinstance(body, str) or len(body) > 4000 or "\x00" in body:
        return None
    if not body.strip().startswith("<@" + bot.bot_id + ">"):
        t_ts = msg.get("thread_ts")
        if t_ts and t_ts in bound_threads:
            raw_bound = html.unescape(body.strip())
            if not raw_bound or len(raw_bound) > 3500:
                return None
            default_model = "auto" if "auto" in bot.models else bot.models[0]
            return default_model, raw_bound
        return None
    match = re.fullmatch(r"<@" + re.escape(bot.bot_id) + r">(?:\s+(.+))?", body.strip(), re.S)
    if not match:
        return None
    raw = html.unescape((match[1] or "").strip())
    if msg.get("files"):
        if _is_voice_files(bot, msg.get("files")):
            return "voice", json.dumps({"text": raw, "files": msg["files"]}, ensure_ascii=False)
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
    return "help", "대상을 먼저 지정하세요."


def parts(label, body):
    """Split formatted body (with CJK tables & balanced fences) cleanly for Slack."""
    chunks = formatting.split_for_slack(body, max_chars=3200)
    return [f"[{label} {i}/{len(chunks)}] " + v + ("\n[계속]" if i < len(chunks) else "")
            for i, v in enumerate(chunks, 1)]


def verify_bot(bot, http):
    me = http.me()
    require(me.get("user_id") == bot.bot_id, "slack_wrong_bot")
    ch = http.channel(bot.channel_id)
    require(ch.get("id") == bot.channel_id, "slack_wrong_channel")
    return ch


class Journal:
    """Each bot has one writer. No transaction spans a Slack or Bot Hub call."""

    def __init__(self, folder, bot, create=True):
        self.path = Path(folder) / (bot.bot_id + ".sqlite3")
        value = [bot.bot_id, bot.channel_id, bot.owner_id, sorted(bot.models)]
        self.scope = hashlib.sha256(json.dumps(value).encode()).hexdigest()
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
                db.execute("CREATE TABLE IF NOT EXISTS events_meta(mid TEXT PRIMARY KEY, scope TEXT NOT NULL, rich_json TEXT, thread_ts TEXT)")
                db.execute("""UPDATE events SET state='held',error='unconfirmed_'||state,
                              prompt=NULL WHERE state IN ('submitting','posting')""")

    @contextmanager
    def tx(self):
        st = self.path.lstat()
        require(stat.S_ISREG(st.st_mode) and st.st_uid == os.getuid() and st.st_nlink == 1
                and not st.st_mode & 0o077 and (st.st_dev, st.st_ino) == self.inode,
                "slack_unsafe_database")
        db = sqlite3.connect(self.path.absolute().as_uri() + "?mode=rw", uri=True, timeout=5)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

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

    def get_meta(self, key, default=None):
        with self.tx() as db:
            row = db.execute("SELECT v FROM meta WHERE scope=? AND k=?", (self.scope, key)).fetchone()
            return row["v"] if row else default

    def set_meta(self, key, value):
        with self.tx() as db:
            if value is None:
                db.execute("DELETE FROM meta WHERE scope=? AND k=?", (self.scope, key))
            else:
                db.execute("INSERT OR REPLACE INTO meta VALUES(?,?,?)", (self.scope, key, str(value)))

    def pending_owes(self):
        with self.tx() as db:
            return db.execute("SELECT count(*) FROM owes WHERE scope=? AND settled_at IS NULL", (self.scope,)).fetchone()[0]

    def settle_owe(self, mid):
        with self.tx() as db:
            db.execute("UPDATE owes SET settled_at=? WHERE mid=? AND scope=? AND settled_at IS NULL",
                       (int(time.time()), mid, self.scope))

    def set_rich(self, mid, rich_obj=None, *, thread_ts=None):
        with self.tx() as db:
            raw = json.dumps(rich_obj, ensure_ascii=False) if rich_obj is not None else None
            db.execute("INSERT OR REPLACE INTO events_meta(mid,scope,rich_json,thread_ts) VALUES(?,?,?,?)",
                       (mid, self.scope, raw, thread_ts))

    def get_rich(self, mid):
        with self.tx() as db:
            row = db.execute("SELECT rich_json,thread_ts FROM events_meta WHERE mid=? AND scope=?", (mid, self.scope)).fetchone()
            if not row:
                return None, None
            rich = json.loads(row["rich_json"]) if row["rich_json"] else None
            return rich, row["thread_ts"]

    def ingest(self, last, batch):
        with self.tx() as db:
            now = time.time_ns()
            for item in batch:
                mid, model, text = item[0], item[1], item[2]
                target_ts = item[3] if len(item) > 3 else None
                cur = db.execute("""INSERT OR IGNORE INTO events(mid,scope,model,state,prompt,touched)
                                    VALUES(?,?,?,'queued',?,?)""", (mid, self.scope, model, text, now))
                if cur.rowcount == 1:
                    db.execute("INSERT OR IGNORE INTO owes(mid,scope,created_at,settled_at) VALUES(?,?,?,NULL)",
                               (mid, self.scope, int(time.time())))
                    if target_ts:
                        db.execute("INSERT OR REPLACE INTO events_meta(mid,scope,rich_json,thread_ts) VALUES(?,?,NULL,?)",
                                   (mid, self.scope, target_ts))
            db.execute("INSERT OR REPLACE INTO cursor VALUES(?,?)", (self.scope, last))

    def pull(self):
        with self.tx() as db:
            return [dict(r) for r in db.execute("""SELECT * FROM events WHERE scope=?
                AND state IN ('queued','waiting','reply','confirm') ORDER BY touched,rowid LIMIT 12""",
                (self.scope,))]

    def move(self, row, state, **values):
        fields = {"state": state, "touched": time.time_ns(), **values}
        assignments = ",".join(k + "=?" for k in fields)
        with self.tx() as db:
            updated = db.execute("UPDATE events SET " + assignments + " WHERE mid=? AND scope=? AND state=?",
                                 (*fields.values(), row["mid"], self.scope, row["state"])).rowcount
            require(updated == 1, "slack_stale_event")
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


def age(ts):
    return time.time() - float(Decimal(ts))


class Bridge:
    def __init__(self, bot, http, store, call, *, mirror_threads=False, mirror_thread=None,
                 home=None, voice_transcribe=None):
        self.bot, self.http, self.store, self.call = bot, http, store, call
        self.channel = bot.channel_id
        self.mirror_threads = mirror_threads or (mirror_thread is not None)
        self.mirror_thread = mirror_thread
        self.home = Path(home) if home is not None else Path(store.path).resolve().parents[1]
        self.voice_transcribe = voice_transcribe
        self.channel_topic = ""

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
        ch = verify_bot(self.bot, self.http)
        topic = (ch.get("topic") or {}).get("value") if isinstance(ch.get("topic"), dict) else ch.get("topic")
        if isinstance(topic, str) and topic.strip():
            self.channel_topic = topic.strip()[:400]
            self.store.set_meta("channel_topic", self.channel_topic)
        if self.store.position() is None:
            latest = self.http.messages(self.channel, limit=1)
            last = latest[0]["ts"] if latest else f"{int(time.time()):010d}.000000"
            self.store.ingest(last, [])
        if self.mirror_threads:
            row = self.store.thread_cursor(default=-1)
            if row == -1:
                ev = self.call("hub_events", {"after_post": 0, "after_job": 0, "wait": 0})
                self.store.set_thread_cursor(ev.get("next_post", 0))

    def scan(self):
        last = self.store.position()
        require(ident(last), "slack_not_initialized")
        page = self.http.messages(self.channel, after=last, limit=PAGE)
        require(all(ident(m.get("ts")) for m in page), "slack_bad_page")
        bound = self._bound_map()
        batch = []
        cursor = last
        for m in sorted(page, key=lambda v: Decimal(v["ts"])):
            ts = m["ts"]
            if Decimal(ts) <= Decimal(cursor):
                continue
            cursor = ts
            command = parse(self.bot, m, bound_threads=bound.keys())
            if command and -60 <= age(ts) <= MAX_AGE:
                batch.append((ts, *command, m.get("thread_ts") or ts))
                if hasattr(self.http, "add_reaction"):
                    with suppress(Exception):
                        self.http.add_reaction(self.channel, ts, "eyes")
        if Decimal(cursor) > Decimal(last):
            self.store.ingest(cursor, batch)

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
            line = (header + " " + snippet)[:3400]
            self.http.post(self.channel, None, line)
            self.store.set_thread_cursor(post["seq"])

    def _portal_base(self) -> str:
        return getattr(self.bot, "portal_base_url", None) or f"http://127.0.0.1:{os.environ.get('BOTHUB_PORT', '8091')}"

    def _ops_board_payload(self) -> tuple[str, list[dict]]:
        status = self.call("hub_status", {})
        jobs = self.call("hub_jobs", {"active": True})
        pending_decs = decisions.DecisionStore(self.home).list(status="pending", limit=10)
        dot_info = dotomation_bridge.subdots_status(self.home)
        owes_cnt = self.store.pending_owes()
        sup = autonomy.get_superkit(self.home, f"slack:{self.channel}")
        lines = [
            f"*Bot Hub Ops Board* · Superkit: `{'ON' if sup['enabled'] else 'OFF'}` · Owes: `{owes_cnt}`",
            "| Route | State | Note |",
            "| :--- | :--- | :--- |",
        ]
        for m in self.bot.models:
            if m == "auto":
                lines.append("| auto | ready | smart routing |")
                continue
            st = status.get(m, {})
            state = "paused" if st.get("paused") else ("ready" if st.get("configured") else "off")
            lines.append(f"| {m} | {state} | configured={st.get('configured')} |")
        active_list = jobs.get("jobs", []) if isinstance(jobs, dict) else []
        lines.append(f"Active Jobs: {len(active_list)} · Pending Decisions: {len(pending_decs)} · Dots: {', '.join(dot_info.get('dots_configured') or []) or 'none'}")
        rendered = formatting.render_gfm_tables("\n".join(lines))[:3400]
        page_info = portal.create_portal_page(
            self.home,
            "ops_board",
            "Bot Hub Live Ops Board",
            {"markdown": "\n".join(lines)},
            base_url=self._portal_base(),
        )
        purl = formatting.sanitize_evidence_url(page_info["url"])
        blocks: list[dict] = [{"type": "section", "text": {"type": "mrkdwn", "text": rendered[:2900]}}]
        if purl:
            blocks.append({"type": "actions", "elements": [{"type": "button", "text": {"type": "plain_text", "text": "Ops 포털 열기"}, "url": purl, "action_id": "bh_ops_portal"}]})
        return rendered, blocks

    def update_ops_board(self) -> dict:
        text, blocks = self._ops_board_payload()
        target_ch = getattr(self.bot, "ops_channel_id", None) or self.channel
        board_ts = self.store.get_meta("ops_board_ts")
        if board_ts and hasattr(self.http, "edit_message"):
            try:
                res = self.http.edit_message(target_ch, board_ts, text, blocks=blocks)
                return {"mode": "patched", "ts": res.get("ts", board_ts), "channel": target_ch, "text": text}
            except SlackError:
                pass
        if hasattr(self.http, "post_rich"):
            res = self.http.post_rich(target_ch, None, text, blocks=blocks)
        else:
            res = self.http.post(target_ch, None, text)
        if isinstance(res, dict) and ident(res.get("ts")):
            self.store.set_meta("ops_board_ts", res["ts"])
        return {"mode": "created", "ts": res.get("ts"), "channel": target_ch, "text": text}

    def handle_interaction(self, payload: dict) -> dict:
        """Process Slack Block Kit interactive payload with owner governance."""
        user_id = (payload.get("user") or {}).get("id") or ""
        ch_id = (payload.get("channel") or {}).get("id") or self.channel
        msg_ts = (payload.get("message") or {}).get("ts") or ""
        actions = payload.get("actions") or []
        act = actions[0] if actions else {}
        action_id = str(act.get("action_id") or "")

        if str(user_id) != self.bot.owner_id:
            ep = decisions.ephemeral_owner_only("slack")
            if hasattr(self.http, "post_ephemeral") and user_id:
                with suppress(Exception):
                    self.http.post_ephemeral(ch_id, user_id, ep["text"])
            return ep

        if action_id.startswith("bh_dec:"):
            parts_id = action_id.split(":", 2)
            dec_id = parts_id[1] if len(parts_id) > 1 else ""
            choice = act.get("value") or (parts_id[2] if len(parts_id) > 2 else "")
            try:
                settled = decisions.DecisionStore(self.home).answer(
                    dec_id, choice, actor_id=user_id, owner_id=self.bot.owner_id, source="slack_button"
                )
                txt = f":white_check_mark: 결정 완료: *{settled['title']}* → `{choice}`"
                if msg_ts and hasattr(self.http, "edit_message"):
                    with suppress(Exception):
                        self.http.edit_message(ch_id, msg_ts, txt, blocks=[])
                return {"response_type": "ephemeral", "text": txt}
            except Problem as exc:
                return {"response_type": "ephemeral", "text": HINTS.get(exc.code, exc.code)}
        if action_id.startswith("bh_dot_undo:"):
            _, alias, bid = (action_id.split(":", 2) + ["", ""])[:3]
            try:
                restored = dotomation_bridge.restore_dot_instructions(
                    self.home, alias, bid or None, sync_aside=False, author="slack_undo"
                )
                txt = f":leftwards_arrow_with_hook: Dot `{restored['alias']}` 개인 지침을 백업 `{restored['restored_from']}`으로 복원했습니다."
                if msg_ts and hasattr(self.http, "edit_message"):
                    with suppress(Exception):
                        self.http.edit_message(ch_id, msg_ts, txt, blocks=[])
                return {"response_type": "ephemeral", "text": txt}
            except Problem as exc:
                return {"response_type": "ephemeral", "text": HINTS.get(exc.code, exc.code)}
        return {"response_type": "ephemeral", "text": "처리됨"}

    def reply(self, row, text):
        require(isinstance(text, str) and 0 < len(text.encode()) <= 65536 and text.strip(),
                "slack_empty_result")
        if self.bot.token in text:
            text = "보호된 인증 정보가 포함된 응답을 차단했습니다."
        self.store.move(row, "reply", prompt=None, output=text)

    def _submit_special(self, row) -> bool:
        model = row["model"]
        prompt = row["prompt"] or ""
        if model == "help":
            example = ("멘션 뒤에 " + "/".join(self.bot.models) + " 중 하나와 요청을 적으세요."
                       if len(self.bot.models) > 1 else "멘션 뒤에 " + self.bot.models[0] + "에 보낼 요청을 적으세요.")
            return self.reply(row, (prompt + "\n" + example + " · status · threads · steer · dot · board · page · ask · approve · decide · superkit · memory").strip()) or True
        if model == "status":
            status = self.call("hub_status", {})
            lines = []
            for name in self.bot.models:
                if name == "auto":
                    lines.append("auto · 스마트 라우팅 사용 가능")
                    continue
                item = status.get(name)
                if item is None:
                    continue
                check = "꺼짐" if not item["configured"] else ("일시 정지" if item["paused"] else "설정됨")
                if name == "duet" and check == "설정됨":
                    check += " · 전송 전 과금 정책 검사, 기본 차단"
                lines.append(name + " · " + check)
            return self.reply(row, "\n".join(lines) + "\n서버 설정 기준입니다. 로그인과 한도는 별도로 확인하세요.") or True
        if model == "threads":
            listed = self.call("hub_thread_read", {})
            rows = listed.get("threads", [])
            if not rows:
                return self.reply(row, "열린 공유 스레드가 없습니다.") or True
            lines = [f"{t['id']}  {t['title']}  (멤버: {', '.join(t['members'])}, 글 {t['posts']})" for t in rows[:15]]
            return self.reply(row, "\n".join(lines)) or True
        if model == "steer":
            tid, text = prompt.split("\n", 1)
            try:
                res = self.call("hub_thread_post", {"thread": tid, "text": text, "key": self.key(row["mid"])})
            except Problem as exc:
                if exc.code in SAFE_ERRORS or exc.code in HINTS:
                    return self.reply(row, SAFE_ERRORS.get(exc.code, HINTS[exc.code])) or True
                self.store.move(row, "held", prompt=None, error="hub_submission_unconfirmed")
                return True
            return self.reply(row, f"스레드 {tid[:8]}에 소유자 지침 #{res['seq']} 을 기록했습니다 (hop 초기화).") or True
        if model == "dot":
            sync_live = "--live" in prompt
            clean_p = prompt.replace("--live", "").strip()
            try:
                res = dotomation_bridge.dot_command(self.home, clean_p, author="slack_owner", sync_aside=sync_live)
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
                    "blocks": [
                        {"type": "section", "text": {"type": "mrkdwn", "text": f"*Dot `{res['alias']}`* 백업 ID `{bid}`"}},
                        {"type": "actions", "elements": [{"type": "button", "text": {"type": "plain_text", "text": "되돌리기 (Undo)"},
                                                          "action_id": f"bh_dot_undo:{res['alias']}:{bid}"[:255], "value": bid}]}
                    ]
                })
            verb = "복원" if res.get("mode") == "restore" else "갱신"
            msg = (f"[Dot `{res['alias']}` {verb} 완료 · state={res['sync_state']} · rule={'보존' if res['has_rule_block'] else '미포함'}]\n"
                   f"backup_id={bid}\n{res['personal_text'] or '(개인 지침 비움)'}")
            return self.reply(row, msg) or True
        if model == "board":
            info = self.update_ops_board()
            return self.reply(row, f"#ops 라이브 보드를 {info['mode']} 했습니다 (ts={info['ts']}).\n{info['text'][:2000]}") or True
        if model == "page":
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
                    "blocks": [{"type": "actions", "elements": [{"type": "button", "text": {"type": "plain_text", "text": "포털 / VM 열기"}, "url": purl, "action_id": "bh_vm_open"}]}]
                })
            return self.reply(row, f"웹 포털 페이지를 생성했습니다:\n{page_info['url']}") or True
        if model in ("ask", "approve"):
            store = decisions.DecisionStore(self.home)
            form = decisions.parse_ask_form(prompt)
            if model == "approve":
                title, _, detail = prompt.partition("|")
                dec = store.create_approval(title.strip() or "승인 요청", detail.strip() or title.strip() or "실행 승인",
                                            owner_id=self.bot.owner_id, platform="slack", channel_id=self.channel,
                                            portal_base_url=self._portal_base())
            elif form:
                dec = store.create(form["title"], form["questions"], summary=form["summary"], tier=form["tier"],
                                   owner_id=self.bot.owner_id, platform="slack", channel_id=self.channel,
                                   portal_base_url=self._portal_base(), default_option=form["default_option"])
            else:
                parts_q = [p.strip() for p in prompt.split("|") if p.strip()]
                qtitle = parts_q[0] if parts_q else "확인 요청"
                opts = parts_q[1:] if len(parts_q) > 1 else ["Approve", "Reject"]
                dec = store.create(qtitle, [{"id": "choice", "label": qtitle, "type": "choice", "options": opts}],
                                   owner_id=self.bot.owner_id, platform="slack", channel_id=self.channel,
                                   portal_base_url=self._portal_base())
            blks = decisions.slack_blocks(dec)
            if blks:
                self.store.set_rich(row["mid"], {"blocks": blks})
            return self.reply(row, f"[{dec['kind'].upper()} · `{dec['id'][:8]}` · tier={dec['tier']}]\n{dec['title']}\nPortal: {dec['portal_url']}") or True
        if model == "decide":
            tokens = prompt.split(maxsplit=2)
            store = decisions.DecisionStore(self.home)
            if len(tokens) == 1:
                items = store.list(status="pending", limit=10)
                if not items:
                    return self.reply(row, "대기 중인 결정이 없습니다.") or True
                return self.reply(row, "\n".join(f"- `{d['id'][:8]}` ({d['tier']}): {d['title']} · {d['portal_url']}" for d in items)) or True
            if len(tokens) < 3:
                return self.reply(row, "사용법: `@Bot decide <id_or_prefix> <선택값>`") or True
            target = next((d for d in store.list(status="pending", limit=50) if d["id"].startswith(tokens[1])), None)
            if not target:
                return self.reply(row, HINTS["decision_not_found"]) or True
            try:
                settled = store.answer(target["id"], tokens[2], actor_id=self.bot.owner_id, owner_id=self.bot.owner_id, source="slack_cmd")
                return self.reply(row, f"✅ 결정 완료 (`{settled['id'][:8]}`): {settled['title']} -> `{settled['answers']}`") or True
            except Problem as exc:
                return self.reply(row, HINTS.get(exc.code, exc.code)) or True
        if model == "superkit":
            arg = prompt.strip().lower()
            scope = f"slack:{self.channel}"
            if arg in ("on", "enable", "1", "true"):
                res = autonomy.set_superkit(self.home, True, scope=scope)
            elif arg in ("off", "disable", "0", "false"):
                res = autonomy.set_superkit(self.home, False, scope=scope)
            else:
                res = autonomy.get_superkit(self.home, scope=scope)
            return self.reply(row, f"Superkit 자율 실행: `{'ON' if res['enabled'] else 'OFF'}` (max_steps={res['max_steps']}, scope={scope})") or True
        if model == "thread_ctrl":
            sub, _, arg = prompt.partition(" ")
            sub = sub.lower()
            arg = arg.strip()
            _, src_ts = self.store.get_rich(row["mid"])
            if sub in ("done", "working"):
                target_ts = arg if ident(arg) else (src_ts or row["mid"])
                if hasattr(self.http, "add_reaction"):
                    with suppress(Exception):
                        self.http.add_reaction(self.channel, target_ts, "white_check_mark" if sub == "done" else "hammer_and_wrench")
                return self.reply(row, f"스레드 `{target_ts}` 상태를 `{sub}` 으로 표시했습니다.") or True
            if sub == "open":
                parts_o = arg.split(maxsplit=1)
                if len(parts_o) != 2:
                    return self.reply(row, "사용법: `@Bot thread open <멤버1,멤버2> <제목>` (예: `@Bot thread open muse,duet 아키텍처 점검`)") or True
                members = [NAMES.get(m.strip().lower(), m.strip().lower()) for m in parts_o[0].split(",") if m.strip()]
                try:
                    opened = self.call("hub_thread_open", {"title": parts_o[1][:120], "members": members})
                except Problem as exc:
                    return self.reply(row, SAFE_ERRORS.get(exc.code, HINTS.get(exc.code, exc.code))) or True
                tid = opened["id"]
                return self.reply(row, f"공유 스레드 `{tid}` 를 열었습니다 (멤버: {', '.join(opened['members'])}).\n후속 진행: `@Bot round {tid[:8]} <질문>` 또는 `@Bot steer {tid} <지침>`") or True
            if sub == "bind":
                parts_b = arg.split()
                if len(parts_b) == 2 and ident(parts_b[0]) and UUID.fullmatch(parts_b[1]):
                    bm = self._bound_map()
                    bm[parts_b[0]] = parts_b[1]
                    self._set_bound_map(bm)
                    return self.reply(row, f"Slack 스레드 `{parts_b[0]}`을 허브 스레드 `{parts_b[1][:8]}`에 바인딩했습니다.") or True
            return self.reply(row, "사용법: `@Bot thread open <멤버,멤버> <제목>` · `@Bot thread done|working [thread_ts]` · `@Bot thread bind <thread_ts> <hub_thread_uuid>`") or True
        if model in ("discuss", "round"):
            parts_d = prompt.split(maxsplit=1)
            if len(parts_d) != 2:
                hint = ("사용법: `@Bot discuss <멤버1,멤버2> <주제>` (예: `@Bot discuss muse,duet 설계 비교`)"
                        if model == "discuss" else "사용법: `@Bot round <스레드UUID_또는_앞8자> <추가 질문>`")
                return self.reply(row, hint) or True
            if model == "discuss":
                members = [NAMES.get(m.strip().lower(), m.strip().lower()) for m in parts_d[0].split(",") if m.strip()]
                topic = parts_d[1].strip()
                try:
                    opened = self.call("hub_thread_open", {"title": topic[:120], "members": members})
                except Problem as exc:
                    return self.reply(row, SAFE_ERRORS.get(exc.code, HINTS.get(exc.code, exc.code))) or True
                tid = opened["id"]
                members = list(opened["members"])
            else:
                listed = self.call("hub_thread_read", {}).get("threads", [])
                matched = next((t for t in listed if t["id"].startswith(parts_d[0])), None)
                if not matched:
                    return self.reply(row, SAFE_ERRORS["thread_not_found"]) or True
                tid = matched["id"]
                members = list(matched["members"])
                topic = parts_d[1].strip()
            try:
                self.call("hub_thread_post", {"thread": tid, "text": topic, "key": f"{self.key(row['mid'])}.topic"})
            except Problem as exc:
                return self.reply(row, SAFE_ERRORS.get(exc.code, HINTS.get(exc.code, exc.code))) or True
            turns = [f"[공유 스레드 토론 `{tid[:8]}` · 멤버: {', '.join(members)}]"]
            for idx, m in enumerate(members[:6], 1):
                try:
                    job = self.call("hub_delegate", {
                        "key": f"{self.key(row['mid'])}.r{idx}",
                        "model": m,
                        "prompt": f"공유 스레드({tid[:8]})의 기존 대화를 보고 아래 주제에 대해 의견을 답하세요:\n{topic}",
                        "role": "worker",
                        "workspace": "none",
                        "thread": tid,
                        "share": True,
                        "ttl_seconds": 600,
                    })
                    for _ in range(2):
                        if job.get("state") in FINAL:
                            break
                        job = self.call("hub_result", {"id": job["id"], "wait": 25})
                    if job.get("state") == "completed":
                        turns.append(f"\n*[{m}]*\n{str(job.get('output') or '').strip()[:1500]}")
                    else:
                        turns.append(f"\n*[{m}]* 상태: `{job.get('state')}` (job `{job['id'][:8]}`)")
                except Problem as exc:
                    turns.append(f"\n*[{m}]* 생략: {SAFE_ERRORS.get(exc.code, HINTS.get(exc.code, exc.code))}")
            turns.append(f"\n계속 진행: `@Bot round {tid[:8]} <추가 질문>` · 개입: `@Bot steer {tid} <지침>`")
            return self.reply(row, "\n".join(turns)) or True
        if model == "memory_cmd":
            tokens = prompt.split(maxsplit=1)
            act = tokens[0].lower() if tokens else "recall"
            body_m = tokens[1] if len(tokens) == 2 else ""
            if act in ("retain", "save", "저장"):
                res = mnemopi_store.retain(self.home, "owner", body_m or "(empty)", kind="semantic",
                                           author_id="slack_owner", share_to_shared=True)
                return self.reply(row, f"🧠 기억 저장 완료 (`{res['id'][:8]}`)") or True
            q = body_m if act in ("recall", "search", "검색") else prompt
            res = mnemopi_store.recall(self.home, "owner", q or "*", limit=5, include_shared=True)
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
        if self._submit_special(row):
            return
        model = row["model"]
        require(model in self.bot.models, "slack_wrong_model")
        if self.bot.token in row["prompt"]:
            return self.reply(row, "인증 정보가 포함된 요청을 차단했습니다.")
        effective_prompt = row["prompt"]
        if self.channel_topic and getattr(self.bot, "topic_context", True):
            effective_prompt = f"[Channel Context: {self.channel_topic}]\n{effective_prompt}"
        bound = self._bound_map()
        _, src_ts = self.store.get_rich(row["mid"])
        target_thread = bound.get(src_ts) if src_ts else None

        if autonomy.get_superkit(self.home, f"slack:{self.channel}")["enabled"]:
            self.store.move(row, "submitting", fingerprint=fingerprint({"model": model, "prompt": effective_prompt}), prompt=None)
            res = autonomy.run_autonomous_step(
                self.home, self.call, model=model, prompt=effective_prompt,
                key_prefix=self.key(row["mid"]), scope=f"slack:{self.channel}",
                thread=target_thread, portal_base_url=self._portal_base(),
                owner_id=self.bot.owner_id, platform="slack", channel_id=self.channel,
            )
            if res.get("decision"):
                blks = decisions.slack_blocks(res["decision"])
                if blks:
                    self.store.set_rich(row["mid"], {"blocks": blks}, thread_ts=src_ts)
            return self.reply(row, res.get("output") or "(빈 결과)")

        request = {"model": model, "prompt": effective_prompt, "role": "worker", "workspace": "none",
                   "ttl_seconds": 1800}
        if target_thread:
            request["thread"] = target_thread
        self.store.move(row, "submitting", fingerprint=fingerprint(request), prompt=None)
        try:
            job = self.call("hub_delegate", {"key": self.key(row["mid"]), **request})
        except Problem as exc:
            if exc.code in SAFE_ERRORS:
                return self.reply(row, SAFE_ERRORS[exc.code])
            return self.store.move(row, "held", prompt=None, error="hub_submission_unconfirmed")
        self.validate_job(row, job)
        self.store.move(row, "waiting", prompt=None, job=job["id"])

    @staticmethod
    def validate_job(row, job):
        require(isinstance(job, dict) and job.get("sender") == "owner" and job.get("role") == "worker"
                and (row["model"] == "auto" or job.get("model") == row["model"])
                and job.get("workspace") == "none"
                and isinstance(job.get("id"), str) and re.fullmatch(
                    "[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", job["id"])
                and (not row["job"] or job["id"] == row["job"])
                and isinstance(job.get("state"), str)
                and job["state"] in FINAL | {"queued", "sending", "running"}, "slack_job_mismatch")

    def poll(self, row):
        job = self.call("hub_result", {"id": row["job"], "wait": 0})
        self.validate_job(row, job)
        if job["state"] == "completed":
            out_text = str(job.get("output") or "")
            ask_form = decisions.parse_ask_form(out_text)
            if ask_form:
                dec = decisions.DecisionStore(self.home).create(
                    ask_form["title"], ask_form["questions"], summary=ask_form["summary"],
                    tier=ask_form["tier"], author=row["model"], owner_id=self.bot.owner_id,
                    platform="slack", channel_id=self.channel, job_id=row["job"],
                    portal_base_url=self._portal_base(), default_option=ask_form["default_option"],
                )
                blks = decisions.slack_blocks(dec)
                if blks:
                    self.store.set_rich(row["mid"], {"blocks": blks})
                out_text = f"{out_text}\n\n[{dec['tier']} 결정 · Portal: {dec['portal_url']}]"
            done_u = decisions.extract_done_url(out_text)
            if done_u:
                pr = decisions.verify_proof_url(done_u)
                out_text += f"\n\n✅ Proof Verified ({pr['status_code']}, {pr['latency_ms']}ms): {pr['url']}" if pr["verified"] else f"\n\n⚠️ Proof Probe Failed ({pr['error']}): {pr['url']}"
            return self.reply(row, out_text)
        if job["state"] in FINAL:
            return self.reply(row, "처리 중단 · " + job["state"] + " · 같은 요청을 다시 보내기 전에 상태를 확인하세요.")
        self.store.move(row, "waiting")

    def post(self, row):
        chunks = parts(row["model"], row["output"])
        chunk = chunks[row["part"]]
        rich, src_ts = self.store.get_rich(row["mid"])
        thread_target = src_ts or row["mid"]
        self.store.move(row, "posting")
        try:
            if rich and row["part"] + 1 == len(chunks) and hasattr(self.http, "post_rich"):
                receipt = self.http.post_rich(self.channel, thread_target, chunk, blocks=rich.get("blocks"))
            else:
                receipt = self.http.post(self.channel, thread_target, chunk)
        except SlackError as exc:
            if exc.code == "slack_rate_limited" and not exc.uncertain:
                self.store.move(row, "reply")
            else:
                if exc.uncertain:
                    self.store.move(row, "held", error="unconfirmed_posting")
                else:
                    self.store.move(row, "held", error=exc.code)
            raise
        if not isinstance(receipt, dict) or not ident(receipt.get("ts")):
            return self.store.move(row, "held", error="unconfirmed_posting")
        self.store.move(row, "confirm", sent=receipt["ts"])

    def confirm(self, row, mid=None):
        sent = mid or row["sent"]
        require(ident(sent), "slack_missing_receipt")
        result = self.http.message(self.channel, sent)
        chunks = parts(row["model"], row["output"])
        _, src_ts = self.store.get_rich(row["mid"])
        expected_thread = src_ts or row["mid"]
        require(result.get("ts") == sent and result.get("text") == chunks[row["part"]]
                and result.get("thread_ts", expected_thread) == expected_thread, "slack_receipt_mismatch")
        if row["part"] + 1 == len(chunks):
            self.store.move(row, "done", sent=sent, output=None, error=None)
            self.store.settle_owe(row["mid"])
            if hasattr(self.http, "add_reaction"):
                with suppress(Exception):
                    self.http.add_reaction(self.channel, row["mid"], "white_check_mark")
        else:
            self.store.move(row, "reply", part=row["part"] + 1, sent=None, error=None)

    def key(self, mid):
        return "slack." + self.bot.bot_id + "." + mid

    def recover(self, hub, mid):
        require(ident(mid), "slack_invalid_id")
        with self.store.tx() as db:
            record = db.execute("SELECT * FROM events WHERE mid=? AND scope=?", (mid, self.store.scope)).fetchone()
        require(record and record["state"] == "held" and record["error"] in
                ("unconfirmed_submitting", "hub_submission_unconfirmed"), "slack_not_an_uncertain_submission")
        row = dict(record)
        with hub.tx(write=False) as db:
            matched = db.execute("SELECT * FROM jobs WHERE sender='owner' AND idem=? AND fingerprint=?",
                                 (digest(self.key(mid)), row["fingerprint"])).fetchone()
            require(matched, "slack_no_matching_job")
            job = visible(matched)
        self.validate_job(row, job)
        self.store.move(row, "waiting", error=None, job=job["id"])
        return {"recovered": True, "job": job["id"], "submitted": False}

    def reconcile(self, mid, sent):
        require(ident(mid) and ident(sent), "slack_invalid_id")
        with self.store.tx() as db:
            record = db.execute("SELECT * FROM events WHERE mid=? AND scope=?", (mid, self.store.scope)).fetchone()
        require(record and record["state"] == "held" and record["error"] == "unconfirmed_posting",
                "slack_not_an_uncertain_post")
        self.confirm(dict(record), sent)
        return {"verified": True, "message": mid, "receipt": sent}

    def tick_governance(self):
        if not (self.home / "decisions.sqlite3").exists():
            return
        res = decisions.DecisionStore(self.home).tick()
        for dec in res["auto_settled"]:
            with suppress(Exception):
                self.http.post(dec.get("channel_id") or self.channel, None,
                               f"⏱️ 180초 경과 자동 결정 (`{dec['id'][:8]}`): {dec['title']} -> `{dec['answers']}`")

    def process(self, stop=None):
        steps = (("queued", self.submit), ("waiting", self.poll), ("reply", self.post), ("confirm", self.confirm))
        for row in self.store.pull():
            try:
                for state, step in steps:
                    if stop is not None and stop.is_set():
                        return
                    if row["state"] == state:
                        step(row)
                        if state == "confirm":
                            return
            except SlackError as exc:
                if exc.code == "slack_not_found" and row["state"] == "confirm":
                    self.store.move(row, "held", error="reply_no_longer_visible")
                raise
            except Problem as exc:
                if exc.code == "connection_or_reply_unconfirmed" and row["state"] in ("queued", "waiting"):
                    raise
                self.store.move(row, "held", prompt=None, error="slack_validation_failed")
        with suppress(Exception):
            self.tick_governance()
        self.mirror()


def show(bot, event, **fields):
    hint = HINTS.get(event)
    print(json.dumps({"bot": bot.bot_id, "event": event, **({"message": hint} if hint else {}), **fields},
                     ensure_ascii=False), file=sys.stderr, flush=True)


def _read_app_token(folder: Path, bot) -> str | None:
    fname = getattr(bot, "app_token_file", None)
    if not fname:
        return None
    p = folder / fname
    if not p.is_file() or p.is_symlink():
        return None
    return p.read_text(encoding="ascii").strip()


def listen(bridge, stop, interval):
    ready = False
    delay = interval
    wake = threading.Event()
    sm = None
    folder = Path(bridge.store.path).parent
    app_token = _read_app_token(folder, bridge.bot)
    if getattr(bridge.bot, "gateway", False) and app_token and hasattr(bridge.http, "open_socket_url"):
        import ws_client

        def on_envelope(msg):
            mtype = msg.get("type")
            payload = msg.get("payload") or {}
            if mtype == "interactive":
                with suppress(Exception):
                    return bridge.handle_interaction(payload)
            wake.set()
            return None

        sm = ws_client.SlackSocketMode(app_token, on_envelope, http_client=bridge.http)
        threading.Thread(target=sm.run_forever, daemon=True, name="slack-sm-" + bridge.bot.bot_id[-6:]).start()
    try:
        while not stop.is_set():
            try:
                if not ready:
                    bridge.begin()
                    show(bridge.bot, "listening", models=bridge.bot.models, socket_mode=bool(sm))
                    ready = True
                if stop.is_set():
                    return
                bridge.scan()
                if not stop.is_set():
                    bridge.process(stop)
                delay = interval
            except SlackError as exc:
                if exc.code in ("slack_unauthorized", "slack_forbidden", "slack_invalid_token"):
                    show(bridge.bot, exc.code)
                    return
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
            if sm is not None:
                wake.wait(delay)
                wake.clear()
            else:
                stop.wait(delay)
    finally:
        if sm is not None:
            sm.stop()


def register(commands):
    sub = commands.add_parser("slack", help="개인 Slack 봇 연결, Socket Mode/Cataly 컨트롤 및 배달 확인")
    group = sub.add_subparsers(dest="action", required=True)
    for entry in ("setup", "guide", "doctor", "status"):
        group.add_parser(entry)
    run = group.add_parser("run", help="허용한 Slack 채널에서 새 소유자 멘션을 받습니다.")
    run.add_argument("--interval", type=int, default=3, choices=range(2, 61), metavar="SECONDS")
    run.add_argument("--mirror-threads", action="store_true", help="공유 스레드의 에이전트 대화를 읽기 전용으로 미러링합니다.")
    run.add_argument("--mirror-thread", help="특정 공유 스레드 UUID만 미러링합니다.")
    run.add_argument("--gateway", action="store_true", help="Slack Socket Mode를 우선 사용해 지연을 줄입니다.")
    recover = group.add_parser("recover", help="허브 기록에서 원본 요청을 찾아 결과 추적을 재개합니다.")
    recover.add_argument("bot_id")
    recover.add_argument("message_ts")
    rec = group.add_parser("reconcile", help="재전송 없이 답변 타임스탬프를 확인합니다.")
    for name in ("bot_id", "message_ts", "reply_ts"):
        rec.add_argument(name)


def execute(api, home, action, **args):
    if action == "guide":
        return slack_setup.guide()
    if action == "setup":
        return slack_setup.setup(home)
    bots = slack_setup.load(home)
    folder = home / "slack"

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
            http = SlackHTTP(bot.token)
            try:
                verify_bot(bot, http)
                messages = http.messages(bot.channel_id, limit=1)
                result.append({"bot": bot.bot_id, "identity_and_channel": True, "history_observed": bool(messages),
                               "configured_routes": [m for m in bot.models if m == "auto" or status.get(m, {}).get("configured")],
                               "gateway": bot.gateway, "write_tested": False, "inference_tested": False})
            except (Problem, SlackError) as exc:
                result.append({"bot": bot.bot_id, "error": exc.code,
                               **({"message": HINTS[exc.code]} if exc.code in HINTS else {})})
        return {"bots": result, "slack_checks_ok": all("error" not in row for row in result)}
    if action == "status":
        return {"bots": {bot.bot_id: Journal(folder, bot, False).summary()
                         if (folder / (bot.bot_id + ".sqlite3")).exists() else {"started": False} for bot in bots}}
    with api.exclusive(folder, "slack_already_running"):
        if action in ("recover", "reconcile"):
            bot = next((b for b in bots if b.bot_id == args["bot_id"]), None)
            require(bot is not None, "slack_unknown_bot")
            if action == "recover":
                hub, _, _ = api.load(home)
                return Bridge(bot, None, Journal(folder, bot), call, home=home).recover(hub, args["message_ts"])
            http = SlackHTTP(bot.token)
            try:
                verify_bot(bot, http)
                return Bridge(bot, http, Journal(folder, bot), call, home=home).reconcile(args["message_ts"], args["reply_ts"])
            except SlackError as exc:
                raise Problem(503, exc.code) from None
        call("hub_status", {})
        stop = threading.Event()
        threads = []
        for bot in bots:
            if args.get("gateway") and not bot.gateway:
                from dataclasses import replace
                bot = replace(bot, gateway=True)
            bridge = Bridge(bot, SlackHTTP(bot.token), Journal(folder, bot), call,
                            mirror_threads=bool(args.get("mirror_threads")),
                            mirror_thread=args.get("mirror_thread"), home=home)
            threads.append(threading.Thread(target=listen, args=(bridge, stop, args["interval"]), daemon=True))
        try:
            for t in threads:
                t.start()
            while any(t.is_alive() for t in threads):
                time.sleep(0.4)
            raise Problem(503, "slack_listeners_stopped")
        finally:
            stop.set()
            until = time.monotonic() + 22
            for t in threads:
                if t.ident is not None:
                    t.join(max(0, until - time.monotonic()))
