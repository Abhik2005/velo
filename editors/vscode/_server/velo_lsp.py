#!/usr/bin/env python3
"""Velo LSP server (Tier B) — stdio JSON-RPC 2.0, no dependencies.

Reuses the real Python compiler frontend via velo_analysis (lexer, parser,
driver). Speaks the standard LSP 3.17 frame protocol:

    Content-Length: N\r\n
    \r\n
    {json}

Capabilities: full-text sync, diagnostics (publishDiagnostics), document
symbols, hover, go-to-definition, completion. Feature order per ROADMAP:
diagnostics -> outline -> hover -> goto-def -> completions.

The repo root (a checkout containing `velo/`) is passed as argv[1] or via the
VELO_LSP_REPO environment variable; PYTHONPATH must make `velo` importable.
Requests are processed sequentially — this is a deliberate v1 simplification.

stdout is reserved for the protocol; logs go to stderr.
"""

import json
import os
import re
import sys
from pathlib import Path

SERVER_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SERVER_DIR))

from velo_analysis import VeloAnalysis, _uri_to_path  # noqa: E402

SERVER_VERSION = "1.0.0"

CAPABILITIES = {
    "capabilities": {
        "textDocumentSync": 2,
        "documentSymbolProvider": True,
        "hoverProvider": True,
        "definitionProvider": True,
        "referencesProvider": True,
        "documentHighlightProvider": True,
        "foldingRangeProvider": True,
        "selectionRangeProvider": True,
        "workspaceSymbolProvider": True,
        "renameProvider": {"prepareProvider": True},
        "codeActionProvider": True,
        "completionProvider": {"resolveProvider": False, "triggerCharacters": ["."]},
    },
    "serverInfo": {"name": "velo-lsp", "version": SERVER_VERSION},
}


