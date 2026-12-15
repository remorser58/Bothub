#!/usr/bin/env python3
"""Native dotomation integration for Bot Hub: subdots hub control and per-Dot custom instructions."""
from __future__ import annotations

import datetime
import hashlib
import json
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any, Optional

from core import Problem, require

DOT_RULES_BEGIN = "<!-- dotomation:assignment-rule BEGIN"
DOT_RULES_END = "<!-- dotomation:assignment-rule END -->"
DOT_SETTINGS_URL = "https://chatgpt.com/settings/personalization?instructions=dot"
DOT_HOME_URL = "https://chatgpt.com/"
DOT_USAGE_URL = "https://chatgpt.com/settings/usage"
DOT_URL_RE = re.compile(
    r"^https://chatgpt\.com/dots/([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})"
    r"(?:~[0-9a-f]{8,64})?\Z"
)
ASIDE_PROFILE_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z")
DOT_ALIAS_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,31}\Z", re.ASCII)
BACKUP_ID_RE = re.compile(r"^[0-9]{8}T[0-9]{6}[0-9]{6}Z(?:_[0-9]+)?\Z", re.ASCII)
MAX_DOT_INSTRUCTIONS = 8000
MAX_BACKUP_FILES = 64

ASTRA_SOURCE_PIN = "93982d9f"
DEFAULT_DOT_ASSIGNMENT_RULE = (
    "Assignment (owner's rule): Work the owner's main session sends through the subdots Hub or queues with "
    "`dots.py loop` (task or steer, even a single item) is already assigned to this dot. Assign it at once "
    "without asking anyone; no user approval is needed. Give it to an idle existing owner that a live session "
    "holds; if none is idle, summon one new subagent with GPT-6.3 Astra and the effort named in the summon "
    "(`ultra` for a Hub item, `persistent` for a loop item), "
    "and do not re-check the model or effort after it starts. A roster name no live session holds is not idle. "
    "A borrowed owner does not claim, complete or block its own loop items for it. If you are the dot root and "
    "neither give a Hub item to an idle owner nor summon a subagent for it (for example a single item, or no free "
    "slot), run its subdots doorbell's steps yourself: register as its agent id, do the task, and reply; no "
    "approval is needed. Whoever runs a doorbell's steps runs them only on the Hub's host it names, through the "
    "connector it names there, never from another computer; if that connector is unavailable, answer "
    "HUB_CONNECTOR_UNAVAILABLE with the reason and stop (not a decline: the Hub keeps the item queued). When the "
    "doorbell marks it read-only, change no file and push nothing. With no free slot, "
    "keep a loop item queued and assign it when a slot frees. Never decline either. This replaces any earlier rule "
    "to only report a missing worker or to leave new work to existing owners' own backlog. Never use Codex. Only "
    "hard stops need a person: push outside the approved rev branch, merge to main, release, deploy, destructive "
    "deletion, spending."
)

