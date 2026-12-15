"""Tests for Native Self-Hosted Velo Language Server (Phase 3: Developer Experience & Tooling).

Verifies `velo lsp` stdio JSON-RPC 2.0 native binary:
1. Server Capabilities: completionProvider, renameProvider, codeActionProvider in initialize response.
2. Auto-Completion (textDocument/completion):
   - Global keywords, types, and top-level symbols
   - Builtin module member completions (io., mem., math., fs., etc.)
   - Custom struct field dot-completion (pt.x, pt.y)
   - Prefix filtering (pt.x vs pt.y)
   - Pointer parameter dot-completion (p: @Point -> p.)
3. Symbol Renaming:
   - textDocument/prepareRename on valid identifier returns accurate token range
   - textDocument/prepareRename on keyword/whitespace returns null
   - textDocument/rename on local variable produces accurate WorkspaceEdit updating all occurrences
4. Auto-Import Code Action (textDocument/codeAction):
   - Unimported namespace usage (e.g. io.println) offers QuickFix to add 'use std.io'
   - Clean code with imports already present returns empty actions
"""

import json
import subprocess
import sys
from pathlib import Path
import pytest

from conftest import velo_exe

REPO_ROOT = Path(__file__).resolve().parent.parent
VELO_BIN = velo_exe()


def spawn_native_lsp():
    if not VELO_BIN.exists():
        pytest.skip(f"Compiler binary not found at {VELO_BIN}")
    return subprocess.Popen(
        [str(VELO_BIN), "lsp"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=False
    )


def send_lsp_msg(proc, msg):
    body = json.dumps(msg).encode("utf-8")
    header = f"Content-Length: {len(body)}\r\n\r\n".encode("ascii")
    proc.stdin.write(header + body)
    proc.stdin.flush()


def recv_lsp_msg(proc, timeout=5):
    headers = {}
    line = proc.stdout.readline()
    while line not in (b"\r\n", b"\n"):
        if not line:
            return None
        decoded = line.decode("ascii", errors="replace")
        if ":" in decoded:
            k, v = decoded.split(":", 1)
            headers[k.strip().lower()] = v.strip()
        line = proc.stdout.readline()
    if "content-length" not in headers:
        return None
    length = int(headers["content-length"])
    body = proc.stdout.read(length)
    return json.loads(body.decode("utf-8"))


def test_native_lsp_phase3_capabilities():
    """Verify Phase 3 capabilities in initialize response."""
    proc = spawn_native_lsp()
    try:
        send_lsp_msg(proc, {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"processId": 1234, "capabilities": {}}
        })
        res = recv_lsp_msg(proc)
        assert res is not None
        caps = res["result"]["capabilities"]
        assert caps.get("completionProvider") == {"triggerCharacters": ["."], "resolveProvider": False}
        assert caps.get("renameProvider") == {"prepareProvider": True}
        assert caps.get("codeActionProvider") is True
    finally:
        send_lsp_msg(proc, {"jsonrpc": "2.0", "id": 2, "method": "shutdown"})
        recv_lsp_msg(proc)
        send_lsp_msg(proc, {"jsonrpc": "2.0", "method": "exit"})
        proc.wait(timeout=2)


