"""Unified Bot Hub product initialization (`init --all`), supervisor (`up`), and service generators."""
from __future__ import annotations

import json
import os
import secrets
import shutil
import socket
import stat
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Optional

from core import Hub, PRODUCTS, Problem, Routes, require

REPO_ROOT = Path(__file__).resolve().parent


def _discover_siblings(home: Path, sibling_root: Optional[Path] = None) -> dict[str, str]:
    """Locate available sibling provider/toolkit directories without mutating them."""
    import sources
    roots = [
        Path(sibling_root) if sibling_root is not None else None,
        home / "sources",
        REPO_ROOT.parent,
    ]
    found: dict[str, str] = {}
    for base in roots:
        if base is None or not base.is_dir():
            continue
        for key, folder_name in {**sources.REPOS, **sources.TOOLKIT_REPOS}.items():
            if key in found:
                continue
            cand = base / folder_name
            if key == "dots":
                if (cand / "tools" / "subdots.py").is_file():
                    found[key] = str(cand.resolve())
            elif (cand / "server.py").is_file():
                found[key] = str(cand.resolve())
    return found


def init_all(
    home: Path,
    *,
    sibling_root: Optional[Path] = None,
    enable_gemini: bool = False,
) -> dict[str, Any]:
    """Initialize Bot Hub with full automation defaults: keys, WAL ledger, Mnemopi stores, Portal, and dotomation."""
    import bothub
    import dotomation_bridge
    import mnemopi_store

    home = Path(home)
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(home, 0o700)
    discovered = _discover_siblings(home, sibling_root=sibling_root)

    with bothub.exclusive(home):
        cfg_path = home / "config.json"
        db_path = home / "ledger.sqlite3"
        cfg = json.loads(json.dumps(bothub.DEFAULTS))
        # Enable discovered providers cleanly while keeping unconfigured external keys safe.
        for mod_name in ("duet", "muse", "pickle", "keyring", "dots"):
            if mod_name in cfg and isinstance(cfg[mod_name], dict):
                cfg[mod_name]["enabled"] = mod_name in discovered or mod_name in ("duet", "muse")
        cfg["gemini"]["enabled"] = bool(enable_gemini)
        enabled_workers = [m for m in ("muse", "dots", "pickle", "keyring", "duet") if cfg.get(m, {}).get("enabled")]
        if not enabled_workers:
            enabled_workers = ["muse", "duet"]
        cfg["routing"] = {
            "worker": enabled_workers,
            "reviewer": [m for m in ("duet", "muse", "dots") if m in enabled_workers] or enabled_workers[:1],
            "researcher": [m for m in ("duet", "dots", "muse") if m in enabled_workers] or enabled_workers[:1],
        }
        if not db_path.exists():
            require(not cfg_path.exists(), "missing_ledger")
            Hub(db_path, Routes(cfg), create=True)
            with cfg_path.open("x", encoding="utf-8") as fh:
                json.dump(cfg, fh, indent=2)
                fh.write("\n")
        elif not cfg_path.exists():
            with cfg_path.open("x", encoding="utf-8") as fh:
                json.dump(cfg, fh, indent=2)
                fh.write("\n")

        for name in ("owner", *PRODUCTS):
            kp = home / f"{name}.key"
            if not kp.exists():
                with kp.open("x", encoding="utf-8") as fp:
                    fp.write(secrets.token_urlsafe(32) + "\n")
            os.chmod(kp, 0o600)

    # Provision private Mnemopi memory stores, Portal dir, and dotomation dir.
    mem_paths: dict[str, str] = {}
    for actor in ("owner", "shared", *PRODUCTS):
        mem_paths[actor] = str(mnemopi_store.ensure_db(home, actor))
    (home / "portal").mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(home / "portal", 0o700)
    (home / "dots").mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(home / "dots", 0o700)
    dot_status = dotomation_bridge.subdots_status(home, toolkit_root=Path(discovered["dots"]) if "dots" in discovered else None)
    bothub.load(home)
    return {
        "ready": True,
        "mode": "all",
        "home": str(home),
        "discovered": discovered,
        "memories": sorted(mem_paths.keys()),
        "dots_toolkit": dot_status["toolkit_found"],
        "omp": bothub.omp_config(home, "owner"),
    }


