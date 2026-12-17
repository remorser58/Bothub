"""SQLite projections for shared rooms. Delivery is a view of the original note."""
from __future__ import annotations

import json
import sqlite3
from typing import Final, TypedDict

from bothub_native import native


SCHEMA: Final = (
    """CREATE TABLE IF NOT EXISTS addresses(
        seq INTEGER PRIMARY KEY, recipient TEXT, reply_to INTEGER,
        author TEXT NOT NULL, idem TEXT NOT NULL, UNIQUE(author,idem))""",
    "CREATE INDEX IF NOT EXISTS addressed ON addresses(recipient,seq)",
    """CREATE TRIGGER IF NOT EXISTS remove_address AFTER DELETE ON posts WHEN OLD.kind='note'
       BEGIN DELETE FROM addresses WHERE seq=OLD.seq; END""",
    "CREATE INDEX IF NOT EXISTS pending_by_room ON thread_jobs(thread) WHERE published=0",
    """CREATE TABLE IF NOT EXISTS thread_totals(
        thread TEXT PRIMARY KEY, total INTEGER NOT NULL, last_seq INTEGER NOT NULL) WITHOUT ROWID""",
    """CREATE TABLE IF NOT EXISTS thread_limits(
        thread TEXT PRIMARY KEY, max_hops INTEGER NOT NULL) WITHOUT ROWID""",
    """CREATE TABLE IF NOT EXISTS address_hops(
        seq INTEGER PRIMARY KEY, hops INTEGER NOT NULL) WITHOUT ROWID""",
    # Old hub versions append posts and delete whole threads. Maintain counts for those writers too.
    """CREATE TRIGGER IF NOT EXISTS count_post AFTER INSERT ON posts BEGIN
        INSERT INTO thread_totals VALUES(NEW.thread,1,NEW.seq)
        ON CONFLICT(thread) DO UPDATE SET total=total+1,last_seq=NEW.seq;
       END""",
    """CREATE TRIGGER IF NOT EXISTS forget_totals AFTER DELETE ON threads BEGIN
        DELETE FROM thread_totals WHERE thread=OLD.id;
        DELETE FROM thread_limits WHERE thread=OLD.id;
       END""",
    """CREATE TRIGGER IF NOT EXISTS forget_address_hops AFTER DELETE ON posts BEGIN
        DELETE FROM address_hops WHERE seq=OLD.seq;
       END""",
    """INSERT INTO thread_totals SELECT t.id,count(p.seq),coalesce(max(p.seq),0)
       FROM threads t LEFT JOIN posts p ON p.thread=t.id
       WHERE t.id NOT IN (SELECT thread FROM thread_totals) GROUP BY t.id""",
)


ROOMS: Final = """SELECT t.*, coalesce(n.total,0) AS total, coalesce(n.last_seq,0) AS last_seq,
    b.body AS brief, l.max_hops AS max_hops,
    (SELECT count(*) FROM thread_jobs j WHERE j.thread=t.id AND j.published=0) AS pending
    FROM threads t LEFT JOIN thread_totals n ON n.thread=t.id
    LEFT JOIN briefs b ON b.thread=t.id LEFT JOIN thread_limits l ON l.thread=t.id """


POSTS: Final = """SELECT p.*, a.recipient, a.reply_to, coalesce(h.hops,0) AS hops
    FROM posts p LEFT JOIN addresses a ON a.seq=p.seq LEFT JOIN address_hops h ON h.seq=p.seq """


class Page(TypedDict):
    posts: list[dict]
    next_after: int
    more: bool


def summary(row: sqlite3.Row, *, brief: bool = False) -> dict[str, str | int | list[str]]:
    info: dict[str, str | int | list[str]] = {
        k: row[k] for k in ("id", "title", "created_at", "updated_at", "last_seq", "pending")
    }
    info.update(members=json.loads(row["members"]), posts=row["total"], has_brief=row["brief"] is not None)
    if "max_hops" in row.keys() and row["max_hops"] is not None:
        info["max_hops"] = row["max_hops"]
    if brief and info["has_brief"]:
        info["brief"] = row["brief"]
    return info


def incoming(db: sqlite3.Connection, sender: str, cursor: tuple[int, int]) -> list[sqlite3.Row]:
    """Only messages addressed to this identity in rooms it still belongs to."""
    after, limit = cursor
    return db.execute("""SELECT p.*, a.recipient, a.reply_to, coalesce(h.hops,0) AS hops, l.max_hops AS limit_hops
        FROM addresses a
        JOIN posts p ON p.seq=a.seq JOIN threads t ON t.id=p.thread
        LEFT JOIN address_hops h ON h.seq=p.seq LEFT JOIN thread_limits l ON l.thread=t.id
        WHERE a.recipient=? AND a.seq>? AND (?='owner' OR instr(t.members,?)>0)
        ORDER BY a.seq LIMIT ?""", (sender, after, sender, json.dumps(sender), limit)).fetchall()


def page(rows: list[sqlite3.Row], after: int, *, inbox: bool, max_hops: int = 6) -> Page:
    # A page must fit even when embedded as a JSON string in an MCP response.
    from core import READ_BYTES, READ_POSTS

    posts, size = [], 0
    for row in rows[:READ_POSTS]:
        item = {k: row[k] for k in ("seq", "author", "kind")}
        item.update(text=row["body"], at=row["created_at"])
        item.update({k: row[k] for k in ("model", "job", "reply_to") if row[k] is not None})
        if row["recipient"] is not None:
            item["to"] = row["recipient"]
        keys = row.keys()
        if "hops" in keys and (row["recipient"] is not None or row["reply_to"] is not None):
            item["hops"] = row["hops"]
        if inbox:
            item["thread"] = row["thread"]
            limit = row["limit_hops"] if "limit_hops" in keys and row["limit_hops"] is not None else max_hops
            item["auto_wake_allowed"] = row["author"] == "owner" or item.get("hops", 0) < limit
        line = json.dumps(item, ensure_ascii=False)
        size += (native.quoted_size(line) if native is not None else len(json.dumps(line, ensure_ascii=False).encode())) + 1
        if posts and size > READ_BYTES:
            break
        posts.append(item)
    return {"posts": posts, "next_after": posts[-1]["seq"] if posts else after, "more": len(posts) < len(rows)}