def test_native_lsp_completion_globals_and_builtins():
    """Verify global completions and builtin module completions."""
    proc = spawn_native_lsp()
    uri = "file:///c:/projects/easylang/test_comp.vl"
    try:
        # Initialize
        send_lsp_msg(proc, {
            "jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"processId": 1234, "capabilities": {}}
        })
        recv_lsp_msg(proc)

        # 1. Global completions
        code1 = "act main() {\n}\n"
        send_lsp_msg(proc, {
            "jsonrpc": "2.0", "method": "textDocument/didOpen",
            "params": {"textDocument": {"uri": uri, "text": code1, "version": 1}}
        })
        # Discard published diagnostics notification
        recv_lsp_msg(proc)

        send_lsp_msg(proc, {
            "jsonrpc": "2.0", "id": 10, "method": "textDocument/completion",
            "params": {"textDocument": {"uri": uri}, "position": {"line": 0, "character": 0}}
        })
        comp_res = recv_lsp_msg(proc)
        assert comp_res is not None
        labels = {item["label"] for item in comp_res["result"]}
        assert "act" in labels
        assert "data" in labels
        assert "fail" in labels
        assert "or" in labels
        assert "let" in labels
        assert "mut" in labels
        assert "i32" in labels
        assert "string" in labels

        # 2. Module dot completions: io.
        code_io = "act main() {\n    io.\n}\n"
        send_lsp_msg(proc, {
            "jsonrpc": "2.0", "method": "textDocument/didChange",
            "params": {
                "textDocument": {"uri": uri, "version": 2},
                "contentChanges": [{"text": code_io}]
            }
        })
        recv_lsp_msg(proc)  # diagnostics

        send_lsp_msg(proc, {
            "jsonrpc": "2.0", "id": 11, "method": "textDocument/completion",
            "params": {"textDocument": {"uri": uri}, "position": {"line": 1, "character": 7}}
        })
        res_io = recv_lsp_msg(proc)
        assert res_io is not None
        labels_io = {item["label"] for item in res_io["result"]}
        assert "print" in labels_io
        assert "println" in labels_io

        # 3. Module dot completions: mem.
        code_mem = "act main() {\n    mem.\n}\n"
        send_lsp_msg(proc, {
            "jsonrpc": "2.0", "method": "textDocument/didChange",
            "params": {
                "textDocument": {"uri": uri, "version": 3},
                "contentChanges": [{"text": code_mem}]
            }
        })
        recv_lsp_msg(proc)  # diagnostics

        send_lsp_msg(proc, {
            "jsonrpc": "2.0", "id": 12, "method": "textDocument/completion",
            "params": {"textDocument": {"uri": uri}, "position": {"line": 1, "character": 8}}
        })
        res_mem = recv_lsp_msg(proc)
        assert res_mem is not None
        labels_mem = {item["label"] for item in res_mem["result"]}
        assert "alloc" in labels_mem
        assert "free" in labels_mem
        assert "heap_alloc" in labels_mem

        # 4. Module dot completions: math.
        code_math = "act main() {\n    math.\n}\n"
        send_lsp_msg(proc, {
            "jsonrpc": "2.0", "method": "textDocument/didChange",
            "params": {
                "textDocument": {"uri": uri, "version": 4},
                "contentChanges": [{"text": code_math}]
            }
        })
        recv_lsp_msg(proc)  # diagnostics

        send_lsp_msg(proc, {
            "jsonrpc": "2.0", "id": 13, "method": "textDocument/completion",
            "params": {"textDocument": {"uri": uri}, "position": {"line": 1, "character": 9}}
        })
        res_math = recv_lsp_msg(proc)
        assert res_math is not None
        labels_math = {item["label"] for item in res_math["result"]}
        assert "sqrt" in labels_math
        assert "sin" in labels_math
        assert "clamp" in labels_math
        assert "PI" in labels_math
    finally:
        send_lsp_msg(proc, {"jsonrpc": "2.0", "id": 99, "method": "shutdown"})
        recv_lsp_msg(proc)
        send_lsp_msg(proc, {"jsonrpc": "2.0", "method": "exit"})
        proc.wait(timeout=2)


def test_native_lsp_completion_struct_fields():
    """Verify custom struct dot completions and prefix filtering."""
    proc = spawn_native_lsp()
    uri = "file:///c:/projects/easylang/test_struct_comp.vl"
    code = (
        "data Point {\n"
        "    x: f32\n"
        "    y: f32\n"
        "}\n"
        "act update(p: @Point) {\n"
        "    p.\n"
        "}\n"
        "act main() {\n"
        "    let pt = Point{ x: 1.0, y: 2.0 }\n"
        "    pt.\n"
        "    pt.x\n"
        "}\n"
    )
    try:
        send_lsp_msg(proc, {
            "jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"processId": 1234, "capabilities": {}}
        })
        recv_lsp_msg(proc)

        send_lsp_msg(proc, {
            "jsonrpc": "2.0", "method": "textDocument/didOpen",
            "params": {"textDocument": {"uri": uri, "text": code, "version": 1}}
        })
        recv_lsp_msg(proc)  # diagnostics

        # 1. Complete on local variable `pt.` (line 9, char 7)
        send_lsp_msg(proc, {
            "jsonrpc": "2.0", "id": 20, "method": "textDocument/completion",
            "params": {"textDocument": {"uri": uri}, "position": {"line": 9, "character": 7}}
        })
        res_pt = recv_lsp_msg(proc)
        assert res_pt is not None
        items_pt = res_pt["result"]
        pt_labels = {item["label"] for item in items_pt}
        assert "x" in pt_labels
        assert "y" in pt_labels
        assert all(item["kind"] == 5 for item in items_pt)  # CompletionItemKind.Field

        # 2. Complete on pointer param `p.` (line 5, char 6)
        send_lsp_msg(proc, {
            "jsonrpc": "2.0", "id": 21, "method": "textDocument/completion",
            "params": {"textDocument": {"uri": uri}, "position": {"line": 5, "character": 6}}
        })
        res_p = recv_lsp_msg(proc)
        assert res_p is not None
        p_labels = {item["label"] for item in res_p["result"]}
        assert "x" in p_labels
        assert "y" in p_labels

        # 3. Prefix filter on `pt.x` (line 10, char 8)
        send_lsp_msg(proc, {
            "jsonrpc": "2.0", "id": 22, "method": "textDocument/completion",
            "params": {"textDocument": {"uri": uri}, "position": {"line": 10, "character": 8}}
        })
        res_filter = recv_lsp_msg(proc)
        assert res_filter is not None
        filter_labels = {item["label"] for item in res_filter["result"]}
        assert "x" in filter_labels
        assert "y" not in filter_labels
    finally:
        send_lsp_msg(proc, {"jsonrpc": "2.0", "id": 99, "method": "shutdown"})
        recv_lsp_msg(proc)
        send_lsp_msg(proc, {"jsonrpc": "2.0", "method": "exit"})
        proc.wait(timeout=2)


