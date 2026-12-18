"""Resolve user-owned sibling checkouts. Never import the files being checked.

Callers run Python in isolated mode with a fresh, empty -X pycache_prefix.
As with the launcher, the local account and its Git credential helper are trusted.
"""
import errno
import functools
import grp
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import stat
import subprocess
import zipfile
from tempfile import TemporaryDirectory

from providers import unique_fields


PINS = Path(__file__).with_name("pins.json")
REPOS = {"duet": "Duetomation", "muse": "Musemation", "pickle": "Picklimation", "keyring": "Keyrimation", "bird": "Birdomation"}
TOOLKIT_REPOS = {"dots": "dotomation"}


class SourceError(RuntimeError):
    """Safe to display without Git's potentially sensitive diagnostic text."""


@functools.lru_cache(maxsize=None)
def _alone(gid, uid):
    """Whether the group holds this account and nobody else, like the per-user groups Linux hands out.

    A clone made under the usual Linux umask of 002 is writable by such a group. OpenSSH on Debian
    accepts the same case and no other.
    """
    try:
        listed = set(grp.getgrgid(gid).gr_mem)
        name = pwd.getpwuid(uid).pw_name
    except KeyError:
        return False
    primary = {user.pw_uid for user in pwd.getpwall() if user.pw_gid == gid}
    return listed <= {name} and primary <= {uid} and bool(listed or primary)


def _listed(where):
    """Whether an access control list may name further writers of this path or descriptor.

    With such a list the group bits are its mask, which also covers every user and group it names.
    A system that cannot show the list counts as having one.
    """
    look = getattr(os, "listxattr", None)
    if look is None:
        return True
    try:
        names = look(where) if isinstance(where, int) else look(where, follow_symlinks=False)
    except OSError as exc:
        return exc.errno != errno.ENOTSUP  # a volume without extended attributes holds no list
    return any("acl" in name.lower() for name in names)


def _trusted(st, where, directory=False):
    kind = stat.S_ISDIR(st.st_mode) if directory else stat.S_ISREG(st.st_mode) and st.st_nlink == 1
    if (not kind or st.st_uid != os.getuid() or st.st_mode & 0o002
            or st.st_mode & 0o020 and (_listed(where) or not _alone(st.st_gid, st.st_uid))):
        raise SourceError("본인 소유의 원본 경로와 파일을 사용하고 그룹·기타 쓰기 권한을 제거하세요.")


def _read(path):
    _trusted(path.lstat(), path)
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as f:
        _trusted(os.fstat(f.fileno()), f.fileno())
        data = f.read(2**21 + 1)
        if len(data) > 2**21:
            raise SourceError("소스 크기 제한을 넘었습니다. 고정 버전을 확인하세요.")
        return data


def _pins(providers):
    try:
        pins = json.loads(_read(PINS), object_pairs_hook=unique_fields)
        for name in providers:
            pin = pins[name]
            files = pin["files"]
            toolkit = name in TOOLKIT_REPOS
            repo = TOOLKIT_REPOS[name] if toolkit else REPOS[name]
            pattern = r"(?:tools/)?[A-Za-z_]\w*\.py" if toolkit else r"[A-Za-z_]\w*\.py|browser_driver\.mjs|tools/build_release\.py"
            if (pin["repo"] != repo or not re.fullmatch("[0-9a-f]{40}", pin["commit"])
                    or not isinstance(files, dict) or not files or (not toolkit and "server.py" not in files)
                    or not all(re.fullmatch(pattern, f, re.ASCII) and re.fullmatch("[0-9a-f]{64}", h)
                               for f, h in files.items())):
                raise ValueError
        return pins
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        raise SourceError("Bot Hub의 신뢰할 수 있는 버전에서 pins.json을 복구하세요.") from None


def _verify_docs(root, folder):
    _trusted(folder.lstat(), folder, directory=True)
    for entry in folder.iterdir():
        if entry.is_symlink():
            raise SourceError(f"{root.name}에 예상하지 않은 모듈 또는 링크가 있습니다. 깨끗한 사본을 사용하세요.")
        if entry.is_dir():
            _verify_docs(root, entry)
        else:
            _trusted(entry.lstat(), entry)
            if entry.name.lower().endswith((".py", ".pyw", ".pyc", ".pyo", ".pyd", ".so", ".mjs")):
                raise SourceError(f"{root.name}에 예상하지 않은 모듈 또는 링크가 있습니다. 깨끗한 사본을 사용하세요.")


