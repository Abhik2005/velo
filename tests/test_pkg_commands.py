"""Tests for `velo pkg init`, `add`, `remove`, `search`, `test`, and package dependency imports."""

import hashlib
import http.server
import io
import json
import os
import shutil
import socketserver
import subprocess
import tarfile
import threading
from pathlib import Path

import pytest

from conftest import cc_dir, velo_exe

REPO_ROOT = Path(__file__).resolve().parent.parent
VELO_EXE = velo_exe()


def _base_env():
    env = os.environ.copy()
    cdir = cc_dir()
    if cdir and cdir not in env.get("PATH", ""):
        env["PATH"] = cdir + os.pathsep + env.get("PATH", "")
    return env


def _run(cmd, cwd=None, env=None):
    return subprocess.run(
        [str(c) for c in cmd],
        cwd=str(cwd) if cwd else str(REPO_ROOT),
        env=env or _base_env(),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
    )


def _make_tarball_bytes(pkg_name: str, version: str, lib_vl_code: str) -> tuple[bytes, str]:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        manifest_bytes = (
            f'pkg {{\n    name: "{pkg_name}"\n    version: "{version}"\n    entry: "src/lib.vl"\n}}\n'
        ).encode("utf-8")
        ti_m = tarfile.TarInfo("velo.pkg")
        ti_m.size = len(manifest_bytes)
        tf.addfile(ti_m, io.BytesIO(manifest_bytes))

        code_bytes = lib_vl_code.encode("utf-8")
        ti_c = tarfile.TarInfo("src/lib.vl")
        ti_c.size = len(code_bytes)
        tf.addfile(ti_c, io.BytesIO(code_bytes))
    raw = buf.getvalue()
    return raw, hashlib.sha256(raw).hexdigest()


class _RegistryHTTPServer(threading.Thread):
    def __init__(self, routes: dict[str, bytes]):
        super().__init__(daemon=True)
        self.routes = routes
        self.port = 0
        self.httpd = None
        self.ready = threading.Event()

    def run(self):
        routes = self.routes

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path in routes:
                    data = routes[self.path]
                    self.send_response(200)
                    ctype = "application/json" if self.path.endswith(".json") else "application/gzip"
                    self.send_header("Content-Type", ctype)
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                else:
                    self.send_response(404)
                    self.end_headers()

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


@pytest.fixture(autouse=True)
def require_compiler():
    if not VELO_EXE.exists():
        pytest.skip("bin/velo.exe not built")


def test_pkg_init_app_and_lib_and_test_workflow(tmp_path):
    app_dir = tmp_path / "my-app"
    res_app = _run([VELO_EXE, "pkg", "init", str(app_dir)])
    assert res_app.returncode == 0, res_app.stdout + res_app.stderr
    assert (app_dir / "velo.pkg").exists()
    assert (app_dir / "src" / "main.vl").exists()
    assert (app_dir / "tests" / "my_app_test.vl").exists()

    # Re-initializing same dir must fail cleanly
    res_dup = _run([VELO_EXE, "pkg", "init", str(app_dir)])
    assert res_dup.returncode != 0
    assert "already exists" in res_dup.stdout

    # Run scaffolded app tests and app execution
    res_app_test = _run([VELO_EXE, "pkg", "test", str(app_dir)])
    assert res_app_test.returncode == 0, res_app_test.stdout + res_app_test.stderr
    assert "1 passed; 0 failed" in res_app_test.stdout

    res_app_run = _run([VELO_EXE, "pkg", "run", str(app_dir)], cwd=app_dir)
    assert res_app_run.returncode == 0, res_app_run.stdout + res_app_run.stderr
    assert "Hello from my_app!" in res_app_run.stdout

    # Scaffold a library package with explicit name and verify `pkg test`
    lib_dir = tmp_path / "lib_proj"
    res_lib = _run([VELO_EXE, "pkg", "init", str(lib_dir), "--lib", "--name", "greeter"])
    assert res_lib.returncode == 0, res_lib.stdout + res_lib.stderr
    assert (lib_dir / "src" / "lib.vl").exists()
    assert (lib_dir / "tests" / "greeter_test.vl").exists()

    res_lib_test = _run([VELO_EXE, "pkg", "test", str(lib_dir)])
    assert res_lib_test.returncode == 0, res_lib_test.stdout + res_lib_test.stderr
    assert "1 passed; 0 failed" in res_lib_test.stdout

    # Reject invalid explicit name
    bad = _run([VELO_EXE, "pkg", "init", str(tmp_path / "bad"), "--name", "123invalid"])
    assert bad.returncode != 0


