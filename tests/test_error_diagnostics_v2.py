"""Phase 88.6: Expanded VELO-E0023..VELO-E0035 error registry, explain CLI,
and bounded Levenshtein 'did you mean' typo hints.
"""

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


def test_errors_md_extended_registry():
    content = ERRORS_DOC.read_text(encoding="utf-8")
    for i in range(23, 36):
        code = f"VELO-E{i:04d}"
        assert code in content, f"Missing {code} in docs/ERRORS.md"


def test_velo_explain_extended_codes():
    for i in range(23, 36):
        code = f"VELO-E{i:04d}"
        res = _run(["explain", code])
        assert res.returncode == 0, res.stdout + res.stderr
        assert code in res.stdout
    # Short forms normalize cleanly
    for alias, want in [("E0024", "VELO-E0024"), ("0035", "VELO-E0035")]:
        res = _run(["explain", alias])
        assert res.returncode == 0 and want in res.stdout


EXTENDED_MATRIX = [
    ("VELO-E0024", 'act main() { let x: i32 = "bad" }'),
    ("VELO-E0025", 'act main() { mut x: i32 = 1; x = "bad" }'),
    ("VELO-E0026", "act main() { let x = 1; x = 2 }"),
    ("VELO-E0027", "act pick(b: bool) -> i32 { if b { return 1 } }\nact main() { let _ = pick(true) }"),
    ("VELO-E0028", 'act f(a: i32) -> i32 { return a }\nact main() -> i32 { return f("bad") }'),
    ("VELO-E0029", 'data Pt { x: i32 }\nact main() { let p = Pt { x: "bad" } }'),
    ("VELO-E0030", "act main() -> i32 { return nope() }"),
    ("VELO-E0031", "data Pt { width: i32 }\nact main() -> i32 { let p = Pt { width: 1 }; return p.widht }"),
    ("VELO-E0032", "act main() -> i32 { let n: i32 = 5; return n.foo }"),
    ("VELO-E0033", 'act main() { fail "bad" }'),
    ("VELO-E0034", "act main() -> i32 { if 123 { return 1 } return 0 }"),
    ("VELO-E0035", "act main() -> i32 { let n: i32 = 5; return n.@ }"),
]


@pytest.mark.parametrize("code, src", EXTENDED_MATRIX)
def test_extended_codes_emitted(tmp_path, code, src):
    f = tmp_path / f"{code}.vl"
    f.write_text(src, encoding="utf-8")
    res = _run(["check", str(f)], cwd=tmp_path)
    assert res.returncode != 0
    out = res.stdout + res.stderr
    assert f"[{code}]" in out, out


@pytest.mark.parametrize(
    "name, src, want_hint",
    [
        (
            "ident",
            "act main() -> i32 {\n    let counter = 42\n    return conuter\n}\n",
            "did you mean 'counter'?",
        ),
        (
            "fn_call",
            "act helper() -> i32 { return 1 }\nact main() -> i32 { return helpr() }\n",
            "did you mean 'helper'?",
        ),
        (
            "struct_name",
            "data Point { x: i32 }\nact main() -> i32 { let p = Poin { x: 1 }; return 0 }\n",
            "did you mean 'Point'?",
        ),
        (
            "struct_init_field",
            "data Box { width: i32 }\nact main() -> i32 { let b = Box { widht: 1 }; return 0 }\n",
            "did you mean 'width'?",
        ),
        (
            "struct_member_field",
            "data Box { width: i32 }\nact main() -> i32 { let b = Box { width: 1 }; return b.widht }\n",
            "did you mean 'width'?",
        ),
        (
            "bare_variant",
            "kind Color { Red, Blue }\nact main() -> i32 { let c = .Redd; return 0 }\n",
            "did you mean 'Red'?",
        ),
        (
            "qualified_variant",
            "kind Color { Red, Blue }\nact main() -> i32 { let c = Color.Redd; return 0 }\n",
            "did you mean 'Red'?",
        ),
    ],
)
def test_typo_hints_did_you_mean(tmp_path, name, src, want_hint):
    f = tmp_path / f"typo_{name}.vl"
    f.write_text(src, encoding="utf-8")
    res = _run(["check", str(f)], cwd=tmp_path)
    assert res.returncode != 0
    out = res.stdout + res.stderr
    assert want_hint in out, f"Expected hint {want_hint!r} in:\n{out}"
