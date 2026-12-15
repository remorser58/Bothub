"""Owner CLI for offline pool, peer routing and explicit auto-routing changes."""
from __future__ import annotations

import argparse
from contextlib import nullcontext
import http.client
import json
import os
from pathlib import Path
import secrets
import sys
import tempfile
from types import ModuleType

from core import ACTIVE, PRODUCTS, ROLES, SINGLES, Hub, Problem, require
import peer_setup
from providers import GatewayAuthError, _read_json, fixed_account, gemini_pool, modu_pool


def arguments(cmds: argparse._SubParsersAction) -> None:
    """Register owner-only management command groups with the shared parser."""
    accounts = cmds.add_parser("accounts", help="List pools or change them with the hub stopped.")
    actions = accounts.add_subparsers(dest="action", required=True)
    actions.add_parser("list").add_argument("model", choices=PRODUCTS, nargs="?")
    actions.add_parser("sync", help="Append registered accounts without sending a job.").add_argument(
        "model", choices=(*SINGLES, "gemini", "modu"))
    add = actions.add_parser("add", description="Dots members require --agent and --dot.")
    for parser in (add, actions.add_parser("remove")):
        parser.add_argument("model", choices=PRODUCTS)
        parser.add_argument("account")
    for option in ("agent", "dot", "socket", "project"):
        add.add_argument("--" + option, help="Dots only")

    peers = cmds.add_parser("peers", help="Manage peer identities and delegation grants.")
    actions = peers.add_subparsers(dest="action", required=True)
    actions.add_parser("list")
    connect = actions.add_parser("connect", help="Register bots, create their shared room and print per-bot MCP settings.")
    connect.add_argument("members", nargs="+", type=str.lower, help="Bot IDs, e.g. horon cataly superagent openbot dots muse")
    connect.add_argument("--title", default="Bot Hub")
    lead = actions.add_parser("lead", help="Set up one lead and grant delegation to explicit targets.")
    lead.add_argument("lead", choices=peer_setup.HOSTS, type=str.lower)
    lead.add_argument("targets", nargs="+", type=str.lower)
    lead.add_argument("--title")
    actions.add_parser("add").add_argument("name")
    actions.add_parser("remove", help="Retire this name permanently and revoke its grants.").add_argument("name")
    for operation in ("link", "unlink"):
        parser = actions.add_parser(operation)
        parser.add_argument("source")
        parser.add_argument("target", help="Built-in product or registered peer ID")

    routing = cmds.add_parser("routing", help="Configure explicit priority routes for model='auto'.")
    r_actions = routing.add_subparsers(dest="action", required=True)
    r_actions.add_parser("list")
    r_set = r_actions.add_parser("set", help="Set ordered candidate destinations for a role.")
    r_set.add_argument("role", choices=ROLES)
    r_set.add_argument("targets", nargs="+")
    r_clear = r_actions.add_parser("clear", help="Remove routing policy for one role or all roles.")
    r_clear.add_argument("role", choices=ROLES, nargs="?")


def _discover(hub: Hub, model: str) -> list[str]:
    """Use the same read-only provider contracts used for admission."""
    try:
        if model == "gemini":
            return list(gemini_pool(hub.routes.settings[model])[1])
        if model == "modu":
            return list(modu_pool(hub.routes.settings[model])[1])
        return hub.routes.registered(hub.routes.capabilities(model))
    except GatewayAuthError:
        if model == "modu":
            raise Problem(503, "modu_gateway_auth") from None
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
        elif name == "dots" or fixed_account(name, route) is not None:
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
    require(fixed_account(model, cfg) is None, "account_pool_fixed", 409)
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