def test_pkg_add_remove_and_local_dep_import(tmp_path):
    lib_dir = tmp_path / "math_helper"
    assert _run([VELO_EXE, "pkg", "init", str(lib_dir), "--lib"]).returncode == 0

    app_dir = tmp_path / "consumer"
    assert _run([VELO_EXE, "pkg", "init", str(app_dir)]).returncode == 0

    # Add local, registry semver, and git deps; test update + remove
    res_add_local = _run([VELO_EXE, "pkg", "add", "math_helper", "--local", "../math_helper", "-m", str(app_dir)])
    assert res_add_local.returncode == 0, res_add_local.stdout + res_add_local.stderr

    res_add_ver = _run([VELO_EXE, "pkg", "add", "json@^1.2.0", "-m", str(app_dir)])
    assert res_add_ver.returncode == 0, res_add_ver.stdout + res_add_ver.stderr

    res_add_git = _run(
        [VELO_EXE, "pkg", "add", "remote_lib", "--git", "https://example.com/remote.git", "--tag", "v0.3.0", "-m", str(app_dir)]
    )
    assert res_add_git.returncode == 0, res_add_git.stdout + res_add_git.stderr

    # Update json version in-place (must not duplicate key)
    res_upd = _run([VELO_EXE, "pkg", "add", "json", "1.4.0", "-m", str(app_dir)])
    assert res_upd.returncode == 0, res_upd.stdout + res_upd.stderr
    manifest_text = (app_dir / "velo.pkg").read_text(encoding="utf-8")
    assert manifest_text.count("json:") == 1
    assert 'json: "1.4.0"' in manifest_text

    # Reject invalid semver requirement without corrupting velo.pkg
    bad_ver = _run([VELO_EXE, "pkg", "add", "json", "not_semver", "-m", str(app_dir)])
    assert bad_ver.returncode != 0
    assert 'json: "1.4.0"' in (app_dir / "velo.pkg").read_text(encoding="utf-8")

    # Remove json and remote_lib, then verify check passes
    assert _run([VELO_EXE, "pkg", "remove", "json", str(app_dir)]).returncode == 0
    assert _run([VELO_EXE, "pkg", "remove", "remote_lib", str(app_dir)]).returncode == 0
    assert _run([VELO_EXE, "pkg", "remove", "missing_pkg", str(app_dir)]).returncode != 0
    assert _run([VELO_EXE, "pkg", "check", str(app_dir)]).returncode == 0

    # Import installed local dependency cleanly via `use "math_helper"` in app/src/main.vl
    (app_dir / "src" / "main.vl").write_text(
        'use std.io\nuse "math_helper"\n\nact main() {\n    println_str(math_helper_greeting())\n}\n',
        encoding="utf-8",
    )
    res_run = _run([VELO_EXE, "pkg", "run", str(app_dir)], cwd=app_dir)
    assert res_run.returncode == 0, res_run.stdout + res_run.stderr
    assert "hello from math_helper" in res_run.stdout


