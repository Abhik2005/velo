"""
Unit and integration tests for Task 49.1:
Windows continuous integration matrix (Windows-only since 2026-12-16;
formerly multi-platform), bootstrap scripts, and determinism verification.
"""

import os
import sys
import subprocess
from pathlib import Path
import pytest
from conftest import velo_exe

REPO_ROOT = Path(__file__).parent.parent.resolve()
CI_YML = REPO_ROOT / ".github" / "workflows" / "ci.yml"
BOOTSTRAP_SH = REPO_ROOT / "scripts" / "bootstrap.sh"
BOOTSTRAP_BAT = REPO_ROOT / "scripts" / "bootstrap.bat"
BOOTSTRAP_SANITIZED_SH = REPO_ROOT / "scripts" / "bootstrap_sanitized.sh"
CHECK_DET = REPO_ROOT / "scripts" / "check_determinism.py"
VELO_EXE = velo_exe()

def test_ci_workflow_exists_and_configured():
    """
    Parse the workflow and assert its structure, not its substrings.

    The previous version asserted that strings like "ubuntu-22.04" and
    "pytest tests -q" appeared somewhere in the file. That passes for a workflow
    whose jobs are commented out, whose steps are under the wrong key, or that
    GitHub would reject outright. Parsing the YAML and walking the job/step tree
    is the difference between testing the workflow and testing the prose.

    Whether the workflow has ever *run* is a separate question, answered by
    tests/test_ci_evidence.py against docs/CI_STATUS.md.
    """
    yaml = pytest.importorskip("yaml")
    assert CI_YML.exists(), ".github/workflows/ci.yml must exist"
    doc = yaml.safe_load(CI_YML.read_text(encoding="utf-8"))

    # Triggers: a real mapping, not the string "push:".
    # PyYAML parses the bare key `on:` as the boolean True, so accept both.
    triggers = doc.get("on", doc.get(True))
    assert triggers, "workflow must declare triggers"
    assert "push" in triggers, "workflow must trigger on push"
    assert "pull_request" in triggers, "workflow must trigger on pull_request"

    jobs = doc.get("jobs") or {}
    assert jobs, "workflow must declare jobs"

    # Windows-only CI (owner decision, 2026-12-16): the former Linux/macOS
    # matrix jobs and the Linux sanitizer lane are gone; see gaps.md
    # "Windows-only GitHub Actions" for rationale and residuals.
    required = {"fast", "deps-lock", "windows-gcc", "windows-msvc", "clean-checkout"}
    missing = required - set(jobs)
    assert not missing, f"workflow is missing required jobs: {sorted(missing)}"

    for name, job in jobs.items():
        assert "runs-on" in job, f"job {name} has no runs-on"
        steps = job.get("steps") or []
        assert steps, f"job {name} has no steps"
        for step in steps:
            assert ("uses" in step) or ("run" in step), (
                f"job {name} has a step with neither uses nor run"
            )


def test_all_workflows_run_on_windows():
    """Windows-only CI (2026-12-16): every job in every workflow runs on Windows.

    The former Linux/macOS matrix jobs were removed by owner decision. This
    guard fails if a non-Windows runner creeps back into ci.yml,
    fuzz_nightly.yml, or pages.yml.
    """
    yaml = pytest.importorskip("yaml")
    workflows_dir = REPO_ROOT / ".github" / "workflows"
    for filename in ("ci.yml", "fuzz_nightly.yml", "pages.yml"):
        path = workflows_dir / filename
        assert path.exists(), f"{filename} must exist"
        doc = yaml.safe_load(path.read_text(encoding="utf-8"))
        jobs = doc.get("jobs") or {}
        assert jobs, f"{filename} declares no jobs"
        for name, job in jobs.items():
            runs_on = str(job.get("runs-on") or "")
            assert "windows" in runs_on, (
                f"{filename} job {name} must run on a Windows runner, "
                f"got runs-on={runs_on!r}"
            )


