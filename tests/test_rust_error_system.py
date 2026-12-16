"""Phase 89: Rust-Grade Velo Error System (Unique & Easy).

Verifies:
- 89.1: Zero-boilerplate `or return` auto-promotion (string/int -> Error & custom converters)
  and lazy `or wrap "<ctx>"` with defer cleanup + tuple destructuring.
- 89.2: Outcome helpers `.is_ok()`, `.is_err()`, `.unwrap_or(fallback)`, `.expect(msg)`,
  `.unwrap()`, and `expr!` trap diagnostics.
- 89.3: `std.error` compile-time file/line trace provenance (`error_at`, `error_format_trace`).
- 89.4: Non-breaking `std.fs` (`fs_try_*`) and `std.os` (`os_try_*`) outcome APIs.
- 89.5: Full token-width spans (`^^^^^^^`) and Rust-style `help:` lines (plain & colored, JSON-clean).
- 89.6: Extended `VELO-E0036..VELO-E0045` registry + `velo explain` + `docs/ERRORS.md`.
"""

import json
import os
import subprocess
from pathlib import Path
import pytest
from conftest import cc_dir, velo_exe

REPO_ROOT = Path(__file__).parent.parent.resolve()
VELO_EXE = velo_exe()
ERRORS_DOC = REPO_ROOT / "docs" / "ERRORS.md"


def _env():
    env = os.environ.copy()
    env["VELO_STD"] = str(REPO_ROOT / "std")
    cdir = cc_dir()
    if cdir and cdir not in env.get("PATH", ""):
        env["PATH"] = cdir + os.pathsep + env.get("PATH", "")
    return env