def test_pkg_search_and_registry_add_install_import(tmp_path):
    tar10, sha10 = _make_tarball_bytes(
        "ini_tiny",
        "1.0.0",
        'view act ini_version_num() -> i32 { return 10 }\n',
    )
    tar11, sha11 = _make_tarball_bytes(
        "ini_tiny",
        "1.1.0",
        'view act ini_version_num() -> i32 { return 11 }\n',
    )

    srv = _RegistryHTTPServer({})
    srv.start()
    srv.ready.wait(timeout=5)
    reg_url = f"http://127.0.0.1:{srv.port}"

    srv.routes["/catalog.json"] = json.dumps(
        {
            "packages": [
                {"name": "ini_tiny", "version": "1.1.0", "description": "Minimal INI parser"},
                {"name": "ansi_tint", "version": "0.2.0", "description": "Terminal ANSI styles"},
            ]
        }
    ).encode("utf-8")
    srv.routes["/ini_tiny/index.json"] = json.dumps(
        {
            "name": "ini_tiny",
            "description": "Minimal INI parser",
            "versions": {
                "1.0.0": {"url": f"{reg_url}/tarballs/ini_tiny-1.0.0.tar.gz", "sha256": sha10},
                "1.1.0": {"url": f"{reg_url}/tarballs/ini_tiny-1.1.0.tar.gz", "sha256": sha11},
            },
        }
    ).encode("utf-8")
    srv.routes["/tarballs/ini_tiny-1.0.0.tar.gz"] = tar10
    srv.routes["/tarballs/ini_tiny-1.1.0.tar.gz"] = tar11

    try:
        # Cleartext HTTP blocked unless --insecure
        blocked = _run([VELO_EXE, "pkg", "search", "ini", "--registry", reg_url])
        assert blocked.returncode != 0
        assert "--insecure" in blocked.stdout

        # Search catalog text & JSON modes
        found = _run([VELO_EXE, "pkg", "search", "ini", "--registry", reg_url, "--insecure"])
        assert found.returncode == 0, found.stdout + found.stderr
        assert "ini_tiny" in found.stdout and "v1.1.0" in found.stdout
        assert "ansi_tint" not in found.stdout

        found_json = _run([VELO_EXE, "pkg", "search", "ANSI", "--registry", reg_url, "--insecure", "--json"])
        assert found_json.returncode == 0, found_json.stdout + found_json.stderr
        assert "[Velo Warning]" in found_json.stdout
        parsed = json.loads(found_json.stdout.strip().splitlines()[-1])
        assert len(parsed) == 1 and parsed[0]["name"] == "ansi_tint"

        # Fallback probe when catalog.json is 404
        saved_catalog = srv.routes.pop("/catalog.json")
        fallback = _run([VELO_EXE, "pkg", "search", "ini_tiny", "--registry", reg_url, "--insecure"])
        assert fallback.returncode == 0, fallback.stdout + fallback.stderr
        assert "ini_tiny" in fallback.stdout and "v1.1.0" in fallback.stdout
        srv.routes["/catalog.json"] = saved_catalog

        # Scaffold app, `pkg add` latest from registry, `pkg install`, import via `use ini_tiny`, and run!
        app_dir = tmp_path / "reg_consumer"
        assert _run([VELO_EXE, "pkg", "init", str(app_dir)]).returncode == 0
        res_add = _run([VELO_EXE, "pkg", "add", "ini_tiny", "--registry", reg_url, "--insecure", "-m", str(app_dir)])
        assert res_add.returncode == 0, res_add.stdout + res_add.stderr
        assert '"^1.1.0"' in (app_dir / "velo.pkg").read_text(encoding="utf-8")

        res_inst = _run([VELO_EXE, "pkg", "install", str(app_dir), "--registry", reg_url, "--insecure"])
        assert res_inst.returncode == 0, res_inst.stdout + res_inst.stderr

        (app_dir / "src" / "main.vl").write_text(
            'use std.io\nuse ini_tiny\n\nact main() {\n    println_str("ver={ini_version_num()}")\n}\n',
            encoding="utf-8",
        )
        res_run = _run([VELO_EXE, "pkg", "run", str(app_dir)], cwd=app_dir)
        assert res_run.returncode == 0, res_run.stdout + res_run.stderr
        assert "ver=11" in res_run.stdout
    finally:
        srv.stop()


def test_pkg_test_filter_and_failure_exit_code(tmp_path):
    pkg_dir = tmp_path / "suite_pkg"
    assert _run([VELO_EXE, "pkg", "init", str(pkg_dir), "--lib"]).returncode == 0

    (pkg_dir / "tests" / "extra_test.vl").write_text(
        'test "alpha pass" {\n    assert(2 * 3 == 6)\n}\n\ntest "beta fail" {\n    assert(2 * 3 == 99)\n}\n',
        encoding="utf-8",
    )

    # Filter only passing tests
    ok = _run([VELO_EXE, "pkg", "test", str(pkg_dir), "--filter", "alpha"])
    assert ok.returncode == 0, ok.stdout + ok.stderr
    assert "1 passed; 0 failed" in ok.stdout

    # Unfiltered run must fail due to "beta fail"
    fail = _run([VELO_EXE, "pkg", "test", str(pkg_dir)])
    assert fail.returncode != 0
    assert "FAILED" in fail.stdout
