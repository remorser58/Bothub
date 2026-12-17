#!/usr/bin/env python3
"""Deterministic release archive builder for Bot Hub (zip + SHA-256 manifest + SHA256SUMS)."""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from protocol import VERSION  # noqa: E402

INCLUDE_PATTERNS = (
    "Cargo.toml",
    "Cargo.lock",
    "build.rs",
    "src/**/*.rs",
    "native-cli/Cargo.toml",
    "native-cli/build.rs",
    "native-cli/src/**/*.rs",
    "omation-memory.ts",
    "*.py",
    "inbox.mjs",
    "lead.mjs",
    "pins.json",
    "stack.lock.json",
    "peer.openapi.json",
    "README.md",
    "PROVIDERS.md",
    "DISCORD.md",
    "SLACK.md",
    "VERIFICATION.md",
    "assets/bothub.webp",
    "tools/build_release.py",
)
FIXED_TIME = (2026, 12, 15, 0, 0, 0)


def collect_files(root: Path = ROOT) -> list[Path]:
    seen: set[Path] = set()
    for pat in INCLUDE_PATTERNS:
        for p in root.glob(pat):
            if p.is_file() and not p.is_symlink():
                seen.add(p)
    return sorted(seen, key=lambda p: p.relative_to(root).as_posix())


def build_release(out_dir: Path, *, version: str = VERSION, root: Path = ROOT) -> dict:
    out_dir = Path(out_dir)
    out_dir.mkdir(mode=0o755, parents=True, exist_ok=True)
    files = collect_files(root)
    prefix = f"bothub-{version}"
    zip_path = out_dir / f"{prefix}.zip"
    manifest_path = out_dir / f"{prefix}.manifest.json"
    sums_path = out_dir / "SHA256SUMS"

    entries = []
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for path in files:
            rel = path.relative_to(root).as_posix()
            data = path.read_bytes()
            sha = hashlib.sha256(data).hexdigest()
            entries.append({"path": rel, "bytes": len(data), "sha256": sha})
            zi = zipfile.ZipInfo(f"{prefix}/{rel}", date_time=FIXED_TIME)
            zi.compress_type = zipfile.ZIP_DEFLATED
            zi.external_attr = (0o100755 if rel == "omation-memory.ts" else 0o100644) << 16
            zf.writestr(zi, data)

    manifest = {"product": "bothub", "version": version, "files": entries}
    manifest_bytes = (json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    manifest_path.write_bytes(manifest_bytes)

    zip_sha = hashlib.sha256(zip_path.read_bytes()).hexdigest()
    man_sha = hashlib.sha256(manifest_bytes).hexdigest()
    sums_text = f"{zip_sha}  {zip_path.name}\n{man_sha}  {manifest_path.name}\n"
    sums_path.write_text(sums_text, encoding="utf-8")

    return {
        "product": "bothub",
        "version": version,
        "zip": str(zip_path),
        "zip_sha256": zip_sha,
        "manifest": str(manifest_path),
        "checksums": str(sums_path),
        "file_count": len(entries),
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Build deterministic Bot Hub release artifacts.")
    ap.add_argument("--out-dir", default="dist")
    ap.add_argument("--version", default=VERSION)
    args = ap.parse_args(argv)
    print(json.dumps(build_release(Path(args.out_dir), version=args.version), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
