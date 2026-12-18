"""Offline Discord onboarding. Only the running bot authenticates with Discord."""
from contextlib import contextmanager
from dataclasses import dataclass, field
import getpass
import json
import os
from pathlib import Path
import re
import stat
import sys
import warnings

from core import Problem, require
from providers import _read_json


MODELS = ("dots", "duet", "muse", "gemini")
TEAM_MODELS = ("dots", "duet", "muse", "pickle", "keyring", "modu", "bird")
ALLOWED_MODELS = (*TEAM_MODELS, "gemini", "auto")
PORTAL = "https://discord.com/developers/applications"
PERMISSIONS = (1 << 10) | (1 << 11) | (1 << 16)
_FIELDS = {"bot_id", "owner_id", "guild_id", "channel_id", "models"}
_OPTIONAL_FIELDS = {"ops_channel_id", "portal_base_url", "gateway", "allow_voice", "topic_context"}


@dataclass(frozen=True)
class Bot:
    bot_id: str
    owner_id: str
    guild_id: str
    channel_id: str
    token: str = field(repr=False)
    models: tuple[str, ...]
    ops_channel_id: str | None = None
    portal_base_url: str | None = None
    gateway: bool = False
    allow_voice: bool = False
    topic_context: bool = True


def _invite(bot_id, guild_id, permissions=PERMISSIONS):
    return (f"https://discord.com/oauth2/authorize?client_id={bot_id}&scope=bot"
            f"&permissions={permissions}&guild_id={guild_id}&disable_guild_select=true")


def guide() -> dict:
    """Return instructions only. No filesystem access, browser or networking."""
    return {
        "portal": PORTAL,
        "steps": [
            "개인용 비공개 서버에 일반 텍스트 채널을 만드세요. 채널을 볼 수 있는 사람에게 답변이 보입니다.",
            "Developer Portal의 New Application에서 공용 봇 1개 또는 팀 봇 7개를 만드세요.",
            "Installation에서 Guild Install을 사용하세요. General Information의 Application ID가 봇 ID입니다.",
            "Bot 탭의 봇 토큰은 비밀번호 관리자에 보관하세요. Reset Token은 기존 토큰을 무효화합니다.",
            "전용 채팅과 담당 작업에서 멘션 없이 대화하려면 Bot 탭의 Message Content Intent를 켜세요. 전체 채팅에서는 봇을 멘션하세요.",
            "Discord 사용자 설정 → 고급 → 개발자 모드를 켜고 본인, 서버, 채널의 ID를 복사하세요.",
            "python3 -B bothub.py discord setup을 본인 터미널에서 실행하세요. 토큰은 숨김 입력란에만 넣으세요.",
            "출력된 봇별 초대 링크에서 서버와 권한을 확인하세요. 봇의 채널 접근은 전용 채널로 제한하세요.",
            "봇을 실행한 뒤 실제 봇을 멘션하여 @Bot status를 보내세요. 모델 요청에는 계정 사용량이 발생할 수 있습니다.",
        ],
        "permissions": ["View Channel", "Send Messages", "Read Message History"],
        "invite_template": _invite("APPLICATION_ID", "GUILD_ID"),
        "examples": ["@Bot status", "@Bot muse 이 문장을 요약해 줘", "@Muse 이 문장을 요약해 줘",
                     "@Bot auto 오늘 할 일을 세 가지로 정리해 줘"],
        "manual": {
            "directory": "BOTHUB_HOME/discord (기본 ~/.bothub/discord), 두 디렉터리 모두 본인 소유 0700",
            "config.json": {"bots": [{"bot_id":"APPLICATION_ID", "owner_id":"USER_ID",
                                     "guild_id":"SERVER_ID", "channel_id":"CHANNEL_ID", "models":list(ALLOWED_MODELS)}]},
            "files": "ID를 실제 숫자 문자열로 바꾸고 봇 1~8개에 각각 허용할 대상만 models에 남기세요.",
            "auto": "auto를 추가하기 전에 python3 -B bothub.py routing list로 worker 정책을 확인하세요. 허브는 봇의 models 목록과 별도로 정책에 따라 대상을 고릅니다.",
            "secrets": "봇마다 <bot_id>.key에 Bot 접두어 없이 토큰 한 줄만 저장하세요. config.json과 키는 본인 소유 0600입니다.",
            "privacy": "로컬에 평문으로 저장됩니다. 채팅, 명령 인자, 저장소에 토큰을 넣지 마세요. 사용자 토큰은 지원하지 않습니다.",
        },
    }


