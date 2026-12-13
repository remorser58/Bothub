"""SQLite projections for shared rooms. Delivery is a view of the original note."""
from __future__ import annotations

import json
import sqlite3
from typing import Final, TypedDict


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
    # Old hub versions append posts and delete whole threads. Maintain counts for those writers too.
    """CREATE TRIGGER IF NOT EXISTS count_post AFTER INSERT ON posts BEGIN
        INSERT INTO thread_totals VALUES(NEW.thread,1,NEW.seq)
        ON CONFLICT(thread) DO UPDATE SET total=total+1,last_seq=NEW.seq;
       END""",
    """CREATE TRIGGER IF NOT EXISTS forget_totals AFTER DELETE ON threads BEGIN
        DELETE FROM thread_totals WHERE thread=OLD.id;
       END""",
    """INSERT INTO thread_totals SELECT t.id,count(p.seq),coalesce(max(p.seq),0)
       FROM threads t LEFT JOIN posts p ON p.thread=t.id
       WHERE t.id NOT IN (SELECT thread FROM thread_totals) GROUP BY t.id""",
)


ROOMS: Final = """SELECT t.*, coalesce(n.total,0) AS total, coalesce(n.last_seq,0) AS last_seq,
    b.body AS brief, (SELECT count(*) FROM thread_jobs j WHERE j.thread=t.id AND j.published=0) AS pending
    FROM threads t LEFT JOIN thread_totals n ON n.thread=t.id LEFT JOIN briefs b ON b.thread=t.id """


POSTS: Final = """SELECT p.*, a.recipient, a.reply_to FROM posts p LEFT JOIN addresses a ON a.seq=p.seq """


class Page(TypedDict):
    posts: list[dict]
    next_after: int
    more: bool


def summary(row: sqlite3.Row, *, brief: bool = False) -> dict[str, str | int | list[str]]:
    info = {k: row[k] for k in ("id", "title", "created_at", "updated_at", "last_seq", "pending")}
    info.update(members=json.loads(row["members"]), posts=row["total"], has_brief=row["brief"] is not None)
    if brief and info["has_brief"]:
        info["brief"] = row["brief"]
    return info


def incoming(db: sqlite3.Connection, sender: str, cursor: tuple[int, int]) -> list[sqlite3.Row]:
    """Only messages addressed to this identity in rooms it still belongs to."""
    after, limit = cursor
    return db.execute("""SELECT p.*, a.recipient, a.reply_to FROM addresses a
        JOIN posts p ON p.seq=a.seq JOIN threads t ON t.id=p.thread
        WHERE a.recipient=? AND a.seq>? AND (?='owner' OR instr(t.members,?)>0)
        ORDER BY a.seq LIMIT ?""", (sender, after, sender, json.dumps(sender), limit)).fetchall()


def page(rows: list[sqlite3.Row], after: int, *, inbox: bool) -> Page:
    # A page must fit even when embedded as a JSON string in an MCP response.
    from core import READ_BYTES, READ_POSTS

    posts, size = [], 0
    for row in rows[:READ_POSTS]:
        item = {k: row[k] for k in ("seq", "author", "kind")}
        item.update(text=row["body"], at=row["created_at"])
        item.update({k: row[k] for k in ("model", "job", "reply_to") if row[k] is not None})
        if row["recipient"] is not None:
            item["to"] = row["recipient"]
        if inbox:
            item["thread"] = row["thread"]
        size += len(json.dumps(json.dumps(item, ensure_ascii=False), ensure_ascii=False).encode()) + 1
        if posts and size > READ_BYTES:
            break
        posts.append(item)
    return {"posts": posts, "next_after": posts[-1]["seq"] if posts else after, "more": len(posts) < len(rows)}
