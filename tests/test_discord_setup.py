"""Terminal and private-file checks only. No Discord API or credential access."""
from contextlib import contextmanager
import io
import json
import os
from pathlib import Path
import stat
import tempfile
import unittest
from unittest import mock
from urllib.parse import parse_qs, urlsplit
import warnings

from core import Problem
import discord_setup as ds


OWNER, GUILD, CHANNEL = (str(111111111111111110 + i) for i in range(3))
BOTS = [str(222222222222222220 + i) for i in range(4)]
TOKENS = [f"fake.{i}." + ("x"*52) for i in range(4)]
ONE = ["1", OWNER, GUILD, BOTS[0], CHANNEL, "SAVE"]
FOUR = ["4", OWNER, GUILD, BOTS[0], CHANNEL, BOTS[1], "", BOTS[2], "", BOTS[3], "", "SAVE"]


class Terminal(io.StringIO):
    def isatty(self):
        return True


@contextmanager
def prompts(answers=ONE, hidden=TOKENS):
    stream = Terminal()
    with mock.patch.object(ds.sys, "stdin", Terminal()), mock.patch.object(ds.sys, "stdout", stream), \
            mock.patch.object(ds.sys, "stderr", stream), mock.patch("builtins.input", side_effect=answers), \
            mock.patch.object(ds.getpass, "getpass", side_effect=hidden) as ask:
        yield stream, ask


class DiscordSetupTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve() / "hub"
        self.folder = self.home / "discord"
        self.config = self.folder / "config.json"
        self.key = self.folder / (BOTS[0] + ".key")

    def create(self):
        with prompts() as (stream, ask):
            summary = ds.setup(self.home)
        ask.assert_called_once()
        self.assertNotIn(TOKENS[0], stream.getvalue() + json.dumps(summary))
        return summary

    def test_setup_without_network_and_no_secret_in_summaries(self):
        with mock.patch("socket.socket", side_effect=AssertionError("unexpected network")):
            guide = ds.guide()
            self.assertIn("https://discord.com/developers/applications", guide["portal"])
            self.assertEqual(len(guide["permissions"]), 3)
            self.assertFalse(self.home.exists())
            summary = self.create()
            bot, = ds.load(self.home)
        self.assertFalse(summary["authenticated"])
        self.assertEqual(summary["configured"], 1)
        self.assertEqual((bot.bot_id,bot.owner_id,bot.guild_id,bot.channel_id),
                         (BOTS[0],OWNER,GUILD,CHANNEL))
        self.assertEqual(bot.models, ("dots","duet","muse","gemini"))
        self.assertEqual(bot.token, TOKENS[0])
        self.assertNotIn(bot.token, repr(bot) + self.config.read_text())
        for path in (self.home, self.folder, self.config, self.key):
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o700 if path.is_dir() else 0o600)
        url = urlsplit(summary["invites"][0]["url"])
        self.assertEqual((url.scheme,url.netloc,url.path), ("https","discord.com","/oauth2/authorize"))
        self.assertEqual(parse_qs(url.query), {
            "client_id":[bot.bot_id],"guild_id":[GUILD],"scope":["bot"],
            "permissions":["68608"],"disable_guild_select":["true"]})

    def test_four_bot_binding_and_reused_channel(self):
        with prompts(FOUR) as (stream, ask):
            summary = ds.setup(self.home)
        self.assertEqual(ask.call_count, 4)
        self.assertEqual(summary["configured"], 4)
        bots = ds.load(self.home)
        for i, bot in enumerate(bots):
            self.assertEqual((bot.bot_id, bot.channel_id, bot.token, bot.models),
                             (BOTS[i], CHANNEL, TOKENS[i], (ds.MODELS[i],)))
            self.assertNotIn(bot.token, repr(bots)+stream.getvalue()+str(summary)+self.config.read_text())

    def test_manual_subset_and_strict_model_config(self):
        self.create()
        item = json.loads(self.config.read_bytes())["bots"][0]
        item["models"] = ["muse", "dots"]
        self.config.write_text(json.dumps({"bots":[item]}))
        self.assertEqual(ds.load(self.home)[0].models, ("muse", "dots"))
        for change in ({"models":[]},{"models":["dots","dots"]},{"models":["muse",1]},
                       {"models":["all"]},{"models":"dots"},{"token":TOKENS[0]},
                       {"token_file":"../owner.key"},{"bot_id":"../owner"},{"owner_id":BOTS[0]},
                       {"guild_id":"０"*18},{"bot_id":"0"*18},{"channel_id":int(CHANNEL)},
                       {"guild_id":str(2**64)},{"owner_id":"1"}):
            self.config.write_text(json.dumps({"bots":[item | change]}))
            with self.assertRaises(Problem) as caught:
                ds.load(self.home)
            self.assertNotIn(TOKENS[0], str(caught.exception))
        self.config.write_text('{"bots":[],"bots":' + json.dumps([item]) + "}")
        with self.assertRaises(Problem):
            ds.load(self.home)

    def test_no_overwrite_existing_or_partial(self):
        self.create()
        for partial in (False, True):
            if partial:
                self.key.unlink()
                with self.assertRaises(Problem):
                    ds.load(self.home)
            original = {f.name:f.read_bytes() for f in self.folder.iterdir()}
            with prompts([]) as (_, ask), self.assertRaisesRegex(Problem, "discord_setup_exists"):
                ds.setup(self.home)
            ask.assert_not_called()
            self.assertEqual(original, {f.name:f.read_bytes() for f in self.folder.iterdir()})

    def test_no_echo_fallback_or_piped_approval(self):
        with mock.patch.object(ds.sys, "stdin", io.StringIO("SAVE\n")), \
                self.assertRaisesRegex(Problem, "terminal_required"):
            ds.setup(self.home)
        def no_hidden_input(_):
            warnings.warn("unsafe fallback", ds.getpass.GetPassWarning)
            raise AssertionError("input would have been visible")
        with prompts(hidden=no_hidden_input), self.assertRaisesRegex(Problem, "terminal_required"):
            ds.setup(self.home)
        with prompts(ONE[:-1] + ["yes"]) as (_, ask), self.assertRaisesRegex(Problem, "cancelled"):
            ds.setup(self.home)
        ask.assert_not_called()
        self.assertFalse(self.home.exists())

    def test_secret_validation_before_writes(self):
        for invalid in ("", "x"*39, "y"*257, "Bot "+TOKENS[0], "mfa."+TOKENS[0],
                        TOKENS[0]+"\nX: bad", "한"*55, TOKENS[0]+" "):
            with prompts(hidden=[invalid]), self.assertRaisesRegex(Problem, "invalid_bot_token") as caught:
                ds.setup(self.home)
            self.assertNotIn(TOKENS[0], str(caught.exception))
            self.assertFalse(self.home.exists())
        for ids, tokens in ((FOUR,[TOKENS[0]]*4),(FOUR[:5]+[BOTS[0]]+FOUR[6:],TOKENS)):
            with prompts(ids, tokens), self.assertRaisesRegex(Problem, "discord_duplicate"):
                ds.setup(self.home)
            self.assertFalse(self.home.exists())

    def test_permissions_and_links(self):
        self.create()
        for path in (self.home, self.folder, self.config, self.key):
            mode = stat.S_IMODE(path.stat().st_mode)
            path.chmod(mode | 0o040)
            with self.assertRaises(Problem):
                ds.load(self.home)
            path.chmod(mode)
            real = path.with_name(path.name+".orig")
            path.rename(real)
            path.symlink_to(real)
            with self.assertRaises(Problem):
                ds.load(self.home)
            path.unlink()
            real.rename(path)
        copy = self.home / "alias"
        os.link(self.key, copy)
        with self.assertRaises(Problem):
            ds.load(self.home)
        self.key.unlink()
        os.mkfifo(self.key, 0o600)
        with self.assertRaises(Problem):
            ds.load(self.home)

    def test_key_file_cannot_inject_headers_or_use_multiple_lines(self):
        self.create()
        for text in (TOKENS[0]+"\r\n"+TOKENS[1], TOKENS[0]+"\n\n", TOKENS[0]+"\x00", TOKENS[0]+"\r"):
            self.key.write_text(text)
            with self.assertRaisesRegex(Problem, "invalid_bot_token"):
                ds.load(self.home)

    def test_bird_and_seven_bot_team_presets_and_limits(self):
        self.assertIn("bird", ds.TEAM_MODELS)
        self.assertIn("bird", ds.ALLOWED_MODELS)
        self.create()
        item = json.loads(self.config.read_bytes())["bots"][0]
        item["models"] = ["bird", "modu"]
        self.config.write_text(json.dumps({"bots": [item]}))
        self.assertEqual(ds.load(self.home)[0].models, ("bird", "modu"))

        for count, expected in (("6", ds.TEAM_MODELS[:6]), ("7", ds.TEAM_MODELS)):
            home = self.home.with_name(f"team_{count}")
            n = len(expected)
            bots = [str(333333333333333330 + i) for i in range(n)]
            toks = [f"fake.team.{i}." + ("y" * 48) for i in range(n)]
            answers = [count, OWNER, GUILD, bots[0], CHANNEL]
            for b in bots[1:]:
                answers.extend([b, ""])
            answers.append("SAVE")
            with prompts(answers, toks):
                summary = ds.setup(home)
            self.assertEqual(summary["configured"], n)
            loaded = ds.load(home)
            self.assertEqual([b.models for b in loaded], [(m,) for m in expected])

        eight = [dict(item, bot_id=str(444444444444444440 + i), models=[ds.ALLOWED_MODELS[i]])
                 for i in range(8)]
        key_dir = self.home / "discord"
        for i in range(8):
            k = key_dir / (eight[i]["bot_id"] + ".key")
            k.write_text(f"fake.eight.{i}." + ("z" * 48) + "\n")
            k.chmod(0o600)
        self.config.write_text(json.dumps({"bots": eight}))
        self.assertEqual(len(ds.load(self.home)), 8)

        nine = eight + [dict(item, bot_id=str(444444444444444448), models=["auto"])]
        self.config.write_text(json.dumps({"bots": nine}))
        with self.assertRaisesRegex(Problem, "discord_invalid_bot_count"):
            ds.load(self.home)