class Protocol:
    def __init__(self, in_stream, out_stream):
        self.in_stream = in_stream
        self.out_stream = out_stream

    def read_message(self):
        headers = {}
        line = self.in_stream.readline()
        if not line:
            return None
        while line not in (b"\r\n", b"\n"):
            try:
                key, value = line.decode("ascii").split(":", 1)
            except (ValueError, UnicodeDecodeError):
                return None
            headers[key.strip().lower()] = value.strip()
            line = self.in_stream.readline()
            if not line:
                return None
        length = headers.get("content-length")
        if length is None:
            return None
        body = self.in_stream.read(int(length))
        if len(body) < int(length):
            return None
        try:
            return json.loads(body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as exc:
            self.log(f"malformed JSON body: {exc}")
            return None

    def send(self, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        frame = (f"Content-Length: {len(body)}\r\n\r\n").encode("ascii") + body
        self.out_stream.write(frame)
        self.out_stream.flush()

    @staticmethod
    def log(message: str) -> None:
        sys.stderr.write(f"[velo-lsp] {message}\n")
        sys.stderr.flush()


class Dispatcher:
    """Single-threaded request/notification dispatch over one open workspace."""

    def __init__(self, protocol: Protocol, repo_root: str):
        self.protocol = protocol
        self.repo_root = repo_root
        self.analysis = VeloAnalysis(repo_root)
        self.shutdown_requested = False

    # -- outgoing ------------------------------------------------------------

    def respond(self, request_id, result=None, error=None):
        reply = {"jsonrpc": "2.0", "id": request_id}
        if error is not None:
            reply["error"] = error
        else:
            reply["result"] = result
        self.protocol.send(reply)

    def notify(self, method: str, params) -> None:
        self.protocol.send({"jsonrpc": "2.0", "method": method, "params": params})

    def publish(self, uri: str) -> None:
        payload = self.analysis.diagnostics(uri)
        self.notify("textDocument/publishDiagnostics", payload)

    # -- requests ------------------------------------------------------------

    def on_initialize(self, params):
        return CAPABILITIES

    def on_shutdown(self, params):
        self.shutdown_requested = True
        return None

    def did_open(self, params):
        td = params["textDocument"]
        self.analysis.open(td["uri"], _uri_to_path(td["uri"]), td["text"], td.get("version", 0))
        self.publish(td["uri"])

    def _pos_to_off(text: str, line: int, char: int) -> int:
        lines = text.splitlines(keepends=True)
        if line <= 0:
            return min(max(0, char), len(lines[0]) if lines else 0)
        if line >= len(lines):
            return len(text)
        return sum(len(l) for l in lines[:line]) + min(max(0, char), len(lines[line]))

    def did_change(self, params):
        td = params["textDocument"]
        changes = params.get("contentChanges") or []
        if not changes:
            return
        uri = td["uri"]
        doc = self.analysis.documents.get(uri)
        text = doc["text"] if doc else ""
        for ch in changes:
            rng = ch.get("range")
            if rng:
                s = self._pos_to_off(text, rng["start"]["line"], rng["start"]["character"])
                e = self._pos_to_off(text, rng["end"]["line"], rng["end"]["character"])
                text = text[:s] + ch.get("text", "") + text[e:]
            else:
                text = ch.get("text", "")
        self.analysis.change(uri, text, td.get("version", 0))
        self.publish(uri)

    @staticmethod
    def _ident_at(text: str, line0: int, char0: int):
        lines = text.splitlines()
        if line0 < 0 or line0 >= len(lines):
            return None
        ln = lines[line0]
        if char0 < 0 or char0 > len(ln):
            return None
        s = char0
        if s == len(ln) or not (ln[s].isalnum() or ln[s] == "_"):
            if s > 0 and (ln[s - 1].isalnum() or ln[s - 1] == "_"):
                s -= 1
            else:
                return None
        a, b = s, s
        while a > 0 and (ln[a - 1].isalnum() or ln[a - 1] == "_"):
            a -= 1
        while b < len(ln) and (ln[b].isalnum() or ln[b] == "_"):
            b += 1
        return ln[a:b], a, b

    @staticmethod
    def _scan_ident_spans(text: str, name: str):
        spans = []
        pat = re.compile(rf"\b{re.escape(name)}\b")
        for idx, line in enumerate(text.splitlines()):
            code_part = line.split("//", 1)[0]
            for m in pat.finditer(code_part):
                spans.append((idx, m.start(), m.end()))
        return spans

    def references(self, params):
        uri = params["textDocument"]["uri"]
        pos = params["position"]
        doc = self.analysis.documents.get(uri)
        if not doc:
            return []
        hit = self._ident_at(doc["text"], pos["line"], pos["character"])
        if not hit:
            return []
        name = hit[0]
        locs = []
        for u, d in self.analysis.documents.items():
            for ln, s, e in self._scan_ident_spans(d["text"], name):
                locs.append({"uri": u, "range": {"start": {"line": ln, "character": s}, "end": {"line": ln, "character": e}}})
        return locs

    def document_highlight(self, params):
        uri = params["textDocument"]["uri"]
        pos = params["position"]
        doc = self.analysis.documents.get(uri)
        if not doc:
            return []
        hit = self._ident_at(doc["text"], pos["line"], pos["character"])
        if not hit:
            return []
        return [{"range": {"start": {"line": ln, "character": s}, "end": {"line": ln, "character": e}}, "kind": 2}
                for ln, s, e in self._scan_ident_spans(doc["text"], hit[0])]

    def prepare_rename(self, params):
        uri = params["textDocument"]["uri"]
        pos = params["position"]
        doc = self.analysis.documents.get(uri)
        if not doc:
            return None
        hit = self._ident_at(doc["text"], pos["line"], pos["character"])
        if not hit:
            return None
        return {"start": {"line": pos["line"], "character": hit[1]}, "end": {"line": pos["line"], "character": hit[2]}}

    def rename(self, params):
        uri = params["textDocument"]["uri"]
        pos = params["position"]
        new_name = params.get("newName", "")
        doc = self.analysis.documents.get(uri)
        if not doc or not new_name:
            return None
        hit = self._ident_at(doc["text"], pos["line"], pos["character"])
        if not hit:
            return None
        changes = {}
        for u, d in self.analysis.documents.items():
            edits = [{"range": {"start": {"line": ln, "character": s}, "end": {"line": ln, "character": e}}, "newText": new_name}
                     for ln, s, e in self._scan_ident_spans(d["text"], hit[0])]
            if edits:
                changes[u] = edits
        return {"changes": changes}

    def workspace_symbol(self, params):
        query = (params.get("query") or "").lower()
        out = []
        for u, d in self.analysis.documents.items():
            for sym in self.analysis.document_symbols(u) or []:
                base = sym["name"].split("(", 1)[0].strip()
                if base.startswith("aka "):
                    base = base[4:].strip()
                if not query or query in base.lower():
                    out.append({"name": base, "kind": sym["kind"], "location": {"uri": u, "range": sym["selectionRange"]}})
        return out

    def folding_range(self, params):
        uri = params["textDocument"]["uri"]
        doc = self.analysis.documents.get(uri)
        if not doc:
            return []
        stack, out = [], []
        for idx, line in enumerate(doc["text"].splitlines()):
            code_part = line.split("//", 1)[0]
            for ch in code_part:
                if ch == "{":
                    stack.append(idx)
                elif ch == "}" and stack:
                    sl = stack.pop()
                    if idx > sl:
                        out.append({"startLine": sl, "endLine": idx})
        return out

    def selection_range(self, params):
        uri = params["textDocument"]["uri"]
        doc = self.analysis.documents.get(uri)
        if not doc:
            return []
        lines = doc["text"].splitlines()
        out = []
        for pos in params.get("positions") or []:
            ln = pos["line"]
            hit = self._ident_at(doc["text"], ln, pos["character"])
            ws, we = (hit[1], hit[2]) if hit else (pos["character"], pos["character"] + 1)
            out.append({
                "range": {"start": {"line": ln, "character": ws}, "end": {"line": ln, "character": we}},
                "parent": {
                    "range": {"start": {"line": ln, "character": 0}, "end": {"line": ln, "character": len(lines[ln]) if ln < len(lines) else 0}},
                    "parent": {"range": {"start": {"line": 0, "character": 0}, "end": {"line": max(0, len(lines) - 1), "character": 0}}},
                },
            })
        return out

    def code_action(self, params):
        uri = params["textDocument"]["uri"]
        diags = (params.get("context") or {}).get("diagnostics") or []
        actions = []
        for d in diags:
            msg = d.get("message") or ""
            m = re.search(r"did you mean '([^']+)'\?", msg)
            if m:
                actions.append({
                    "title": f"Replace with '{m.group(1)}'",
                    "kind": "quickfix",
                    "isPreferred": True,
                    "edit": {"changes": {uri: [{"range": d["range"], "newText": m.group(1)}]}},
                })
        return actions

    def did_close(self, params):
        uri = params["textDocument"]["uri"]
        self.analysis.close(uri)
        self.notify("textDocument/publishDiagnostics", {"uri": uri, "diagnostics": []})

    def document_symbol(self, params):
        uri = params["textDocument"]["uri"]
        return self.analysis.document_symbols(uri)

    def hover(self, params):
        uri = params["textDocument"]["uri"]
        pos = params["position"]
        return self.analysis.hover(uri, pos["line"], pos["character"])

    def definition(self, params):
        uri = params["textDocument"]["uri"]
        pos = params["position"]
        return self.analysis.definition(uri, pos["line"], pos["character"])

    def completion(self, params):
        uri = params["textDocument"]["uri"]
        pos = params["position"]
        return self.analysis.completions(uri, pos["line"], pos["character"])

    # -- loop ----------------------------------------------------------------

    HANDLERS = {
        "initialize": on_initialize,
        "shutdown": on_shutdown,
        "textDocument/didOpen": did_open,
        "textDocument/didChange": did_change,
        "textDocument/didClose": did_close,
        "textDocument/documentSymbol": document_symbol,
        "textDocument/hover": hover,
        "textDocument/definition": definition,
        "textDocument/references": references,
        "textDocument/documentHighlight": document_highlight,
        "textDocument/prepareRename": prepare_rename,
        "textDocument/rename": rename,
        "textDocument/foldingRange": folding_range,
        "textDocument/selectionRange": selection_range,
        "textDocument/codeAction": code_action,
        "workspace/symbol": workspace_symbol,
        "textDocument/completion": completion,
    }

    NOTIFICATIONS = {"textDocument/didOpen", "textDocument/didChange", "textDocument/didClose"}

    def dispatch(self, message) -> bool:
        """Handle one message; False means the exit notification arrived."""
        method = message.get("method")
        if not method:
            return True
        Protocol.log(f"recv {method}")
        if method == "exit":
            return False
        handler = self.HANDLERS.get(method)
        if handler is None and "id" in message:
            self.respond(message["id"], error={"code": -32601, "message": f"unhandled: {method}"})
            return True
        if handler is None:
            return True
        try:
            result = handler(self, message.get("params") or {})
        except FileNotFoundError as exc:
            Protocol.log(f"{method}: {exc}")
            if "id" in message:
                self.respond(message["id"], error={"code": -32603, "message": str(exc)})
            return True
        except Exception as exc:  # noqa: BLE001 — one bad request must not kill the loop
            Protocol.log(f"{method}: {type(exc).__name__}: {exc}")
            if "id" in message:
                self.respond(message["id"], error={"code": -32603, "message": str(exc)})
            return True
        if "id" in message:
            self.respond(message["id"], result)
        if method == "exit":
            return False
        return True


def main() -> int:
    repo_root = None
    if len(sys.argv) > 1:
        repo_root = sys.argv[1]
    else:
        repo_root = os.environ.get("VELO_LSP_REPO")
    if not repo_root:
        Protocol.log("no repo root passed (argv[1] or VELO_LSP_REPO); import will fail loudly")
    protocol = Protocol(sys.stdin.buffer, sys.stdout.buffer)
    dispatcher = Dispatcher(protocol, repo_root or "")
    Protocol.log(f"starting velo-lsp {SERVER_VERSION} (repo: {repo_root})")
    while True:
        message = protocol.read_message()
        if message is None:
            Protocol.log("stdin closed; exiting")
            return 0
        if not dispatcher.dispatch(message):
            return 0


if __name__ == "__main__":
    sys.exit(main())
