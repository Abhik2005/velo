"""Tests for Phase 88 Tasks 88.1 & 88.2:
- Lazy short-circuiting and outcome chaining for `expr or <fallback>`
- Inline outcome catch/transform handlers (`expr or |err| { ... }` and `expr or |err| <expr>`)
"""

import os
import subprocess
from pathlib import Path

import pytest

from conftest import cc_dir, velo_exe

REPO_ROOT = Path(__file__).resolve().parent.parent
VELO_EXE = velo_exe()


def _base_env():
    env = os.environ.copy()
    env["VELO_STD"] = str(REPO_ROOT / "std")
    cdir = cc_dir()
    if cdir and cdir not in env.get("PATH", ""):
        env["PATH"] = cdir + os.pathsep + env.get("PATH", "")
    return env


def _run_velo(args, tmp_path: Path):
    return subprocess.run(
        [str(VELO_EXE)] + [str(a) for a in args],
        cwd=str(tmp_path),
        env=_base_env(),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
    )


@pytest.fixture(autouse=True)
def require_compiler():
    if not VELO_EXE.exists():
        pytest.skip("bin/velo.exe not built")


def test_lazy_or_fallback_and_outcome_chaining(tmp_path):
    src = tmp_path / "lazy_chain.vl"
    src.write_text(
        """use std.io

mut g_hits: i32 = 0

act record_hit(val: i32) -> i32 {
    g_hits += 1
    return val
}

act step_ok(v: i32) -> i32 or i32 {
    return v
}

act step_fail(code: i32) -> i32 or i32 {
    fail code
}

act step_str_fail(msg: string) -> i32 or string {
    g_hits += 10
    fail msg
}

act step_str_ok(v: i32) -> i32 or string {
    g_hits += 100
    return v
}

act propagate_chain(fail_first: bool, fail_second: bool) -> i32 or string {
    let first = if fail_first { step_fail(7) } else { step_ok(11) }
    let second = if fail_second { step_str_fail("boom") } else { step_str_ok(22) }
    let res = first or second or return
    return res
}

act side_effect_void(ok: bool) -> void or string {
    if not ok { fail "err" }
    return
}

act log_void_warn() -> void {
    g_hits += 1000
}

act main() {
    let a = step_ok(42) or record_hit(99)
    let h1 = g_hits
    let b = step_fail(1) or record_hit(99)
    let h2 = g_hits

    let chained_val = step_fail(2) or step_str_ok(77) or 55
    let chained_fb = step_fail(3) or step_str_fail("nope") or 55

    let r_first = propagate_chain(false, true)
    let r_second = propagate_chain(true, false)
    let r_both = propagate_chain(true, true)

    g_hits = 0
    side_effect_void(true) or log_void_warn()
    let vh1 = g_hits
    side_effect_void(false) or log_void_warn()
    let vh2 = g_hits

    println_str("a={a},h1={h1},b={b},h2={h2},cv={chained_val},cf={chained_fb}")
    println_str("p1={r_first.val},p2={r_second.val},p3={r_both.err},vh={vh1}/{vh2}")
}
""",
        encoding="utf-8",
    )
    res = _run_velo(["run", src], tmp_path)
    assert res.returncode == 0, res.stdout + res.stderr
    assert "a=42,h1=0,b=99,h2=1,cv=77,cf=55" in res.stdout
    assert "p1=11,p2=22,p3=boom,vh=0/1000" in res.stdout


def test_or_catch_expr_block_defer_loop_and_tuples(tmp_path):
    src = tmp_path / "catch_all.vl"
    src.write_text(
        """use std.io

act parse_num(flag: i32) -> i32 or string {
    if flag < 0 { fail "neg" }
    return flag * 10
}

act get_pair(ok: bool) -> (i32, i32) or i32 {
    if ok { return (3, 4) }
    fail 404
}

act map_and_defer(flag: i32, trace: @i32) -> i32 or i32 {
    defer { trace.@ += 100 }
    let v = parse_num(flag) or |err| {
        trace.@ += 1
        if err == "neg" {
            fail 500
        }
        0
    }
    return v + 1
}

act check_void_catch(ok: bool, out_err: @string) -> void or string {
    if not ok { fail "disk_full" }
    return
}

act parse_generic[T](val: T, fail_it: bool) -> T or string {
    if fail_it { fail "gen_err" }
    return val
}

act wrap_generic[T](val: T, fail_it: bool) -> T or i32 {
    let res = parse_generic[T](val, fail_it) or |e| {
        if e == "gen_err" { fail 77 }
        fail 1
    }
    return res
}

act main() {
    // 1. Expression catch form with error payload inspection + lazy success
    mut lazy_guard: i32 = 0
    let ok_val = parse_num(5) or |e| {
        lazy_guard += 1
        0
    }
    let rec_val = parse_num(-1) or |e| if e == "neg" { 123 } else { 0 }

    // 2. Diverging catch with fail + defer cleanup
    mut trace_fail: i32 = 0
    let mf = map_and_defer(-2, @trace_fail)
    mut trace_ok: i32 = 0
    let mo = map_and_defer(2, @trace_ok)

    // 3. Break/continue inside loop via catch block with loop-local defer
    mut sum: i32 = 0
    mut iter_defers: i32 = 0
    mut idx: i32 = 0
    loop idx < 5 {
        defer { iter_defers += 1 }
        let step_in = if idx == 1 { -1 } else if idx == 4 { -2 } else { idx }
        let n = parse_num(step_in) or |e| {
            if idx == 1 {
                idx += 1
                continue
            }
            break
        }
        sum += n
        idx += 1
    }

    // 4. Tuple unpacking + generic outcome catch + void catch
    let (px, py) = get_pair(false) or |code| (code, code + 1)
    let gw = wrap_generic[i32](9, true)
    let gs = wrap_generic[i32](9, false)
    mut caught = "none"
    check_void_catch(false, @caught) or |msg| {
        caught = msg
    }

    println_str("lazy={ok_val}/{lazy_guard},rec={rec_val},mf={mf.err}/{trace_fail},mo={mo.val}/{trace_ok}")
    println_str("loop={sum}/{iter_defers},pair={px}:{py},gen={gw.err}/{gs.val},vc={caught}")
}
""",
        encoding="utf-8",
    )
    res = _run_velo(["run", src], tmp_path)
    assert res.returncode == 0, res.stdout + res.stderr
    assert "lazy=50/0,rec=123,mf=500/101,mo=21/100" in res.stdout
    assert "loop=50/5,pair=404:405,gen=77/9,vc=disk_full" in res.stdout


