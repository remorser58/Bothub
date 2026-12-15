"""Bounded multi-step autonomous execution (/superkit), delegation tags, and Done=url proof probing."""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from typing import Any, Callable, Optional

from core import FINAL, Problem, PRODUCTS, require
import decisions

_DELEGATE_RE = re.compile(
    r"<bothub-delegate\s+([^>]*)>(.*?)</bothub-delegate>",
    re.DOTALL | re.IGNORECASE,
)
_ATTR_RE = re.compile(r'(\w+)\s*=\s*"([^"]*)"')
_SCOPE_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,64}\Z", re.ASCII)
HARD_MAX_STEPS = 6


def _state_path(home: Path) -> Path:
    return Path(home) / "autonomy.json"


def _load_config(home: Path) -> dict[str, Any]:
    p = _state_path(home)
    if not p.exists() or p.is_symlink():
        return {"scopes": {}}
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
        return doc if isinstance(doc, dict) and isinstance(doc.get("scopes"), dict) else {"scopes": {}}
    except ValueError:
        return {"scopes": {}}


def get_superkit(home: Path, scope: str = "global") -> dict[str, Any]:
    require(isinstance(scope, str) and bool(_SCOPE_RE.fullmatch(scope)), "invalid_request")
    doc = _load_config(home)
    entry = doc["scopes"].get(scope) or doc["scopes"].get("global") or {}
    return {
        "scope": scope,
        "enabled": bool(entry.get("enabled", False)),
        "max_steps": int(entry.get("max_steps", 4)),
        "updated_at": entry.get("updated_at"),
    }


def set_superkit(home: Path, enabled: bool, *, scope: str = "global", max_steps: int = 4) -> dict[str, Any]:
    require(isinstance(scope, str) and bool(_SCOPE_RE.fullmatch(scope)), "invalid_request")
    require(isinstance(enabled, bool) and isinstance(max_steps, int) and 1 <= max_steps <= HARD_MAX_STEPS, "invalid_request")
    doc = _load_config(home)
    entry = {"enabled": enabled, "max_steps": max_steps, "updated_at": int(time.time())}
    doc["scopes"][scope] = entry
    path = _state_path(home)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    staged = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    fd = os.open(staged, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(doc, fh, ensure_ascii=False, indent=2)
        os.replace(staged, path)
    finally:
        if staged.exists():
            staged.unlink(missing_ok=True)
    return {"scope": scope, **entry}


def extract_directives(output: str) -> dict[str, Any]:
    """Extract `<bothub-delegate>`, `<bothub-ask>` / Cataly form, and `Done = url` contracts."""
    delegates: list[dict[str, str]] = []
    for m in _DELEGATE_RE.finditer(output or ""):
        attrs = dict(_ATTR_RE.findall(m.group(1) or ""))
        model = str(attrs.get("model") or "auto").strip().lower()
        role = str(attrs.get("role") or "worker").strip().lower()
        body = m.group(2).strip()
        if body and (model == "auto" or model in PRODUCTS):
            delegates.append({"model": model, "role": role, "prompt": body})
    ask_form = decisions.parse_ask_form(output or "")
    done_url = decisions.extract_done_url(output or "")
    return {"delegates": delegates, "ask": ask_form, "done_url": done_url}


def run_autonomous_step(
    home: Path,
    call_fn: Callable[[str, dict[str, Any]], dict[str, Any]],
    *,
    model: str,
    prompt: str,
    key_prefix: str,
    scope: str = "global",
    thread: Optional[str] = None,
    portal_base_url: Optional[str] = None,
    owner_id: Optional[str] = None,
    platform: Optional[str] = None,
    channel_id: Optional[str] = None,
    max_steps: Optional[int] = None,
) -> dict[str, Any]:
    """Run up to `max_steps` bounded execution steps, pausing on decisions and verifying Done URLs."""
    cfg = get_superkit(home, scope)
    limit = min(HARD_MAX_STEPS, max(1, int(max_steps or cfg["max_steps"])))
    cur_model = model
    cur_prompt = prompt
    trace: list[dict[str, Any]] = []
    last_output = ""

    for step_idx in range(1, limit + 1):
        req: dict[str, Any] = {"key": f"{key_prefix}.s{step_idx}", "model": cur_model, "prompt": cur_prompt, "role": "worker"}
        if thread:
            req["thread"] = thread
        job = call_fn("hub_delegate", req)
        jid = job["id"]
        while job.get("state") not in FINAL:
            job = call_fn("hub_result", {"id": jid, "wait": 25})
        trace.append({"step": step_idx, "job_id": jid, "model": cur_model, "state": job.get("state")})
        if job.get("state") != "completed":
            return {
                "status": "stopped",
                "steps": trace,
                "output": f"중단됨 ({job.get('state')}) · job={jid[:8]}",
                "decision": None,
                "proof": None,
            }
        last_output = str(job.get("output") or "")
        dirs = extract_directives(last_output)
        if dirs["ask"]:
            store = decisions.DecisionStore(home)
            dec = store.create(
                dirs["ask"]["title"],
                dirs["ask"]["questions"],
                summary=dirs["ask"]["summary"],
                tier=dirs["ask"]["tier"],
                author=cur_model,
                owner_id=owner_id,
                platform=platform,
                channel_id=channel_id,
                thread_id=thread,
                job_id=jid,
                portal_base_url=portal_base_url,
                default_option=dirs["ask"]["default_option"],
            )
            return {
                "status": "awaiting_decision",
                "steps": trace,
                "output": last_output,
                "decision": dec,
                "proof": None,
            }
        if dirs["done_url"]:
            proof = decisions.verify_proof_url(dirs["done_url"])
            badge = f"\n\n✅ Proof Verified ({proof['status_code']}, {proof['latency_ms']}ms): {proof['url']}" if proof["verified"] else f"\n\n⚠️ Proof Probe Failed ({proof['error']}): {proof['url']}"
            return {
                "status": "completed",
                "steps": trace,
                "output": last_output + badge,
                "decision": None,
                "proof": proof,
            }
        if not dirs["delegates"]:
            return {
                "status": "completed",
                "steps": trace,
                "output": last_output,
                "decision": None,
                "proof": None,
            }
        nxt = dirs["delegates"][0]
        cur_model = nxt["model"]
        cur_prompt = nxt["prompt"]

    return {
        "status": "completed",
        "steps": trace,
        "output": last_output,
        "decision": None,
        "proof": None,
    }
