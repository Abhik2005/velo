"""Tests for the static Velo package registry (`registry/packages/` + `website/public/registry/`)."""

import hashlib
import http.server
import json
import os
import socketserver
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from conftest import cc_dir, velo_exe

REPO_ROOT = Path(__file__).resolve().parent.parent
PACKAGES_DIR = REPO_ROOT / "registry" / "packages"
PUBLIC_REG_DIR = REPO_ROOT / "website" / "public" / "registry"
BUILD_REGISTRY_SCRIPT = REPO_ROOT / "scripts" / "build_registry.py"
VELO_EXE = velo_exe()


def _base_env():
    env = os.environ.copy()
    cdir = cc_dir()
    if cdir and cdir not in env.get("PATH", ""):
        env["PATH"] = cdir + os.pathsep + env.get("PATH", "")
    return env


def _run(cmd, cwd=None):
    return subprocess.run(
        [str(c) for c in cmd],
        cwd=str(cwd) if cwd else str(REPO_ROOT),
        env=_base_env(),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
    )


class _StaticDirServer(threading.Thread):
    def __init__(self, root: Path):
        super().__init__(daemon=True)
        self.root = root
        self.port = 0
        self.httpd = None
        self.ready = threading.Event()

    def run(self):
        root = str(self.root)

        class Handler(http.server.SimpleHTTPRequestHandler):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, directory=root, **kwargs)

            def log_message(self, fmt, *args):
                return

        class ThreadingHTTP(socketserver.ThreadingMixIn, http.server.HTTPServer):
            allow_reuse_address = True

        self.httpd = ThreadingHTTP(("127.0.0.1", 0), Handler)
        self.port = self.httpd.server_address[1]
        self.ready.set()
        self.httpd.serve_forever()

    def stop(self):
        if self.httpd:
            self.httpd.shutdown()
            self.httpd.server_close()


@pytest.mark.fast
def test_committed_static_registry_matches_packages():
    """Verify `website/public/registry/` is up to date with `registry/packages/`."""
    assert PUBLIC_REG_DIR.is_dir(), "website/public/registry missing"
    assert (PUBLIC_REG_DIR / "catalog.json").is_file(), "catalog.json missing"

    proc = _run([sys.executable, str(BUILD_REGISTRY_SCRIPT), "--check", "--skip-tests"])
    assert proc.returncode == 0, proc.stdout + proc.stderr

    catalog = json.loads((PUBLIC_REG_DIR / "catalog.json").read_text(encoding="utf-8"))
    names = {p["name"] for p in catalog["packages"]}
    assert {"ini_config", "ansi_term", "vec_math", "slug_fmt"} <= names

    for entry in catalog["packages"]:
        name = entry["name"]
        ver = entry["version"]
        idx = json.loads((PUBLIC_REG_DIR / name / "index.json").read_text(encoding="utf-8"))
        v_obj = idx["versions"][ver]
        tar_path = PUBLIC_REG_DIR / "tarballs" / f"{name}-{ver}.tar.gz"
        assert tar_path.is_file()
        assert hashlib.sha256(tar_path.read_bytes()).hexdigest() == v_obj["sha256"]


def test_starter_packages_pass_pkg_test():
    if not VELO_EXE.exists():
        pytest.skip("bin/velo.exe not built")

    for pdir in sorted(p for p in PACKAGES_DIR.iterdir() if p.is_dir()):
        res = _run([VELO_EXE, "pkg", "test", str(pdir)])
        assert res.returncode == 0, f"{pdir.name} pkg test failed:\n{res.stdout}\n{res.stderr}"
        assert "0 failed" in res.stdout


def test_end_to_end_consumer_uses_all_registry_packages(tmp_path):
    if not VELO_EXE.exists():
        pytest.skip("bin/velo.exe not built")

    reg_dir = tmp_path / "served_reg"
    reg_dir.mkdir(parents=True, exist_ok=True)
    srv = _StaticDirServer(reg_dir)
    srv.start()
    srv.ready.wait(timeout=5)
    reg_url = f"http://127.0.0.1:{srv.port}"

    try:
        build_proc = _run(
            [
                sys.executable,
                str(BUILD_REGISTRY_SCRIPT),
                "--out",
                str(reg_dir),
                "--base-url",
                reg_url,
                "--skip-tests",
            ]
        )
        assert build_proc.returncode == 0, build_proc.stdout + build_proc.stderr

        # Search catalog over HTTP
        search_res = _run([VELO_EXE, "pkg", "search", "--registry", reg_url, "--insecure"])
        assert search_res.returncode == 0, search_res.stdout + search_res.stderr
        for pkg_name in ("ini_config", "ansi_term", "vec_math", "slug_fmt"):
            assert pkg_name in search_res.stdout

        # Initialize consumer app, add all 4 packages from registry, install, and run
        app_dir = tmp_path / "real_app"
        assert _run([VELO_EXE, "pkg", "init", str(app_dir)]).returncode == 0
        for pkg_name in ("ini_config", "ansi_term", "vec_math", "slug_fmt"):
            r_add = _run([VELO_EXE, "pkg", "add", pkg_name, "--registry", reg_url, "--insecure", "-m", str(app_dir)])
            assert r_add.returncode == 0, r_add.stdout + r_add.stderr

        r_inst = _run([VELO_EXE, "pkg", "install", str(app_dir), "--registry", reg_url, "--insecure"])
        assert r_inst.returncode == 0, r_inst.stdout + r_inst.stderr

        (app_dir / "src" / "main.vl").write_text(
            """use std.io
use ini_config
use ansi_term
use vec_math
use slug_fmt

act main() {
    let cfg = "[app]\\ntitle = Hello Velo Registry!\\n"
    let title = ini_get(cfg, "app", "title", "none")
    let slug = to_slug(title)
    let ok = ansi_green("PASS")
    let dist = vec2_len(vec2_make(3.0, 4.0))
    println_str("{slug}|{ansi_visible_len(ok)}|{dist}")
}
""",
            encoding="utf-8",
        )

        r_run = _run([VELO_EXE, "pkg", "run", str(app_dir)], cwd=app_dir)
        assert r_run.returncode == 0, r_run.stdout + r_run.stderr
        assert "hello-velo-registry|4|5.0" in r_run.stdout
    finally:
        srv.stop()
