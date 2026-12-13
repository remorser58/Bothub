"""Owner CLI for offline pool and delegation changes. Lists also work while serving."""
from __future__ import annotations

import argparse
from contextlib import nullcontext
import http.client
import json
import os
from pathlib import Path
import secrets
import tempfile
from types import ModuleType

from core import ACTIVE, PRODUCTS, SINGLES, Hub, Problem, require, valid_peer
from providers import GatewayAuthError, _read_json, gemini_pool


def arguments(cmds: argparse._SubParsersAction) -> None:
    """Register the two owner-only command groups with the shared parser."""
    accounts = cmds.add_parser("accounts", help="List pools or change them with the hub stopped.")
    actions = accounts.add_subparsers(dest="action", required=True)
    actions.add_parser("list").add_argument("model", choices=PRODUCTS, nargs="?")
    actions.add_parser("sync", help="Append registered accounts without sending a job.").add_argument(
        "model", choices=(*SINGLES, "gemini"))
    add = actions.add_parser("add", description="Dots members require --agent and --dot.")
    for parser in (add, actions.add_parser("remove")):
        parser.add_argument("model", choices=PRODUCTS)
        parser.add_argument("account")
    for option in ("agent", "dot", "socket", "project"):
        add.add_argument("--" + option, help="Dots only")

    peers = cmds.add_parser("peers", help="Manage peer identities and one-way delegation grants.")
    actions = peers.add_subparsers(dest="action", required=True)
    actions.add_parser("list")
    actions.add_parser("add").add_argument("name")
    actions.add_parser("remove", help="Retire this name permanently and revoke its grants.").add_argument("name")
    for operation in ("link", "unlink"):
        parser = actions.add_parser(operation)
        parser.add_argument("source")
        parser.add_argument("target", choices=PRODUCTS)


def _discover(hub: Hub, model: str) -> list[str]:
    """Use the same read-only provider contracts used for admission."""
    try:
        if model == "gemini":
            return list(gemini_pool(hub.routes.settings[model])[1])
        return hub.routes.registered(hub.routes.capabilities(model))
    except GatewayAuthError:
        raise Problem(503, "gemini_gateway_auth") from None
    except (OSError, ValueError, KeyError, TypeError, http.client.HTTPException):
        raise Problem(503, "preflight_unavailable") from None


def _accounts(hub: Hub, model: str | None) -> dict[str, dict[str, dict]]:
    status = hub.status("owner")
    pools = {}
    for name in (model,) if model else PRODUCTS:
        route = hub.routes.settings[name]
        row = status[name]
        if "agents" in route or "accounts" in route:
            mode = "pool"
        elif "account" in route or name == "dots":
            mode = "fixed"
        else:
            mode = "implicit"
        pools[name] = {"enabled": row["configured"], "mode": mode, "paused": row["paused"],
                       "members": row.get("accounts", []), "unnamed_holds": row.get("unnamed_holds", [])}
    return {"accounts": pools}


def _pool_change(hub: Hub, args: argparse.Namespace) -> bool:
    """Preserve order, raw Dots overrides, and bindings for unaffected workers."""
    model = args.model
    cfg = hub.routes.settings[model]
    require("account" not in cfg, "account_pool_fixed", 409)
    dots = model == "dots"
    field = "agents" if dots else "accounts"
    aliases = hub.routes.accounts(model)
    entries = list(cfg.get(field, []))
    removing = args.action == "remove"
    if removing:
        require(args.account in aliases, "unknown_account", 404)
        require(len(aliases) > 1, "account_pool_last", 409)
        entries.pop(aliases.index(args.account))
    elif args.action == "sync":
        entries.extend(alias for alias in _discover(hub, model) if alias not in aliases)
    else:
        require(args.action == "add")
        options = {k: v for k, v in vars(args).items() if k in ("agent", "dot", "socket", "project")
                   and v is not None}
        require(dots or not options, "invalid_options")
        entry = {"account": args.account, **options} if dots else args.account
        if args.account in aliases:
            require(entries[aliases.index(args.account)] == entry, "invalid_account_pool", 409)
            return False
        if dots and cfg["enabled"] and not aliases:
            require(all(options.get(k, cfg[k]) == cfg[k] for k in ("agent", "dot", "project", "socket")),
                    "account_pool_fixed", 409)
        entries.append(entry)
    if entries == cfg.get(field):
        return False
    with hub.tx(write=False) as db:
        active = db.execute(f"SELECT DISTINCT account FROM jobs WHERE model=? AND state IN ({','.join('?'*len(ACTIVE))})",
                            (model, *ACTIVE))
        if removing:
            require(all(row[0] != args.account for row in active), "account_pool_busy", 409)
            require(not db.execute("SELECT 1 FROM account_holds WHERE model=? AND account=?",
                                   (model, args.account)).fetchone(), "account_pool_held", 409)
        else:
            require(all(row[0] in aliases for row in active), "account_pool_busy", 409)
    cfg[field] = entries
    return True