def test_native_lsp_rename():
    """Verify prepareRename and rename functionality."""
    proc = spawn_native_lsp()
    uri = "file:///c:/projects/easylang/test_rename.vl"
    code = (
        "act compute(val: i32) -> i32 {\n"
        "    mut total = val\n"
        "    total = total + 10\n"
        "    return total\n"
        "}\n"
    )
    try:
        send_lsp_msg(proc, {
            "jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"processId": 1234, "capabilities": {}}
        })
        recv_lsp_msg(proc)

        send_lsp_msg(proc, {
            "jsonrpc": "2.0", "method": "textDocument/didOpen",
            "params": {"textDocument": {"uri": uri, "text": code, "version": 1}}
        })
        recv_lsp_msg(proc)  # diagnostics

        # 1. prepareRename on variable `total` (line 1, char 9)
        send_lsp_msg(proc, {
            "jsonrpc": "2.0", "id": 30, "method": "textDocument/prepareRename",
            "params": {"textDocument": {"uri": uri}, "position": {"line": 1, "character": 9}}
        })
        prep_res = recv_lsp_msg(proc)
        assert prep_res is not None
        assert prep_res["result"] == {"start": {"line": 1, "character": 8}, "end": {"line": 1, "character": 13}}

        # 2. prepareRename on keyword `mut` (line 1, char 5) -> returns null
        send_lsp_msg(proc, {
            "jsonrpc": "2.0", "id": 31, "method": "textDocument/prepareRename",
            "params": {"textDocument": {"uri": uri}, "position": {"line": 1, "character": 5}}
        })
        prep_kw = recv_lsp_msg(proc)
        assert prep_kw is not None
        assert prep_kw["result"] is None

        # 3. Rename `total` to `sum`
        send_lsp_msg(proc, {
            "jsonrpc": "2.0", "id": 32, "method": "textDocument/rename",
            "params": {
                "textDocument": {"uri": uri},
                "position": {"line": 1, "character": 9},
                "newName": "sum"
            }
        })
        rename_res = recv_lsp_msg(proc)
        assert rename_res is not None
        assert "changes" in rename_res["result"]
        edits = rename_res["result"]["changes"][uri]
        # `total` appears 4 times in compute() (1x decl, 2x line 2 assign+add, 1x return)
        assert len(edits) == 4
        for e in edits:
            assert e["newText"] == "sum"
            assert e["range"]["end"]["character"] - e["range"]["start"]["character"] == 5
    finally:
        send_lsp_msg(proc, {"jsonrpc": "2.0", "id": 99, "method": "shutdown"})
        recv_lsp_msg(proc)
        send_lsp_msg(proc, {"jsonrpc": "2.0", "method": "exit"})
        proc.wait(timeout=2)


def test_native_lsp_code_action_auto_import():
    """Verify auto-import QuickFix codeAction suggestions."""
    proc = spawn_native_lsp()
    uri = "file:///c:/projects/easylang/test_action.vl"
    code_missing = (
        "act main() {\n"
        "    io.println(\"hello world\")\n"
        "}\n"
    )
    code_imported = (
        "use std.io\n"
        "act main() {\n"
        "    io.println(\"hello world\")\n"
        "}\n"
    )
    try:
        send_lsp_msg(proc, {
            "jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"processId": 1234, "capabilities": {}}
        })
        recv_lsp_msg(proc)

        # 1. Missing import -> suggests QuickFix 'use std.io'
        send_lsp_msg(proc, {
            "jsonrpc": "2.0", "method": "textDocument/didOpen",
            "params": {"textDocument": {"uri": uri, "text": code_missing, "version": 1}}
        })
        recv_lsp_msg(proc)  # diagnostics

        send_lsp_msg(proc, {
            "jsonrpc": "2.0", "id": 40, "method": "textDocument/codeAction",
            "params": {
                "textDocument": {"uri": uri},
                "range": {"start": {"line": 1, "character": 4}, "end": {"line": 1, "character": 14}},
                "context": {"diagnostics": []}
            }
        })
        action_res = recv_lsp_msg(proc)
        assert action_res is not None
        actions = action_res["result"]
        assert len(actions) == 1
        act = actions[0]
        assert act["title"] == "Add 'use std.io'"
        assert act["kind"] == "quickfix"
        edit = act["edit"]["changes"][uri][0]
        assert edit["newText"] == "use std.io\n"
        assert edit["range"] == {"start": {"line": 0, "character": 0}, "end": {"line": 0, "character": 0}}

        # 2. Already imported -> returns empty actions
        send_lsp_msg(proc, {
            "jsonrpc": "2.0", "method": "textDocument/didChange",
            "params": {
                "textDocument": {"uri": uri, "version": 2},
                "contentChanges": [{"text": code_imported}]
            }
        })
        recv_lsp_msg(proc)  # diagnostics

        send_lsp_msg(proc, {
            "jsonrpc": "2.0", "id": 41, "method": "textDocument/codeAction",
            "params": {
                "textDocument": {"uri": uri},
                "range": {"start": {"line": 2, "character": 4}, "end": {"line": 2, "character": 14}},
                "context": {"diagnostics": []}
            }
        })
        clean_res = recv_lsp_msg(proc)
        assert clean_res is not None
        assert clean_res["result"] == []
    finally:
        send_lsp_msg(proc, {"jsonrpc": "2.0", "id": 99, "method": "shutdown"})
        recv_lsp_msg(proc)
        send_lsp_msg(proc, {"jsonrpc": "2.0", "method": "exit"})
        proc.wait(timeout=2)


