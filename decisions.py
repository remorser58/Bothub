"""Cataly ASK form parser, owner/routine governance, Approval & Proof cards, and Discord/Slack renderers."""
from __future__ import annotations

import json
import os
import re
import sqlite3
import stat
import threading
import time
import urllib.error
import urllib.request
import uuid
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Any, Iterator, Optional

from core import Problem, require
from formatting import sanitize_evidence_url
import sqlite_session

DECISION_ID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z")
_COMMENT_FORM_RE = re.compile(r"<!--\s*(?:bothub-form|cataly-ask)\s+(\{.*?\})\s*-->", re.DOTALL)
_TAG_ASK_RE = re.compile(r"<bothub-ask(?:\s+([^>]*))?>(.*?)</bothub-ask>", re.DOTALL | re.IGNORECASE)
_ATTR_RE = re.compile(r'(\w+)\s*=\s*"([^"]*)"')
_DONE_URL_RE = re.compile(r"(?im)^\s*Done\s*=\s*url\s+(\S+)")

WARN_SECONDS = 60
AUTO_DECIDE_SECONDS = 180
_TIMED_DECISIONS = "status='pending' AND (warned_60s_at IS NULL OR tier='routine')"
_SCHEMA_LOCK = threading.Lock()


def parse_ask_form(text: str) -> Optional[dict[str, Any]]:
    """Parse Cataly <!--bothub-form {...}--> or <bothub-ask ...> interactive form markup."""
    if not isinstance(text, str) or not text:
        return None
    raw_obj: Optional[dict[str, Any]] = None
    cm = _COMMENT_FORM_RE.search(text)
    if cm:
        try:
            doc = json.loads(cm.group(1))
            if isinstance(doc, dict):
                raw_obj = doc
        except ValueError:
            raw_obj = None
    if raw_obj is None:
        tm = _TAG_ASK_RE.search(text)
        if tm:
            attrs = dict(_ATTR_RE.findall(tm.group(1) or ""))
            body = tm.group(2).strip()
            try:
                inner = json.loads(body) if body.startswith("{") else {}
            except ValueError:
                inner = {}
            if isinstance(inner, dict) and inner.get("questions"):
                raw_obj = {**attrs, **inner}
            else:
                opts = [ln.lstrip("-* ").strip() for ln in body.splitlines() if ln.strip()]
                raw_obj = {
                    "title": attrs.get("title") or "확인이 필요합니다",
                    "tier": attrs.get("tier") or "owner",
                    "default": attrs.get("default"),
                    "questions": [{
                        "id": "choice",
                        "label": attrs.get("prompt") or attrs.get("title") or "선택하세요",
                        "type": "choice" if opts else "textarea",
                        "options": opts,
                    }],
                }
    if not raw_obj:
        return None
    tier = str(raw_obj.get("tier") or "owner").lower()
    if tier not in ("owner", "routine"):
        tier = "owner"
    questions = raw_obj.get("questions")
    if not isinstance(questions, list) or not questions:
        opts = raw_obj.get("options") if isinstance(raw_obj.get("options"), list) else []
        questions = [{"id": "choice", "label": str(raw_obj.get("prompt") or raw_obj.get("title") or "선택"), "type": "choice" if opts else "textarea", "options": opts}]
    norm_qs = []
    for idx, q in enumerate(questions[:12]):
        if not isinstance(q, dict):
            continue
        qtype = str(q.get("type") or ("choice" if q.get("options") else "textarea"))
        opts = [str(o)[:80] for o in (q.get("options") or [])][:25]
        norm_qs.append({
            "id": str(q.get("id") or f"q{idx}")[:32],
            "label": str(q.get("label") or f"질문 {idx + 1}")[:240],
            "type": qtype,
            "options": opts,
            "secret": bool(q.get("secret")) or qtype == "password",
            "default": q.get("default"),
        })
    if not norm_qs:
        return None
    needs_portal = (
        len(norm_qs) > 1
        or any(q["secret"] or q["type"] in ("textarea", "password", "text") or len(q["options"]) > 5 for q in norm_qs)
    )
    return {
        "title": str(raw_obj.get("title") or "확인이 필요합니다")[:200],
        "summary": str(raw_obj.get("summary") or "")[:1200],
        "tier": tier,
        "default_option": raw_obj.get("default") or (norm_qs[0]["options"][0] if norm_qs[0]["options"] else None),
        "questions": norm_qs,
        "needs_portal": needs_portal,
    }