def _peer_change(hub: Hub, args: argparse.Namespace) -> bool:
    data = hub.routes.settings
    peers = data.get("peers", [])
    edges = data["edges"]
    if args.action in ("link", "unlink"):
        require(args.source in PRODUCTS or args.source in peers, "invalid_peer_route")
        require(args.target in PRODUCTS and args.source != args.target, "invalid_peer_route")
        edge = args.source + ">" + args.target
        if args.action == "link":
            if edge in edges:
                return False
            edges.append(edge)
        else:
            if edge not in edges:
                return False
            data["edges"] = [e for e in edges if e != edge]
        return True

    name = args.name
    require(valid_peer(name), "invalid_peer")
    if args.action == "remove":
        require(name in peers, "invalid_peer", 404)
        require(not hub.jobs(name, active=True)["jobs"], "peer_busy", 409)
        peers.remove(name)
        data["edges"] = [e for e in edges if not e.startswith(name + ">")]
        # The unregistered key is no longer loaded. Keep it to reserve the identity.
        return True
    require(args.action == "add")
    if name in peers:
        return False
    # Even a missing key must not give a new actor access to previous work.
    with hub.tx(write=False) as db:
        require(not db.execute("SELECT 1 FROM jobs WHERE sender=? LIMIT 1", (name,)).fetchone()
                and not any(name in json.loads(row[0]) for row in db.execute("SELECT members FROM threads")),
                "peer_identity_used", 409)
    data["peers"] = [*peers, name]
    return True


def _save(home: Path, data: dict, key: Path | None) -> None:
    """Stage the private config before publishing a new identity. Commit with one rename."""
    raw = (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode()
    _read_json(raw)  # Enforce the reader's byte limit before replacing a working config.
    staged = tempfile.NamedTemporaryFile(dir=home, delete=False)
    created = None
    try:
        with staged:
            staged.write(raw)
            staged.flush()
            os.fsync(staged.fileno())
        if key:
            try:
                fd = os.open(key, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            except FileExistsError:
                raise Problem(409, "peer_identity_used") from None
            with os.fdopen(fd, "w") as fp:
                created = os.fstat(fp.fileno())
                fp.write(secrets.token_urlsafe(32) + "\n")
                fp.flush()
                os.fsync(fp.fileno())
        os.replace(staged.name, home / "config.json")
    except OSError:
        # Undo only our own unpublished key. A retired identity stays reserved.
        if created is not None and key and os.path.samestat(created, key.lstat()):
            key.unlink()
        raise
    finally:
        Path(staged.name).unlink(missing_ok=True)


def execute(api: ModuleType, home: Path, cmd: str, *, action: str, **options: str | None) -> dict[str, bool | list | dict]:
    """The CLI checks owner access before entry. Serialize edits with the serving process."""
    args = argparse.Namespace(action=action, **options)
    with api.exclusive(home) if action != "list" else nullcontext():
        hub, _, _ = api.load(home)
        data = hub.routes.settings
        if cmd == "accounts":
            changed = action != "list" and _pool_change(hub, args)
        else:
            require(cmd == "peers")
            changed = action != "list" and _peer_change(hub, args)
        if changed:
            api.validate_settings(data)
            key = api.credential_path(home, args.name) if cmd == "peers" and action == "add" else None
            _save(home, data, key)
        result = (_accounts(hub, options.get("model")) if cmd == "accounts" else
                  {"peers": data.get("peers", []), "edges": data["edges"]})
        return {"changed": changed, **result}