def _run(args, cwd=None):
    return subprocess.run(
        [str(VELO_EXE)] + args,
        cwd=str(cwd or REPO_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=_env(),
    )


def test_auto_promote_and_or_wrap_with_defer(tmp_path):
    src = tmp_path / "promote_wrap.vl"
    src.write_text(
        """use std.io
use std.error

data CustomErr { tag: i32 }
data AppErr { code: i32, note: string }

act to_AppErr(e: CustomErr) -> AppErr {
    return AppErr { code: e.tag, note: "converted" }
}

act parse_port(s: string) -> i32 or string {
    if s == "bad" { fail "invalid port" }
    return 8080
}

act sys_fail() -> i32 or i32 {
    fail 13
}

act custom_fail() -> i32 or CustomErr {
    fail CustomErr { tag: 77 }
}

act run_custom() -> i32 or AppErr {
    let v = custom_fail() or return
    return v
}

act lazy_ctx(cnt: @i32) -> string {
    cnt.@ += 1
    return "should_not_run"
}

act load_service(port_s: string, hit: @i32) -> (i32, i32) or Error {
    defer { println_str("CLEANUP") }
    let port = parse_port(port_s) or wrap lazy_ctx(hit)
    if port == 8080 {
        let _ = sys_fail() or wrap "checking system permission"
    }
    return (port, 1)
}

act str_wrap_caller() -> i32 or string {
    let p = parse_port("bad") or wrap "parsing bind addr"
    return p
}

act main() {
    mut hit: i32 = 0
    let r_str = load_service("bad", @hit)
    println_str("R_STR={error_format_trace(r_str.err)}")

    let r_int = load_service("good", @hit)
    println_str("HIT={hit}|R_INT={error_format_trace(r_int.err)}")

    let sc = str_wrap_caller()
    println_str("STR_WRAP={sc.err}")

    let rc = run_custom()
    println_str("CUSTOM={rc.err.code}:{rc.err.note}")
}
""",
        encoding="utf-8",
    )
    res = _run(["run", str(src)], cwd=tmp_path)
    assert res.returncode == 0, res.stdout + res.stderr
    assert "R_STR=[Generic] should_not_run: invalid port" in res.stdout
    assert "promote_wrap.vl:" in res.stdout
    assert "HIT=1|" in res.stdout
    assert "R_INT=[Generic] checking system permission: error code 13" in res.stdout
    assert "STR_WRAP=parsing bind addr: invalid port" in res.stdout
    assert "CUSTOM=77:converted" in res.stdout
    assert res.stdout.count("CLEANUP") == 2


def test_outcome_combinators_and_expect_trap(tmp_path):
    ok_src = tmp_path / "combo_ok.vl"
    ok_src.write_text(
        """use std.io
use std.error

act get_num(ok_flag: bool) -> i32 or Error {
    if !ok_flag { fail error_with_kind(ErrorKind.NotFound, 404, "missing id") }
    return 42
}

act main() {
    let a = get_num(true)
    let b = get_num(false)
    mut calls: i32 = 0
    let va = a.unwrap_or(99)
    let vb = b.unwrap_or(99)
    let ex = a.expect("must have id")
    let bang = a!
    println_str("OK={a.is_ok()}|ERR={b.is_err()}|VA={va}|VB={vb}|EX={ex}|BANG={bang}")
}
""",
        encoding="utf-8",
    )
    ok_res = _run(["run", str(ok_src)], cwd=tmp_path)
    assert ok_res.returncode == 0, ok_res.stdout + ok_res.stderr
    assert "OK=true|ERR=true|VA=42|VB=99|EX=42|BANG=42" in ok_res.stdout

    panic_src = tmp_path / "combo_panic.vl"
    panic_src.write_text(
        """use std.error

act load_missing() -> i32 or Error {
    fail error_at(ErrorKind.NotFound, 2, "config missing", "cfg.vl", 9)
}

act main() {
    let _v = load_missing().expect("failed to boot server")
}
""",
        encoding="utf-8",
    )
    p_res = _run(["run", str(panic_src)], cwd=tmp_path)
    assert p_res.returncode != 0
    combined = p_res.stdout + p_res.stderr
    assert "[Velo Panic] failed to boot server" in combined
    assert "[NotFound] config missing" in combined
    assert "at cfg.vl:9" in combined


def test_std_fs_and_os_try_outcome_apis(tmp_path):
    target_file = (tmp_path / "hello.txt").as_posix()
    copied_file = (tmp_path / "copied.txt").as_posix()
    missing_file = (tmp_path / "does_not_exist.txt").as_posix()
    src = tmp_path / "std_try_test.vl"
    src.write_text(
        f"""use std.io
use std.fs
use std.os
use std.mem
use std.error

act workflow(arena: @Arena) -> string or Error {{
    fs_try_write_file("{target_file}", "hello rust-like velo") or wrap "writing seed"
    fs_try_copy("{target_file}", "{copied_file}") or wrap "copying seed"
    let sz = fs_try_size("{copied_file}") or return
    let body = fs_try_read_file("{copied_file}") or wrap "reading copy"
    fs_try_remove("{target_file}") or return
    os_try_set_env("VELO_PHASE89_TEST", "ready") or return
    let ev = os_try_get_env(arena, "VELO_PHASE89_TEST") or return
    let cwd = os_try_get_cwd(arena) or return
    let miss = fs_try_read_file("{missing_file}")
    if miss.is_err() {{
        return "{{body}}|{{sz}}|{{ev}}|MISS={{error_kind_name(miss.err.kind)}}|HAS_CWD={{str.len(cwd) > 0}}"
    }}
    return "unexpected"
}}

act main() {{
    mut arena = arena_init(4096)
    defer arena_free(@arena)
    let out = workflow(@arena).expect("workflow failed")
    println_str(out)
}}
""",
        encoding="utf-8",
    )
    res = _run(["run", str(src)], cwd=tmp_path)
    assert res.returncode == 0, res.stdout + res.stderr
    assert "hello rust-like velo|20|ready|MISS=NotFound|HAS_CWD=true" in res.stdout


def test_full_span_carets_and_help_lines(tmp_path):
    src = tmp_path / "span_help.vl"
    src.write_text(
        """act main() -> i32 {
    let immutable_val: i32 = 10
    immutable_val = 20
    return 0
}
""",
        encoding="utf-8",
    )
    res = _run(["check", str(src)], cwd=tmp_path)
    assert res.returncode != 0
    out = res.stdout + res.stderr
    assert "[VELO-E0026]" in out
    assert "  |     ^^^^^^^^^^^^^" in out, f"Expected 13-caret span on 'immutable_val':\n{out}"
    assert "  = help: declare the binding with 'mut' to allow reassignment" in out

    # Color mode turns help: green cleanly
    c_res = _run(["check", str(src), "--color=always"], cwd=tmp_path)
    assert "\x1b[32mhelp\x1b[0m:" in (c_res.stdout + c_res.stderr)

    # JSON lane strips spans and help lines completely
    j_res = _run(["check", str(src), "--json"], cwd=tmp_path)
    assert j_res.returncode != 0
    assert "^" not in j_res.stdout
    assert "help:" not in j_res.stdout
    report = json.loads(j_res.stdout)
    assert "[VELO-E0026]" in report["diagnostics"][0]["message"]


def test_extended_registry_0036_to_0045(tmp_path):
    doc = ERRORS_DOC.read_text(encoding="utf-8")
    for i in range(36, 46):
        code = f"VELO-E{i:04d}"
        assert code in doc, f"{code} missing from docs/ERRORS.md"
        exp = _run(["explain", code])
        assert exp.returncode == 0 and code in exp.stdout

    cases = [
        ("VELO-E0036", "data N { x: i32 }\nact f(n: ?@N) -> i32 { return n.x }"),
        ("VELO-E0037", "act f() -> i32 or string { fail \"x\" }\nact main() -> i32 { return f() or return }"),
        ("VELO-E0038", "act main() -> i32 { return 5! }"),
        ("VELO-E0039", 'act main() -> i32 { let x = if true { 1 } else { "a" }; return 0 }'),
        ("VELO-E0041", 'act f() -> i32 or string { fail "x" }\nact main() { let x = f() or "bad" }'),
        ("VELO-E0042", "act f(p: @i32) -> @i32 { return p + 1 }"),
        ("VELO-E0043", 'act main() { on "hi" { 1 => {} } }'),
        ("VELO-E0044", "act main() { defer return }"),
        ("VELO-E0045", "act main() { let x = 42 or |e| 0 }"),
    ]
    for code, body in cases:
        f = tmp_path / f"{code}.vl"
        f.write_text(body, encoding="utf-8")
        flags = ["--strict-safety"] if code == "VELO-E0042" else []
        res = _run(["check", str(f)] + flags, cwd=tmp_path)
        assert res.returncode != 0
        out = res.stdout + res.stderr
        assert f"[{code}]" in out, f"Expected [{code}] in:\n{out}"


def test_monomorphize_preserves_file_and_std_provenance(tmp_path):
    """Importing std.coll / std.io must preserve .file_path and module_path across
    monomorphizer rewriting under --strict-safety without false stdlib errors."""
    src = tmp_path / "strict_user.vl"
    src.write_text(
        """use std.io
use std.coll

act main() -> i32 {
    let _x = undeclared_sym
    return 0
}
""",
        encoding="utf-8",
    )
    res = _run(["check", str(src), "--strict-safety"], cwd=tmp_path)
    assert res.returncode != 0
    out = res.stdout + res.stderr
    assert f"{src.as_posix()}:5:14: error: [VELO-E0001]" in out
    assert "std/io/print.vl" not in out
    assert "Semantic analysis failed with 1 errors." in out


def test_colorful_diagnostics_across_commands_and_env(tmp_path):
    """Rust-style rich ANSI colors work across check/build/run with --color=always
    and FORCE_COLOR=1, stay off in pipes by default, and respect NO_COLOR."""
    src = tmp_path / "color_demo.vl"
    src.write_text(
        """act main() -> i32 {
    let counter = 10
    counter = 20
    return conuter
}
""",
        encoding="utf-8",
    )
    for cmd in ["check", "build", "run"]:
        res = _run([cmd, str(src), "--color=always"], cwd=tmp_path)
        assert res.returncode != 0
        out = res.stdout + res.stderr
        assert "\x1b[31merror\x1b[0m:" in out
        assert "\x1b[1;34m" in out  # blue line-number gutter
        assert "\x1b[36m: did you mean 'counter'?" in out
        assert "\x1b[32mhelp\x1b[0m:" in out

    # FORCE_COLOR activates auto mode even when piped; NO_COLOR disables it
    env_fc = _env()
    env_fc["FORCE_COLOR"] = "1"
    fc_res = subprocess.run(
        [str(VELO_EXE), "check", str(src)],
        cwd=str(tmp_path), capture_output=True, text=True, encoding="utf-8", errors="replace", env=env_fc
    )
    assert "\x1b[1;34m" in (fc_res.stdout + fc_res.stderr)

    env_nc = _env()
    env_nc["FORCE_COLOR"] = "1"
    env_nc["NO_COLOR"] = "1"
    nc_res = subprocess.run(
        [str(VELO_EXE), "check", str(src)],
        cwd=str(tmp_path), capture_output=True, text=True, encoding="utf-8", errors="replace", env=env_nc
    )
    assert "\x1b[" not in (nc_res.stdout + nc_res.stderr)


def test_missing_main_diagnostic_for_run_and_build(tmp_path):
    """velo run/build without act main() must emit a Velo error instead of a C linker WinMain/main error."""
    test_only = tmp_path / "only_test.vl"
    test_only.write_text('test "smoke" {\n    assert(1 + 1 == 2)\n}\n', encoding="utf-8")

    r_run = _run(["run", str(test_only)], cwd=tmp_path)
    assert r_run.returncode != 0
    out_run = r_run.stdout + r_run.stderr
    assert "Executable entry point 'act main()' not found; file defines 'test' blocks" in out_run
    assert "velo test" in out_run
    assert "WinMain" not in out_run
    assert "compilation failed" not in out_run

    r_test = _run(["test", str(test_only)], cwd=tmp_path)
    assert r_test.returncode == 0, r_test.stdout + r_test.stderr

    lib_only = tmp_path / "lib.vl"
    lib_only.write_text("act helper() -> i32 { return 7 }\n", encoding="utf-8")

    r_build = _run(["build", str(lib_only)], cwd=tmp_path)
    assert r_build.returncode != 0
    out_build = r_build.stdout + r_build.stderr
    assert "Executable entry point 'act main()' not found" in out_build
    assert "WinMain" not in out_build

    r_chk = _run(["check", str(lib_only)], cwd=tmp_path)
    assert r_chk.returncode == 0, r_chk.stdout + r_chk.stderr

    r_obj = _run(["build", "-c", str(lib_only), "-o", str(tmp_path / "lib.o")], cwd=tmp_path)
    assert r_obj.returncode == 0, r_obj.stdout + r_obj.stderr