def extract_done_url(text: str) -> Optional[str]:
    """Extract and sanitize `Done = url <...>` completion evidence URL."""
    if not isinstance(text, str):
        return None
    m = _DONE_URL_RE.search(text)
    return sanitize_evidence_url(m.group(1)) if m else None


def verify_proof_url(url: str, *, expect_status: int = 200, timeout: float = 4.0) -> dict[str, Any]:
    """Probe a declared `Done = url` HTTP endpoint live before marking work verified."""
    from urllib.parse import urlsplit
    clean = sanitize_evidence_url(url)
    if not clean:
        return {"verified": False, "url": url, "status_code": None, "latency_ms": 0.0, "error": "invalid_request"}
    t0 = time.monotonic()
    req = urllib.request.Request(clean, method="GET", headers={"User-Agent": "bothub-proof-probe/1.0"})
    host = (urlsplit(clean).hostname or "").lower()
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({})) if host in ("127.0.0.1", "localhost", "::1") else urllib.request.build_opener()
    try:
        with opener.open(req, timeout=timeout) as resp:
            code = int(getattr(resp, "status", 200))
            ms = round((time.monotonic() - t0) * 1000, 1)
            return {
                "verified": code == expect_status,
                "url": clean,
                "status_code": code,
                "latency_ms": ms,
                "error": None if code == expect_status else f"unexpected_status_{code}",
            }
    except urllib.error.HTTPError as exc:
        ms = round((time.monotonic() - t0) * 1000, 1)
        return {"verified": False, "url": clean, "status_code": int(exc.code), "latency_ms": ms, "error": f"http_{exc.code}"}
    except Exception as exc:
        ms = round((time.monotonic() - t0) * 1000, 1)
        return {"verified": False, "url": clean, "status_code": None, "latency_ms": ms, "error": exc.__class__.__name__}