def test_windows_jobs_cover_gcc_and_msvc():
    """Both Windows backends must be exercised: MSYS2 GCC and MSVC cl.exe."""
    yaml = pytest.importorskip("yaml")
    jobs = yaml.safe_load(CI_YML.read_text(encoding="utf-8"))["jobs"]
    assert "windows-gcc" in jobs, "ci.yml must define a windows-gcc job"
    assert "windows-msvc" in jobs, "ci.yml must define a windows-msvc job"


def test_every_job_runs_the_test_suite():
    """
    Each job must actually invoke pytest.

    A job that bootstraps the compiler and stops proves only that it compiles,
    which is how `windows-msvc` was silently reduced to two test files.
    """
    yaml = pytest.importorskip("yaml")
    jobs = yaml.safe_load(CI_YML.read_text(encoding="utf-8"))["jobs"]
    for name, job in jobs.items():
        commands = [
            str(step.get("run", ""))
            for step in (job.get("steps") or [])
        ]
        joined = "\n".join(commands)
        assert "pytest" in joined, f"job {name} never runs pytest"


def test_fast_job_runs_only_the_fast_lane():
    """
    The push lane must select `-m fast` and must not bootstrap a compiler.

    Task 76.6 exists because a 16-minute red X on every push trains people to
    ignore CI. A `fast` job that quietly runs the whole suite, or that builds the
    compiler first, restores the problem while looking solved.
    """
    yaml = pytest.importorskip("yaml")
    jobs = yaml.safe_load(CI_YML.read_text(encoding="utf-8"))["jobs"]
    assert "fast" in jobs, "the workflow must declare a `fast` job"

    job = jobs["fast"]
    commands = "\n".join(str(step.get("run", "")) for step in (job.get("steps") or []))

    assert "-m fast" in commands, (
        "the fast job must select the fast tier with `-m fast`, otherwise it runs "
        "the full suite"
    )
    assert "bootstrap" not in commands, (
        "the fast job must not bootstrap the compiler: the fast tier is defined "
        "as tests that never invoke a C compiler"
    )
    assert job.get("if") in (None, ""), (
        "the fast job must run on every push; a conditional defeats the lane"
    )


def test_all_jobs_run_on_every_trigger():
    """
    Windows-only CI (owner decision, 2026-12-16) superseded the Task 76.6
    push gating: heavy jobs run on push as well as pull_request and manual
    dispatch, accepting the ~16-minute cost on every push. The `fast` job
    remains the seconds-long lane; it is no longer the only push signal.

    No job may carry a `github.event_name` condition.
    """
    yaml = pytest.importorskip("yaml")
    jobs = yaml.safe_load(CI_YML.read_text(encoding="utf-8"))["jobs"]

    for name, job in jobs.items():
        condition = str(job.get("if") or "")
        assert "github.event_name" not in condition, (
            f"job {name} is gated on the event type ({condition!r}); "
            "Windows-only CI runs every job on push, pull_request, and "
            "workflow_dispatch"
        )

def test_bootstrap_sh_structure():
    """Verify that scripts/bootstrap.sh has the correct structure, permissions, and POSIX commands."""
    assert BOOTSTRAP_SH.exists(), "scripts/bootstrap.sh must exist"
    content = BOOTSTRAP_SH.read_text(encoding="utf-8")

    # POSIX shebang and flags
    assert content.startswith("#!/usr/bin/env bash")
    assert "set -euo pipefail" in content

    # Compiler probe and compilation flags
    assert "gcc" in content
    assert "clang" in content
    assert "-std=c99" in content
    assert "-O2" in content
    assert "-I runtime" in content
    assert "-lm" in content
    assert "-lpthread" in content

    # Self-hosting bootstrap steps
    assert "bin/velo build src/main.vl -o bin/velo_gen2" in content
    assert "bin/velo_gen2 build src/main.vl -o bin/velo_gen3" in content
    assert "check_determinism.py" in content
    assert "--quick" in content or "-q" in content
    assert "--full" in content

def test_bootstrap_bat_structure():
    """Verify that scripts/bootstrap.bat supports --full for 3-stage self-hosting verification."""
    assert BOOTSTRAP_BAT.exists(), "scripts/bootstrap.bat must exist"
    content = BOOTSTRAP_BAT.read_text(encoding="utf-8")

    assert "bootstrap.c" in content
    assert "--full" in content
    assert "bin\\velo.exe build src/main.vl -o bin\\velo_gen2.exe" in content
    assert "bin\\velo_gen2.exe build src/main.vl -o bin\\velo_gen3.exe" in content
    assert "check_determinism.py" in content