def _snowflake(value):
    require(isinstance(value, str) and re.fullmatch(r"[1-9][0-9]{14,19}", value)
            and int(value) < 1 << 64, "discord_invalid_id")
    return value


def _token(value):
    # Treat bot tokens as opaque. Syntax checks cannot establish identity or validity.
    require(isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_.-]{40,256}", value)
            and not value.lower().startswith("mfa."), "discord_invalid_bot_token")
    return value


def _validate(records, get_token, *, local_token=None):
    require(type(records) is list and 1 <= len(records) <= 8, "discord_invalid_bot_count")
    result = []
    for item in records:
        optional = _OPTIONAL_FIELDS | ({"local_token"} if local_token else set())
        require(type(item) is dict and _FIELDS <= item.keys() <= (_FIELDS | optional), "discord_invalid_config")
        require(type(item.get("local_token", False)) is bool, "discord_invalid_config")
        for key in ("bot_id", "owner_id", "guild_id", "channel_id"):
            _snowflake(item[key])
        if item.get("ops_channel_id") is not None:
            _snowflake(item["ops_channel_id"])
        portal_url = item.get("portal_base_url")
        if portal_url is not None:
            require(isinstance(portal_url, str) and portal_url.startswith(("http://127.0.0.1", "http://localhost", "https://")),
                    "discord_invalid_config")
        for flag_key in ("gateway", "allow_voice", "topic_context"):
            if flag_key in item:
                require(type(item[flag_key]) is bool, "discord_invalid_config")
        require(item["owner_id"] != item["bot_id"], "discord_invalid_owner")
        models = item["models"]
        require(type(models) is list and 1 <= len(models) <= len(ALLOWED_MODELS)
                and all(m in ALLOWED_MODELS for m in models) and len(set(models)) == len(models),
                "discord_invalid_models")
        bot_id = item["bot_id"]
        require(all(b.bot_id != bot_id for b in result), "discord_duplicate_bot")
        read = local_token if item.get("local_token") else get_token
        token = _token(read(bot_id))
        require(all(b.token != token for b in result), "discord_duplicate_token")
        result.append(Bot(
            bot_id, item["owner_id"], item["guild_id"], item["channel_id"],
            token, tuple(models),
            ops_channel_id=item.get("ops_channel_id"),
            portal_base_url=portal_url,
            gateway=bool(item.get("gateway", False)),
            allow_voice=bool(item.get("allow_voice", False)),
            topic_context=bool(item.get("topic_context", True)),
        ))
    return result


@contextmanager
def _directory(name, parent=None):
    # Bind subsequent opens to this directory, including when its name is replaced.
    fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
    try:
        info = os.fstat(fd)
        require(info.st_uid == os.getuid() and stat.S_IMODE(info.st_mode) == 0o700,
                "discord_unsafe_directory")
        yield fd
    finally:
        os.close(fd)


def _read(folder, name, limit):
    fd = os.open(name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=folder)
    with os.fdopen(fd, "rb") as fp:
        info = os.fstat(fp.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and info.st_nlink == 1
                and stat.S_IMODE(info.st_mode) == 0o600 and 0 < info.st_size <= limit,
                "discord_unsafe_file")
        raw = fp.read(limit + 1)
        require(len(raw) == info.st_size, "discord_file_changed")
        return raw


def load(home: Path, *, bot_home: Path | None = None) -> list[Bot]:
    try:
        with _directory(home) as root, _directory("discord", root) as folder:
            data = _read_json(_read(folder, "config.json", 16384))
            require(data.keys() == {"bots"}, "discord_invalid_config")

            def read_token(bot_id):
                value = _read(folder, bot_id + ".key", 258).decode("ascii")
                return value.removesuffix("\r\n") if value.endswith("\r\n") else value.removesuffix("\n")

            if bot_home is not None:
                available = {bot.bot_id: bot for bot in load(bot_home)}

                def configured(bot_id):
                    require(bot_id in available, "discord_unknown_bot")
                    return available[bot_id].token

                def local(bot_id):
                    require(bot_id not in available, "discord_duplicate_bot")
                    return read_token(bot_id)

                bots = _validate(data["bots"], configured, local_token=local)
                for bot in bots:
                    if bot.bot_id in available:
                        require(bot.guild_id != available[bot.bot_id].guild_id, "discord_wrong_channel")
                return bots

            return _validate(data["bots"], read_token)
    except (ValueError, OSError, RecursionError):
        raise Problem(400, "discord_config_unavailable") from None