class DecisionStore:
    """Owner-private SQLite WAL governance store for interactive decisions and approvals."""

    def __init__(self, home: Path):
        self.home = Path(home)
        self.home.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(self.home, 0o700)
        self.path = self.home / "decisions.sqlite3"
        # Another listener may have created the file. Validate the actual winner below.
        with suppress(FileExistsError):
            self.path.touch(mode=0o600, exist_ok=False)
        st = self.path.lstat()
        require(stat.S_ISREG(st.st_mode) and st.st_uid == os.getuid() and st.st_nlink == 1, "invalid_decision_id")
        os.chmod(self.path, 0o600)
        self.inode = (st.st_dev, st.st_ino)
        # Simultaneous WAL conversions can return SQLITE_BUSY without waiting for the timeout.
        with _SCHEMA_LOCK, self.tx() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA busy_timeout=5000")
            db.execute("""CREATE TABLE IF NOT EXISTS decisions (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                summary TEXT NOT NULL,
                tier TEXT NOT NULL,
                kind TEXT NOT NULL,
                status TEXT NOT NULL,
                questions_json TEXT NOT NULL,
                answers_json TEXT,
                default_option TEXT,
                author TEXT NOT NULL,
                owner_id TEXT,
                actor_id TEXT,
                platform TEXT,
                channel_id TEXT,
                thread_id TEXT,
                job_id TEXT,
                portal_token TEXT,
                portal_url TEXT,
                created_at INTEGER NOT NULL,
                warned_60s_at INTEGER,
                settled_at INTEGER,
                source TEXT
            )""")
            db.execute("CREATE INDEX IF NOT EXISTS decision_timers ON decisions(created_at) WHERE " + _TIMED_DECISIONS)

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        require(sqlite_session.private_file(self.path, self.inode), "decision_not_found")
        with sqlite_session.transaction(self.path, self.inode) as db:
            yield db

    @staticmethod
    def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        d["questions"] = json.loads(d.pop("questions_json"))
        raw_ans = d.pop("answers_json")
        d["answers"] = json.loads(raw_ans) if raw_ans else None
        return d

    def create(
        self,
        title: str,
        questions: Optional[list[dict[str, Any]]] = None,
        *,
        summary: str = "",
        tier: str = "owner",
        kind: str = "ask",
        author: str = "owner",
        owner_id: Optional[str] = None,
        platform: Optional[str] = None,
        channel_id: Optional[str] = None,
        thread_id: Optional[str] = None,
        job_id: Optional[str] = None,
        portal_base_url: Optional[str] = None,
        default_option: Optional[str] = None,
        now: Optional[int] = None,
    ) -> dict[str, Any]:
        require(isinstance(title, str) and bool(title.strip()), "decision_invalid_answer")
        require(tier in ("owner", "routine") and kind in ("ask", "approval"), "decision_invalid_answer")
        qs = questions or [{"id": "choice", "label": title.strip(), "type": "choice", "options": ["Approve", "Reject"]}]
        needs_portal = len(qs) > 1 or any(bool(q.get("secret")) or q.get("type") in ("password", "textarea", "text") or len(q.get("options") or []) > 5 for q in qs)
        dec_id = str(uuid.uuid4())
        ts = int(now if now is not None else time.time())
        if default_option is None and tier == "routine":
            opts = qs[0].get("options") or []
            default_option = str(qs[0].get("default") or (opts[0] if opts else "Continue"))

        import portal
        page = portal.create_portal_page(
            self.home,
            "decision_form",
            title.strip()[:200],
            {
                "decision_id": dec_id,
                "tier": tier,
                "summary": summary[:1200],
                "questions": qs,
                "owner_id": owner_id,
            },
            base_url=portal_base_url,
        )
        with self.tx() as db:
            db.execute(
                """INSERT INTO decisions(id,title,summary,tier,kind,status,questions_json,answers_json,
                   default_option,author,owner_id,actor_id,platform,channel_id,thread_id,job_id,
                   portal_token,portal_url,created_at,warned_60s_at,settled_at,source)
                   VALUES(?,?,?,?,?,'pending',?,NULL,?,?,?,NULL,?,?,?,?,?,?,?,NULL,NULL,NULL)""",
                (
                    dec_id,
                    title.strip()[:200],
                    summary[:1200],
                    tier,
                    kind,
                    json.dumps(qs, ensure_ascii=False),
                    default_option,
                    author,
                    owner_id,
                    platform,
                    channel_id,
                    thread_id,
                    job_id,
                    page["token"],
                    page["url"],
                    ts,
                ),
            )
            row = db.execute("SELECT * FROM decisions WHERE id=?", (dec_id,)).fetchone()
        out = self._row_to_dict(row)
        out["needs_portal"] = needs_portal
        return out

    def create_approval(
        self,
        title: str,
        action_summary: str,
        *,
        command_preview: str = "",
        risk: str = "high",
        owner_id: Optional[str] = None,
        platform: Optional[str] = None,
        channel_id: Optional[str] = None,
        portal_base_url: Optional[str] = None,
    ) -> dict[str, Any]:
        """Create an owner-only pre-execution Approval decision card."""
        summary = f"[Risk: {risk}] {action_summary}"
        if command_preview:
            summary += f"\nCommand: {command_preview[:400]}"
        return self.create(
            title,
            [{"id": "approval", "label": action_summary, "type": "choice", "options": ["Approve", "Reject"]}],
            summary=summary,
            tier="owner",
            kind="approval",
            owner_id=owner_id,
            platform=platform,
            channel_id=channel_id,
            portal_base_url=portal_base_url,
        )

    def get(self, decision_id: str) -> dict[str, Any]:
        require(isinstance(decision_id, str) and bool(DECISION_ID_RE.fullmatch(decision_id)), "invalid_decision_id")
        with self.tx() as db:
            row = db.execute("SELECT * FROM decisions WHERE id=?", (decision_id,)).fetchone()
        require(row is not None, "decision_not_found", 404)
        return self._row_to_dict(row)

    def list(self, *, status: str = "all", limit: int = 30) -> list[dict[str, Any]]:
        require(status in ("all", "pending", "settled"), "invalid_query")
        sql = "SELECT * FROM decisions"
        args: tuple[Any, ...] = ()
        if status != "all":
            sql += " WHERE status=?"
            args = (status,)
        sql += " ORDER BY created_at DESC LIMIT ?"
        with self.tx() as db:
            rows = db.execute(sql, (*args, max(1, min(limit, 100)))).fetchall()
        return [self._row_to_dict(r) for r in rows]

    def answer(
        self,
        decision_id: str,
        answers: Any,
        *,
        actor_id: str,
        owner_id: Optional[str] = None,
        source: str = "api",
        secret_redacted: bool = False,
        now: Optional[int] = None,
    ) -> dict[str, Any]:
        require(isinstance(decision_id, str) and bool(DECISION_ID_RE.fullmatch(decision_id)), "invalid_decision_id")
        with self.tx() as db:
            row = db.execute("SELECT * FROM decisions WHERE id=?", (decision_id,)).fetchone()
            require(row is not None, "decision_not_found", 404)
            expected_owner = row["owner_id"] or owner_id
            if row["tier"] == "owner" and expected_owner is not None:
                require(str(actor_id) == str(expected_owner), "decision_owner_only", 403)
            require(row["status"] == "pending", "decision_already_settled", 409)

            qs = json.loads(row["questions_json"])
            if isinstance(answers, str):
                norm: dict[str, str] = {qs[0]["id"]: answers.strip()}
            elif isinstance(answers, dict):
                norm = {str(k): str(v).strip() for k, v in answers.items()}
            else:
                raise Problem(400, "decision_invalid_answer")

            require(bool(norm), "decision_invalid_answer")
            sanitized: dict[str, str] = {}
            for q in qs:
                qid = str(q["id"])
                if qid not in norm and len(qs) == 1 and "choice" in norm:
                    val = norm["choice"]
                else:
                    val = norm.get(qid, "")
                if q.get("secret") or q.get("type") == "password":
                    sanitized[qid] = "[REDACTED]"
                    continue
                opts = q.get("options") or []
                if opts and q.get("type") in ("choice", "select"):
                    require(val in opts, "decision_invalid_answer")
                else:
                    require(bool(val), "decision_invalid_answer")
                sanitized[qid] = val

            ts = int(now if now is not None else time.time())
            changed = db.execute(
                """UPDATE decisions SET status='settled', answers_json=?, actor_id=?, settled_at=?, source=?
                   WHERE id=? AND status='pending'""",
                (json.dumps(sanitized, ensure_ascii=False), str(actor_id), ts, source, decision_id),
            ).rowcount
            require(changed == 1, "decision_already_settled", 409)
            updated = db.execute("SELECT * FROM decisions WHERE id=?", (decision_id,)).fetchone()

        result = self._row_to_dict(updated)
        result["secret_redacted"] = bool(secret_redacted)
        if (self.home / "memories").is_dir():
            try:
                import mnemopi_store
                mnemopi_store.retain(
                    self.home,
                    "owner",
                    f"[decision:{decision_id[:8]}] {result['title']} -> {json.dumps(sanitized, ensure_ascii=False)}",
                    kind="semantic",
                    importance=0.7,
                    author_id=str(actor_id),
                    tags=["decision", result["tier"]],
                    share_to_shared=result["platform"] != "discord",
                )
            except Exception:
                pass
        return result

    def tick(self, *, now: Optional[int] = None) -> dict[str, list[dict[str, Any]]]:
        """Evaluate 60s reminder milestones and 180s auto-decisions for `routine` items."""
        ts = int(now if now is not None else time.time())
        warned: list[dict[str, Any]] = []
        auto_settled: list[dict[str, Any]] = []
        with self.tx() as db:
            pending = db.execute("SELECT * FROM decisions WHERE " + _TIMED_DECISIONS +
                                 " AND created_at<=? ORDER BY created_at",
                                 (ts - min(WARN_SECONDS, AUTO_DECIDE_SECONDS),)).fetchall()
            for r in pending:
                age = ts - int(r["created_at"])
                if r["warned_60s_at"] is None and age >= WARN_SECONDS:
                    changed = db.execute("""UPDATE decisions SET warned_60s_at=?
                        WHERE id=? AND status='pending' AND warned_60s_at IS NULL""", (ts, r["id"])).rowcount
                    if changed:
                        warned.append(self._row_to_dict(db.execute("SELECT * FROM decisions WHERE id=?", (r["id"],)).fetchone()))
                if r["tier"] == "routine" and age >= AUTO_DECIDE_SECONDS:
                    qs = json.loads(r["questions_json"])
                    default_opt = r["default_option"] or (qs[0]["options"][0] if qs and qs[0].get("options") else "Continue")
                    ans = {qs[0]["id"]: default_opt}
                    cnt = db.execute(
                        """UPDATE decisions SET status='settled', answers_json=?, actor_id='auto_180s', settled_at=?, source='governance_timeout'
                           WHERE id=? AND status='pending'""",
                        (json.dumps(ans, ensure_ascii=False), ts, r["id"]),
                    ).rowcount
                    if cnt == 1:
                        auto_settled.append(self._row_to_dict(db.execute("SELECT * FROM decisions WHERE id=?", (r["id"],)).fetchone()))
        return {"warned": warned, "auto_settled": auto_settled}