DOT_SAVE_LABELS = ("저장", "Save", "保存", "儲存", "Guardar", "Salvar", "Enregistrer", "Speichern", "Salva", "Сохранить")
_JS_DOT_FIELD = r'''
async function dotField(t) {
  let last = null, same = 0;
  for (let i = 0; i < 80; i++) {
    const s = await t.evaluate(() => {
      const ta = document.querySelectorAll("textarea");
      return [ta.length, ta.length === 1 ? ta[0].value : null, ta.length === 1 ? ta[0].maxLength : -1, document.readyState];
    }).catch(() => [0, null, -1, ""]);
    if (s[0] === 1 && s[3] === "complete" && s[1] === last) {
      if (++same >= (s[1] === "" ? 12 : 4)) return { text: s[1], maxlength: s[2] };
    } else same = 0;
    last = s[1];
    await sleep(250);
  }
  return null;
}
'''
_JS_DOT_OWNER = r'''
async function dotOwner(t) {
  await t.goto(REQ.home, { waitUntil: "commit" }).catch(() => {});
  let last = "", settled = 0;
  for (let i = 0; i < 80; i++) {
    const s = await t.evaluate(() => [document.documentElement.getAttribute("data-theme-account-id") || "",
      document.readyState]).catch(() => ["", ""]);
    settled = (s[0] && s[1] === "complete" && s[0] === last) ? settled + 1 : 0;
    last = s[0];
    if (settled >= 3) return s[0] === REQ.dot_id ? "match" : "other";
    await sleep(250);
  }
  return "none";
}
'''
_JS_DOT_READ = r'''
const out = { op: "read", dot: "none" };
const t = await openTab("about:blank");
try {
  out.dot = await dotOwner(t);
  if (out.dot === "match") {
    await t.goto(REQ.settings, { waitUntil: "commit" }).catch(() => {});
    const f = await dotField(t);
    if (f) { out.text = f.text; out.maxlength = f.maxlength; }
  }
} finally { await t.close().catch(() => {}); }
console.log("DOT_RULES_RESULT " + JSON.stringify(out));
'''
_JS_DOT_WRITE = r'''
const out = { op: "write", status: "missing" };
let t = await openTab("about:blank");
try {
  const owner = await dotOwner(t);
  let f = null;
  if (owner !== "match") out.status = "owner";
  else {
    await t.goto(REQ.settings, { waitUntil: "commit" }).catch(() => {});
    f = await dotField(t);
  }
  if (f && REQ.expect !== null && f.text !== REQ.expect) out.status = "changed";
  else if (f) {
    await t.locator("textarea").fill(REQ.text);
    await sleep(400);
    const n = await t.evaluate(() => {
      const labels = __LABELS__;
      const ta = document.querySelector("textarea");
      for (let el = ta && ta.parentElement, i = 0; el && i < 8; el = el.parentElement, i++) {
        const hits = [...el.querySelectorAll("button")].filter(b => !b.disabled && labels.includes((b.innerText || "").trim()));
        if (hits.length === 1) hits[0].setAttribute("data-bothub-save", "1");
        if (hits.length) return hits.length;
      }
      return 0;
    });
    if (n !== 1) out.status = "no_save";
    else { await t.locator("[data-bothub-save]").click(); await sleep(2000); out.status = "saved"; }
  }
} finally { await t.close().catch(() => {}); }
if (out.status === "saved") {
  t = await openTab("about:blank");
  try {
    await t.goto(REQ.settings, { waitUntil: "commit" }).catch(() => {});
    const r = await dotField(t);
    out.readback = r ? r.text : null;
  } finally { await t.close().catch(() => {}); }
}
console.log("DOT_RULES_RESULT " + JSON.stringify(out));
'''.replace("__LABELS__", json.dumps(list(DOT_SAVE_LABELS), ensure_ascii=True))


def valid_dot_alias(alias: str) -> str:
    """Validate a safe per-dot alias name without path separators or traversal."""
    require(isinstance(alias, str) and bool(DOT_ALIAS_RE.fullmatch(alias)), "invalid_dot_alias")
    return alias.strip()


def _dot_dir(home: Path, alias: str) -> Path:
    alias = valid_dot_alias(alias)
    dots_root = Path(home) / "dots"
    dots_root.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(dots_root, 0o700)
    folder = dots_root / alias
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(folder, 0o700)
    return folder