def _routing_change(hub: Hub, args: argparse.Namespace) -> bool:
    data = hub.routes.settings
    peers = set(data.get("peers", ()))
    current = dict(data.get("routing", {}))
    if args.action == "clear":
        if args.role is None:
            if not current:
                return False
            data.pop("routing", None)
            return True
        if args.role not in current:
            return False
        current.pop(args.role, None)
        if current:
            data["routing"] = current
        else:
            data.pop("routing", None)
        return True
    require(args.action == "set")
    targets = list(args.targets)
    require(1 <= len(targets) <= 16 and len(set(targets)) == len(targets)
            and all(t in PRODUCTS or t in peers for t in targets), "invalid_routing")
    if current.get(args.role) == targets:
        return False
    current[args.role] = targets
    data["routing"] = current
    return True


def _save(home: Path, data: dict, keys: list[Path]) -> None:
    """Stage the private config before publishing a new identity. Commit with one rename."""
    raw = (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode()
    _read_json(raw)  # Enforce the reader's byte limit before replacing a working config.
    staged = tempfile.NamedTemporaryFile(dir=home, delete=False)
    created = {}
    try:
        with staged:
            staged.write(raw)
            staged.flush()
            os.fsync(staged.fileno())
        for key in keys:
            try:
                fd = os.open(key, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            except FileExistsError:
                raise Problem(409, "peer_identity_used") from None
            with os.fdopen(fd, "w") as fp:
                created[key] = os.fstat(fp.fileno())
                fp.write(secrets.token_urlsafe(32) + "\n")
                fp.flush()
                os.fsync(fp.fileno())
        os.replace(staged.name, home / "config.json")
    except (OSError, Problem):
        for path, original in created.items():
            if os.path.samestat(original, path.lstat()):
                path.unlink()
        raise
    finally:
        Path(staged.name).unlink(missing_ok=True)


def execute(api: ModuleType, home: Path, cmd: str, *, action: str, **options) -> dict[str, bool | str | list | dict | tuple]:
    """The CLI checks owner access before entry. Serialize edits with the serving process."""
    args = argparse.Namespace(action=action, **options)
    with api.exclusive(home) if action != "list" else nullcontext():
        hub, _, _ = api.load(home)
        data = hub.routes.settings
        if cmd == "accounts":
            changed = action != "list" and _pool_change(hub, args)
        elif cmd == "routing":
            changed = action != "list" and _routing_change(hub, args)
        else:
            require(cmd == "peers")
            if action == "lead":
                args.members = [args.lead, *args.targets]
                if args.title is None:
                    args.title = f"Bot Hub · {args.lead}"
                peer_setup.validate_targets(args, hub, home)
            changed = action != "list" and peer_setup.change(hub, args)
        if action in ("connect", "lead"):
            api.ports()
            title, members, room = peer_setup.room_for(hub, args)
        if changed:
            api.validate_settings(data)
            _save(home, data, [api.credential_path(home, n) for n in data.get("peers", []) if n not in hub.peers])
        if action in ("connect", "lead"):
            if changed:
                hub, _, _ = api.load(home)
            uid = room or hub.open_thread("owner", title, members)["id"]
            if action == "lead":
                client = api.omp_config(home, args.lead, uid)["mcpServers"]["bothub"]
                result = peer_setup.export(home, peer_setup.Profile(args.lead, tuple(sorted(args.targets)), uid), client)
                # Only publish delegation rights after the lead extension is ready.
                grants_changed = False
                for target in args.targets:
                    link = argparse.Namespace(action="link", source=args.lead, target=target)
                    grants_changed = peer_setup.change(hub, link) or grants_changed
                if grants_changed:
                    api.validate_settings(hub.routes.settings)
                    _save(home, hub.routes.settings, [])
                return {**result, "changed": changed or not room or result["changed"] or grants_changed}
            return {"changed": changed or not room, "thread": uid,
                    "omp_extension_args": ["-e", str(Path(__file__).resolve().with_name("inbox.mjs")),
                                           "--bothub-python", sys.executable],
                    "clients": {name: api.omp_config(home, name, uid) for name in members}}
        if cmd == "accounts":
            result = _accounts(hub, options.get("model"))
        elif cmd == "routing":
            result = {"routing": data.get("routing", {})}
        else:
            result = {"peers": data.get("peers", []), "edges": data["edges"]}
        return {"changed": changed, **result}
