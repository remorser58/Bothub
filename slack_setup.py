"""Offline Slack onboarding. Only the running bot authenticates with Slack."""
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

from core import PRODUCTS, Problem, require
from providers import _read_json


MODELS = ("dots", "duet", "muse", "gemini")
ALLOWED_MODELS = (*PRODUCTS, "auto")
PORTAL = "https://api.slack.com/apps"
_FIELDS = {"bot_id", "owner_id", "channel_id", "models"}
_OPTIONAL_FIELDS = {"ops_channel_id", "portal_base_url", "app_token_file", "gateway", "allow_voice", "topic_context"}


@dataclass(frozen=True)
class Bot:
    bot_id: str
    owner_id: str
    channel_id: str
    token: str = field(repr=False)
    models: tuple[str, ...]
    ops_channel_id: str | None = None
    portal_base_url: str | None = None
    app_token_file: str | None = None
    gateway: bool = False
    allow_voice: bool = False
    topic_context: bool = True


def guide() -> dict:
    """Return instructions only. No filesystem access, browser or networking."""
    return {
        "portal": PORTAL,
        "steps": [
            "개인용 비공개 Slack 채널을 만드세요. 채널을 볼 수 있는 사용자에게 답변이 보입니다.",
            "Slack App을 만들고 Bot Token Scopes(app_mentions:read, channels:history, groups:history, channels:read, groups:read, chat:write)를 추가한 뒤 워크스페이스에 설치하세요.",
            "Bot User OAuth Token(xoxb-...)을 비밀번호 관리자에 보관하세요.",
            "Slack 프로필의 Member ID(U...)와 봇의 User ID(U...), 그리고 전용 채널의 Channel ID(C... 또는 G...)를 복사하세요.",
            "전용 채널에 `/invite @봇이름`으로 봇을 초대한 뒤 python3 -B bothub.py slack setup을 실행하세요.",
            "봇을 실행한 뒤 @Bot status 를 보내 동작을 확인하세요.",
        ],
        "scopes": ["app_mentions:read", "channels:history", "groups:history", "channels:read", "groups:read", "chat:write"],
        "examples": ["@Bot status", "@Bot threads", "@Bot steer <thread_id> 결론만 정리해 줘", "@Bot muse 이 문장을 요약해 줘"],
        "manual": {
            "directory": "BOTHUB_HOME/slack (기본 ~/.bothub/slack), 두 디렉터리 모두 본인 소유 0700",
            "config.json": {"bots": [{"bot_id": "BOT_USER_ID", "owner_id": "USER_ID",
                                      "channel_id": "CHANNEL_ID", "models": list(ALLOWED_MODELS)}]},
            "secrets": "봇마다 <bot_id>.key 에 xoxb-... 토큰 한 줄만 저장하세요. config.json과 키는 본인 소유 0600입니다.",
        },
    }


def _user(value):
    require(isinstance(value, str) and re.fullmatch(r"[UW][A-Z0-9]{8,14}", value) is not None, "slack_invalid_id")
    return value


def _channel(value):
    require(isinstance(value, str) and re.fullmatch(r"[CGD][A-Z0-9]{8,14}", value) is not None, "slack_invalid_id")
    return value


def _token(value):
    require(isinstance(value, str) and re.fullmatch(r"xoxb-[A-Za-z0-9-]{20,256}", value) is not None,
            "slack_invalid_bot_token")
    return value


def _validate(records, get_token):
    require(type(records) is list and 1 <= len(records) <= 4, "slack_invalid_bot_count")
    result = []
    for item in records:
        require(type(item) is dict and _FIELDS <= item.keys() <= (_FIELDS | _OPTIONAL_FIELDS), "slack_invalid_config")
        _user(item["bot_id"])
        _user(item["owner_id"])
        _channel(item["channel_id"])
        if item.get("ops_channel_id") is not None:
            _channel(item["ops_channel_id"])
        portal_url = item.get("portal_base_url")
        if portal_url is not None:
            require(isinstance(portal_url, str) and portal_url.startswith(("http://127.0.0.1", "http://localhost", "https://")),
                    "slack_invalid_config")
        app_tok_file = item.get("app_token_file")
        if app_tok_file is not None:
            require(isinstance(app_tok_file, str) and re.fullmatch(r"[A-Za-z0-9._-]{1,80}", app_tok_file) is not None
                    and ".." not in app_tok_file and not app_tok_file.startswith("."), "slack_invalid_config")
        for flag_key in ("gateway", "allow_voice", "topic_context"):
            if flag_key in item:
                require(type(item[flag_key]) is bool, "slack_invalid_config")
        require(item["owner_id"] != item["bot_id"], "slack_invalid_owner")
        models = item["models"]
        require(type(models) is list and 1 <= len(models) <= len(ALLOWED_MODELS)
                and all(m in ALLOWED_MODELS for m in models) and len(set(models)) == len(models),
                "slack_invalid_models")
        bot_id = item["bot_id"]
        require(all(b.bot_id != bot_id for b in result), "slack_duplicate_bot")
        token = _token(get_token(bot_id))
        require(all(b.token != token for b in result), "slack_duplicate_token")
        result.append(Bot(
            bot_id, item["owner_id"], item["channel_id"], token, tuple(models),
            ops_channel_id=item.get("ops_channel_id"),
            portal_base_url=portal_url,
            app_token_file=app_tok_file,
            gateway=bool(item.get("gateway", False)),
            allow_voice=bool(item.get("allow_voice", False)),
            topic_context=bool(item.get("topic_context", True)),
        ))
    return result