def test_check_determinism_script_runs():
    """Verify that scripts/check_determinism.py executes and confirms SHA-256 fixed-point determinism."""
    assert CHECK_DET.exists(), "scripts/check_determinism.py must exist"
    res = subprocess.run([sys.executable, str(CHECK_DET)], cwd=str(REPO_ROOT), capture_output=True, text=True, encoding="utf-8", errors="replace")
    assert res.returncode == 0, f"check_determinism.py failed:\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"
    assert "SHA-256 MATCH" in res.stdout


def _run_determinism_with_encoding(encoding):
    """Run the determinism script with the CHILD's stdout forced to `encoding`.

    PYTHONIOENCODING makes the encoding explicit on every platform, so the
    test never inspects or depends on the host console (a Windows CI runner
    and a Linux runner take the same path). This is the same mechanism a
    cp1252 console uses, without needing one.
    """
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = encoding
    # Make sure no ambient UTF-8 mode masks the encoding under test.
    env.pop("PYTHONUTF8", None)
    return subprocess.run(
        [sys.executable, str(CHECK_DET)],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        timeout=600,
    )


def test_check_determinism_is_encoding_independent():
    """Task 66.2: the determinism check must succeed under any codec.

    This is the contract that replaced the Task 66.1 red row. The script was
    printing a check mark and an em dash, so a cp1252 console raised
    UnicodeEncodeError *after* the hashes had matched and the release gate
    exited 1 for no reason. Its output is now ASCII only.

    The codecs are exercised through the child's `PYTHONIOENCODING`, so the
    assertion never inspects the host console and behaves identically on a
    Windows runner and a Linux runner.
    """
    for encoding in ("cp1252", "utf-8", "ascii", "latin-1"):
        res = _run_determinism_with_encoding(encoding)
        blob = res.stdout + res.stderr
        assert res.returncode == 0, f"{encoding}: expected exit 0, got {res.returncode}:\n{blob}"
        assert "Gen2:" in res.stdout, f"{encoding}: no Gen2 hash:\n{blob}"
        assert "Gen3:" in res.stdout, f"{encoding}: no Gen3 hash:\n{blob}"
        assert "SHA-256 MATCH" in res.stdout, f"{encoding}: no match line:\n{blob}"
        assert "UnicodeEncodeError" not in blob, f"{encoding}: still raising:\n{blob}"

        # The match line is only meaningful if the two hashes it reports are
        # actually equal: a comparison that broke and printed the same label
        # twice would still satisfy the assertions above.
        hashes = [
            line.split(":", 1)[1].strip()
            for line in res.stdout.splitlines()
            if line.startswith(("Gen2:", "Gen3:"))
        ]
        assert len(hashes) == 2, f"{encoding}: expected two hash lines:\n{blob}"
        assert hashes[0] == hashes[1], f"{encoding}: reported hashes differ:\n{blob}"
        assert len(hashes[0]) == 64, f"{encoding}: not a SHA-256 digest: {hashes[0]!r}"
        assert all(c in "0123456789abcdef" for c in hashes[0]), (
            f"{encoding}: digest is not lowercase hex: {hashes[0]!r}"
        )


def test_check_determinism_output_is_ascii():
    """The script's own source must not smuggle non-ASCII into its output.

    Encoding-independence is a property of the bytes this script prints, so it
    is checked at the source: a future edit that adds a glyph would reintroduce
    the cp1252 crash even though the behavioural test above still passed on a
    UTF-8 host.
    """
    source = CHECK_DET.read_text(encoding="utf-8")
    non_ascii = [
        (lineno, line)
        for lineno, line in enumerate(source.splitlines(), 1)
        if any(ord(ch) > 127 for ch in line)
    ]
    assert not non_ascii, (
        "scripts/check_determinism.py must stay ASCII-only so its output "
        "cannot raise UnicodeEncodeError on a cp1252 console; found:\n  "
        + "\n  ".join(f"line {n}: {text!r}" for n, text in non_ascii)
    )