def _write(folder, name, raw):
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    with os.fdopen(os.open(name, flags, 0o600, dir_fd=folder), "wb") as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())


def _secret_input(bot_id):
    # getpass may otherwise fall back to echoing characters on an unsuitable terminal.
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        return getpass.getpass(f"{bot_id} 봇 토큰 (숨김 입력)  ")


def _collect():
    print("Discord 개인 봇 설정", PORTAL, file=sys.stderr)
    print("봇 토큰은 이 기기에 평문 0600으로 보관됩니다. 사용자 토큰은 입력하지 마세요.", file=sys.stderr)
    print(f"공용 봇의 기본 대상은 {', '.join(MODELS)}입니다. discord/config.json의 models에서 {', '.join(ALLOWED_MODELS)} 중 선택할 수 있습니다.", file=sys.stderr)
    count = input("공용 봇 1개 또는 팀 봇 7개를 선택하세요 [1/7, 기존 구성 4/6]  ").strip()
    require(count in ("1", "4", "6", "7"), "discord_invalid_bot_count")
    owner = _snowflake(input("본인 Discord 사용자 ID  ").strip())
    guild = _snowflake(input("Discord 서버 ID  ").strip())
    records = []
    # Keep the original four-route and six-route presets for existing installations.
    selected = TEAM_MODELS if count == "7" else TEAM_MODELS[:6] if count == "6" else MODELS
    for targets in ([selected] if count == "1" else [(m,) for m in selected]):
        label = ", ".join(targets)
        bot = _snowflake(input(f"{label} 봇의 Application ID  ").strip())
        previous = records[-1]["channel_id"] if records else ""
        hint = f" (Enter로 {previous} 재사용)" if previous else ""
        channel = _snowflake(input(f"{label} 전용 텍스트 채널 ID{hint}  ").strip() or previous)
        records.append(dict(bot_id=bot, owner_id=owner, guild_id=guild, channel_id=channel, models=list(targets)))
    print(f"소유자 {owner}  서버 {guild}", file=sys.stderr)
    for record in records:
        print(record["bot_id"], "→", record["channel_id"], ", ".join(record["models"]), file=sys.stderr)
    require(input("이 매핑과 봇 토큰을 로컬에 저장하려면 SAVE를 입력하세요  ").strip() == "SAVE",
            "discord_setup_cancelled")
    return records, _validate(records, _secret_input)


def setup(home: Path) -> dict:
    """Create once. Missing or interrupted setups are never overwritten."""
    require(sys.stdin.isatty() and sys.stdout.isatty() and sys.stderr.isatty(),
            "discord_interactive_terminal_required")
    try:
        if os.path.lexists(home):
            with _directory(home) as root:
                require("discord" not in os.listdir(root), "discord_setup_exists", 409)
        records, bots = _collect()
        home.mkdir(mode=0o700, exist_ok=True, parents=True)
        with _directory(home) as root:
            os.mkdir("discord", 0o700, dir_fd=root)
            with _directory("discord", root) as folder:
                for bot in bots:
                    _write(folder, bot.bot_id + ".key", (bot.token + "\n").encode("ascii"))
                # Publish the nonsecret manifest only after all private keys are durable.
                _write(folder, "config.json", (json.dumps({"bots":records}, indent=2) + "\n").encode())
        require(load(home) == bots, "discord_setup_changed")
        return {"configured":len(bots), "authenticated":False,
                "invites":[{"bot_id":b.bot_id, "models":list(b.models),
                            "url":_invite(b.bot_id, b.guild_id)} for b in bots],
                "next":"위 링크에서 봇을 추가하고 지정한 비공개 채널에만 권한을 부여하세요. 로그인과 실행은 별도입니다."}
    except (EOFError, getpass.GetPassWarning):
        raise Problem(400, "discord_interactive_terminal_required") from None
    except FileExistsError:
        raise Problem(409, "discord_setup_exists") from None
    except (ValueError, OSError):
        raise Problem(400, "discord_setup_failed") from None
