"""Provision the locked Bun projects without changing the machine's global tools."""
import hashlib
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import tarfile
import tempfile
import urllib.request
import zipfile

from sources import SourceError

BUN = {
    "darwin-arm64": "b5d6bc2e13caf14e57c89661e89efd073ff16165b41bfe43882616410609cd10",
    "darwin-amd64": "fb0121739a7e80e7511b6bfe4d2116422b48ba18a013acadef0c425348e95891",
    "linux-arm64": "18656a3bf0ea5641f5796ae4213b75255579a70a0fded2f337933785568cdf84",
    "linux-amd64": "dcb23a18a1c2fff12d57bcef696dbbb42eb67fde29f43816ecb595459a24c463"
}
GO = {
    "darwin-amd64": "830cfc7aa9cac957f03908131bee2a0e0e5d5b22f1596e2b5dcdd8740e1ee597",
    "darwin-arm64": "fc3e42ad253316ca380b8c79650e5949a2070035240bcba14020400eef19d2b0",
    "linux-amd64": "174b28eaedab04ef98bf14ee72d24122d14f66fcde618c76028b61d9f88fff91",
    "linux-arm64": "6646f0fca41f88090aef3ebbfc2b93a80b33c329f16f8a140302809eea0ebbdb"
}


def _download(url, dest, expected):
    try:
        with urllib.request.urlopen(url, timeout=60) as response, dest.open('xb') as out:
            digest = hashlib.sha256()
            for data in iter(lambda: response.read(1024 * 1024), b''):
                digest.update(data)
                out.write(data)
    except OSError as exc:
        raise SourceError(f"{dest.name} 다운로드 실패. 네트워크 또는 기존 Bun 및 Go 설치를 확인하세요.") from exc
    if digest.hexdigest() != expected:
        raise SourceError(f"{dest.name} SHA-256 불일치. 설치를 중단했습니다.")


def _runtime(name, root):
    binary = shutil.which(name)
    if binary:
        check = subprocess.run([binary, '--version' if name == 'bun' else 'version'],
                               stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, timeout=10)
        match = re.search(r'(\d+)\.(\d+)', check.stdout)
        minimum = (1, 4) if name == 'bun' else (1, 23)
        if not check.returncode and match and tuple(map(int, match.groups())) >= minimum:
            return Path(binary).resolve()
    arch = {'aarch64': 'arm64', 'x86_64': 'amd64'}.get(platform.machine(), platform.machine())
    system = platform.system().lower()
    target = f'{system}-{arch}'
    if target not in BUN:
        raise SourceError('이 시스템에서는 Bun 1.4+, Go 1.23+를 PATH에 먼저 설치하세요.')
    with tempfile.TemporaryDirectory(dir=root) as temp:
        if name == 'bun':
            variant = 'aarch64' if arch == 'arm64' else 'x64-baseline'
            file = Path(temp) / f'bun-{system}-{variant}.zip'
            _download(f'https://github.com/oven-sh/bun/releases/download/bun-v1.4.5/{file.name}', file, BUN[target])
            result = root / 'bun'
            with zipfile.ZipFile(file) as archive, archive.open(file.stem + '/bun') as src, result.open('xb') as dst:
                shutil.copyfileobj(src, dst)
            result.chmod(0o700)
            return result
        file = Path(temp) / f'go1.27.5.{target}.tar.gz'
        _download(f'https://go.dev/dl/{file.name}', file, GO[target])
        with tarfile.open(file, 'r:gz') as archive:
            for item in archive:
                if item.isfile() and item.name.startswith('go/') and '..' not in Path(item.name).parts:
                    path = root / item.name
                    path.parent.mkdir(parents=True, exist_ok=True)
                    with archive.extractfile(item) as src, path.open('xb') as dst:
                        shutil.copyfileobj(src, dst)
                    if item.mode & 0o111:
                        path.chmod(0o700)
        return root / 'go/bin/go'


def environment():
    return {k: os.environ[k] for k in ('HOME', 'PATH', 'TMPDIR', 'LANG', 'LC_ALL', 'USER', 'XDG_CACHE_HOME', 'XDG_STATE_HOME',
                                      'SSL_CERT_FILE', 'SSL_CERT_DIR', 'HTTPS_PROXY', 'HTTP_PROXY', 'NO_PROXY')
            if k in os.environ}


def bun_path(root):
    local = root / 'bun'
    if local.is_file():
        return str(local)
    binary = shutil.which('bun')
    if not binary:
        raise SourceError('Bun이 없습니다. bothub.py setup --repair를 실행하세요.')
    return str(Path(binary).resolve())


def install(root):
    bun = _runtime('bun', root)
    env = environment()
    for project in ('gemination', 'Modutomation'):
        try:
            subprocess.run([bun, 'install', '--frozen-lockfile', '--production', '--ignore-scripts'],
                           cwd=root / project, check=True, timeout=240, env=env, stdout=subprocess.DEVNULL)
        except (OSError, subprocess.SubprocessError) as exc:
            raise SourceError(f'{project} 의존성 설치 실패. 네트워크 확인 후 setup을 다시 실행하세요.') from exc
    with tempfile.TemporaryDirectory(dir=root) as tools:
        go = _runtime('go', Path(tools))
        try:
            subprocess.run([bun, 'src/cli.ts', 'provider', 'build-browser'], cwd=root / 'gemination',
                           env={**env, 'GEMINATION_CONFIG_DIR': str(root / 'gateway'), 'GEMINATION_GO_BINARY': str(go)},
                           check=True, timeout=240, stdout=subprocess.DEVNULL)
        except (OSError, subprocess.SubprocessError) as exc:
            raise SourceError('Gemination 빌드 실패. Go 1.23+와 디스크 공간을 확인하세요.') from exc
