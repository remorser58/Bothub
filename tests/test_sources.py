"""Only local fixtures and a mocked Git CLI. No provider code is imported."""
import contextlib
import errno
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import sources
from sources import SourceError, resolve_sources


class Sources(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.manifest = self.root / "pins.json"
        self.files = {"server.py": b"raise RuntimeError\n", "connect.py": b"pass\n"}
        self.pins = {
            name: {"repo": repo, "commit": str(i) * 40,
                   "files": {f: hashlib.sha256(b).hexdigest() for f, b in self.files.items()}}
            for i, (name, repo) in enumerate(sources.REPOS.items(), 1)
        }
        self.manifest.write_text(json.dumps(self.pins))
        manifest = patch.object(sources, "PINS", self.manifest)
        manifest.start()
        self.addCleanup(manifest.stop)
        runner = patch.object(subprocess, "run")
        self.git = runner.start()
        self.addCleanup(runner.stop)
        self.git.side_effect = self.mock_git

    def make(self, repo, parent=None):
        dest = (parent or self.root) / repo
        dest.mkdir()
        for file, data in self.files.items():
            (dest / file).write_bytes(data)
        return dest

    def mock_git(self, args, *, cwd, env, **options):
        self.assertIn("core.hooksPath=/dev/null", args)
        self.assertIs(options["stderr"], subprocess.DEVNULL)
        self.assertNotIn("GIT_DIR", env)
        self.assertEqual(env["GIT_TERMINAL_PROMPT"], "0")
        self.assertNotEqual(cwd, self.root)
        if "clone" in args:
            self.assertIn("--no-checkout", args)
            self.assertEqual(args[-2], f"https://github.com/remorser58/{args[-1]}.git")
            self.make(args[-1], cwd)
        else:
            repo = args[args.index("-C") + 1]
            commit = next(p["commit"] for p in self.pins.values() if p["repo"] == repo)
            if "checkout" in args:
                self.assertEqual(args[-1], commit)
                self.assertIn("--detach", args)
            else:
                self.assertIn("rev-parse", args)
                return subprocess.CompletedProcess(args, 0, commit.encode() + b"\n")
        return subprocess.CompletedProcess(args, 0, b"")

    def test_local_subset_and_no_import(self):
        dest = self.make("Musemation")
        (dest / "README.md").touch()
        (dest / "tests").mkdir()
        self.assertEqual(resolve_sources(self.root, ["muse"], True), {"muse": dest})
        self.git.assert_not_called()

    def test_no_implicit_download(self):
        for names, fetch in [([], True), (["fusion"], True), (["duet"], "false"), (["duet"], False)]:
            with self.assertRaises(SourceError):
                resolve_sources(self.root, names, fetch)
        self.git.assert_not_called()

    def test_bad_manifest(self):
        self.manifest.write_text('{"duet": {}, "duet": ' + json.dumps(self.pins["duet"]) + '}')
        with self.assertRaisesRegex(SourceError, "pins.json"):
            resolve_sources(self.root, ["duet"], True)
        for key, value in [("repo", "../outside"), ("commit", "--help"), ("files", {}),
                           ("files", {"server.py": "a" * 64, "../x.py": "b" * 64})]:
            self.manifest.write_text(json.dumps({"duet": {**self.pins["duet"], key: value}}))
            with self.assertRaisesRegex(SourceError, "pins.json"):
                resolve_sources(self.root, ["duet"], True)
        self.git.assert_not_called()

    def test_tamper_missing_or_symlink_blocks_all_fetches(self):
        dest = self.make("Duetomation")
        file = dest / "connect.py"
        original = self.root / "saved.py"
        file.rename(original)
        for change in (lambda: None, lambda: file.write_bytes(b"bad"), lambda: file.symlink_to(original),
                       lambda: os.link(original, file), lambda: os.mkfifo(file)):
            change()
            with self.assertRaises(SourceError):
                resolve_sources(self.root, ["muse", "duet"], True)
            file.unlink(missing_ok=True)
        self.git.assert_not_called()

    def test_broken_and_directory_symlinks(self):
        for name in ["other", "missing"]:
            if name == "other":
                self.make(name)
            link = self.root / "Musemation"
            link.symlink_to(self.root / name)
            with self.assertRaises(SourceError):
                resolve_sources(self.root, ["muse"], True)
            link.unlink()
        self.git.assert_not_called()

    def test_extra_modules_block_the_checkout(self):
        dest = self.make("Musemation")
        for name in ["extra.py", "server.pyc", "os.so", "ssl", "browser_driver.mjs", "extra.mjs"]:
            path = dest / name
            path.mkdir() if name == "ssl" else path.touch()
            with self.assertRaises(SourceError):
                resolve_sources(self.root, ["muse"])
            path.rmdir() if path.is_dir() else path.unlink()

    def test_browser_checkout_requires_exact_driver_and_release_tool(self) -> None:
        dest = self.make("Duetomation")
        tools = dest / "tools"
        tools.mkdir()
        files = self.pins["duet"]["files"]
        for name in ("browser_driver.mjs", "tools/build_release.py"):
            data = name.encode()
            (dest / name).write_bytes(data)
            files[name] = hashlib.sha256(data).hexdigest()
        self.manifest.write_text(json.dumps(self.pins))
        self.assertEqual(resolve_sources(self.root, ["duet"]), {"duet": dest})
        for name in ("browser_driver.mjs", "tools/build_release.py"):
            with self.subTest(name=name):
                (dest / name).write_bytes(b"changed")
                with self.assertRaisesRegex(SourceError, name):
                    resolve_sources(self.root, ["duet"])
                (dest / name).write_bytes(name.encode())
        unexpected = tools / "__init__.py"
        unexpected.touch()
        with self.assertRaises(SourceError):
            resolve_sources(self.root, ["duet"])
        unexpected.unlink()
        real = self.root / "external-tools"
        tools.rename(real)
        tools.symlink_to(real, target_is_directory=True)
        with self.assertRaises(SourceError):
            resolve_sources(self.root, ["duet"])
        self.git.assert_not_called()

    @contextlib.contextmanager
    def group(self, gid, primary, listed, attributes):
        """Pin who is in a group (the accounts whose primary group it is and the names it lists) and the
        extended attributes an entry shows: their names, the errno of a failed read, or None for a
        system that cannot show any. The group is read again for every resolution, so nothing is cleared."""
        users = [SimpleNamespace(pw_name=f"u{uid}", pw_uid=uid, pw_gid=gid) for uid in primary]
        found = {"return_value": SimpleNamespace(gr_mem=listed)} if listed is not None else {"side_effect": KeyError}
        look = (None if attributes is None else Mock(side_effect=OSError(attributes, "refused"))
                if isinstance(attributes, int) else Mock(return_value=attributes))
        with patch.object(sources.grp, "getgrgid", **found), \
                patch.object(sources.pwd, "getpwuid", return_value=SimpleNamespace(pw_name="me")), \
                patch.object(sources.pwd, "getpwall", return_value=users), \
                patch.object(sources.os, "listxattr", look, create=True):
            yield

    def test_group_write_is_trusted_only_when_it_reaches_this_account_alone(self):
        dest = self.make("Musemation")
        me, guest = os.getuid(), os.getuid() + 1
        cases = (  # mode bit, accounts whose primary group it is, names it lists, extended attributes, trusted
            (0o020, [me], [], [], True),                # the per-user group of a Linux account
            (0o020, [me, guest], [], [], False),        # the same group once another account joined it
            (0o020, [], ["me"], [], True),              # a group that lists this account and nobody else
            (0o020, [me], ["guest"], [], False),        # another account is listed
            (0o020, [], [], [], False),                 # a group of nobody
            (0o020, [me], None, [], False),             # a group the system does not know
            (0o020, [me], [], ["user.note"], True),     # an attribute that is no access control list
            (0o020, [me], [], errno.ENOTSUP, True),     # a volume without extended attributes
            (0o020, [me], [], ["system.posix_acl_access"], False),  # the group bits are an ACL's mask
            (0o020, [me], [], errno.EACCES, False),     # the attributes cannot be read
            (0o020, [me], [], None, False),             # a system that cannot show them, such as macOS
            (0o002, [me], [], [], False),               # anyone may write
        )
        for path in (self.root, dest, dest / "server.py"):
            mode = path.stat().st_mode
            for bit, primary, listed, attributes, trusted in cases:
                path.chmod(mode | bit)
                with self.subTest(path=path.name, bit=oct(bit), primary=primary, listed=listed, attributes=attributes), \
                        self.group(path.stat().st_gid, primary, listed, attributes):
                    if trusted:
                        self.assertEqual(resolve_sources(self.root, ["muse"]), {"muse": dest})
                    else:
                        with self.assertRaises(SourceError):
                            resolve_sources(self.root, ["muse"])
                path.chmod(mode)

    def test_only_fetch_missing_verify_and_reuse(self):
        duet = self.make("Duetomation")
        with patch.dict(os.environ, GIT_DIR="/should/not/pass"):
            got = resolve_sources(self.root, ["duet", "muse"], True)
        self.assertEqual(got, {"duet": duet, "muse": self.root / "Musemation"})
        self.assertEqual(resolve_sources(self.root, ["muse", "duet"]), got)
        self.assertEqual(self.git.call_count, 3)

    def test_missing_parent_created_only_on_request(self):
        parent = self.root / "new"
        with self.assertRaises(SourceError):
            resolve_sources(parent, ["duet"])
        self.assertFalse(parent.exists())
        self.assertEqual(resolve_sources(parent, ["duet"], True), {"duet": parent / "Duetomation"})

    def test_existing_destination_is_never_updated(self):
        def appeared(args, **kw):
            result = self.mock_git(args, **kw)
            if "rev-parse" in args:
                (self.root / "Duetomation").mkdir()
            return result
        self.git.side_effect = appeared
        with self.assertRaises(SourceError):
            resolve_sources(self.root, ["duet"], True)
        self.assertEqual(list((self.root / "Duetomation").iterdir()), [])

    def test_fetch_errors_hide_details_and_remove_temporary_directories(self):
        secret = "https://secret@github.com/"
        for err in [FileNotFoundError(secret), subprocess.TimeoutExpired(secret, 5),
                    subprocess.CalledProcessError(128, secret)]:
            self.git.side_effect = err
            with self.assertRaises(SourceError) as raised:
                resolve_sources(self.root, ["duet"], True)
            self.assertNotIn(secret, str(raised.exception))
            self.assertEqual(list(self.root.iterdir()), [self.manifest])

    def test_bad_second_clone_never_publishes_unverified_tree(self):
        def corrupt(args, **kw):
            result = self.mock_git(args, **kw)
            if args[-1] == "Musemation":
                (kw["cwd"] / "Musemation" / "server.py").write_bytes(b"wrong")
            return result
        self.git.side_effect = corrupt
        with self.assertRaisesRegex(SourceError, "server.py"):
            resolve_sources(self.root, ["duet", "muse"], True)
        self.assertEqual(list(self.root.iterdir()), [self.manifest])

    def test_bad_commit_rejected(self):
        def wrong_head(args, **kw):
            result = self.mock_git(args, **kw)
            return subprocess.CompletedProcess(args, 0, b"0" * 40) if "rev-parse" in args else result
        self.git.side_effect = wrong_head
        with self.assertRaisesRegex(SourceError, "커밋"):
            resolve_sources(self.root, ["duet"], True)
        self.assertEqual(list(self.root.iterdir()), [self.manifest])