def _verify(root, pin):
    _trusted(root.lstat(), root, directory=True)
    files = pin["files"]
    for path in root.iterdir():
        if path.name == "tools" and "tools/build_release.py" in files:
            _trusted(path.lstat(), path, directory=True)
            if all(entry.name == "build_release.py" for entry in path.iterdir()):
                continue
        if path.name == "docs" and path.is_dir() and not path.is_symlink():
            _verify_docs(root, path)
            continue
        if (path.is_symlink() or path.is_dir() and path.name not in
                {".git", ".github", ".venv", "tests", "__pycache__"}
                or path.name not in files and path.name.lower().endswith(
                    (".py", ".pyw", ".pyc", ".pyo", ".pyd", ".so", ".mjs"))):
            raise SourceError(f"{root.name}에 예상하지 않은 모듈 또는 링크가 있습니다. 깨끗한 사본을 사용하세요.")
    for filename, digest in files.items():
        path = root / filename
        if not path.exists() or hashlib.sha256(_read(path)).hexdigest() != digest:
            raise SourceError(f"{root.name}/{filename} 불일치. {pin['commit']} 버전을 별도 폴더에 준비하세요.")


def _from_release(stage: Path, pin: dict) -> None:
    """Materialize a private Bot Hub distribution only after the entire ZIP matches its pin."""
    spec = pin["archive"]
    if not (isinstance(spec, dict) and all(isinstance(spec.get(k), str) for k in ("tag", "file", "sha256"))
            and re.fullmatch(r"v[0-9]+[.][0-9]+[.][0-9]+", spec["tag"])
            and re.fullmatch(r"[A-Za-z][A-Za-z0-9.-]+[.]zip", spec["file"])
            and re.fullmatch(r"[0-9a-f]{64}", spec["sha256"])):
        raise SourceError("Bot Hub의 pins.json에서 배포 파일 정보를 확인하세요.")
    archive = stage / spec["file"]
    try:
        subprocess.run(["gh", "release", "download", spec["tag"], "--repo", "github.com/remorser58/Bothub",
                        "--pattern", archive.name, "--output", str(archive)], cwd=stage, check=True, timeout=90,
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, umask=0o077)
        if hashlib.sha256(_read(archive)).hexdigest() != spec["sha256"]:
            raise SourceError(f"{archive.name} SHA-256 불일치. 설치를 중단했습니다.")
        with zipfile.ZipFile(archive) as bundle:
            bundle.extractall(stage)
        (stage / archive.stem).rename(stage / pin["repo"])
    except (OSError, subprocess.SubprocessError, zipfile.BadZipFile) as exc:
        raise SourceError(f"{archive.name} 설치 실패. gh와 Bot Hub 릴리즈 읽기 권한을 확인하거나 통합 ZIP을 사용하세요.") from exc


def _clone(stage, pin):
    repo, commit = pin["repo"], pin["commit"]
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_TERMINAL_PROMPT="0", GIT_ASKPASS="/usr/bin/false", GIT_ALLOW_PROTOCOL="https",
               GIT_CEILING_DIRECTORIES=str(stage.parent))
    git = ["git", "-c", "core.hooksPath=/dev/null", "-c", "credential.interactive=false",
           "-c", "http.followRedirects=false", "-c", "http.sslVerify=true"]

    def run(*args):
        return subprocess.run(git + list(args), cwd=stage, env=env.copy(), check=True, timeout=90, umask=0o077,
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL).stdout.strip()

    try:
        run("clone", "--no-checkout", "--no-recurse-submodules", "--no-tags", "--template=",
            "--", f"https://github.com/remorser58/{repo}.git", repo)
        # No global filters or template hooks while materializing the pinned commit.
        env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null", GIT_ALLOW_PROTOCOL="")
        run("-C", repo, "checkout", "--detach", "--no-recurse-submodules", commit)
        if run("-C", repo, "rev-parse", "--verify", "HEAD") != commit.encode():
            raise SourceError(f"{repo}의 커밋이 고정 버전과 다릅니다. 저장소를 확인하세요.")
    except FileNotFoundError:
        raise SourceError("Git 실행 파일을 확인하거나 고정 버전의 로컬 사본을 준비하세요.") from None
    except (OSError, subprocess.SubprocessError):
        raise SourceError(f"{repo}를 받지 못했습니다. GitHub 로그인과 비공개 저장소 읽기 권한, "
                          "Git HTTPS 인증 및 네트워크를 확인하세요.") from None