def discord_components(decision: dict[str, Any]) -> list[dict[str, Any]]:
    """Build Discord Action Row buttons + Portal link button for a decision or approval card."""
    rows: list[dict[str, Any]] = []
    qs = decision.get("questions") or []
    buttons: list[dict[str, Any]] = []
    if decision.get("status") == "pending" and qs and len(qs) == 1 and not qs[0].get("secret"):
        opts = (qs[0].get("options") or [])[:4]
        for idx, opt in enumerate(opts):
            style = 3 if opt.lower() in ("approve", "yes", "ok", "confirm") else (4 if opt.lower() in ("reject", "deny", "no", "cancel") else (1 if idx == 0 else 2))
            buttons.append({
                "type": 2,
                "style": style,
                "label": str(opt)[:80],
                "custom_id": f"bh_dec:{decision['id']}:{opt}"[:100],
            })
    purl = sanitize_evidence_url(str(decision.get("portal_url") or ""))
    if purl:
        buttons.append({"type": 2, "style": 5, "label": "웹 포털에서 열기", "url": purl})
    if buttons:
        rows.append({"type": 1, "components": buttons[:5]})
    return rows


def slack_blocks(decision: dict[str, Any]) -> list[dict[str, Any]]:
    """Build Slack Block Kit section + interactive action buttons + Portal URL button."""
    status_label = "대기 중" if decision.get("status") == "pending" else f"완료 ({decision.get('answers')})"
    blocks: list[dict[str, Any]] = [{
        "type": "section",
        "text": {
            "type": "mrkdwn",
            "text": f"*{decision['title']}* (`{decision['tier']}` · `{status_label}`)\n{decision.get('summary') or ''}".strip(),
        },
    }]
    elements: list[dict[str, Any]] = []
    qs = decision.get("questions") or []
    if decision.get("status") == "pending" and qs and len(qs) == 1 and not qs[0].get("secret"):
        for opt in (qs[0].get("options") or [])[:4]:
            btn: dict[str, Any] = {
                "type": "button",
                "text": {"type": "plain_text", "text": str(opt)[:75]},
                "action_id": f"bh_dec:{decision['id']}:{opt}"[:255],
                "value": str(opt)[:2000],
            }
            if opt.lower() in ("approve", "yes", "confirm"):
                btn["style"] = "primary"
            elif opt.lower() in ("reject", "deny", "cancel"):
                btn["style"] = "danger"
            elements.append(btn)
    purl = sanitize_evidence_url(str(decision.get("portal_url") or ""))
    if purl:
        elements.append({
            "type": "button",
            "text": {"type": "plain_text", "text": "웹 포털 열기"},
            "url": purl,
            "action_id": f"bh_portal:{decision['id']}",
        })
    if elements:
        blocks.append({"type": "actions", "elements": elements[:5]})
    return blocks


def ephemeral_owner_only(platform: str) -> dict[str, Any]:
    """Return immediate non-owner ephemeral rejection payload for Discord or Slack."""
    if platform == "discord":
        return {"type": 4, "data": {"content": "소유자만 결정하거나 되돌릴 수 있습니다.", "flags": 64}}
    return {"response_type": "ephemeral", "text": "소유자만 결정하거나 되돌릴 수 있습니다."}
