"""Create the release lock and reproducible, verified Bot Hub stack from clean sources."""
import argparse
import hashlib
import json
from pathlib import Path
import sys
import zipfile

from build_release import FIXED_TIME, VERSION, build_release
from stack_sources import FOLDERS, GATEWAYS, LOCK, tree_hash
import sources


def lock_products(root, revisions):
    sources.resolve_sources(root, list(sources.REPOS))
    sources.resolve_toolkit(root)
    pins = sources._pins(list(sources.REPOS) + ['dots'])
    result = {}
    for name, folder in FOLDERS.items():
        repo = root / folder
        commit = revisions[name] if name in GATEWAYS else pins[name]['commit']
        data = {'commit': commit, 'sha256': tree_hash(repo)}
        if name in GATEWAYS:
            for filename in ('package.json', 'bun.lock'):
                data[filename] = hashlib.sha256((repo / filename).read_bytes()).hexdigest()
            data['src'] = tree_hash(repo / 'src')
        result[name] = data
    return json.dumps(result, indent=2, sort_keys=True) + '\n'


def assemble(products, out):
    lock = json.loads(LOCK.read_bytes())
    if lock_products(products, {n: lock[n]['commit'] for n in GATEWAYS}) != LOCK.read_text():
        raise SystemExit('The product tree does not match stack.lock.json.')
    built = build_release(out)
    stack = out / f'bothub-stack-{VERSION}.zip'
    with zipfile.ZipFile(stack, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
        with zipfile.ZipFile(built['zip']) as hub:
            for entry in hub.infolist():
                data = hub.read(entry)
                entry.filename = 'bothub/' + entry.filename.split('/', 1)[1]
                archive.writestr(entry, data)
        for folder in sorted(FOLDERS.values()):
            for path in sorted((products / folder).rglob('*')):
                if path.is_file():
                    item = zipfile.ZipInfo(path.relative_to(products).as_posix(), date_time=FIXED_TIME)
                    item.external_attr = 0o100644 << 16
                    archive.writestr(item, path.read_bytes(), compress_type=zipfile.ZIP_DEFLATED)
    with Path(built['checksums']).open('a', encoding='utf-8') as sums:
        sums.write(hashlib.sha256(stack.read_bytes()).hexdigest() + '  ' + stack.name + '\n')
    print(stack)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('products', type=Path)
    parser.add_argument('--out-dir', type=Path, default=Path('dist'))
    parser.add_argument('--lock', nargs=2, metavar=('GEMINI_COMMIT', 'MODU_COMMIT'))
    args = parser.parse_args()
    if args.lock:
        sys.stdout.write(lock_products(args.products, dict(zip(GATEWAYS, args.lock))))
    else:
        assemble(args.products, args.out_dir)
