"""Capability-token Web Portal for complex decisions, live #ops board, artifact previews, and VM links."""
from __future__ import annotations

import hmac
import html
import json
import os
import re
import secrets
import stat
import time
from pathlib import Path
from typing import Any, Optional

from core import Problem, require
from formatting import sanitize_evidence_url

TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{24,80}\Z", re.ASCII)
VALID_KINDS = ("decision_form", "ops_board", "artifact_preview", "vm_links")
MAX_PAGE_BYTES = 131072
SECURITY_HEADERS = {
    "Content-Type": "text/html; charset=utf-8",
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
}

_CSS = """
:root{--bg:#0d1117;--card:#161b22;--border:#30363d;--fg:#e6edf3;--muted:#8b949e;--accent:#58a6ff;--ok:#3fb950;--warn:#d29922;}
*{box-sizing:border-box}
body{margin:0;padding:24px;font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif;background:var(--bg);color:var(--fg);line-height:1.55}
.wrap{max-width:780px;margin:0 auto}
.card{background:var(--card);border:1px solid var(--border);border-radius:12px;padding:20px;margin-bottom:16px}
h1{font-size:20px;margin:0 0 8px}
h2{font-size:15px;color:var(--accent);margin:0 0 10px}
.meta{font-size:12px;color:var(--muted);margin-bottom:16px}
label.opt{display:block;padding:8px 10px;margin:6px 0;border:1px solid var(--border);border-radius:8px;cursor:pointer}
input[type=text],input[type=password],textarea,select{width:100%;padding:10px;border:1px solid var(--border);border-radius:8px;background:#0d1117;color:var(--fg);font:inherit}
button,.btn{display:inline-block;padding:10px 16px;border:0;border-radius:8px;background:var(--accent);color:#0d1117;font-weight:600;text-decoration:none;cursor:pointer;margin-right:8px;margin-top:8px}
pre{background:#0d1117;border:1px solid var(--border);border-radius:8px;padding:12px;overflow-x:auto;font-size:13px;white-space:pre-wrap}
.badge{display:inline-block;padding:2px 8px;border-radius:999px;font-size:12px;border:1px solid var(--border)}
.ok{color:var(--ok);border-color:var(--ok)}
.warn{color:var(--warn);border-color:var(--warn)}
"""


def _portal_dir(home: Path) -> Path:
    folder = Path(home) / "portal"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(folder, 0o700)
    return folder