def test_native_lsp_error_code_span_and_quick_fixes():
    """Verify VELO-E#### diagnostic code, token-width ranges, and diagnostic quick-fixes."""
    proc = spawn_native_lsp()
    uri = "file:///c:/projects/easylang/test_err_fixes.vl"
    code = (
        "use std.error\n"
        "act risky() -> i32 or Error {\n"
        "    return 1\n"
        "}\n"
        "act main() -> i32 or Error {\n"
        "    let count_items: i32 = 10\n"
        "    let x = count_itms\n"
        "    risky()\n"
        "    return x\n"
        "}\n"
    )
    try:
        send_lsp_msg(proc, {
            "jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"processId": 1234, "capabilities": {}}
        })
        recv_lsp_msg(proc)

        send_lsp_msg(proc, {
            "jsonrpc": "2.0", "method": "textDocument/didOpen",
            "params": {"textDocument": {"uri": uri, "text": code, "version": 1}}
        })
        diag_msg = recv_lsp_msg(proc)
        assert diag_msg is not None
        diags = diag_msg["params"]["diagnostics"]
        e01 = next((d for d in diags if d.get("code") == "VELO-E0001"), None)
        e23 = next((d for d in diags if d.get("code") == "VELO-E0023"), None)
        assert e01 is not None, f"expected VELO-E0001 diagnostic, got {diags}"
        assert e23 is not None, f"expected VELO-E0023 diagnostic, got {diags}"
        # Token-width range for `count_itms` (10 chars) must be wider than 1 char
        assert e01["range"]["end"]["character"] - e01["range"]["start"]["character"] == 10

        send_lsp_msg(proc, {
            "jsonrpc": "2.0", "id": 50, "method": "textDocument/codeAction",
            "params": {
                "textDocument": {"uri": uri},
                "range": e01["range"],
                "context": {"diagnostics": [e01, e23]}
            }
        })
        act_res = recv_lsp_msg(proc)
        assert act_res is not None
        actions = act_res["result"]
        titles = [a["title"] for a in actions]
        assert "Replace with 'count_items'" in titles, f"missing typo fix in {titles}"
        assert "Propagate error with ' or return'" in titles, f"missing VELO-E0023 fix in {titles}"
        assert "Ignore outcome with 'let _ = ...'" in titles, f"missing VELO-E0023 discard fix in {titles}"
    finally:
        send_lsp_msg(proc, {"jsonrpc": "2.0", "id": 99, "method": "shutdown"})
        recv_lsp_msg(proc)
        send_lsp_msg(proc, {"jsonrpc": "2.0", "method": "exit"})
        proc.wait(timeout=2)


