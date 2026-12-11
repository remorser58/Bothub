"""Display a manual Duet credit observation. No service, credentials or routing access."""
from contextlib import contextmanager, suppress
from decimal import Decimal, localcontext
import json
import os
from pathlib import Path
import re
import secrets
import stat
import time


_FILE = "duet-usage.json"
_MONEY = r"(?:0|[1-9][0-9]{0,8}|[1-9][0-9]{0,2}(?:,[0-9]{3}){1,2})(?:\.[0-9]{1,2})?"
_USD = rf"(?:US\$|\$|USD) *({_MONEY})"
_METER = re.compile(rf"{_USD}(?: */ *| of ){_USD} (사용됨|used)", re.I | re.ASCII)
_DAY = re.compile(r"24(?:-| )?(?:hour|hr|h) (?:limit|cap)", re.I | re.ASCII)
_RESET = re.compile(r"(?:[^$/]*초기화|Resets? [^$/]+)", re.I | re.ASCII)
_BAD = "Claude Duet 크레딧과 24시간 한도 두 항목의 제목과 달러 사용액만 복사하세요."


class UsageError(ValueError):
    """Fixed messages only. Never echo pasted content."""


def _parse(raw):
    if not isinstance(raw, str) or not 0 < len(raw) <= 8192 or "\0" in raw:
        raise UsageError(_BAD)
    lines = [" ".join(line.split()) for line in raw.splitlines() if line.strip()]
    if not lines:
        raise UsageError(_BAD)
    title = lines.pop(0).lower()
    korean = title == "claude duet 크레딧"
    if not korean and title not in ("claude duet credits", "claude duet promotional credits"):
        raise UsageError(_BAD)

    def meter():
        if lines and _RESET.fullmatch(lines[0]):
            lines.pop(0)
        match = _METER.fullmatch(lines.pop(0)) if lines else None
        if not match or match[3].lower() != ("사용됨" if korean else "used"):
            raise UsageError(_BAD)
        return [v.replace(",", "") for v in match.groups()[:2]]

    weekly = meter()
    label = lines.pop(0) if lines else ""
    if not (label in ("24시간 한도", "24 시간 한도") if korean else _DAY.fullmatch(label)):
        raise UsageError(_BAD)
    day = meter()
    # Allow the explanatory footer but never scan other panels for possible values.
    for line in lines:
        if (line.lower() == title or _DAY.fullmatch(line) or line in ("24시간 한도", "24 시간 한도")
                or _RESET.fullmatch(line) or re.search(r"[$@/%]|USD|Bearer |https?:|사용됨", line, re.I)):
            raise UsageError(_BAD)
    return weekly + day


def _report(row=None):
    report = {"source": "manual_observation_only", "billing_authority": False, "gate_changed": False,
              "recorded_at": None, "stale": True, "currency": "USD", "weekly": None,
              "last_24h": None, "available_usd": None}
    if row is None:
        return report
    if (not isinstance(row, list) or len(row) != 5 or type(row[0]) is not int
            or not 0 < row[0] < 2**63 or any(not isinstance(v, str) or "," in v
            or not re.fullmatch(_MONEY, v) for v in row[1:])):
        raise UsageError(_BAD)
    report.update(recorded_at=row[0], stale=not 0 <= int(time.time()) - row[0] < 300)
    with localcontext() as context:
        context.prec = 20
        left = []
        for key, i in (("weekly", 1), ("last_24h", 3)):
            used, limit = Decimal(row[i]), Decimal(row[i + 1])
            if not used.is_finite() or not limit.is_finite() or used < 0 or limit <= 0:
                raise UsageError(_BAD)
            remaining = max(Decimal(0), limit - used)
            report[key] = {"used": f"{used:.2f}", "limit": f"{limit:.2f}",
                           "remaining": f"{remaining:.2f}"}
            left.append(remaining)
        report["available_usd"] = f"{min(left):.2f}"
    return report


def _private(st, directory=False):
    kind = stat.S_ISDIR(st.st_mode) if directory else stat.S_ISREG(st.st_mode) and st.st_nlink == 1
    if not kind or st.st_uid != os.getuid() or st.st_mode & 0o077:
        raise UsageError("소유자 전용 폴더와 원본 파일만 사용할 수 있습니다.")


@contextmanager
def _folder(home, create=False):
    try:
        if create:
            home.mkdir(mode=0o700, parents=True, exist_ok=True)
        try:
            folder = os.open(home, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY)
        except FileNotFoundError:
            if create:
                raise
            yield None
            return
        try:
            _private(os.fstat(folder), directory=True)
            try:
                _private(os.stat(_FILE, dir_fd=folder, follow_symlinks=False))
            except FileNotFoundError:
                if not create:
                    yield None
                    return
            yield folder
        finally:
            os.close(folder)
    except OSError:
        raise UsageError("Duet 사용량 기록의 경로, 저장 공간 및 접근 권한을 확인하세요.") from None


def record(home: Path, raw: str) -> dict:
    """Persist only an epoch timestamp and four validated dollar amounts."""
    row = [int(time.time()), *_parse(raw)]
    result = _report(row)
    with _folder(home, create=True) as folder:
        tmp = ".duet-" + secrets.token_hex(16)
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=folder)
        try:
            with os.fdopen(fd, "w", encoding="ascii") as file:
                json.dump(row, file)
                file.flush()
                os.fsync(file.fileno())
            os.replace(tmp, _FILE, src_dir_fd=folder, dst_dir_fd=folder)
        finally:
            with suppress(FileNotFoundError):
                os.unlink(tmp, dir_fd=folder)
    return result


def status(home: Path) -> dict:
    """Recompute from the saved observation, including when it has aged out."""
    with _folder(home) as folder:
        if folder is None:
            return _report()
        fd = os.open(_FILE, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=folder)
        with os.fdopen(fd, "rb") as file:
            _private(os.fstat(fd))
            payload = file.read(513)
        try:
            if len(payload) <= 512:
                row = json.loads(payload)
                if row is not None:
                    return _report(row)
        except (ValueError, RecursionError):
            pass
        raise UsageError("저장된 Duet 사용량 기록을 읽을 수 없습니다. 사용량을 다시 기록하세요.")