def _write_json(path: Path, data: dict[str, Any]) -> None:
    staged = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    fd = os.open(staged, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
        os.replace(staged, path)
    finally:
        if staged.exists():
            staged.unlink(missing_ok=True)


def _read_page(home: Path, token: str) -> tuple[Path, dict[str, Any]]:
    require(isinstance(token, str) and bool(TOKEN_RE.fullmatch(token)), "portal_token_not_found", 404)
    folder = _portal_dir(home)
    path = folder / f"{token}.json"
    require(path.exists() and not path.is_symlink(), "portal_token_not_found", 404)
    st = path.lstat()
    require(stat.S_ISREG(st.st_mode) and st.st_size <= MAX_PAGE_BYTES, "portal_token_not_found", 404)
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except ValueError:
        raise Problem(404, "portal_token_not_found") from None
    require(isinstance(doc, dict) and doc.get("token") == token, "portal_token_not_found", 404)
    if int(doc.get("expires_at", 0)) < int(time.time()):
        raise Problem(404, "portal_token_not_found")
    return path, doc


def create_portal_page(
    home: Path,
    kind: str,
    title: str,
    payload: dict[str, Any],
    *,
    ttl_seconds: int = 86400,
    base_url: Optional[str] = None,
) -> dict[str, Any]:
    """Create a 256-bit capability Web Portal page and return its token and URL."""
    require(kind in VALID_KINDS and isinstance(title, str) and isinstance(payload, dict), "portal_invalid_payload")
    require(isinstance(ttl_seconds, int) and 60 <= ttl_seconds <= 7 * 86400, "portal_invalid_payload")
    folder = _portal_dir(home)
    now = int(time.time())
    token = secrets.token_urlsafe(32)
    csrf_token = secrets.token_urlsafe(24)
    doc = {
        "token": token,
        "csrf_token": csrf_token,
        "kind": kind,
        "title": title[:200],
        "payload": payload,
        "created_at": now,
        "expires_at": now + ttl_seconds,
        "submitted_at": None,
    }
    raw = json.dumps(doc, ensure_ascii=False)
    require(len(raw.encode("utf-8")) <= MAX_PAGE_BYTES, "portal_invalid_payload")
    _write_json(folder / f"{token}.json", doc)
    # Trim expired portal pages opportunistically.
    for old in folder.glob("*.json"):
        try:
            if now - int(old.lstat().st_mtime) > 7 * 86400:
                old.unlink(missing_ok=True)
        except OSError:
            pass
    rel = f"/p/{token}"
    base = base_url.rstrip("/") if isinstance(base_url, str) and base_url.strip() else ""
    url = f"{base}{rel}" if base else rel
    return {"token": token, "path": rel, "url": url, "expires_at": doc["expires_at"], "kind": kind}


def _page_shell(title: str, body_html: str) -> bytes:
    safe_title = html.escape(title)
    doc = (
        "<!doctype html><html lang='ko'><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width,initial-scale=1'>"
        f"<title>{safe_title}</title><style>{_CSS}</style></head>"
        f"<body><div class='wrap'>{body_html}</div></body></html>"
    )
    return doc.encode("utf-8")


def _render_decision_form(doc: dict[str, Any]) -> str:
    payload = doc.get("payload") or {}
    questions = payload.get("questions") or []
    parts = [f"<div class='card'><h1>{html.escape(doc['title'])}</h1>"]
    meta = f"Decision ID: {html.escape(str(payload.get('decision_id') or '-'))} · Tier: {html.escape(str(payload.get('tier', 'owner')))}"
    parts.append(f"<div class='meta'>{meta}</div>")
    if doc.get("submitted_at"):
        parts.append("<p><span class='badge ok'>이미 응답이 기록되었습니다</span></p></div>")
        return "".join(parts)
    if payload.get("summary"):
        parts.append(f"<pre>{html.escape(str(payload['summary']))}</pre>")
    parts.append(f"<form method='POST' action='/p/{html.escape(doc['token'])}'>")
    parts.append(f"<input type='hidden' name='csrf_token' value='{html.escape(doc['csrf_token'])}'>")
    for idx, q in enumerate(questions):
        qid = html.escape(str(q.get("id") or f"q{idx}"))
        label = html.escape(str(q.get("label") or qid))
        qtype = str(q.get("type") or "choice")
        is_secret = bool(q.get("secret")) or qtype == "password"
        options = q.get("options") or []
        parts.append(f"<h2>{label}</h2>")
        if is_secret:
            parts.append(f"<input type='password' name='{qid}' autocomplete='off' required>")
        elif qtype == "textarea" or (not options and qtype == "text"):
            if qtype == "textarea":
                parts.append(f"<textarea name='{qid}' rows='4' required></textarea>")
            else:
                parts.append(f"<input type='text' name='{qid}' required>")
        elif qtype == "select":
            parts.append(f"<select name='{qid}'>")
            for opt in options:
                so = html.escape(str(opt))
                parts.append(f"<option value='{so}'>{so}</option>")
            parts.append("</select>")
        else:
            for oi, opt in enumerate(options):
                so = html.escape(str(opt))
                chk = " checked" if oi == 0 else ""
                parts.append(f"<label class='opt'><input type='radio' name='{qid}' value='{so}'{chk}> {so}</label>")
    parts.append("<button type='submit'>결정 제출 (Submit)</button></form></div>")
    return "".join(parts)


def _render_ops_board(home: Path, doc: dict[str, Any], hub: Any = None) -> str:
    payload = doc.get("payload") or {}
    parts = [f"<div class='card'><h1>{html.escape(doc['title'])}</h1>"]
    parts.append(f"<div class='meta'>Bot Hub Capability Ops Portal</div>")
    if hub is not None:
        try:
            status = hub.status("owner")
            parts.append("<h2>Provider Routes</h2><pre>" + html.escape(json.dumps(status, ensure_ascii=False, indent=2)) + "</pre>")
            jobs = hub.jobs("owner", active=True)
            parts.append("<h2>Active Jobs</h2><pre>" + html.escape(json.dumps(jobs, ensure_ascii=False, indent=2)) + "</pre>")
        except Exception:
            pass
    if payload.get("sections"):
        for sec in payload["sections"]:
            parts.append(f"<h2>{html.escape(str(sec.get('heading', '')))}</h2>")
            parts.append(f"<pre>{html.escape(str(sec.get('body', '')))}</pre>")
    elif payload.get("markdown"):
        parts.append(f"<pre>{html.escape(str(payload['markdown']))}</pre>")
    parts.append("</div>")
    return "".join(parts)


def _render_vm_links(doc: dict[str, Any]) -> str:
    payload = doc.get("payload") or {}
    links = payload.get("links") or []
    parts = [f"<div class='card'><h1>{html.escape(doc['title'])}</h1><div class='meta'>Remote VM / Web Preview Links</div>"]
    for item in links:
        label = html.escape(str(item.get("label") or "Open Link"))
        raw_url = str(item.get("url") or "")
        safe_url = sanitize_evidence_url(raw_url)
        note = html.escape(str(item.get("note") or ""))
        parts.append("<div class='card'>")
        parts.append(f"<h2>{label}</h2>")
        if note:
            parts.append(f"<div class='meta'>{note}</div>")
        if safe_url:
            eu = html.escape(safe_url)
            parts.append(f"<a class='btn' href='{eu}' target='_blank' rel='noopener noreferrer'>열기 · {eu}</a>")
        else:
            parts.append("<span class='badge warn'>안전하지 않거나 허용되지 않은 URL 차단됨</span>")
        parts.append("</div>")
    if payload.get("command"):
        parts.append(f"<h2>Terminal / SSH</h2><pre>{html.escape(str(payload['command']))}</pre>")
    parts.append("</div>")
    return "".join(parts)


def _render_artifact_preview(doc: dict[str, Any]) -> str:
    payload = doc.get("payload") or {}
    content = str(payload.get("content") or payload.get("markdown") or "")
    summary = str(payload.get("summary") or "")
    parts = [f"<div class='card'><h1>{html.escape(doc['title'])}</h1>"]
    if summary:
        parts.append(f"<div class='meta'>{html.escape(summary)}</div>")
    parts.append(f"<pre>{html.escape(content)}</pre></div>")
    return "".join(parts)


def render_portal_get(home: Path, token: str, *, hub: Any = None) -> tuple[int, bytes, dict[str, str]]:
    """Render an HTML capability portal page for GET /p/<token>."""
    _, doc = _read_page(home, token)
    kind = doc.get("kind")
    if kind == "decision_form":
        body = _render_decision_form(doc)
    elif kind == "ops_board":
        body = _render_ops_board(home, doc, hub=hub)
    elif kind == "vm_links":
        body = _render_vm_links(doc)
    else:
        body = _render_artifact_preview(doc)
    return 200, _page_shell(doc["title"], body), dict(SECURITY_HEADERS)


def handle_portal_post(
    home: Path,
    token: str,
    form_data: dict[str, Any],
) -> tuple[int, bytes, dict[str, str]]:
    """Verify CSRF token and process Portal form submission."""
    path, doc = _read_page(home, token)
    require(doc.get("kind") == "decision_form", "portal_invalid_payload")
    submitted_csrf = str(form_data.get("csrf_token") or "")
    require(hmac.compare_digest(submitted_csrf, str(doc.get("csrf_token") or "")), "portal_csrf_invalid", 403)
    require(not doc.get("submitted_at"), "decision_already_settled", 409)

    payload = doc.get("payload") or {}
    questions = payload.get("questions") or []
    answers: dict[str, str] = {}
    has_secret = False
    for idx, q in enumerate(questions):
        qid = str(q.get("id") or f"q{idx}")
        val = str(form_data.get(qid) or "")
        is_secret = bool(q.get("secret")) or q.get("type") == "password"
        if is_secret:
            has_secret = True
            require(bool(val.strip()), "decision_invalid_answer")
            answers[qid] = "[SECRET_SUBMITTED_VIA_PORTAL]"
        else:
            answers[qid] = val.strip()

    dec_id = payload.get("decision_id")
    if isinstance(dec_id, str) and dec_id:
        import decisions
        store = decisions.DecisionStore(home)
        store.answer(
            dec_id,
            answers,
            actor_id=str(payload.get("owner_id") or "portal_owner"),
            owner_id=payload.get("owner_id"),
            source="portal",
            secret_redacted=has_secret,
        )

    doc["submitted_at"] = int(time.time())
    _write_json(path, doc)
    body = (
        f"<div class='card'><h1>{html.escape(doc['title'])}</h1>"
        "<p><span class='badge ok'>제출 완료 (Submitted)</span></p>"
        "<p class='meta'>응답이 안전하게 기록되었습니다. 민감한 입력은 채팅 채널에 노출되지 않습니다.</p></div>"
    )
    return 200, _page_shell(doc["title"], body), dict(SECURITY_HEADERS)
