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

from core import ACTIVE, PRODUCTS, ROLES, SINGLES, THREADS, Hub, Problem, require, valid_peer, valid_text
from providers import GatewayAuthError, _read_json, gemini_pool


def arguments(cmds: argparse._SubParsersAction) -> None:
    """Register owner-only management command groups with the shared parser."""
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

    peers = cmds.add_parser("peers", help="Manage peer identities and delegation grants.")
    actions = peers.add_subparsers(dest="action", required=True)
    actions.add_parser("list")
    connect = actions.add_parser("connect", help="Register bots, create their shared room and print per-bot MCP settings.")
    connect.add_argument("members", nargs="+", type=str.lower, help="Bot IDs, e.g. horon cataly superagent openbot dots muse")
    connect.add_argument("--title", default="Bot Hub")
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
        require((args.target in PRODUCTS or args.target in peers) and args.source != args.target,
                "invalid_peer_route")
        edge = args.source + ">" + args.target
        if (edge in edges) == (args.action == "link"):
            return False
        if args.action == "link":
            edges.append(edge)
        else:
            data["edges"] = [e for e in edges if e != edge]
        return True

    if args.action == "remove":
        name = args.name
        require(valid_peer(name), "invalid_peer")
        require(name in peers, "invalid_peer", 404)
        require(not hub.jobs(name, active=True)["jobs"], "peer_busy", 409)
        require(not any(j["model"] == name for j in hub.jobs("owner", active=True)["jobs"]), "peer_busy", 409)
        peers.remove(name)
        data["edges"] = [e for e in edges if not e.startswith(name + ">") and not e.endswith(">" + name)]
        if isinstance(data.get("routing"), dict):
            cleaned = {r: [t for t in lst if t != name] for r, lst in data["routing"].items()}
            cleaned = {r: lst for r, lst in cleaned.items() if lst}
            if cleaned:
                data["routing"] = cleaned
            else:
                data.pop("routing", None)
        # The unregistered key is no longer loaded. Keep it to reserve the identity.
        return True
    names = [args.name] if args.action == "add" else [n for n in args.members if n not in PRODUCTS]
    require(names and all(map(valid_peer, names)), "invalid_peer")
    new = [n for n in names if n not in peers]
    if not new:
        return False
    require(len(peers) + len(new) <= 32, "invalid_peer")
    reserved = set(new)
    # A retired identity must stay reserved even if its key was removed.
    with hub.tx(write=False) as db:
        used = db.execute(f"SELECT 1 FROM jobs WHERE sender IN ({','.join('?'*len(new))}) "
                          f"OR model IN ({','.join('?'*len(new))}) LIMIT 1", (*new, *new))
        require(not used.fetchone() and all(reserved.isdisjoint(json.loads(row[0]))
                                           for row in db.execute("SELECT members FROM threads")), "peer_identity_used", 409)
    data["peers"] = peers + new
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


def execute(api: ModuleType, home: Path, cmd: str, *, action: str, **options) -> dict:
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
            changed = action != "list" and _peer_change(hub, args)
        if action == "connect":
            members = sorted(set(args.members))
            require(len(members) == len(args.members) and 1 <= len(members) <= len(PRODUCTS)+32, "invalid_members")
            api.ports()
            title = valid_text(args.title, 720, "invalid_title").strip()
            with hub.tx(write=False) as db:
                room = db.execute("SELECT id FROM threads WHERE title=? AND members=? ORDER BY rowid LIMIT 1",
                                  (title, json.dumps(members))).fetchone()
                require(room or db.execute("SELECT count(*) FROM threads").fetchone()[0] < THREADS, "thread_limit", 429)
        if changed:
            api.validate_settings(data)
            _save(home, data, [api.credential_path(home, n) for n in data.get("peers", []) if n not in hub.peers])
        if action == "connect":
            if changed:
                hub, _, _ = api.load(home)
            uid = room[0] if room else hub.open_thread("owner", title, members)["id"]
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