def resolve_sources(parent: Path, providers: list[str], fetch: bool = False) -> dict[str, Path]:
    """Check every existing sibling before any optional fetch. Never update in place."""
    if (type(fetch) is not bool or not isinstance(providers, (list, tuple)) or not providers or
            any(not isinstance(n, str) or n not in REPOS for n in providers)):
        raise SourceError("duet, muse, pickle, keyring 또는 bird를 선택하고 다운로드는 --fetch로 지정하세요.")
    _alone.cache_clear()  # who is in a group is read once per resolution, never kept from an earlier one
    pins = _pins(providers)
    try:
        parent = Path(parent).expanduser().absolute()
        if fetch:
            parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        _trusted(parent.lstat(), parent, directory=True)
        parent = parent.resolve(strict=True)
        targets = {n: parent / REPOS[n] for n in providers}
        missing = []
        for name, root in targets.items():
            if os.path.lexists(root):
                _verify(root, pins[name])
            elif fetch:
                missing.append(name)
            else:
                raise SourceError(f"{root.name} {pins[name]['commit']} 사본을 준비하거나 --fetch를 지정하세요.")
        if missing:
            with TemporaryDirectory(prefix=".bothub-", dir=parent) as tmp:
                stage = Path(tmp)
                for name in missing:
                    materialize = _from_release if "archive" in pins[name] else _clone
                    materialize(stage, pins[name])
                    _verify(stage / REPOS[name], pins[name])
                for name in missing:
                    if os.path.lexists(targets[name]):
                        raise SourceError("받는 중 대상 경로가 생성되었습니다. 소스 폴더를 다시 확인하세요.")
                    (stage / REPOS[name]).rename(targets[name])
        return targets
    except SourceError:
        raise
    except (OSError, ValueError, TypeError, RuntimeError):
        raise SourceError("소스 폴더와 접근 권한을 확인하세요. 사본이 없으면 --fetch를 지정하세요.") from None


def _verify_toolkit(root, pin):
    _trusted(root.lstat(), root, directory=True)
    files = pin["files"]
    for path in root.iterdir():
        if path.is_symlink():
            raise SourceError(f"{root.name}에 예상하지 않은 모듈 또는 링크가 있습니다. 깨끗한 사본을 사용하세요.")
        if path.name == "docs" and path.is_dir():
            _verify_docs(root, path)
            continue
        if path.name == "tools" and path.is_dir():
            _trusted(path.lstat(), path, directory=True)
            for entry in path.iterdir():
                rel = f"tools/{entry.name}"
                if entry.is_symlink() or (rel not in files and entry.name.lower().endswith(
                        (".py", ".pyw", ".pyc", ".pyo", ".pyd", ".so", ".mjs"))):
                    raise SourceError(f"{root.name}에 예상하지 않은 모듈 또는 링크가 있습니다. 깨끗한 사본을 사용하세요.")
            continue
        if (path.is_dir() and path.name not in {".git", ".github", ".venv", ".agents", "examples", "modes", "profiles", "protocol", "workflows", "tests", "__pycache__"}
                or path.name not in files and path.name.lower().endswith((".py", ".pyw", ".pyc", ".pyo", ".pyd", ".so", ".mjs"))):
            raise SourceError(f"{root.name}에 예상하지 않은 모듈 또는 링크가 있습니다. 깨끗한 사본을 사용하세요.")
    for filename, digest in files.items():
        path = root / filename
        if not path.exists() or hashlib.sha256(_read(path)).hexdigest() != digest:
            raise SourceError(f"{root.name}/{filename} 불일치. {pin['commit']} 버전을 별도 폴더에 준비하세요.")


def resolve_toolkit(parent: Path, name: str = "dots", fetch: bool = False) -> Path:
    """Resolve and verify a pinned external toolkit (such as dotomation)."""
    if type(fetch) is not bool or not isinstance(name, str) or name not in TOOLKIT_REPOS:
        raise SourceError("지원하지 않는 툴킷입니다.")
    _alone.cache_clear()
    pins = _pins([name])
    try:
        parent = Path(parent).expanduser().absolute()
        if fetch:
            parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        _trusted(parent.lstat(), parent, directory=True)
        parent = parent.resolve(strict=True)
        target = parent / TOOLKIT_REPOS[name]
        if os.path.lexists(target):
            _verify_toolkit(target, pins[name])
        elif fetch:
            with TemporaryDirectory(prefix=".bothub-", dir=parent) as tmp:
                stage = Path(tmp)
                _clone(stage, pins[name])
                _verify_toolkit(stage / TOOLKIT_REPOS[name], pins[name])
                if os.path.lexists(target):
                    raise SourceError("받는 중 대상 경로가 생성되었습니다. 소스 폴더를 다시 확인하세요.")
                (stage / TOOLKIT_REPOS[name]).rename(target)
        else:
            raise SourceError(f"{target.name} {pins[name]['commit']} 사본을 준비하거나 --fetch를 지정하세요.")
        return target
    except SourceError:
        raise
    except (OSError, ValueError, TypeError, RuntimeError):
        raise SourceError("소스 폴더와 접근 권한을 확인하세요. 사본이 없으면 --fetch를 지정하세요.") from None