def test_velo_accepts_clang_compiler_flag():
    """Verify that Velo CLI accepts --cc clang without rejecting it as an unknown backend."""
    if not VELO_EXE.exists():
        pytest.skip("bin/velo not built")
    
    # Check help text
    res_help = subprocess.run([str(VELO_EXE), "help"], cwd=str(REPO_ROOT), capture_output=True, text=True, encoding="utf-8", errors="replace")
    assert res_help.returncode == 0
    assert "--cc gcc|clang|cl" in res_help.stdout

    # Test invalid vs accepted cc backend diagnostic
    res_unknown = subprocess.run([str(VELO_EXE), "check", "examples/01_hello.vl", "--cc", "bad_compiler"], cwd=str(REPO_ROOT), capture_output=True, text=True, encoding="utf-8", errors="replace")
    # When --cc is passed to check/build, bad_compiler error should mention clang
    res_build_bad = subprocess.run([str(VELO_EXE), "build", "examples/01_hello.vl", "--cc", "bad_compiler"], cwd=str(REPO_ROOT), capture_output=True, text=True, encoding="utf-8", errors="replace")
    assert "Expected 'gcc', 'clang', or 'cl'" in res_build_bad.stdout or "Expected 'gcc', 'clang', or 'cl'" in res_build_bad.stderr


def test_bootstrap_sanitized_sh_structure():
    """Verify that scripts/bootstrap_sanitized.sh defines sanitizer flags and runs self-hosting."""
    assert BOOTSTRAP_SANITIZED_SH.exists(), "scripts/bootstrap_sanitized.sh must exist"
    content = BOOTSTRAP_SANITIZED_SH.read_text(encoding="utf-8")

    assert content.startswith("#!/usr/bin/env bash")
    assert "set -euo pipefail" in content

    # Sanitizer flags (Task 74.6)
    assert "-fsanitize=address,undefined" in content
    assert "-fno-sanitize-recover=all" in content
    assert "-fno-omit-frame-pointer" in content
    assert "VELO_CFLAGS" in content
    assert "VELO_LDFLAGS" in content
    assert "ASAN_OPTIONS" in content
    assert "UBSAN_OPTIONS" in content

    # Self-hosting verification
    assert "bin/velo build src/main.vl -o bin/velo_gen2" in content
    assert "bin/velo_gen2 build src/main.vl -o bin/velo_gen3" in content
    assert "check_determinism.py" in content
    assert "pytest" in content


def test_ci_has_no_sanitizer_job_under_windows_only():
    """Windows-only CI dropped the Linux ASan+UBSan lane (2026-12-16).

    `-fsanitize=address,undefined` + bootstrap_sanitized.sh are clang/Linux
    tooling with no verified Windows equivalent in-tree, so ci.yml must not
    claim a sanitizer job it cannot run. The script itself is retained for
    manual Linux runs (see test_bootstrap_sanitized_sh_structure) and the
    loss is recorded as a residual limitation in gaps.md.
    """
    yaml = pytest.importorskip("yaml")
    jobs = yaml.safe_load(CI_YML.read_text(encoding="utf-8"))["jobs"]
    assert "sanitizer" not in jobs, (
        "ci.yml must not define a sanitizer job under Windows-only CI; "
        "the ASan+UBSan lane was Linux-only (see gaps.md)"
    )
    assert BOOTSTRAP_SANITIZED_SH.exists(), (
        "scripts/bootstrap_sanitized.sh must be retained for manual Linux runs"
    )


def test_build_modes_doc_has_sanitizer_local_section():
    """Verify that docs/build_sheets/build_modes.md documents sanitizer-local configuration."""
    build_modes_doc = REPO_ROOT / "docs" / "build_sheets" / "build_modes.md"
    assert build_modes_doc.exists(), "docs/build_sheets/build_modes.md must exist"
    content = build_modes_doc.read_text(encoding="utf-8")
    assert "sanitizer-local" in content
    assert "libasan8" in content
    assert "libubsan1" in content
    assert "-fsanitize=address,undefined" in content
    assert "bootstrap_sanitized.sh" in content


