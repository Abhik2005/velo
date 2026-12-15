#!/usr/bin/env python3
"""Build a deterministic static Velo package registry from `registry/packages/`.

For every package under `registry/packages/<name>/`:
  1. Validates manifest and (unless `--skip-tests`) runs `velo pkg test`.
  2. Builds a deterministic `.tar.gz` archive under `<out>/tarballs/`.
  3. Emits `<out>/<name>/index.json` and top-level `<out>/catalog.json`.

Usage:
  python scripts/build_registry.py [--out website/public/registry] [--base-url https://velo-compiler.github.io/velo/registry] [--skip-tests] [--check]
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import tarfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_PACKAGES_DIR = REPO_ROOT / "registry" / "packages"
DEFAULT_OUT_DIR = REPO_ROOT / "website" / "public" / "registry"
DEFAULT_BASE_URL = "https://velo-compiler.github.io/velo/registry"


def _velo_exe() -> Path:
    exe = REPO_ROOT / "bin" / ("velo.exe" if os.name == "nt" else "velo")
    return exe


def _cc_env() -> dict[str, str]:
    env = os.environ.copy()
    if os.name == "nt":
        msys_bin = Path(r"C:\msys64\ucrt64\bin")
        if msys_bin.is_dir():
            cur = env.get("PATH", "")
            if str(msys_bin) not in cur:
                env["PATH"] = str(msys_bin) + os.pathsep + cur
    return env


def parse_manifest_meta(pkg_file: Path) -> dict[str, str]:
    text = pkg_file.read_text(encoding="utf-8")
    m_block = re.search(r"pkg\s*\{([^}]*)\}", text, re.DOTALL)
    if not m_block:
        raise ValueError(f"Missing 'pkg {{ ... }}' block in {pkg_file}")
    body = m_block.group(1)
    fields: dict[str, str] = {}
    for key in ("name", "version", "entry", "description", "license"):
        m = re.search(rf'\b{key}\s*:\s*"([^"]*)"', body)
        if m:
            fields[key] = m.group(1)
    for req in ("name", "version", "entry"):
        if not fields.get(req):
            raise ValueError(f"Missing '{req}' in {pkg_file}")
    return fields


def build_deterministic_tar_gz(pkg_dir: Path) -> tuple[bytes, str]:
    """Create a reproducible `.tar.gz` archive (sorted paths, zero mtime, gzip mtime=0)."""
    include_roots = []
    for name in ("velo.pkg", "src", "std", "tests", "README.md", "LICENSE"):
        p = pkg_dir / name
        if p.exists():
            include_roots.append(p)

    files: list[Path] = []
    for root in include_roots:
        if root.is_file():
            files.append(root)
        else:
            for child in root.rglob("*"):
                if child.is_file() and "__pycache__" not in child.parts and ".velo_cache" not in child.parts:
                    files.append(child)

    rel_pairs = sorted((f.relative_to(pkg_dir).as_posix(), f) for f in files)
    tar_buf = io.BytesIO()
    with tarfile.open(fileobj=tar_buf, mode="w", format=tarfile.USTAR_FORMAT) as tf:
        for rel, full_path in rel_pairs:
            data = full_path.read_bytes()
            ti = tarfile.TarInfo(rel)
            ti.size = len(data)
            ti.mtime = 0
            ti.uid = 0
            ti.gid = 0
            ti.uname = ""
            ti.gname = ""
            ti.mode = 0o644
            tf.addfile(ti, io.BytesIO(data))

    gz_buf = io.BytesIO()
    with gzip.GzipFile(fileobj=gz_buf, mode="wb", mtime=0) as gz:
        gz.write(tar_buf.getvalue())
    raw = gz_buf.getvalue()
    return raw, hashlib.sha256(raw).hexdigest()


def run_package_tests(pkg_dir: Path, velo: Path) -> None:
    if not velo.exists():
        raise RuntimeError(f"Compiler binary missing: {velo}")
    env = _cc_env()
    for subcmd in ("check", "test"):
        res = subprocess.run(
            [str(velo), "pkg", subcmd, str(pkg_dir)],
            cwd=str(REPO_ROOT),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
        )
        if res.returncode != 0:
            raise RuntimeError(f"`velo pkg {subcmd} {pkg_dir}` failed:\n{res.stdout}\n{res.stderr}")


def build_registry(
    packages_dir: Path,
    out_dir: Path,
    base_url: str,
    run_tests: bool = True,
    check_only: bool = False,
) -> dict[str, object]:
    base_url = base_url.rstrip("/")
    velo = _velo_exe()
    pkg_dirs = sorted(p for p in packages_dir.iterdir() if p.is_dir() and (p / "velo.pkg").is_file())
    if not pkg_dirs:
        raise RuntimeError(f"No packages found under {packages_dir}")

    expected_files: dict[Path, bytes] = {}
    catalog_entries: list[dict[str, str]] = []

    for pdir in pkg_dirs:
        meta = parse_manifest_meta(pdir / "velo.pkg")
        if run_tests:
            run_package_tests(pdir, velo)

        raw_tar, digest = build_deterministic_tar_gz(pdir)
        tar_name = f"{meta['name']}-{meta['version']}.tar.gz"
        tar_rel = Path("tarballs") / tar_name
        expected_files[out_dir / tar_rel] = raw_tar

        idx_doc = {
            "name": meta["name"],
            "description": meta.get("description", ""),
            "versions": {
                meta["version"]: {
                    "url": f"{base_url}/tarballs/{tar_name}",
                    "sha256": digest,
                }
            },
        }
        expected_files[out_dir / meta["name"] / "index.json"] = (
            json.dumps(idx_doc, indent=2) + "\n"
        ).encode("utf-8")

        catalog_entries.append(
            {
                "name": meta["name"],
                "version": meta["version"],
                "description": meta.get("description", ""),
                "license": meta.get("license", "MIT"),
            }
        )

    catalog_doc = {
        "registry": base_url,
        "packages": catalog_entries,
    }
    expected_files[out_dir / "catalog.json"] = (json.dumps(catalog_doc, indent=2) + "\n").encode("utf-8")

    if check_only:
        drift = []
        for target, expected in expected_files.items():
            if not target.exists():
                drift.append(f"missing: {target}")
            elif target.read_bytes() != expected:
                drift.append(f"stale: {target}")
        if drift:
            raise RuntimeError("Static registry drift detected:\n" + "\n".join(drift))
        return catalog_doc

    for target, data in expected_files.items():
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)

    return catalog_doc


def main() -> int:
    parser = argparse.ArgumentParser(description="Build Velo static package registry")
    parser.add_argument("--packages-dir", type=Path, default=DEFAULT_PACKAGES_DIR)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT_DIR)
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL)
    parser.add_argument("--skip-tests", action="store_true")
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()

    try:
        catalog = build_registry(
            args.packages_dir,
            args.out,
            args.base_url,
            run_tests=not args.skip_tests,
            check_only=args.check,
        )
    except Exception as exc:
        print(f"[build_registry] ERROR: {exc}", file=sys.stderr)
        return 1

    action = "Verified" if args.check else "Built"
    print(f"[build_registry] {action} {len(catalog['packages'])} packages into {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
