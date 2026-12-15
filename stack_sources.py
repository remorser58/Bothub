"""Versioned, private product installations. A single record selects a completed tree."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import zipfile

import sources
from protocol import VERSION
from sources import SourceError
import stack_runtime

GATEWAYS = {'gemini': 'gemination', 'modu': 'Modutomation'}
FOLDERS = {**sources.REPOS, **sources.TOOLKIT_REPOS, **GATEWAYS}
LOCK = Path(__file__).with_name('stack.lock.json')


def tree_hash(folder, *, dependencies=False):
    digest = hashlib.sha256()
    for file in sorted(folder.rglob('*')):
        name = file.relative_to(folder).as_posix()
        if file.name == '.DS_Store' or (dependencies and name.startswith('.bin/')):
            continue
        if file.is_symlink():
            if not dependencies:
                raise SourceError(f'{folder.name} 소스에는 링크를 사용할 수 없습니다.')
            data = os.readlink(file).encode()
        elif file.is_file():
            data = file.read_bytes()
        else:
            continue
        digest.update(name.encode() + b'\0' + hashlib.sha256(data).digest())
    return digest.hexdigest()


def _record(home):
    file = home / 'stack.json'
    if not os.path.lexists(file):
        return None
    try:
        data = json.loads(sources._read(file))
        name = data['directory']
        if isinstance(name, str) and name.startswith('stack-') and Path(name).name == name:
            return data
    except (OSError, ValueError, TypeError, KeyError):
        pass
    raise SourceError('stack.json이 올바르지 않습니다. setup --repair로 복구하세요.')


def active(home):
    data = _record(home)
    if not data:
        return None
    if data.get('lock') != hashlib.sha256(LOCK.read_bytes()).hexdigest():
        raise SourceError('설치한 제품 버전이 다릅니다. 이 허브의 setup을 먼저 실행하세요.')
    root = home / data['directory']
    if root.is_symlink() or not root.is_dir():
        raise SourceError('제품 폴더가 없습니다. setup --repair로 복구하세요.')
    return root


def _obtain(stage, fetch):
    bundled = LOCK.parent.parent
    if not fetch and all((bundled / name).is_dir() for name in FOLDERS.values()):
        for name in FOLDERS.values():
            shutil.copytree(bundled / name, stage / name, symlinks=True,
                            ignore=shutil.ignore_patterns('.git', 'node_modules', '__pycache__', '.DS_Store'))
        return
    package = f'bothub-stack-{VERSION}.zip'
    with tempfile.TemporaryDirectory(dir=stage) as area:
        try:
            subprocess.run(['gh', 'release', 'download', 'v'+VERSION, '-R', 'github.com/remorser58/bothub',
                            '--pattern', package, '--dir', area], check=True, timeout=150, stdin=subprocess.DEVNULL)
            with zipfile.ZipFile(Path(area) / package) as archive:
                for entry in archive.infolist():
                    if entry.filename.partition('/')[0] in FOLDERS.values():
                        archive.extract(entry, stage)
        except (OSError, subprocess.SubprocessError, zipfile.BadZipFile) as exc:
            raise SourceError(f'gh와 비공개 릴리즈 읽기 권한을 확인하거나 {package}을 사용하세요.') from exc


def stage_install(home, *, repair, fetch):
    lock = LOCK.read_bytes()
    identity = hashlib.sha256(lock).hexdigest()
    old = None if repair else _record(home)
    if old and old.get('lock') == identity and not fetch:
        root = active(home)
        try:
            verify_install(root)
            return root, old
        except (OSError, ValueError, TypeError, KeyError, SourceError) as exc:
            raise SourceError('기존 설치가 손상되었습니다. setup --repair로 별도 복구하세요.') from exc
    root = Path(tempfile.mkdtemp(prefix='stack-', dir=home))
    try:
        _obtain(root, fetch)
        pins = json.loads(lock)
        for name, folder in FOLDERS.items():
            path = root / folder
            if path.is_symlink() or not path.is_dir() or tree_hash(path) != pins[name]['sha256']:
                raise SourceError(f'{folder} 배포 파일 불일치. 원본 통합 ZIP을 사용하거나 setup --fetch로 다시 받으세요.')
        sources.resolve_sources(root, list(sources.REPOS))
        sources.resolve_toolkit(root)
        stack_runtime.install(root)
        record = {'directory': root.name, 'lock': identity, 'version': VERSION,
                  'binary': gateway_hash(root),
                  'dependencies': {name: _dependencies(root / folder) for name, folder in GATEWAYS.items()}}
        (root / 'installed.json').write_text(json.dumps(record))
        verify_install(root)
        return root, record
    except BaseException:
        shutil.rmtree(root)
        raise


def gateway_hash(root):
    return hashlib.sha256((root / 'gateway/provider/browser-gateway').read_bytes()).hexdigest()


def _dependencies(folder):
    modules = folder / 'node_modules'
    if not modules.is_dir() or modules.is_symlink():
        raise SourceError(f'{folder.name} 의존성이 없습니다. setup --repair로 복구하세요.')
    return tree_hash(modules, dependencies=True)


def verify_gateway(root, name):
    folder = root / GATEWAYS[name]
    pins = json.loads(LOCK.read_bytes())[name]
    for filename in ('package.json', 'bun.lock', 'src'):
        path = folder / filename
        digest = tree_hash(path) if filename == 'src' else hashlib.sha256(sources._read(path)).hexdigest()
        if path.is_symlink() or digest != pins[filename]:
            raise SourceError(f'{name} 실행 파일이 변경됐습니다. setup --repair로 복구하세요.')
    stack_runtime.bun_path(root)
    receipt = json.loads(sources._read(root / 'installed.json'))
    if receipt['dependencies'][name] != _dependencies(folder):
        raise SourceError(f'{name} 의존성이 변경됐습니다. setup --repair로 복구하세요.')
    if name == 'gemini':
        binary = root / 'gateway/provider/browser-gateway'
        if not os.access(binary, os.X_OK) or gateway_hash(root) != receipt['binary']:
            raise SourceError('Gemination 실행 파일을 확인하세요. setup --repair로 복구하세요.')


def verify_install(root):
    sources.resolve_sources(root, list(sources.REPOS))
    sources.resolve_toolkit(root)
    for name in GATEWAYS:
        verify_gateway(root, name)


def activate(home, record):
    with tempfile.NamedTemporaryFile(dir=home, delete=False) as out:
        out.write(json.dumps(record).encode())
        out.flush()
        os.fsync(out.fileno())
    os.replace(out.name, home / 'stack.json')


def update(home):
    """Install a newer stable release beside the current hub, keeping the checkout intact."""
    import re
    import sys
    try:
        meta = json.loads(subprocess.check_output(
            ['gh', 'api', 'repos/remorser58/bothub/releases/latest'], timeout=45, stdin=subprocess.DEVNULL))
        tag = meta['tag_name']
        if not re.fullmatch(r'v[0-9]+\.[0-9]+\.[0-9]+', tag) or meta['draft'] or meta['prerelease']:
            raise SourceError('정식 릴리즈 태그를 확인하세요.')
        version = tag[1:]
        if tuple(map(int, version.split('.'))) <= tuple(map(int, VERSION.split('.'))):
            return {'version': VERSION, 'updated': False, 'latest': tag}
        file = f'bothub-stack-{version}.zip'
        digest = next(asset['digest'] for asset in meta['assets'] if asset['name'] == file)
        if not re.fullmatch(r'sha256:[0-9a-f]{64}', digest):
            raise SourceError('릴리즈의 SHA-256을 확인하세요.')
        with tempfile.TemporaryDirectory(dir=home) as tmp:
            subprocess.run(['gh', 'release', 'download', tag, '-R', 'github.com/remorser58/bothub',
                            '--pattern', file, '--dir', tmp], timeout=150, check=True, stdin=subprocess.DEVNULL)
            archive = Path(tmp) / file
            if 'sha256:' + hashlib.sha256(archive.read_bytes()).hexdigest() != digest:
                raise SourceError('업데이트 파일 SHA-256 불일치. 현재 버전을 계속 사용하세요.')
            folder = home / 'releases' / (tag + '-' + digest[7:19])
            with zipfile.ZipFile(archive) as bundle:
                if not folder.exists():
                    stage = Path(tmp) / 'bundle'
                    bundle.extractall(stage)
                    folder.parent.mkdir(mode=0o700, exist_ok=True)
                    stage.rename(folder)
                for entry in bundle.namelist():
                    if entry.startswith('bothub/') and sources._read(folder / entry) != bundle.read(entry):
                        raise SourceError('이미 있는 업데이트 폴더가 원본과 다릅니다. 별도 설치하세요.')
        script = folder / 'bothub/bothub.py'
        subprocess.run([sys.executable, '-B', str(script), 'setup'], check=True)
        return {'version': version, 'updated': True, 'launcher': str(script),
                'next_command': [sys.executable, '-B', str(script), 'up']}
    except (OSError, ValueError, TypeError, KeyError, StopIteration, subprocess.SubprocessError, zipfile.BadZipFile) as exc:
        raise SourceError('업데이트 실패. gh 로그인, 비공개 릴리즈 권한, 네트워크와 설정을 확인하세요.') from exc