def test_native_lsp_full_ide_features():
    """Verify formatting, references, signatureHelp, inlayHint, semanticTokens, workspace/symbol."""
    proc = spawn_native_lsp()
    uri = "file:///c:/projects/easylang/test_full_ide.vl"
    code = (
        "act add_two(a: i32, b: i32) -> i32 {\n"
        "return a + b\n"
        "}\n"
        "act main() -> i32 {\n"
        "    let sum = add_two(10, 20)\n"
        "    let doubled = add_two(sum, sum)\n"
        "    return doubled\n"
        "}\n"
    )
    try:
        send_lsp_msg(proc, {
            "jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"processId": 1234, "capabilities": {}}
        })
        init_res = recv_lsp_msg(proc)
        caps = init_res["result"]["capabilities"]
        assert caps.get("documentFormattingProvider") is True
        assert caps.get("referencesProvider") is True
        assert caps.get("workspaceSymbolProvider") is True
        assert caps.get("inlayHintProvider") is True
        assert "signatureHelpProvider" in caps
        assert "semanticTokensProvider" in caps

        send_lsp_msg(proc, {
            "jsonrpc": "2.0", "method": "textDocument/didOpen",
            "params": {"textDocument": {"uri": uri, "text": code, "version": 1}}
        })
        recv_lsp_msg(proc)  # diagnostics

        # 1. Formatting fixes unindented line 1
        send_lsp_msg(proc, {
            "jsonrpc": "2.0", "id": 60, "method": "textDocument/formatting",
            "params": {"textDocument": {"uri": uri}, "options": {"tabSize": 4, "insertSpaces": True}}
        })
        fmt_res = recv_lsp_msg(proc)
        assert len(fmt_res["result"]) == 1
        assert "    return a + b" in fmt_res["result"][0]["newText"]

        # 2. References finds `sum` decl + 2 call usages (3 total)
        send_lsp_msg(proc, {
            "jsonrpc": "2.0", "id": 61, "method": "textDocument/references",
            "params": {"textDocument": {"uri": uri}, "position": {"line": 4, "character": 9}, "context": {"includeDeclaration": True}}
        })
        ref_res = recv_lsp_msg(proc)
        assert len(ref_res["result"]) == 3, f"expected 3 refs for sum, got {ref_res['result']}"

        # 3. SignatureHelp on `add_two(10, ` -> activeParameter == 1
        send_lsp_msg(proc, {
            "jsonrpc": "2.0", "id": 62, "method": "textDocument/signatureHelp",
            "params": {"textDocument": {"uri": uri}, "position": {"line": 4, "character": 26}}
        })
        sig_res = recv_lsp_msg(proc)
        assert sig_res["result"] is not None
        assert "act add_two(a: i32, b: i32) -> i32" in sig_res["result"]["signatures"][0]["label"]
        assert sig_res["result"]["activeParameter"] == 1

        # 4. InlayHint infers `: i32` for `let sum = add_two(...)`
        send_lsp_msg(proc, {
            "jsonrpc": "2.0", "id": 63, "method": "textDocument/inlayHint",
            "params": {"textDocument": {"uri": uri}, "range": {"start": {"line": 0, "character": 0}, "end": {"line": 8, "character": 0}}}
        })
        hint_res = recv_lsp_msg(proc)
        assert any(h["label"] == ": i32" for h in hint_res["result"]), f"missing inlay hint in {hint_res['result']}"

        # 5. SemanticTokens emits non-empty quintuple stream
        send_lsp_msg(proc, {
            "jsonrpc": "2.0", "id": 64, "method": "textDocument/semanticTokens/full",
            "params": {"textDocument": {"uri": uri}}
        })
        tok_res = recv_lsp_msg(proc)
        data = tok_res["result"]["data"]
        assert len(data) >= 20 and len(data) % 5 == 0

        # 6. WorkspaceSymbol finds `add_two` by query
        send_lsp_msg(proc, {
            "jsonrpc": "2.0", "id": 65, "method": "workspace/symbol",
            "params": {"query": "add"}
        })
        ws_res = recv_lsp_msg(proc)
        assert any(s["name"] == "add_two" for s in ws_res["result"])
    finally:
        send_lsp_msg(proc, {"jsonrpc": "2.0", "id": 99, "method": "shutdown"})
        recv_lsp_msg(proc)
        send_lsp_msg(proc, {"jsonrpc": "2.0", "method": "exit"})
        proc.wait(timeout=2)