@contextmanager
def _directory(name, parent=None):
    fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
    try:
        info = os.fstat(fd)
        require(info.st_uid == os.getuid() and stat.S_IMODE(info.st_mode) == 0o700,
                "slack_unsafe_directory")
        yield fd
    finally:
        os.close(fd)


def _read(folder, name, limit):
    fd = os.open(name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=folder)
    with os.fdopen(fd, "rb") as fp:
        info = os.fstat(fp.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and info.st_nlink == 1
                and stat.S_IMODE(info.st_mode) == 0o600 and 0 < info.st_size <= limit,
                "slack_unsafe_file")
        raw = fp.read(limit + 1)
        require(len(raw) == info.st_size, "slack_file_changed")
        return raw


def load(home: Path) -> list[Bot]:
    try:
        with _directory(home) as root, _directory("slack", root) as folder:
            data = _read_json(_read(folder, "config.json", 16384))
            require(data.keys() == {"bots"}, "slack_invalid_config")

            def read_token(bot_id):
                value = _read(folder, bot_id + ".key", 260).decode("ascii")
                return value.removesuffix("\r\n") if value.endswith("\r\n") else value.removesuffix("\n")

            return _validate(data["bots"], read_token)
    except (ValueError, OSError, RecursionError):
        raise Problem(400, "slack_config_unavailable") from None


def _write(folder, name, raw):
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    with os.fdopen(os.open(name, flags, 0o600, dir_fd=folder), "wb") as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())


def _secret_input(bot_id):
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        return getpass.getpass(f"{bot_id} Slack 봇 토큰 xoxb-... (숨김 입력)  ")


def _collect():
    print("Slack 개인 봇 설정", PORTAL, file=sys.stderr)
    print("봇 토큰은 이 기기에 평문 0600으로 보관됩니다.", file=sys.stderr)
    owner = _user(input("본인 Slack 사용자 ID (U...)  ").strip())
    bot = _user(input("Slack 봇 User ID (U...)  ").strip())
    channel = _channel(input("전용 Slack 채널 ID (C... 또는 G...)  ").strip())
    raw_models = input(f"허용할 모델 (Enter로 기본값 {', '.join(ALLOWED_MODELS)})  ").strip()
    targets = [m.strip().lower() for m in raw_models.split(",") if m.strip()] if raw_models else list(ALLOWED_MODELS)
    records = [dict(bot_id=bot, owner_id=owner, channel_id=channel, models=targets)]
    print(f"소유자 {owner}  봇 {bot} → {channel}  ({', '.join(targets)})", file=sys.stderr)
    require(input("이 매핑과 봇 토큰을 로컬에 저장하려면 SAVE를 입력하세요  ").strip() == "SAVE",
            "slack_setup_cancelled")
    return records, _validate(records, _secret_input)


def setup(home: Path) -> dict:
    require(sys.stdin.isatty() and sys.stdout.isatty() and sys.stderr.isatty(),
            "slack_interactive_terminal_required")
    try:
        if os.path.lexists(home):
            with _directory(home) as root:
                require("slack" not in os.listdir(root), "slack_setup_exists", 409)
        records, bots = _collect()
        home.mkdir(mode=0o700, exist_ok=True, parents=True)
        with _directory(home) as root:
            os.mkdir("slack", 0o700, dir_fd=root)
            with _directory("slack", root) as folder:
                for bot in bots:
                    _write(folder, bot.bot_id + ".key", (bot.token + "\n").encode("ascii"))
                _write(folder, "config.json", (json.dumps({"bots": records}, indent=2) + "\n").encode())
        require(load(home) == bots, "slack_setup_changed")
        return {"configured": len(bots), "authenticated": False,
                "next": "전용 채널에 봇을 초대한 뒤 python3 -B bothub.py slack run 으로 실행하세요."}
    except (EOFError, getpass.GetPassWarning):
        raise Problem(400, "slack_interactive_terminal_required") from None
    except FileExistsError:
        raise Problem(409, "slack_setup_exists") from None
    except (ValueError, OSError):
        raise Problem(400, "slack_setup_failed") from None