def render_service(home: Path, target: str, *, out: Optional[str] = None) -> dict[str, Any]:
    """Render production launchd plist (macOS) or systemd user unit (Linux) for `bothub.py up`."""
    require(target in ("launchd", "systemd"), "invalid_service_target")
    home_str = str(Path(home).expanduser().resolve())
    py = sys.executable
    script = str((REPO_ROOT / "bothub.py").resolve())

    if target == "launchd":
        content = f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>ai.bothub.supervisor</string>
  <key>ProgramArguments</key>
  <array>
    <string>{py}</string>
    <string>-B</string>
    <string>{script}</string>
    <string>up</string>
  </array>
  <key>WorkingDirectory</key><string>{REPO_ROOT}</string>
  <key>EnvironmentVariables</key>
  <dict>
    <key>BOTHUB_HOME</key><string>{home_str}</string>
    <key>LC_ALL</key><string>C.UTF-8</string>
  </dict>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>Umask</key><integer>63</integer>
  <key>StandardOutPath</key><string>{home_str}/bothub.stdout.log</string>
  <key>StandardErrorPath</key><string>{home_str}/bothub.stderr.log</string>
</dict>
</plist>
"""
    else:
        content = f"""[Unit]
Description=Bot Hub Unified Supervisor
After=network-online.target

[Service]
Type=simple
WorkingDirectory={REPO_ROOT}
Environment=BOTHUB_HOME={home_str}
Environment=LC_ALL=C.UTF-8
ExecStart={py} -B {script} up
Restart=always
RestartSec=3
UMask=0077
NoNewPrivileges=true

[Install]
WantedBy=default.target
"""
    if out is not None:
        target_path = Path(out).expanduser()
        require(not target_path.is_symlink(), "invalid_page_path")
        target_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(target_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0), 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
        return {"target": target, "written": str(target_path), "bytes": len(content.encode("utf-8"))}
    return {"target": target, "content": content}


def up(
    api: Any,
    home: Path,
    *,
    public_host: Optional[str] = None,
    keyless_chat: bool = True,
    start_bridges: bool = True,
    start_subdots: bool = True,
    check: bool = False,
) -> dict[str, Any]:
    """Supervise Bot Hub HTTP/Portal/MCP server, optional subdots hub, and Discord/Slack bridges."""
    home = Path(home)
    if not (home / "ledger.sqlite3").exists() or not (home / "config.json").exists():
        init_all(home)
    owner_port, peer_port = api.ports()
    has_discord = (home / "discord" / "config.json").is_file()
    has_slack = (home / "slack" / "config.json").is_file()
    discovered = _discover_siblings(home)
    plan = {
        "ready": True,
        "home": str(home),
        "owner_url": f"http://127.0.0.1:{owner_port}",
        "peer_port": peer_port,
        "keyless_chat": bool(keyless_chat),
        "discovered": discovered,
        "bridges": {"discord": has_discord and start_bridges, "slack": has_slack and start_bridges},
        "subdots": bool(start_subdots and "dots" in discovered),
    }
    if check:
        return plan

    if start_subdots and "dots" in discovered:
        import dotomation_bridge
        try:
            dotomation_bridge.ensure_subdots_hub(home, toolkit_root=Path(discovered["dots"]), start=True)
        except Problem:
            pass

    stop = threading.Event()

    def _wait_hub_ready(timeout: float = 15.0) -> bool:
        deadline = time.monotonic() + timeout
        while not stop.is_set() and time.monotonic() < deadline:
            try:
                with socket.create_connection(("127.0.0.1", owner_port), timeout=0.5):
                    return True
            except OSError:
                stop.wait(0.1)
        return False

    def _run_bridge(name: str, mod_name: str) -> None:
        if not _wait_hub_ready():
            return
        mod = __import__(mod_name)
        try:
            mod.execute(api, home, "run", interval=2, mirror_threads=True)
        except Exception as exc:
            print(json.dumps({"bridge": name, "event": "stopped", "error": getattr(exc, "code", exc.__class__.__name__)},
                             ensure_ascii=False), file=sys.stderr, flush=True)

    if start_bridges and has_discord:
        threading.Thread(
            target=_run_bridge,
            args=("discord", "discord_bridge"),
            daemon=True,
            name="bothub-up-discord",
        ).start()
    if start_bridges and has_slack:
        threading.Thread(
            target=_run_bridge,
            args=("slack", "slack_bridge"),
            daemon=True,
            name="bothub-up-slack",
        ).start()
    try:
        return api.start(home, public_host, keyless=keyless_chat)
    finally:
        stop.set()