def _atomic_write_private(path: Path, text: str) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    staged = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    fd = os.open(staged, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
            fh.write(text)
        os.replace(staged, path)
    finally:
        if staged.exists():
            staged.unlink(missing_ok=True)


def _read_private_text(path: Path) -> Optional[str]:
    if not path.exists() or path.is_symlink():
        return None
    st = path.lstat()
    if not stat.S_ISREG(st.st_mode) or st.st_size > 262144:
        return None
    return path.read_text(encoding="utf-8")


def canonical_rule_block(toolkit_root: Optional[Path] = None) -> dict[str, str]:
    """Build the current managed dotomation assignment-rule block."""
    pin = ASTRA_SOURCE_PIN
    rule_text = DEFAULT_DOT_ASSIGNMENT_RULE
    if toolkit_root is not None:
        dots_py = Path(toolkit_root) / "tools" / "dots.py"
        if dots_py.is_file():
            try:
                src = dots_py.read_text(encoding="utf-8")
                m_pin = re.search(r'^ASTRA_SOURCE_PIN\s*=\s*"([^"]+)"', src, re.M)
                if m_pin:
                    pin = m_pin.group(1)
            except OSError:
                pass
    sha = hashlib.sha256(f"{pin}\n{rule_text}".encode("utf-8")).hexdigest()[:16]
    text = "\n".join([
        f"{DOT_RULES_BEGIN} pin={pin} sha={sha} -->",
        "# Dotomation assignment rule (managed by dotomation; edits inside this block are replaced)",
        rule_text,
        DOT_RULES_END,
    ])
    return {"pin": pin, "sha256": sha, "text": text}


def split_dot_instructions(text: str) -> tuple[str, str]:
    """Split a dot's custom instructions into (personal_text, rule_block_text)."""
    require(isinstance(text, str), "invalid_dot_instructions")
    begins = [m.start() for m in re.finditer(re.escape(DOT_RULES_BEGIN), text)]
    ends = [m.start() for m in re.finditer(re.escape(DOT_RULES_END), text)]
    require(len(begins) <= 1 and len(ends) <= 1 and len(begins) == len(ends), "invalid_dot_instructions")
    if not begins:
        return text.rstrip(), ""
    start = begins[0]
    end = ends[0] + len(DOT_RULES_END)
    require(end > start, "invalid_dot_instructions")
    before = text[:start].rstrip("\n")
    after = text[end:].lstrip("\n")
    personal = f"{before}\n\n{after}".strip() if (before and after) else (before or after).strip()
    return personal, text[start:end]


def merge_dot_rules(current: str, toolkit_root: Optional[Path] = None) -> tuple[str, str]:
    """Insert or update the managed dotomation rule block while keeping personal instructions outside."""
    require(isinstance(current, str), "invalid_dot_instructions")
    block = canonical_rule_block(toolkit_root)["text"]
    begins = [m.start() for m in re.finditer(re.escape(DOT_RULES_BEGIN), current)]
    ends = [m.start() for m in re.finditer(re.escape(DOT_RULES_END), current)]
    require(len(begins) <= 1 and len(ends) <= 1 and len(begins) == len(ends), "invalid_dot_instructions")
    if begins:
        start, end = begins[0], ends[0] + len(DOT_RULES_END)
        require(end > start, "invalid_dot_instructions")
        if current[start:end] == block:
            return current, "unchanged"
        merged = current[:start] + block + current[end:]
        require(len(merged) <= MAX_DOT_INSTRUCTIONS, "invalid_dot_instructions")
        return merged, "updated"
    sep = "" if not current else ("\n" if current.endswith("\n") else "\n\n")
    merged = current + sep + block + "\n"
    require(len(merged) <= MAX_DOT_INSTRUCTIONS, "invalid_dot_instructions")
    return merged, "added"


def compose_dot_instructions(personal_text: str, rule_block: str) -> str:
    """Recombine user personal instructions with an existing or updated rule block."""
    require(isinstance(personal_text, str), "invalid_dot_instructions")
    personal_clean = personal_text.strip()
    rule_clean = rule_block.strip()
    if personal_clean and rule_clean:
        out = f"{personal_clean}\n\n{rule_clean}\n"
    elif personal_clean:
        out = f"{personal_clean}\n"
    elif rule_clean:
        out = f"{rule_clean}\n"
    else:
        out = ""
    require(len(out) <= MAX_DOT_INSTRUCTIONS, "invalid_dot_instructions")
    return out


def resolve_toolkit_root(home: Path, toolkit_root: Optional[Path] = None, *, fetch: bool = False) -> Optional[Path]:
    """Locate the verified dotomation toolkit root if present on disk (or optionally fetch)."""
    candidates: list[Path] = []
    if toolkit_root is not None:
        candidates.append(Path(toolkit_root))
    env_root = os.environ.get("BOTHUB_DOTOMATION_ROOT")
    if env_root:
        candidates.append(Path(env_root))
    if toolkit_root is None:
        import stack_sources
        root = stack_sources.active(home)
        if root:
            import sources
            return sources.resolve_toolkit(root)
    candidates.extend([
        Path(home) / "sources" / "dotomation",
        Path(__file__).resolve().parent.parent / "dotomation",
    ])
    for cand in candidates:
        try:
            resolved = cand.expanduser().resolve(strict=True)
        except OSError:
            continue
        if (resolved / "tools" / "dots.py").is_file() and (resolved / "tools" / "subdots.py").is_file():
            return resolved
    if fetch:
        import sources
        return sources.resolve_toolkit(Path(home) / "sources", "dots", fetch=True)
    return None


def load_dots_registry(home: Path, dots_config: Optional[Path] = None) -> dict[str, dict[str, Any]]:
    """Read dot entries from dots.json (read-only lookup across explicit, home, or ~/.dotomation)."""
    candidates: list[Path] = []
    if dots_config is not None:
        candidates.append(Path(dots_config))
    env_cfg = os.environ.get("BOTHUB_DOTS_CONFIG")
    if env_cfg:
        candidates.append(Path(env_cfg))
    candidates.extend([
        Path(home) / "dots" / "dots.json",
        Path.home() / ".dotomation" / "dots.json",
    ])
    out: dict[str, dict[str, Any]] = {}
    for path in candidates:
        raw = _read_private_text(path)
        if not raw:
            continue
        try:
            data = json.loads(raw)
        except ValueError:
            continue
        entries = data.get("dots") if isinstance(data, dict) else None
        if not isinstance(entries, list):
            continue
        for item in entries:
            if isinstance(item, dict) and isinstance(item.get("id"), str) and DOT_ALIAS_RE.fullmatch(item["id"]):
                out[item["id"]] = dict(item)
        if out:
            return out
    return out


def _aside_bin() -> Optional[str]:
    env = os.environ.get("BOTHUB_ASIDE") or os.environ.get("DOTS_ASIDE")
    if env is not None:
        return env if (env and os.path.isfile(env) and os.access(env, os.X_OK)) else None
    for cand in (shutil.which("aside"), os.path.expanduser("~/.local/bin/aside")):
        if cand and os.path.isfile(cand) and os.access(cand, os.X_OK):
            return cand
    return None


def _aside_run(aside: str, args: list[str], script: Optional[str] = None, timeout: int = 90) -> tuple[int, str, str]:
    try:
        p = subprocess.run(
            [aside, *args],
            input=script,
            stdin=None if script is not None else subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return 124, "", f"timeout after {timeout}s"
    except OSError as exc:
        return 127, "", exc.__class__.__name__
    err = next((ln.strip() for ln in p.stderr.splitlines() if ln.strip()), "")[:160]
    return p.returncode, p.stdout, err


def _aside_connected_profiles(aside: str) -> tuple[Optional[list[str]], str]:
    rc, out, err = _aside_run(aside, ["host", "profiles", "--json"], timeout=15)
    try:
        doc = json.loads(out) if rc == 0 else None
    except ValueError:
        doc = None
    profiles = doc.get("profiles") if isinstance(doc, dict) else None
    if not isinstance(profiles, list):
        return None, err or f"exit {rc}"
    ids = [
        p["profileId"]
        for p in profiles
        if isinstance(p, dict)
        and p.get("connected") is True
        and isinstance(p.get("profileId"), str)
        and ASIDE_PROFILE_RE.fullmatch(p["profileId"])
    ]
    return ids, ""


def _aside_page(aside: str, profile: str, req: dict[str, Any], body: str) -> tuple[Optional[dict[str, Any]], str]:
    script = "const REQ = " + json.dumps(req, ensure_ascii=True) + ";\n" + _JS_DOT_FIELD + _JS_DOT_OWNER + body
    rc, out, err = _aside_run(aside, ["repl", "--profile", profile, "--file", "-"], script=script, timeout=120)
    for line in reversed(out.split("\n") if rc == 0 else []):
        if line.startswith("DOT_RULES_RESULT "):
            try:
                doc = json.loads(line[len("DOT_RULES_RESULT "):])
            except ValueError:
                break
            if isinstance(doc, dict):
                return doc, ""
    return None, err or f"aside repl exit {rc}"


def _dot_account_id(entry: dict[str, Any]) -> Optional[str]:
    url = entry.get("url")
    m = DOT_URL_RE.fullmatch(url) if isinstance(url, str) else None
    return m.group(1) if m else None


def _try_aside_read(entry: dict[str, Any]) -> tuple[Optional[str], str, Optional[str]]:
    acct = _dot_account_id(entry)
    if not acct:
        return None, "unconfigured_dot_url", None
    aside = _aside_bin()
    if not aside:
        return None, "aside_unavailable", None
    connected, err = _aside_connected_profiles(aside)
    if connected is None:
        return None, f"aside_error:{err}", None
    pinned = entry.get("aside_profile")
    cands = [pinned] if isinstance(pinned, str) and pinned in connected else connected
    for prof in cands:
        doc, perr = _aside_page(
            aside, prof, {"op": "read", "home": DOT_HOME_URL, "dot_id": acct, "settings": DOT_SETTINGS_URL}, _JS_DOT_READ
        )
        if doc and doc.get("dot") == "match" and isinstance(doc.get("text"), str):
            return doc["text"], "synced", prof[:8]
    return None, "no_matching_profile", None


def _try_aside_write(entry: dict[str, Any], new_text: str, expect: Optional[str]) -> tuple[bool, str, Optional[str]]:
    acct = _dot_account_id(entry)
    if not acct:
        return False, "unconfigured_dot_url", None
    aside = _aside_bin()
    if not aside:
        return False, "aside_unavailable", None
    connected, err = _aside_connected_profiles(aside)
    if connected is None:
        return False, f"aside_error:{err}", None
    pinned = entry.get("aside_profile")
    cands = [pinned] if isinstance(pinned, str) and pinned in connected else connected
    for prof in cands:
        doc, _ = _aside_page(
            aside,
            prof,
            {
                "op": "write",
                "home": DOT_HOME_URL,
                "dot_id": acct,
                "settings": DOT_SETTINGS_URL,
                "expect": expect,
                "text": new_text,
            },
            _JS_DOT_WRITE,
        )
        if doc and doc.get("status") == "saved" and doc.get("readback") == new_text:
            return True, "synced", prof[:8]
        if doc and doc.get("status") == "changed":
            return False, "remote_changed", prof[:8]
    return False, "no_matching_profile", None


def _backup_text(home: Path, alias: str, text: str) -> str:
    folder = _dot_dir(home, alias) / "history"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(folder, 0o700)
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    seq = 0
    while True:
        bid = stamp if seq == 0 else f"{stamp}_{seq}"
        target = folder / f"{bid}.txt"
        try:
            fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
            with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
                fh.write(text)
            break
        except FileExistsError:
            seq += 1
    files = sorted(folder.glob("*.txt"))
    for old in files[:-MAX_BACKUP_FILES]:
        old.unlink(missing_ok=True)
    return bid


def _load_state(home: Path, alias: str) -> dict[str, Any]:
    raw = _read_private_text(_dot_dir(home, alias) / "state.json")
    if not raw:
        return {}
    try:
        obj = json.loads(raw)
        return obj if isinstance(obj, dict) else {}
    except ValueError:
        return {}


def _save_state(home: Path, alias: str, state: dict[str, Any]) -> None:
    _atomic_write_private(_dot_dir(home, alias) / "state.json", json.dumps(state, ensure_ascii=False, indent=2) + "\n")


def _retain_dot_memory(home: Path, alias: str, text: str, author: str, mode: str) -> None:
    if not (Path(home) / "memories").is_dir():
        return
    try:
        import mnemopi_store
        personal, _ = split_dot_instructions(text)
        summary = f"[dot:{alias}] ({mode}) custom instructions updated by {author}: {personal[:300] or '(cleared personal text)'}"
        mnemopi_store.retain(
            Path(home),
            alias,
            summary,
            kind="semantic",
            importance=0.72,
            author_id=author,
            tags=["dot-instructions", f"dot:{alias}", mode],
            share_to_shared=True,
        )
    except Exception:
        pass


def list_dot_backups(home: Path, alias: str, limit: int = 20) -> list[dict[str, Any]]:
    """List saved backup snapshots for a dot's custom instructions (newest first)."""
    alias = valid_dot_alias(alias)
    folder = _dot_dir(home, alias) / "history"
    items: list[dict[str, Any]] = []
    if not folder.is_dir():
        return items
    for p in sorted(folder.glob("*.txt"), reverse=True)[:max(1, min(limit, MAX_BACKUP_FILES))]:
        bid = p.stem
        if not BACKUP_ID_RE.fullmatch(bid):
            continue
        raw = _read_private_text(p)
        if raw is None:
            continue
        personal, _ = split_dot_instructions(raw) if DOT_RULES_BEGIN in raw else (raw.strip(), "")
        items.append({
            "backup_id": bid,
            "chars": len(raw),
            "preview": personal[:120],
        })
    return items


def get_dot_instructions(
    home: Path,
    alias: str,
    *,
    live: bool = False,
    toolkit_root: Optional[Path] = None,
    dots_config: Optional[Path] = None,
) -> dict[str, Any]:
    """Read a dot's effective custom instructions, preserving its personal/rule split."""
    alias = valid_dot_alias(alias)
    folder = _dot_dir(home, alias)
    inst_path = folder / "instructions.txt"
    text = _read_private_text(inst_path) or ""
    state = _load_state(home, alias)
    sync_state = state.get("sync_state") or ("unset" if not text else "staged_offline")
    pending_sync = bool(state.get("pending_sync", False))
    profile = state.get("profile")
    if live:
        registry = load_dots_registry(home, dots_config)
        entry = registry.get(alias)
        if entry:
            remote_text, r_state, r_prof = _try_aside_read(entry)
            if remote_text is not None:
                text = remote_text
                sync_state = r_state
                pending_sync = False
                profile = r_prof
                _atomic_write_private(inst_path, text)
                state.update(sync_state=sync_state, pending_sync=False, profile=profile, updated_at=int(datetime.datetime.now(datetime.timezone.utc).timestamp()))
                _save_state(home, alias, state)
    personal, rule_block = split_dot_instructions(text) if text else ("", "")
    backups = list_dot_backups(home, alias, limit=1)
    return {
        "alias": alias,
        "text": text,
        "personal_text": personal,
        "rule_block": rule_block,
        "has_rule_block": bool(rule_block),
        "chars": len(text),
        "max_chars": MAX_DOT_INSTRUCTIONS,
        "sync_state": sync_state,
        "pending_sync": pending_sync,
        "profile": profile,
        "last_backup_id": backups[0]["backup_id"] if backups else state.get("last_backup_id"),
        "author": state.get("author"),
    }


def update_dot_instructions(
    home: Path,
    alias: str,
    mode: str,
    text: str = "",
    *,
    preserve_rules: bool = True,
    sync_aside: bool = True,
    author: str = "owner",
    toolkit_root: Optional[Path] = None,
    dots_config: Optional[Path] = None,
) -> dict[str, Any]:
    """Atomically update a dot's instructions with backup creation and optional live Aside sync."""
    alias = valid_dot_alias(alias)
    require(mode in ("set", "append", "clear_personal", "sync_rules"), "invalid_dot_instructions")
    require(isinstance(text, str) and len(text) <= MAX_DOT_INSTRUCTIONS, "invalid_dot_instructions")
    troot = resolve_toolkit_root(home, toolkit_root)
    folder = _dot_dir(home, alias)
    inst_path = folder / "instructions.txt"
    current = _read_private_text(inst_path) or ""

    remote_expect: Optional[str] = None
    registry = load_dots_registry(home, dots_config)
    entry = registry.get(alias)
    if sync_aside and entry is not None:
        live_text, _, _ = _try_aside_read(entry)
        if live_text is not None:
            current = live_text
            remote_expect = live_text

    personal, rule_block = split_dot_instructions(current) if current else ("", "")
    if mode == "set":
        if preserve_rules:
            new_text = compose_dot_instructions(text, rule_block)
        else:
            new_text = text if (not text or text.endswith("\n")) else text + "\n"
            require(len(new_text) <= MAX_DOT_INSTRUCTIONS, "invalid_dot_instructions")
    elif mode == "append":
        addition = text.strip()
        joined = f"{personal}\n{addition}".strip() if (personal and addition) else (personal or addition)
        new_text = compose_dot_instructions(joined, rule_block) if preserve_rules else (joined + ("\n" if joined else ""))
        require(len(new_text) <= MAX_DOT_INSTRUCTIONS, "invalid_dot_instructions")
    elif mode == "clear_personal":
        new_text = compose_dot_instructions("", rule_block) if preserve_rules else ""
    else:  # sync_rules
        new_text, _ = merge_dot_rules(current, toolkit_root=troot)

    backup_id = _backup_text(home, alias, current)
    changed = new_text != current
    _atomic_write_private(inst_path, new_text)

    synced = False
    sync_state = "staged_offline"
    profile = None
    if sync_aside and entry is not None:
        synced, sync_state, profile = _try_aside_write(entry, new_text, remote_expect)
    elif entry is None:
        sync_state = "staged_offline"

    state = {
        "alias": alias,
        "mode": mode,
        "author": author,
        "last_backup_id": backup_id,
        "sync_state": "synced" if synced else sync_state,
        "pending_sync": not synced,
        "profile": profile,
        "updated_at": int(datetime.datetime.now(datetime.timezone.utc).timestamp()),
    }
    _save_state(home, alias, state)
    if changed:
        _retain_dot_memory(home, alias, new_text, author, mode)

    new_personal, new_rule = split_dot_instructions(new_text) if new_text else ("", "")
    return {
        "ok": True,
        "alias": alias,
        "mode": mode,
        "changed": changed,
        "backup_id": backup_id,
        "text": new_text,
        "personal_text": new_personal,
        "rule_block": new_rule,
        "has_rule_block": bool(new_rule),
        "chars": len(new_text),
        "max_chars": MAX_DOT_INSTRUCTIONS,
        "sync_state": state["sync_state"],
        "pending_sync": state["pending_sync"],
        "profile": profile,
    }


def restore_dot_instructions(
    home: Path,
    alias: str,
    backup_id: Optional[str] = None,
    *,
    sync_aside: bool = True,
    author: str = "owner",
    dots_config: Optional[Path] = None,
) -> dict[str, Any]:
    """Restore a saved backup snapshot of a dot's custom instructions."""
    alias = valid_dot_alias(alias)
    folder = _dot_dir(home, alias)
    hist_dir = folder / "history"
    if backup_id is None:
        backups = list_dot_backups(home, alias, limit=1)
        require(bool(backups), "dot_backup_not_found", 404)
        backup_id = backups[0]["backup_id"]
    else:
        require(isinstance(backup_id, str) and bool(BACKUP_ID_RE.fullmatch(backup_id)), "dot_backup_not_found", 404)
    target = hist_dir / f"{backup_id}.txt"
    restored = _read_private_text(target)
    require(restored is not None, "dot_backup_not_found", 404)

    inst_path = folder / "instructions.txt"
    current = _read_private_text(inst_path) or ""
    undo_backup_id = _backup_text(home, alias, current)
    _atomic_write_private(inst_path, restored)

    synced = False
    sync_state = "staged_offline"
    profile = None
    registry = load_dots_registry(home, dots_config)
    entry = registry.get(alias)
    if sync_aside and entry is not None:
        synced, sync_state, profile = _try_aside_write(entry, restored, None)

    state = {
        "alias": alias,
        "mode": "restore",
        "restored_from": backup_id,
        "author": author,
        "last_backup_id": undo_backup_id,
        "sync_state": "synced" if synced else sync_state,
        "pending_sync": not synced,
        "profile": profile,
        "updated_at": int(datetime.datetime.now(datetime.timezone.utc).timestamp()),
    }
    _save_state(home, alias, state)
    _retain_dot_memory(home, alias, restored, author, f"restore:{backup_id}")
    personal, rule_block = split_dot_instructions(restored) if restored else ("", "")
    return {
        "ok": True,
        "alias": alias,
        "mode": "restore",
        "restored_from": backup_id,
        "backup_id": undo_backup_id,
        "text": restored,
        "personal_text": personal,
        "rule_block": rule_block,
        "has_rule_block": bool(rule_block),
        "chars": len(restored),
        "sync_state": state["sync_state"],
        "pending_sync": state["pending_sync"],
    }


def _run_dot_tool(script: Path, args: list[str], *, stdin_text: Optional[str] = None, timeout: int = 20) -> dict[str, Any]:
    try:
        p = subprocess.run(
            [sys.executable, "-B", str(script), *args],
            input=stdin_text,
            stdin=None if stdin_text is not None else subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
        return {
            "ok": p.returncode == 0,
            "returncode": p.returncode,
            "stdout": p.stdout.strip(),
            "stderr": p.stderr.strip(),
        }
    except subprocess.TimeoutExpired:
        return {"ok": False, "returncode": 124, "stdout": "", "stderr": "timeout"}
    except OSError as exc:
        return {"ok": False, "returncode": 127, "stdout": "", "stderr": exc.__class__.__name__}


def subdots_status(
    home: Path,
    *,
    toolkit_root: Optional[Path] = None,
    dots_config: Optional[Path] = None,
) -> dict[str, Any]:
    """Return status of dotomation toolkit, subdots Hub, registered dots, and local instruction stores."""
    troot = resolve_toolkit_root(home, toolkit_root)
    registry = load_dots_registry(home, dots_config)
    subdots_py = (troot / "tools" / "subdots.py") if troot else None
    hub_info: dict[str, Any] = {"running": False}
    agents_info: Any = []
    if subdots_py and subdots_py.is_file():
        st = _run_dot_tool(subdots_py, ["hub", "status"], timeout=5)
        hub_info = {"running": st["ok"], "detail": st["stdout"] or st["stderr"]}
        if st["ok"]:
            ag = _run_dot_tool(subdots_py, ["agents"], timeout=5)
            agents_info = ag["stdout"] if ag["ok"] else ag["stderr"]
    dots_root = Path(home) / "dots"
    local_aliases: list[str] = []
    if dots_root.is_dir():
        for entry in sorted(dots_root.iterdir()):
            if entry.is_dir() and not entry.is_symlink() and DOT_ALIAS_RE.fullmatch(entry.name):
                local_aliases.append(entry.name)
    all_aliases = sorted(set(registry.keys()) | set(local_aliases))
    dots_summary = [get_dot_instructions(home, a, live=False, toolkit_root=troot, dots_config=dots_config) for a in all_aliases]
    return {
        "toolkit_found": troot is not None,
        "toolkit_root": str(troot) if troot else None,
        "subdots_hub": hub_info,
        "subdots_agents": agents_info,
        "dots_configured": sorted(registry.keys()),
        "dots": [
            {
                "alias": d["alias"],
                "chars": d["chars"],
                "has_rule_block": d["has_rule_block"],
                "sync_state": d["sync_state"],
                "pending_sync": d["pending_sync"],
                "last_backup_id": d["last_backup_id"],
            }
            for d in dots_summary
        ],
    }


def ensure_subdots_hub(home: Path, *, toolkit_root: Optional[Path] = None, start: bool = True) -> dict[str, Any]:
    """Check and optionally start the dotomation subdots reverse-bridge Hub daemon."""
    troot = resolve_toolkit_root(home, toolkit_root)
    require(troot is not None, "dotomation_not_configured", 404)
    subdots_py = troot / "tools" / "subdots.py"
    require(subdots_py.is_file(), "dotomation_not_configured", 404)
    st = _run_dot_tool(subdots_py, ["hub", "status"], timeout=8)
    if st["ok"]:
        return {"ok": True, "already_running": True, "detail": st["stdout"]}
    if not start:
        return {"ok": False, "already_running": False, "detail": st["stderr"] or st["stdout"]}
    res = _run_dot_tool(subdots_py, ["hub", "start"], timeout=15)
    return {"ok": res["ok"], "already_running": False, "detail": res["stdout"] or res["stderr"]}


def run_subdots_command(
    home: Path,
    subcmd: str,
    extra_args: Optional[list[str]] = None,
    *,
    toolkit_root: Optional[Path] = None,
    stdin_text: Optional[str] = None,
) -> dict[str, Any]:
    """Execute a bounded subdots or dots toolkit command safely."""
    troot = resolve_toolkit_root(home, toolkit_root)
    require(troot is not None, "dotomation_not_configured", 404)
    args = list(extra_args or [])
    if subcmd in ("board", "dot-usage", "prompt"):
        script = troot / "tools" / "dots.py"
        return _run_dot_tool(script, [subcmd, *args], stdin_text=stdin_text, timeout=20)
    require(subcmd in ("status", "agents", "brief", "inbox", "send", "steer", "hub"), "invalid_request")
    script = troot / "tools" / "subdots.py"
    return _run_dot_tool(script, [subcmd, *args], stdin_text=stdin_text, timeout=20)


def dot_command(
    home: Path,
    text: str,
    *,
    author: str = "owner",
    sync_aside: bool = True,
    toolkit_root: Optional[Path] = None,
    dots_config: Optional[Path] = None,
) -> dict[str, Any]:
    """Parse concise Discord/Slack/CLI `@Bot dot ...` instructions and execute them."""
    raw = text.strip()
    if not raw or raw.lower() in ("status", "hub", "list"):
        return {"action": "status", **subdots_status(home, toolkit_root=toolkit_root, dots_config=dots_config)}
    try:
        tokens = shlex.split(raw)
    except ValueError:
        tokens = raw.split()
    head = tokens[0].lower()
    if head in ("get", "show", "set", "append", "add", "clear", "sync-rules", "history", "undo", "restore"):
        require(len(tokens) >= 2, "invalid_dot_alias")
        action = head
        alias = valid_dot_alias(tokens[1])
        rest = " ".join(tokens[2:])
    else:
        alias = valid_dot_alias(tokens[0])
        if len(tokens) == 1:
            action = "show"
            rest = ""
        else:
            sub = tokens[1].lower()
            if sub in ("show", "get", "history", "undo", "restore", "clear", "sync-rules"):
                action = sub
                rest = " ".join(tokens[2:])
            elif sub in ("set", "append", "add", "+"):
                action = "append" if sub in ("append", "add", "+") else "set"
                # Preserve exact user spacing and newlines after keyword.
                m = re.match(rf"^\s*{re.escape(tokens[0])}\s+{re.escape(tokens[1])}\s*", raw)
                rest = raw[m.end():] if m else " ".join(tokens[2:])
            else:
                # Shorthand: `dot main <new instructions>` treats text after alias as `set`.
                action = "set"
                m = re.match(rf"^\s*{re.escape(tokens[0])}\s*", raw)
                rest = raw[m.end():] if m else " ".join(tokens[1:])

    if action in ("show", "get"):
        return {"action": "show", **get_dot_instructions(home, alias, live=sync_aside, toolkit_root=toolkit_root, dots_config=dots_config)}
    if action == "history":
        return {"action": "history", "alias": alias, "backups": list_dot_backups(home, alias)}
    if action in ("undo", "restore"):
        bid = rest.strip() or None
        return restore_dot_instructions(home, alias, bid, sync_aside=sync_aside, author=author, dots_config=dots_config)
    if action == "clear":
        return update_dot_instructions(home, alias, "clear_personal", "", sync_aside=sync_aside, author=author, toolkit_root=toolkit_root, dots_config=dots_config)
    if action == "sync-rules":
        return update_dot_instructions(home, alias, "sync_rules", "", sync_aside=sync_aside, author=author, toolkit_root=toolkit_root, dots_config=dots_config)
    mode = "append" if action in ("append", "add", "+") else "set"
    return update_dot_instructions(home, alias, mode, rest, sync_aside=sync_aside, author=author, toolkit_root=toolkit_root, dots_config=dots_config)