def test_or_fallback_and_catch_semantic_diagnostics(tmp_path):
    bad = tmp_path / "bad_or.vl"
    bad.write_text(
        """act ok_i32() -> i32 or string { return 1 }
act ok_str() -> string or i32 { return "hi" }

act bad_chain() -> i32 {
    let a = ok_i32() or ok_str()
    return 0
}

act bad_catch_non_outcome() -> i32 {
    let b = 42 or |e| 0
    return b
}

act bad_catch_fallthrough() -> i32 {
    let c = ok_i32() or |e| {
        let ignored = 1
    }
    return c
}
""",
        encoding="utf-8",
    )
    res = _run_velo(["check", bad], tmp_path)
    assert res.returncode != 0
    out = res.stdout + res.stderr
    assert "Chained 'or' outcome success types are incompatible" in out
    assert "'or |err|' requires an outcome type expression" in out
    assert "Catch block in 'or |err| { ... }' must fail, return, break/continue, or yield 'i32'" in out


def test_unused_outcome_warning_strict_error_and_discard(tmp_path):
    ignored_src = tmp_path / "ignored.vl"
    ignored_src.write_text(
        """act risk() -> i32 or string {
    fail "oops"
}

act main() {
    risk()
}
""",
        encoding="utf-8",
    )

    # Default mode: emits VELO-E0023 warning, still succeeds
    warn_res = _run_velo(["check", ignored_src], tmp_path)
    assert warn_res.returncode == 0, warn_res.stdout + warn_res.stderr
    assert "[Velo Warning]" in warn_res.stdout and "VELO-E0023" in warn_res.stdout

    # Strict safety mode: VELO-E0023 promoted to hard compile error
    strict_res = _run_velo(["check", "--strict-safety", ignored_src], tmp_path)
    assert strict_res.returncode != 0
    assert "VELO-E0023" in strict_res.stdout + strict_res.stderr

    # Explicit `let _ = ...` (multiple times in same scope) suppresses cleanly
    discard_src = tmp_path / "discard.vl"
    discard_src.write_text(
        """use std.io

act risk(v: i32) -> i32 or string {
    return v
}

act main() {
    let _ = risk(1)
    let _ = risk(2)
    println_str("discard ok")
}
""",
        encoding="utf-8",
    )
    ok_res = _run_velo(["run", "--strict-safety", discard_src], tmp_path)
    assert ok_res.returncode == 0, ok_res.stdout + ok_res.stderr
    assert "VELO-E0023" not in ok_res.stdout
    assert "discard ok" in ok_res.stdout

    # `velo explain VELO-E0023` works cleanly
    exp = _run_velo(["explain", "VELO-E0023"], tmp_path)
    assert exp.returncode == 0 and "VELO-E0023" in exp.stdout


def test_std_error_composable_and_chained(tmp_path):
    src = tmp_path / "std_err_demo.vl"
    src.write_text(
        """use std.io
use std.mem
use std.error

act open_cfg(path: string) -> i32 or Error {
    if path == "" {
        fail error_with_kind(ErrorKind.NotFound, 404, "missing file")
    }
    return 1
}

act load_app() -> i32 or Error {
    let v = open_cfg("") or |e| {
        fail error_with_context(e, "loading config")
    }
    return v
}

act main() {
    let r = load_app()
    mut formatted = ""
    if not r.ok {
        formatted = error_format(r.err)
    }

    mut arena = arena_init(4096)
    defer arena_free(@arena)
    let root = error_alloc(@arena, ErrorKind.Io, 5, "EIO")
    let mid = error_wrap(@arena, root, "reading header")
    let top = error_wrap(@arena, mid, "opening archive")
    let deep = error_root(top)
    let clen = error_chain_len(top)
    let chain_str = error_format_chain(top)

    println_str("{formatted}|len={clen}|root={deep.code}|{chain_str}")
}
""",
        encoding="utf-8",
    )
    res = _run_velo(["run", src], tmp_path)
    assert res.returncode == 0, res.stdout + res.stderr
    assert "[NotFound] loading config: missing file|len=3|root=5|[Io] opening archive <- [Io] reading header <- [Io] EIO" in res.stdout