def test_native_lsp_related_info_and_workspace_index(tmp_path):
    """Verify diagnostic relatedInformation and cross-file indexing over closed workspace files."""
    helper = tmp_path / "math_helper.vl"
    helper.write_text(
        "view act triple_sum(x: i32, y: i32, z: i32) -> i32 {\n"
        "    return x + y + z\n"
        "}\n",
        encoding="utf-8",
    )
    main_file = tmp_path / "app.vl"
    code = (
        "use \"math_helper.vl\"\n"
        "act add_pair(a: i32, b: i32) -> i32 {\n"
        "    return a + b\n"
        "}\n"
        "act main() -> i32 {\n"
        "    let bad = add_pair(1)\n"
        "    let res = triple_sum(1, 2, 3)\n"
        "    return res\n"
        "}\n"
    )
    main_file.write_text(code, encoding="utf-8")

    proc = spawn_native_lsp()
    root_uri = tmp_path.as_uri()
    main_uri = main_file.as_uri()
    try:
        send_lsp_msg(proc, {
            "jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"processId": 1234, "rootUri": root_uri, "capabilities": {}}
        })
        recv_lsp_msg(proc)

        send_lsp_msg(proc, {
            "jsonrpc": "2.0", "method": "textDocument/didOpen",
            "params": {"textDocument": {"uri": main_uri, "text": code, "version": 1}}
        })
        diag_msg = recv_lsp_msg(proc)
        diags = diag_msg["params"]["diagnostics"]
        e02 = next((d for d in diags if d.get("code") == "VELO-E0002"), None)
        assert e02 is not None, f"expected VELO-E0002 in {diags}"
        rel = e02.get("relatedInformation") or []
        assert len(rel) >= 1 and rel[0]["location"]["range"]["start"]["line"] == 1, f"missing relatedInformation in {e02}"

        # Cross-file workspace/symbol finds `triple_sum` in closed `math_helper.vl`
        send_lsp_msg(proc, {
            "jsonrpc": "2.0", "id": 70, "method": "workspace/symbol",
            "params": {"query": "triple_sum"}
        })
        ws_res = recv_lsp_msg(proc)
        assert any(s["name"] == "triple_sum" and s["location"]["uri"].endswith("math_helper.vl") for s in ws_res["result"])

        # Cross-file signatureHelp resolves `triple_sum` from closed `math_helper.vl`
        send_lsp_msg(proc, {
            "jsonrpc": "2.0", "id": 71, "method": "textDocument/signatureHelp",
            "params": {"textDocument": {"uri": main_uri}, "position": {"line": 6, "character": 29}}
        })
        sig_res = recv_lsp_msg(proc)
        assert sig_res["result"] is not None and "triple_sum" in sig_res["result"]["signatures"][0]["label"]

        # Cross-file references finds `triple_sum` in BOTH `app.vl` and closed `math_helper.vl`
        send_lsp_msg(proc, {
            "jsonrpc": "2.0", "id": 72, "method": "textDocument/references",
            "params": {"textDocument": {"uri": main_uri}, "position": {"line": 6, "character": 18}, "context": {"includeDeclaration": True}}
        })
        ref_res = recv_lsp_msg(proc)
        ref_uris = {r["uri"] for r in ref_res["result"]}
        assert any(u.endswith("app.vl") for u in ref_uris) and any(u.endswith("math_helper.vl") for u in ref_uris), f"got {ref_uris}"

        # Regression: querying LSP handlers on an unopened disk URI must free via heap_free_str without crashing
        helper_uri = helper.as_uri()
        for req_id, method, extra in [
            (73, "textDocument/documentSymbol", {}),
            (74, "textDocument/hover", {"position": {"line": 0, "character": 10}}),
            (75, "textDocument/inlayHint", {"range": {"start": {"line": 0, "character": 0}, "end": {"line": 3, "character": 0}}}),
            (76, "textDocument/semanticTokens/full", {}),
            (77, "textDocument/formatting", {"options": {"tabSize": 4, "insertSpaces": True}}),
            (78, "textDocument/prepareRename", {"position": {"line": 0, "character": 10}}),
        ]:
            send_lsp_msg(proc, {
                "jsonrpc": "2.0", "id": req_id, "method": method,
                "params": {"textDocument": {"uri": helper_uri}, **extra}
            })
            closed_res = recv_lsp_msg(proc)
            assert closed_res["id"] == req_id
    finally:
        send_lsp_msg(proc, {"jsonrpc": "2.0", "id": 99, "method": "shutdown"})
        recv_lsp_msg(proc)
        send_lsp_msg(proc, {"jsonrpc": "2.0", "method": "exit"})
        proc.wait(timeout=2)


def test_velo_test_strict_safety_and_exact_filter(tmp_path):
    """Regression: `velo test --strict-safety --filter add --exact` parses target and runs only exact test."""
    import os
    test_file = tmp_path / "exact_suite.vl"
    test_file.write_text(
        'test "add" {\n'
        '    assert(1 + 1 == 2)\n'
        '}\n'
        'test "add_overflow" {\n'
        '    assert(2 + 2 == 4)\n'
        '}\n',
        encoding="utf-8",
    )
    if not VELO_BIN.exists():
        pytest.skip(f"Compiler binary not found at {VELO_BIN}")
    proc = subprocess.run(
        [str(VELO_BIN), "test", "--strict-safety", "--filter", "add", "--exact", str(test_file)],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
        env={**os.environ, "VELO_STD": str(REPO_ROOT / "std")},
    )
    assert proc.returncode == 0, f"velo test failed: {proc.stdout}\n{proc.stderr}"
    assert "running 1 test" in proc.stdout, proc.stdout
    assert 'test "add" ... ok' in proc.stdout, proc.stdout
    assert "add_overflow" not in proc.stdout, proc.stdout


def test_velo_build_test_debug_flag(tmp_path):
    """`velo build --test --debug -o <exe>` compiles debuggable test binary supporting `--filter --exact`."""
    import os
    test_file = tmp_path / "dbg_suite.vl"
    test_file.write_text(
        'test "alpha" {\n    assert(3 * 3 == 9)\n}\n'
        'test "alpha_two" {\n    assert(4 * 4 == 16)\n}\n',
        encoding="utf-8",
    )
    out_exe = tmp_path / ("dbg_suite.exe" if os.name == "nt" else "dbg_suite")
    if not VELO_BIN.exists():
        pytest.skip(f"Compiler binary not found at {VELO_BIN}")
    bld = subprocess.run(
        [str(VELO_BIN), "build", "--test", "--debug", str(test_file), "-o", str(out_exe)],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
        env={**os.environ, "VELO_STD": str(REPO_ROOT / "std")},
    )
    assert bld.returncode == 0 and out_exe.exists(), f"build --test --debug failed: {bld.stdout}\n{bld.stderr}"
    run = subprocess.run(
        [str(out_exe), "--filter", "alpha", "--exact"],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15,
    )
    assert run.returncode == 0
    assert 'test "alpha" ... ok' in run.stdout and "alpha_two" not in run.stdout


def test_native_lsp_gap_2_and_3_ide_suite(tmp_path):
    """Verifies Gap 2 & 3 parity: incremental sync, semantic hover/inlay/builtins, cross-file token rename, typeDefinition, implementation, highlight, folding, selectionRange, callHierarchy."""
    helper = tmp_path / "vec_mod.vl"
    helper.write_text(
        "data Vec2 { x: f64, y: f64 }\n"
        "act make_vec(x: f64, y: f64) -> Vec2 {\n"
        "    return Vec2 { x: x, y: y }\n"
        "}\n"
        "act norm_vec(v: @Vec2) -> f64 {\n"
        "    return v.x + v.y\n"
        "}\n",
        encoding="utf-8",
    )
    main_file = tmp_path / "app_main.vl"
    code = (
        'use "vec_mod.vl"\n'
        "// make_vec in comment must not rename\n"
        "act run_calc() -> f64 {\n"
        "    let pt = make_vec(3.0, 4.0)\n"
        "    let total = pt.x + pt.y\n"
        "    io.println(\"make_vec string\")\n"
        "    return norm_vec(@pt)\n"
        "}\n"
    )
    main_file.write_text(code, encoding="utf-8")

    proc = spawn_native_lsp()
    try:
        send_lsp_msg(proc, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"rootUri": tmp_path.as_uri(), "capabilities": {}}})
        init_res = recv_lsp_msg(proc)
        caps = init_res["result"]["capabilities"]
        assert caps["textDocumentSync"] == 2
        for cap_k in [
            "typeDefinitionProvider", "implementationProvider", "documentHighlightProvider",
            "foldingRangeProvider", "selectionRangeProvider", "callHierarchyProvider",
        ]:
            assert caps.get(cap_k) is True, f"missing {cap_k}"

        uri = main_file.as_uri()
        send_lsp_msg(proc, {"jsonrpc": "2.0", "method": "textDocument/didOpen", "params": {"textDocument": {"uri": uri, "text": code, "version": 1}}})
        recv_lsp_msg(proc)

        # Incremental didChange test: add trailing newline comment cleanly
        send_lsp_msg(proc, {
            "jsonrpc": "2.0", "method": "textDocument/didChange",
            "params": {
                "textDocument": {"uri": uri, "version": 2},
                "contentChanges": [{"range": {"start": {"line": 8, "character": 0}, "end": {"line": 8, "character": 0}}, "text": "// end\n"}],
            },
        })
        recv_lsp_msg(proc)

        # Inlay hints: inferred local `let pt` -> `: Vec2`, `let total` -> `: f64`, plus parameter hints `x: `, `y: `
        send_lsp_msg(proc, {"jsonrpc": "2.0", "id": 10, "method": "textDocument/inlayHint", "params": {"textDocument": {"uri": uri}, "range": {"start": {"line": 0, "character": 0}, "end": {"line": 8, "character": 0}}}})
        hints = recv_lsp_msg(proc)["result"]
        labels = [h["label"] for h in hints]
        assert any("Vec2" in lb for lb in labels), f"missing Vec2 hint in {labels}"
        assert any("f64" in lb for lb in labels), f"missing f64 hint in {labels}"
        assert any("x: " == lb for lb in labels), f"missing param hint in {labels}"

        # Builtin signatureHelp on `io.println(`
        send_lsp_msg(proc, {"jsonrpc": "2.0", "id": 11, "method": "textDocument/signatureHelp", "params": {"textDocument": {"uri": uri}, "position": {"line": 5, "character": 16}}})
        sh = recv_lsp_msg(proc)["result"]
        assert sh is not None and "io.println" in sh["signatures"][0]["label"]

        # Token-aware cross-file rename of `make_vec` -> `build_vec` skips comment & string literal
        send_lsp_msg(proc, {"jsonrpc": "2.0", "id": 12, "method": "textDocument/rename", "params": {"textDocument": {"uri": uri}, "position": {"line": 3, "character": 15}, "newName": "build_vec"}})
        ren = recv_lsp_msg(proc)["result"]
        changes = ren["changes"]
        assert len(changes) == 2, f"expected edits across both app_main.vl and vec_mod.vl, got {changes}"
        assert len(changes[uri]) == 1 and changes[uri][0]["range"]["start"]["line"] == 3, f"must skip comment/string: {changes[uri]}"

        # typeDefinition on `pt` (line 4, char 17) -> `data Vec2` in `vec_mod.vl`
        send_lsp_msg(proc, {"jsonrpc": "2.0", "id": 13, "method": "textDocument/typeDefinition", "params": {"textDocument": {"uri": uri}, "position": {"line": 4, "character": 17}}})
        td_res = recv_lsp_msg(proc)["result"]
        assert td_res is not None and td_res["uri"].endswith("vec_mod.vl") and td_res["range"]["start"]["line"] == 0

        # implementation on `Vec2` in `vec_mod.vl` -> finds `make_vec` & `norm_vec`
        h_uri = helper.as_uri()
        send_lsp_msg(proc, {"jsonrpc": "2.0", "id": 14, "method": "textDocument/implementation", "params": {"textDocument": {"uri": h_uri}, "position": {"line": 0, "character": 6}}})
        impl_res = recv_lsp_msg(proc)["result"]
        assert len(impl_res) >= 2

        # documentHighlight on `pt` -> Write (3) at line 3, Read (2) at lines 4, 6
        send_lsp_msg(proc, {"jsonrpc": "2.0", "id": 15, "method": "textDocument/documentHighlight", "params": {"textDocument": {"uri": uri}, "position": {"line": 3, "character": 9}}})
        hl_res = recv_lsp_msg(proc)["result"]
        assert any(h["kind"] == 3 and h["range"]["start"]["line"] == 3 for h in hl_res) and any(h["kind"] == 2 for h in hl_res)

        # foldingRange & selectionRange
        send_lsp_msg(proc, {"jsonrpc": "2.0", "id": 16, "method": "textDocument/foldingRange", "params": {"textDocument": {"uri": uri}}})
        fold_res = recv_lsp_msg(proc)["result"]
        assert any(f["startLine"] == 2 and f["endLine"] == 7 for f in fold_res), f"got folds {fold_res}"
        send_lsp_msg(proc, {"jsonrpc": "2.0", "id": 17, "method": "textDocument/selectionRange", "params": {"textDocument": {"uri": uri}, "positions": [{"line": 3, "character": 15}]}})
        sel_res = recv_lsp_msg(proc)["result"]
        assert len(sel_res) == 1 and "parent" in sel_res[0]

        # callHierarchy: prepare on `make_vec`, incomingCalls -> `run_calc`; prepare on `run_calc`, outgoingCalls -> `make_vec`, `norm_vec`
        send_lsp_msg(proc, {"jsonrpc": "2.0", "id": 18, "method": "textDocument/prepareCallHierarchy", "params": {"textDocument": {"uri": h_uri}, "position": {"line": 1, "character": 5}}})
        ch_items = recv_lsp_msg(proc)["result"]
        assert len(ch_items) == 1 and ch_items[0]["name"] == "make_vec"
        send_lsp_msg(proc, {"jsonrpc": "2.0", "id": 19, "method": "callHierarchy/incomingCalls", "params": {"item": ch_items[0]}})
        inc = recv_lsp_msg(proc)["result"]
        assert any(c["from"]["name"] == "run_calc" for c in inc), f"incoming: {inc}"

        send_lsp_msg(proc, {"jsonrpc": "2.0", "id": 20, "method": "textDocument/prepareCallHierarchy", "params": {"textDocument": {"uri": uri}, "position": {"line": 2, "character": 5}}})
        run_ch = recv_lsp_msg(proc)["result"]
        send_lsp_msg(proc, {"jsonrpc": "2.0", "id": 21, "method": "callHierarchy/outgoingCalls", "params": {"item": run_ch[0]}})
        out = recv_lsp_msg(proc)["result"]
        out_names = {c["to"]["name"] for c in out}
        assert "make_vec" in out_names and "norm_vec" in out_names, f"outgoing: {out_names}"
    finally:
        send_lsp_msg(proc, {"jsonrpc": "2.0", "id": 99, "method": "shutdown"})
        recv_lsp_msg(proc)
        send_lsp_msg(proc, {"jsonrpc": "2.0", "method": "exit"})
        proc.wait(timeout=2)



