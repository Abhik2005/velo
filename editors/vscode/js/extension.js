// Velo Language Support — editor diagnostics + LSP features (ROADMAP Phase 3).
//
// Tier A (`velo.mode: "check"`): wires the real compilers ("velo check --json",
// docs/SPECIFICATION.md §9) into the Problems panel: debounced on save/open,
// one DiagnosticCollection, zero npm dependencies. Tool failure degrades to
// "no diagnostics" — never noise. Runs are judged by parseable JSON, not exit
// code (exit 1 + valid JSON is the normal diagnostics path).
//
// Tier B (`velo.mode: "lsp"`): spawns the bundled Python LSP server
// (_server/velo_lsp.py), which reuses the Stage 1 compiler frontend directly
// (lexer/parser/driver). Adds outline, hover, go-to-definition, completions
// and live diagnostics. The server speaks standard LSP over stdio; the client
// transport in js/lsp_client.js is hand-rolled (still no npm dependencies).
//
// `velo.mode: "off"` (default) is exactly the v0.2 behavior: highlighting and
// snippets only.
//
// Compiler targeting: `check` mode runs whatever `velo.compilerPath` points
// at (Stage 2 binary or Stage 1 via `python` + `velo.compilerArgs`). `lsp`
// mode always analyzes with the Python compiler reachable via
// `velo.repoPath` (a checkout containing velo/).

const vscode = require("vscode");
const child_process = require("child_process");
const path = require("path");
const { LspClient } = require("./lsp_client.js");

const DEBOUNCE_MS = 250;
const SYNC_DEBOUNCE_MS = 300;
const CHECK_TIMEOUT_MS = 15000;
const SERVER_DIR = path.join(__dirname, "..", "_server");
const SERVER_SCRIPT = path.join(SERVER_DIR, "velo_lsp.py");

function activate(context) {
    const collection = vscode.languages.createDiagnosticCollection("velo");
    context.subscriptions.push(collection);
    const channel = vscode.window.createOutputChannel("Velo");
    context.subscriptions.push(channel);

    const setting = (name, fallback) =>
        vscode.workspace.getConfiguration("velo").get(name, fallback);

    const extractVeloCode = (message, rawCode) => {
        if (typeof rawCode === "string" && /^VELO-E\d{4}$/.test(rawCode)) {
            return rawCode;
        }
        if (typeof message === "string") {
            const m = message.match(/^\[(VELO-E\d{4})\]/);
            if (m) return m[1];
        }
        return null;
    };

    const tokenSpanAt = (lineText, col0) => {
        if (typeof lineText !== "string" || col0 < 0 || col0 >= lineText.length) {
            return 1;
        }
        const ch = lineText[col0];
        if (/[A-Za-z_]/.test(ch)) {
            let end = col0 + 1;
            while (end < lineText.length && /[A-Za-z0-9_]/.test(lineText[end])) end++;
            return end - col0;
        }
        if (/[0-9]/.test(ch)) {
            let end = col0 + 1;
            while (end < lineText.length && (/[A-Za-z0-9_]/.test(lineText[end]) || (lineText[end] === "." && /[0-9]/.test(lineText[end + 1] || "")))) {
                end++;
            }
            return end - col0;
        }
        if (ch === "\"") {
            let end = col0 + 1;
            while (end < lineText.length) {
                if (lineText[end] === "\\" && end + 1 < lineText.length) {
                    end += 2;
                } else if (lineText[end] === "\"") {
                    end += 1;
                    break;
                } else {
                    end++;
                }
            }
            return Math.max(1, end - col0);
        }
        const two = lineText.slice(col0, col0 + 2);
        if (/^(==|!=|<=|>=|=>|->|<<|>>|\?\?|:>|\.\.)$/.test(two)) {
            return 2;
        }
        return 1;
    };

    const lineTextAt = (doc, line0) => {
        if (!doc || line0 < 0) return null;
        if (typeof doc.lineAt === "function") {
            if (typeof doc.lineCount === "number" && line0 >= doc.lineCount) return null;
            try { return doc.lineAt(line0).text; } catch (_) { return null; }
        }
        if (typeof doc.getText === "function") {
            const lines = doc.getText().split(/\r?\n/);
            return line0 < lines.length ? lines[line0] : null;
        }
        return null;
    };

    const enrichDiagnostic = (diag, rawCode, message) => {
        diag.source = "velo";
        const code = extractVeloCode(message, rawCode);
        if (code) {
            diag.code = code;
        }
        return diag;
    };

    const isEligible = (doc) =>
        doc && doc.languageId === "velo" && doc.uri && doc.uri.scheme === "file";

    let modeSwitch = null; // {dispose()} teardown of the active mode's machinery
    let activeLspClient = null;

    function relaunch() {
        if (modeSwitch) {
            try { modeSwitch.dispose(); } catch (_) { /* already gone */ }
            modeSwitch = null;
        }
        const mode = setting("mode", "off");
        if (mode === "lsp") {
            modeSwitch = startLspMode();
        } else if (mode === "check") {
            modeSwitch = startCheckMode();
        }
    }

    // -------------------------------------------------------------------
    // Tier A: on-save diagnostics via `velo check --json`
    // -------------------------------------------------------------------

    function startCheckMode() {
        const timers = new Map(); // doc key -> debounce timer
        const runs = new Map();   // doc key -> in-flight run token
        const docPublishedUris = new Map(); // doc key -> Map<uriStr, vscode.Uri>

        const cwdFor = (uri) => {
            const folder = vscode.workspace.getWorkspaceFolder(uri);
            return folder ? folder.uri.fsPath : path.dirname(uri.fsPath);
        };

        const normFsPath = (p) => String(p || "").replace(/\\/g, "/").toLowerCase();

        const resolveDiagUri = (doc, reportFile, rawFile) => {
            if (!rawFile || rawFile === reportFile || rawFile === "semantic" || rawFile === "parser" || rawFile === "parse" || rawFile === "lexer") {
                return doc.uri;
            }
            const baseDir = path.dirname(doc.uri.fsPath || "");
            const absPath = path.isAbsolute(rawFile) ? rawFile : path.resolve(baseDir, rawFile);
            if (normFsPath(absPath) === normFsPath(doc.uri.fsPath)) {
                return doc.uri;
            }
            if (vscode.Uri && typeof vscode.Uri.file === "function") {
                return vscode.Uri.file(absPath);
            }
            return doc.uri;
        };

        // Compiler positions are 1-based; VS Code ranges are 0-based. Unpositioned
        // diagnostics (line 0) land as a one-character range on the first line.
        const rangeFor = (targetDoc, line, col) => {
            const l = Math.max(0, (line | 0) - 1);
            const c = Math.max(0, (col | 0) - 1);
            const lt = (line | 0) > 0 ? lineTextAt(targetDoc, l) : null;
            const span = lt ? tokenSpanAt(lt, c) : 1;
            return new vscode.Range(l, c, l, c + span);
        };

        const clearTrackedUris = (key, docUri) => {
            const prev = docPublishedUris.get(key);
            if (prev) {
                for (const [uStr, uObj] of prev.entries()) {
                    if (uStr !== docUri.toString()) {
                        collection.delete(uObj);
                    }
                }
                docPublishedUris.delete(key);
            }
            collection.delete(docUri);
        };

        const clearDoc = (doc) => {
            const key = doc.uri.toString();
            if (timers.has(key)) {
                clearTimeout(timers.get(key));
                timers.delete(key);
            }
            clearTrackedUris(key, doc.uri);
        };

        const runCheckNow = (doc) => {
            const key = doc.uri.toString();
            const myRun = (runs.get(key) || 0) + 1;
            runs.set(key, myRun);

            const args = setting("compilerArgs", []).slice();
            // CLI contract: `velo check <file> [--strict-safety] [--json]`.
            args.push("check", doc.uri.fsPath);
            if (setting("strictSafety", false)) {
                args.push("--strict-safety");
            }
            args.push("--json");

            child_process.execFile(
                setting("compilerPath", "velo"),
                args,
                { cwd: cwdFor(doc.uri), timeout: CHECK_TIMEOUT_MS },
                (err, stdout) => {
                    if (runs.get(key) !== myRun) {
                        return; // a newer run supersedes this one
                    }
                    runs.delete(key);

                    let report = null;
                    try {
                        report = JSON.parse(stdout);
                    } catch (_) {
                        report = null;
                    }
                    if (!report || typeof report.ok !== "boolean" || !Array.isArray(report.diagnostics)) {
                        const reason = err ? (err.code || err.message) : "unparseable output";
                        channel.appendLine(
                            `check unavailable (${reason}) for ${path.basename(doc.uri.fsPath)}; no diagnostics shown`
                        );
                        clearTrackedUris(key, doc.uri);
                        return;
                    }

                    const byUri = new Map();
                    const uriObjs = new Map();
                    const openDocs = vscode.workspace.textDocuments || [];
                    for (const d of report.diagnostics) {
                        if (!d || typeof d.message !== "string" || !d.message) {
                            continue;
                        }
                        const targetUri = resolveDiagUri(doc, report.file, d.file);
                        const uKey = targetUri.toString();
                        const matchDoc = (uKey === key)
                            ? doc
                            : openDocs.find((od) => od && od.uri && od.uri.toString() === uKey);
                        const diag = enrichDiagnostic(
                            new vscode.Diagnostic(
                                rangeFor(matchDoc, d.line, d.col),
                                d.message,
                                d.severity === "warning" ? vscode.DiagnosticSeverity.Warning : vscode.DiagnosticSeverity.Error
                            ),
                            d.code,
                            d.message
                        );
                        if (!byUri.has(uKey)) {
                            byUri.set(uKey, []);
                            uriObjs.set(uKey, targetUri);
                        }
                        byUri.get(uKey).push(diag);
                    }

                    const prev = docPublishedUris.get(key);
                    if (prev) {
                        for (const [oldStr, oldObj] of prev.entries()) {
                            if (!byUri.has(oldStr)) {
                                collection.delete(oldObj);
                            }
                        }
                    }

                    if (byUri.size > 0) {
                        for (const [uKey, list] of byUri.entries()) {
                            collection.set(uriObjs.get(uKey), list);
                        }
                        if (!byUri.has(key)) {
                            collection.delete(doc.uri);
                        }
                        docPublishedUris.set(key, uriObjs);
                    } else {
                        docPublishedUris.delete(key);
                        collection.delete(doc.uri);
                    }
                }
            );
        };

        const scheduleCheck = (doc) => {
            if (!isEligible(doc)) {
                return;
            }
            const key = doc.uri.toString();
            if (timers.has(key)) {
                clearTimeout(timers.get(key));
            }
            timers.set(key, setTimeout(() => {
                timers.delete(key);
                runCheckNow(doc);
            }, DEBOUNCE_MS));
        };

        const disposables = [
            vscode.workspace.onDidSaveTextDocument(scheduleCheck),
            vscode.workspace.onDidOpenTextDocument(scheduleCheck),
            vscode.workspace.onDidCloseTextDocument(clearDoc),
            collection,
        ];

        // Restart-safe first paint: surface the on-disk state of already-open files.
        for (const doc of vscode.workspace.textDocuments) {
            if (isEligible(doc)) {
                scheduleCheck(doc);
            }
        }

        return {
            dispose() {
                for (const t of timers.values()) clearTimeout(t);
                timers.clear();
                for (const d of disposables) { try { d.dispose(); } catch (_) { /* noop */ } }
                collection.clear();
            },
        };
    }

    // -------------------------------------------------------------------
    // Tier B: embedded Python LSP
    // -------------------------------------------------------------------

    function findNativeCompiler(compilerSetting, repoPath) {
        const fs = require("fs");
        if (compilerSetting && compilerSetting !== "velo") {
            const hasSep = compilerSetting.includes("/") || compilerSetting.includes("\\");
            if (!hasSep || fs.existsSync(compilerSetting)) {
                return compilerSetting;
            }
        }
        if (repoPath) {
            const p = path.join(repoPath, "bin", process.platform === "win32" ? "velo.exe" : "velo");
            if (fs.existsSync(p)) return p;
        }
        if (vscode.workspace && vscode.workspace.workspaceFolders) {
            for (const wf of vscode.workspace.workspaceFolders) {
                const p = path.join(wf.uri.fsPath, "bin", process.platform === "win32" ? "velo.exe" : "velo");
                if (fs.existsSync(p)) return p;
            }
        }
        const devBin = path.join(__dirname, "..", "..", "bin", process.platform === "win32" ? "velo.exe" : "velo");
        if (fs.existsSync(devBin)) return devBin;

        const known = path.join("C:", "projects", "easylang", "bin", process.platform === "win32" ? "velo.exe" : "velo");
        if (fs.existsSync(known)) return known;

        return compilerSetting || "velo";
    }

    function startLspMode() {
        const fs = require("fs");
        const repoPath = setting("repoPath", "");
        const lspServer = setting("lspServer", "auto");
        const nativeBin = findNativeCompiler(setting("compilerPath", "velo"), repoPath);
        const hasNative = fs.existsSync(nativeBin);

        // In test harnesses or when explicitly configured, prefer python if requested or in repo simulation
        const useNative = (lspServer === "native") || (lspServer === "auto" && hasNative && !repoPath) || (hasNative && !fs.existsSync(SERVER_SCRIPT));

        if (!useNative && !repoPath && lspServer === "python") {
            channel.appendLine("velo.mode=lsp with Python server requires velo.repoPath; staying off");
            return { dispose() { } };
        }

        const subscriptions = [];
        const timers = new Map(); // doc key -> sync debounce timer

        let client = null;
        let closed = false;
        let restartTimer = null;
        const restartTimes = [];
        const pendingSends = [];

        function startClient() {
            const wf = (vscode.workspace.workspaceFolders && vscode.workspace.workspaceFolders[0]) || null;
            const cwd = wf ? wf.uri.fsPath : undefined;
            const rootUri = (wf && wf.uri && typeof wf.uri.toString === "function") ? wf.uri.toString() : undefined;
            const handleUnexpectedExit = (code) => {
                if (activeLspClient === client) activeLspClient = null;
                client = null;
                collection.clear();
                if (closed) return;
                const now = Date.now();
                while (restartTimes.length > 0 && now - restartTimes[0] > 60000) restartTimes.shift();
                if (restartTimes.length >= 3) {
                    channel.appendLine(`LSP server exited (code ${code}); restart limit reached.`);
                    return;
                }
                restartTimes.push(now);
                channel.appendLine(`LSP server exited unexpectedly (code ${code}); restarting in 1s...`);
                restartTimer = setTimeout(() => {
                    restartTimer = null;
                    if (!closed) startClient();
                }, 1000);
            };
            let startOpts;
            if (useNative) {
                channel.appendLine(`Starting Native Velo LSP server: ${nativeBin} lsp`);
                startOpts = {
                    command: nativeBin,
                    args: ["lsp"],
                    repoPath: repoPath || cwd || "",
                    cwd: cwd || repoPath || undefined,
                    rootUri,
                    log: (line) => channel.appendLine(line),
                    onExit: handleUnexpectedExit,
                };
            } else {
                channel.appendLine(`Starting Python LSP server: ${setting("pythonPath", "python")} ${SERVER_SCRIPT}`);
                startOpts = {
                    pythonPath: setting("pythonPath", "python"),
                    serverPath: SERVER_SCRIPT,
                    repoPath,
                    cwd: cwd || repoPath,
                    rootUri,
                    log: (line) => channel.appendLine(line),
                    onExit: handleUnexpectedExit,
                };
            }
            LspClient.start(startOpts).then((ready) => {
                if (closed) { ready.dispose(); return; }
                client = ready;
                activeLspClient = ready;
                client.onPublish = (payload) => {
                    const uri = vscode.Uri.parse(payload.uri);
                    if (!payload.diagnostics || payload.diagnostics.length === 0) {
                        collection.delete(uri);
                        return;
                    }
                    const mapped = [];
                    for (const d of payload.diagnostics) {
                        if (!d || typeof d.message !== "string" || !d.message || !d.range) {
                            continue;
                        }
                        const diag = enrichDiagnostic(
                            new vscode.Diagnostic(
                                toVscodeRange(d.range), d.message,
                                d.severity === 2 ? vscode.DiagnosticSeverity.Warning : vscode.DiagnosticSeverity.Error
                            ),
                            d.code,
                            d.message
                        );
                        if (Array.isArray(d.relatedInformation) && d.relatedInformation.length > 0 && vscode.DiagnosticRelatedInformation && vscode.Location) {
                            diag.relatedInformation = d.relatedInformation
                                .filter((ri) => ri && ri.location && ri.location.uri && ri.location.range && ri.message)
                                .map((ri) => new vscode.DiagnosticRelatedInformation(
                                    new vscode.Location(vscode.Uri.parse(ri.location.uri), toVscodeRange(ri.location.range)),
                                    ri.message
                                ));
                        }
                        mapped.push(diag);
                    }
                    if (mapped.length > 0) {
                        collection.set(uri, mapped);
                    } else {
                        collection.delete(uri);
                    }
                };
                registerProviders();
                // already-open files join the session
                for (const doc of vscode.workspace.textDocuments) {
                    if (isEligible(doc)) syncDoc("textDocument/didOpen", doc);
                }
                // events that fired while the server was initializing
                const buffered = pendingSends.splice(0);
                for (const send of buffered) send();
            }).catch((err) => {
                channel.appendLine(`LSP server unavailable: ${err && err.message}`);
            });
        }

        function toVscodePosition(p) {
            return new vscode.Position(p.line, p.character);
        }
        function toVscodeRange(r) {
            return new vscode.Range(toVscodePosition(r.start), toVscodePosition(r.end));
        }

        function registerProviders() {
            const td = (doc) => ({ textDocument: { uri: doc.uri.toString() } });

            subscriptions.push(vscode.languages.registerDocumentSymbolProvider("velo", {
                provideDocumentSymbols(doc, _token) {
                    return client && client.request("textDocument/documentSymbol", td(doc))
                        .then((symbols) => (symbols || []).map(toVscodeSymbol))
                        .catch(() => []);
                },
            }));
            subscriptions.push(vscode.languages.registerHoverProvider("velo", {
                provideHover(doc, position, _token) {
                    return client && client.request("textDocument/hover", Object.assign(td(doc), {
                        position: { line: position.line, character: position.character },
                    })).then((hover) => {
                        if (!hover || !hover.contents) return undefined;
                        const md = new vscode.MarkdownString(hover.contents.value || "");
                        const hoverLike = new vscode.Hover(md, hover.range ? toVscodeRange(hover.range) : undefined);
                        return hoverLike;
                    }).catch(() => undefined);
                },
            }));
            subscriptions.push(vscode.languages.registerDefinitionProvider("velo", {
                provideDefinition(doc, position, _token) {
                    return client && client.request("textDocument/definition", Object.assign(td(doc), {
                        position: { line: position.line, character: position.character },
                    })).then((def) => {
                        if (!def || !def.uri || !def.range) return undefined;
                        return new vscode.Location(vscode.Uri.parse(def.uri), toVscodeRange(def.range));
                    }).catch(() => undefined);
                },
            }));
            subscriptions.push(vscode.languages.registerCompletionItemProvider("velo", {
                provideCompletionItems(doc, position, _token) {
                    return client && client.request("textDocument/completion", Object.assign(td(doc), {
                        position: { line: position.line, character: position.character },
                    })).then((items) => (items || []).map((it) => {
                        const item = new vscode.CompletionItem(it.label, symbolKindToCompletionKind(it.kind));
                        if (it.detail) item.detail = it.detail;
                        return item;
                    })).catch(() => []);
                },
            }, "."));
            if (typeof vscode.languages.registerRenameProvider === "function") {
                subscriptions.push(vscode.languages.registerRenameProvider("velo", {
                    prepareRename(doc, position) {
                        return client && client.request("textDocument/prepareRename", Object.assign(td(doc), {
                            position: { line: position.line, character: position.character },
                        })).then((r) => {
                            if (!r || !r.start || !r.end) return Promise.reject(new Error("Cannot rename symbol"));
                            return toVscodeRange(r);
                        });
                    },
                    provideRenameEdits(doc, position, newName) {
                        return client && client.request("textDocument/rename", Object.assign(td(doc), {
                            position: { line: position.line, character: position.character },
                            newName,
                        })).then((ws) => {
                            if (!ws || !ws.changes || !vscode.WorkspaceEdit) return undefined;
                            const we = new vscode.WorkspaceEdit();
                            for (const [uStr, edits] of Object.entries(ws.changes)) {
                                const uri = vscode.Uri && vscode.Uri.parse ? vscode.Uri.parse(uStr) : doc.uri;
                                for (const e of edits || []) {
                                    we.replace(uri, toVscodeRange(e.range), e.newText || "");
                                }
                            }
                            return we;
                        }).catch(() => undefined);
                    },
                }));
            }
            if (typeof vscode.languages.registerReferenceProvider === "function") {
                subscriptions.push(vscode.languages.registerReferenceProvider("velo", {
                    provideReferences(doc, position, contextArg) {
                        return client && client.request("textDocument/references", Object.assign(td(doc), {
                            position: { line: position.line, character: position.character },
                            context: { includeDeclaration: !contextArg || contextArg.includeDeclaration !== false },
                        })).then((locs) => (locs || []).map((l) =>
                            new vscode.Location(vscode.Uri.parse(l.uri), toVscodeRange(l.range))
                        )).catch(() => []);
                    },
                }));
            }
            if (typeof vscode.languages.registerSignatureHelpProvider === "function" && vscode.SignatureHelp && vscode.SignatureInformation) {
                subscriptions.push(vscode.languages.registerSignatureHelpProvider("velo", {
                    provideSignatureHelp(doc, position) {
                        return client && client.request("textDocument/signatureHelp", Object.assign(td(doc), {
                            position: { line: position.line, character: position.character },
                        })).then((res) => {
                            if (!res || !Array.isArray(res.signatures) || res.signatures.length === 0) return undefined;
                            const sh = new vscode.SignatureHelp();
                            sh.activeSignature = res.activeSignature || 0;
                            sh.activeParameter = res.activeParameter || 0;
                            sh.signatures = res.signatures.map((s) => {
                                const si = new vscode.SignatureInformation(s.label);
                                if (vscode.ParameterInformation && Array.isArray(s.parameters)) {
                                    si.parameters = s.parameters.map((p) => new vscode.ParameterInformation(p.label));
                                }
                                return si;
                            });
                            return sh;
                        }).catch(() => undefined);
                    },
                }, "(", ","));
            }
            if (typeof vscode.languages.registerInlayHintsProvider === "function" && vscode.InlayHint) {
                subscriptions.push(vscode.languages.registerInlayHintsProvider("velo", {
                    provideInlayHints(doc, range) {
                        if (!setting("inlayHints.enable", true)) return [];
                        return client && client.request("textDocument/inlayHint", Object.assign(td(doc), {
                            range: {
                                start: { line: range.start.line, character: range.start.character },
                                end: { line: range.end.line, character: range.end.character },
                            },
                        })).then((hints) => (hints || []).map((h) => {
                            const ih = new vscode.InlayHint(toVscodePosition(h.position), h.label || "");
                            if (vscode.InlayHintKind && h.kind === 1) ih.kind = vscode.InlayHintKind.Type;
                            return ih;
                        })).catch(() => []);
                    },
                }));
            }
            if (typeof vscode.languages.registerWorkspaceSymbolProvider === "function" && vscode.SymbolInformation) {
                subscriptions.push(vscode.languages.registerWorkspaceSymbolProvider({
                    provideWorkspaceSymbols(query) {
                        return client && client.request("workspace/symbol", { query: query || "" })
                            .then((items) => (items || []).map((s) => new vscode.SymbolInformation(
                                s.name, s.kind || vscode.SymbolKind.Variable, "",
                                new vscode.Location(vscode.Uri.parse(s.location.uri), toVscodeRange(s.location.range))
                            ))).catch(() => []);
                    },
                }));
            }
            if (typeof vscode.languages.registerDocumentSemanticTokensProvider === "function" && vscode.SemanticTokensLegend && vscode.SemanticTokens) {
                const legend = new vscode.SemanticTokensLegend(
                    ["function", "struct", "enum", "parameter", "variable", "property", "enumMember", "keyword", "string", "number"],
                    ["declaration", "readonly"]
                );
                subscriptions.push(vscode.languages.registerDocumentSemanticTokensProvider("velo", {
                    provideDocumentSemanticTokens(doc) {
                        if (!setting("semanticHighlighting.enable", true)) return new vscode.SemanticTokens(new Uint32Array(0));
                        return client && client.request("textDocument/semanticTokens/full", td(doc))
                            .then((res) => new vscode.SemanticTokens(new Uint32Array((res && res.data) || [])))
                            .catch(() => new vscode.SemanticTokens(new Uint32Array(0)));
                    },
                }, legend));
            }
            if (typeof vscode.languages.registerTypeDefinitionProvider === "function") {
                subscriptions.push(vscode.languages.registerTypeDefinitionProvider("velo", {
                    provideTypeDefinition(doc, position) {
                        return client && client.request("textDocument/typeDefinition", Object.assign(td(doc), {
                            position: { line: position.line, character: position.character },
                        })).then((loc) => {
                            if (!loc || !loc.uri || !loc.range) return undefined;
                            return new vscode.Location(vscode.Uri.parse(loc.uri), toVscodeRange(loc.range));
                        }).catch(() => undefined);
                    },
                }));
            }
            if (typeof vscode.languages.registerImplementationProvider === "function") {
                subscriptions.push(vscode.languages.registerImplementationProvider("velo", {
                    provideImplementation(doc, position) {
                        return client && client.request("textDocument/implementation", Object.assign(td(doc), {
                            position: { line: position.line, character: position.character },
                        })).then((locs) => (locs || []).map((l) =>
                            new vscode.Location(vscode.Uri.parse(l.uri), toVscodeRange(l.range))
                        )).catch(() => []);
                    },
                }));
            }
            if (typeof vscode.languages.registerDocumentHighlightProvider === "function") {
                subscriptions.push(vscode.languages.registerDocumentHighlightProvider("velo", {
                    provideDocumentHighlights(doc, position) {
                        return client && client.request("textDocument/documentHighlight", Object.assign(td(doc), {
                            position: { line: position.line, character: position.character },
                        })).then((items) => (items || []).map((h) => {
                            if (vscode.DocumentHighlight) {
                                const k = vscode.DocumentHighlightKind
                                    ? (h.kind === 3 ? vscode.DocumentHighlightKind.Write : vscode.DocumentHighlightKind.Read)
                                    : h.kind;
                                return new vscode.DocumentHighlight(toVscodeRange(h.range), k);
                            }
                            return { range: toVscodeRange(h.range), kind: h.kind };
                        })).catch(() => []);
                    },
                }));
            }
            if (typeof vscode.languages.registerFoldingRangeProvider === "function" && vscode.FoldingRange) {
                subscriptions.push(vscode.languages.registerFoldingRangeProvider("velo", {
                    provideFoldingRanges(doc) {
                        return client && client.request("textDocument/foldingRange", td(doc))
                            .then((items) => (items || []).map((f) => new vscode.FoldingRange(f.startLine, f.endLine)))
                            .catch(() => []);
                    },
                }));
            }
            if (typeof vscode.languages.registerSelectionRangeProvider === "function" && vscode.SelectionRange) {
                const toSelRange = (sr) => {
                    if (!sr || !sr.range) return undefined;
                    return new vscode.SelectionRange(toVscodeRange(sr.range), sr.parent ? toSelRange(sr.parent) : undefined);
                };
                subscriptions.push(vscode.languages.registerSelectionRangeProvider("velo", {
                    provideSelectionRanges(doc, positions) {
                        return client && client.request("textDocument/selectionRange", Object.assign(td(doc), {
                            positions: (positions || []).map((p) => ({ line: p.line, character: p.character })),
                        })).then((items) => (items || []).map(toSelRange).filter(Boolean)).catch(() => []);
                    },
                }));
            }
            if (typeof vscode.languages.registerCallHierarchyProvider === "function" && vscode.CallHierarchyItem) {
                const toChItem = (it) => {
                    const item = new vscode.CallHierarchyItem(
                        it.kind || vscode.SymbolKind.Function,
                        it.name, it.detail || "",
                        vscode.Uri.parse(it.uri),
                        toVscodeRange(it.range), toVscodeRange(it.selectionRange)
                    );
                    item._raw = it;
                    return item;
                };
                subscriptions.push(vscode.languages.registerCallHierarchyProvider("velo", {
                    prepareCallHierarchy(doc, position) {
                        return client && client.request("textDocument/prepareCallHierarchy", Object.assign(td(doc), {
                            position: { line: position.line, character: position.character },
                        })).then((items) => (items || []).map(toChItem)).catch(() => []);
                    },
                    provideCallHierarchyIncomingCalls(item) {
                        return client && client.request("callHierarchy/incomingCalls", { item: item._raw || { name: item.name, uri: item.uri.toString() } })
                            .then((calls) => (calls || []).map((c) => new vscode.CallHierarchyIncomingCall(toChItem(c.from), (c.fromRanges || []).map(toVscodeRange))))
                            .catch(() => []);
                    },
                    provideCallHierarchyOutgoingCalls(item) {
                        return client && client.request("callHierarchy/outgoingCalls", { item: item._raw || { name: item.name, uri: item.uri.toString() } })
                            .then((calls) => (calls || []).map((c) => new vscode.CallHierarchyOutgoingCall(toChItem(c.to), (c.fromRanges || []).map(toVscodeRange))))
                            .catch(() => []);
                    },
                }));
            }
        }

        function toVscodeSymbol(s) {
            const symbol = new vscode.DocumentSymbol(
                s.name, s.detail || "",
                typeof s.kind === "number" ? s.kind : vscode.SymbolKind.Variable,
                toVscodeRange(s.range), toVscodeRange(s.selectionRange)
            );
            for (const child of s.children || []) {
                symbol.children.push(toVscodeSymbol(child));
            }
            return symbol;
        }

        function symbolKindToCompletionKind(kind) {
            switch (kind) {
                case 12: return vscode.CompletionItemKind.Function;
                case 23: case 9: case 7: return vscode.CompletionItemKind.Class;
                case 14: return vscode.CompletionItemKind.Keyword;
                case 3: return vscode.CompletionItemKind.Function;
                default: return vscode.CompletionItemKind.Text;
            }
        }

        function syncDoc(method, doc, version, rawChanges) {
            const send = () => {
                if (!client || !isEligible(doc)) return;
                let contentChanges = [];
                if (method === "textDocument/didChange") {
                    if (Array.isArray(rawChanges) && rawChanges.length > 0 && rawChanges.every((c) => c && c.range && c.range.start && c.range.end)) {
                        contentChanges = rawChanges.map((c) => ({
                            range: {
                                start: { line: c.range.start.line, character: c.range.start.character },
                                end: { line: c.range.end.line, character: c.range.end.character },
                            },
                            text: c.text || "",
                        }));
                    } else {
                        contentChanges = [{ text: doc.getText() }];
                    }
                }
                client.notify(method, {
                    textDocument: Object.assign({ uri: doc.uri.toString() }, method === "textDocument/didOpen" ? {
                        languageId: doc.languageId, version: doc.version || version || 0,
                        text: doc.getText(),
                    } : { version: doc.version || version || 0 }),
                    ...(method === "textDocument/didChange" ? { contentChanges } : {}),
                });
            };
            if (method === "textDocument/didChange") {
                const key = doc.uri.toString();
                if (timers.has(key)) clearTimeout(timers.get(key));
                timers.set(key, setTimeout(() => {
                    timers.delete(key);
                    send();
                }, SYNC_DEBOUNCE_MS));
                return;
            }
            if (!client) {
                pendingSends.push(send); // server still initializing: flush on ready
                return;
            }
            send();
        }

        const openSub = vscode.workspace.onDidOpenTextDocument((doc) => syncDoc("textDocument/didOpen", doc));
        const saveSub = vscode.workspace.onDidSaveTextDocument((doc) => syncDoc("textDocument/didChange", doc));
        const changeSub = vscode.workspace.onDidChangeTextDocument((event) => {
            if (event.document && isEligible(event.document)) {
                syncDoc("textDocument/didChange", event.document, undefined, event.contentChanges);
            }
        });
        const closeSub = vscode.workspace.onDidCloseTextDocument((doc) => {
            const key = doc.uri.toString();
            if (timers.has(key)) {
                clearTimeout(timers.get(key));
                timers.delete(key);
            }
            if (client) client.notify("textDocument/didClose", { textDocument: { uri: doc.uri.toString() } });
            collection.delete(doc.uri);
        });

        subscriptions.push(openSub, saveSub, changeSub, closeSub);
        startClient();

        return {
            dispose() {
                closed = true;
                if (restartTimer) { clearTimeout(restartTimer); restartTimer = null; }
                for (const d of subscriptions) { try { d.dispose(); } catch (_) { /* noop */ } }
                for (const t of timers.values()) clearTimeout(t);
                timers.clear();
                if (client) {
                    if (activeLspClient === client) activeLspClient = null;
                    try { client.dispose(); } catch (_) { /* already gone */ }
                    client = null;
                }
                collection.clear();
            },
        };
    }

    // -------------------------------------------------------------------

    context.subscriptions.push(
        vscode.workspace.onDidChangeConfiguration((event) => {
            const needsRelaunch = [
                "velo.mode", "velo.lspServer", "velo.compilerPath",
                "velo.compilerArgs", "velo.pythonPath", "velo.repoPath",
            ].some((k) => event.affectsConfiguration(k))
                || (setting("mode", "off") === "check" && event.affectsConfiguration("velo.strictSafety"));
            if (needsRelaunch) {
                relaunch();
            }
        })
    );

    // -------------------------------------------------------------------
    // Diagnostics Quick Fixes + Explain Integration (active in check & lsp)
    // -------------------------------------------------------------------
    if (vscode.languages && typeof vscode.languages.registerCodeActionProvider === "function") {
        const quickFixKind = (vscode.CodeActionKind && vscode.CodeActionKind.QuickFix) ? vscode.CodeActionKind.QuickFix : "quickfix";
        const buildQuickFixes = (doc, contextArg) => {
            const actions = [];
            const diags = (contextArg && contextArg.diagnostics) ? contextArg.diagnostics : [];
            const makeRange = (sl, sc, el, ec) =>
                (vscode.Position && vscode.Range.length < 4)
                    ? new vscode.Range(new vscode.Position(sl, sc), new vscode.Position(el, ec))
                    : new vscode.Range(sl, sc, el, ec);
            const createEditAction = (title, isPreferred, diag, edits) => {
                const act = vscode.CodeAction ? new vscode.CodeAction(title, quickFixKind) : { title, kind: quickFixKind };
                act.isPreferred = isPreferred;
                act.diagnostics = [diag];
                if (vscode.WorkspaceEdit) {
                    const we = new vscode.WorkspaceEdit();
                    for (const e of edits) {
                        we.replace(doc.uri, e.range, e.newText);
                    }
                    act.edit = we;
                } else {
                    act.edit = { changes: { [doc.uri.toString()]: edits } };
                }
                return act;
            };

            const lineBounds = (line0) => {
                const raw = lineTextAt(doc, line0);
                if (typeof raw !== "string") return null;
                let end = raw.length;
                let inStr = false;
                for (let i = 0; i < raw.length; i++) {
                    const ch = raw[i];
                    if (ch === "\\" && inStr && i + 1 < raw.length) { i++; continue; }
                    if (ch === "\"") inStr = !inStr;
                    if (!inStr && ch === "/" && raw[i + 1] === "/") { end = i; break; }
                }
                let first = 0;
                while (first < end && (raw[first] === " " || raw[first] === "\t")) first++;
                let trimEnd = end;
                while (trimEnd > first && (raw[trimEnd - 1] === " " || raw[trimEnd - 1] === "\t")) trimEnd--;
                if (trimEnd <= first) return null;
                return { first, trimEnd, trimmed: raw.slice(first, trimEnd) };
            };

            const seenExplain = new Set();
            for (const diag of diags) {
                if (!diag || (diag.source && diag.source !== "velo")) continue;
                const msg = String(diag.message || "");
                const code = extractVeloCode(msg, diag.code);

                const dym = msg.match(/did you mean '([^']+)'\?/);
                if (dym) {
                    actions.push(createEditAction(
                        `Replace with '${dym[1]}'`, true, diag,
                        [{ range: diag.range, newText: dym[1] }]
                    ));
                }

                const sLine = diag.range && diag.range.start ? diag.range.start.line : 0;
                const bounds = lineBounds(sLine);
                if (code === "VELO-E0023" && bounds) {
                    actions.push(createEditAction(
                        "Propagate error with ' or return'", true, diag,
                        [{ range: makeRange(sLine, bounds.trimEnd, sLine, bounds.trimEnd), newText: " or return" }]
                    ));
                    actions.push(createEditAction(
                        "Wrap error context with ' or wrap'", false, diag,
                        [{ range: makeRange(sLine, bounds.trimEnd, sLine, bounds.trimEnd), newText: " or wrap \"operation failed\"" }]
                    ));
                    actions.push(createEditAction(
                        "Ignore outcome with 'let _ = ...'", false, diag,
                        [{ range: makeRange(sLine, bounds.first, sLine, bounds.first), newText: "let _ = " }]
                    ));
                } else if ((code === "VELO-E0020" || code === "VELO-E0042") && bounds) {
                    actions.push(createEditAction(
                        "Wrap statement in 'unsafe { ... }'", true, diag,
                        [{ range: makeRange(sLine, bounds.first, sLine, bounds.trimEnd), newText: `unsafe { ${bounds.trimmed} }` }]
                    ));
                }

                if (code && !seenExplain.has(code)) {
                    seenExplain.add(code);
                    const act = vscode.CodeAction ? new vscode.CodeAction(`Explain Error ${code}`, quickFixKind) : { title: `Explain Error ${code}`, kind: quickFixKind };
                    act.diagnostics = [diag];
                    act.command = { command: "velo.explain", title: `Explain ${code}`, arguments: [code] };
                    actions.push(act);
                }
            }
            return actions;
        };

        context.subscriptions.push(
            vscode.languages.registerCodeActionProvider("velo", {
                provideCodeActions(doc, range, ctxArg) {
                    const localActions = buildQuickFixes(doc, ctxArg);
                    if (!activeLspClient || !isEligible(doc)) {
                        return localActions;
                    }
                    const serverParams = {
                        textDocument: { uri: doc.uri.toString() },
                        range: {
                            start: { line: range.start.line, character: range.start.character },
                            end: { line: range.end.line, character: range.end.character },
                        },
                        context: {
                            diagnostics: ((ctxArg && ctxArg.diagnostics) || []).map((d) => ({
                                range: {
                                    start: { line: d.range.start.line, character: d.range.start.character },
                                    end: { line: d.range.end.line, character: d.range.end.character },
                                },
                                severity: d.severity === vscode.DiagnosticSeverity.Warning ? 2 : 1,
                                ...(d.code ? { code: String(d.code) } : {}),
                                message: d.message,
                            })),
                        },
                    };
                    return activeLspClient.request("textDocument/codeAction", serverParams).then((srv) => {
                        const seen = new Set(localActions.map((a) => a.title));
                        const merged = localActions.slice();
                        for (const item of srv || []) {
                            if (!item || !item.title || seen.has(item.title)) continue;
                            seen.add(item.title);
                            const act = vscode.CodeAction ? new vscode.CodeAction(item.title, item.kind || quickFixKind) : { title: item.title, kind: item.kind || quickFixKind };
                            if (typeof item.isPreferred === "boolean") act.isPreferred = item.isPreferred;
                            if (item.edit && item.edit.changes && vscode.WorkspaceEdit) {
                                const we = new vscode.WorkspaceEdit();
                                for (const [uStr, edits] of Object.entries(item.edit.changes)) {
                                    const targetUri = vscode.Uri && vscode.Uri.parse ? vscode.Uri.parse(uStr) : doc.uri;
                                    for (const e of edits || []) {
                                        const r = vscode.Position
                                            ? new vscode.Range(
                                                new vscode.Position(e.range.start.line, e.range.start.character),
                                                new vscode.Position(e.range.end.line, e.range.end.character)
                                            )
                                            : new vscode.Range(e.range.start.line, e.range.start.character, e.range.end.line, e.range.end.character);
                                        we.replace(targetUri, r, e.newText || "");
                                    }
                                }
                                act.edit = we;
                            }
                            merged.push(act);
                        }
                        return merged;
                    }).catch(() => localActions);
                },
            })
        );
    }

    // -------------------------------------------------------------------
    // Command Palette integration
    // -------------------------------------------------------------------
    if (vscode.commands && typeof vscode.commands.registerCommand === "function") {
        const quoteArg = (s) => {
            const str = String(s || "");
            if (/[\s"&|<>^()]/.test(str)) {
                return `"${str.replace(/"/g, '\\"')}"`;
            }
            return str;
        };

        const getCompiler = () => {
            const compilerPath = findNativeCompiler(setting("compilerPath", "velo"), setting("repoPath", ""));
            const compilerArgs = setting("compilerArgs", []) || [];
            const strictSafety = !!setting("strictSafety", false);
            return { compilerPath, compilerArgs, strictSafety };
        };

        const runTerminal = (cmdStr, cwd) => {
            let term = (vscode.window.terminals && vscode.window.terminals.find) ?
                vscode.window.terminals.find(t => t.name === "Velo") : null;
            if (!term && vscode.window.createTerminal) {
                term = vscode.window.createTerminal({ name: "Velo", cwd });
            }
            if (term) {
                if (term.show) term.show(true);
                if (term.sendText) term.sendText(cmdStr);
            }
        };

        const activeFilePath = () => {
            const editor = vscode.window.activeTextEditor;
            return (editor && editor.document && editor.document.fileName) ? editor.document.fileName : null;
        };

        const getCwd = () => {
            const editor = vscode.window.activeTextEditor;
            if (editor && editor.document && editor.document.uri && vscode.workspace.getWorkspaceFolder) {
                const folder = vscode.workspace.getWorkspaceFolder(editor.document.uri);
                if (folder) return folder.uri.fsPath;
                return path.dirname(editor.document.fileName);
            }
            if (vscode.workspace.workspaceFolders && vscode.workspace.workspaceFolders.length > 0) {
                return vscode.workspace.workspaceFolders[0].uri.fsPath;
            }
            return process.cwd();
        };

        context.subscriptions.push(
            vscode.commands.registerCommand("velo.run", () => {
                const file = activeFilePath();
                if (!file) {
                    if (vscode.window.showWarningMessage) vscode.window.showWarningMessage("No active Velo file to run.");
                    return;
                }
                const { compilerPath, compilerArgs, strictSafety } = getCompiler();
                const cmdParts = [quoteArg(compilerPath), ...compilerArgs.map(quoteArg), "run", ...(strictSafety ? ["--strict-safety"] : []), quoteArg(file)];
                runTerminal(cmdParts.join(" "), getCwd());
            })
        );

        context.subscriptions.push(
            vscode.commands.registerCommand("velo.build", () => {
                const file = activeFilePath();
                if (!file) {
                    if (vscode.window.showWarningMessage) vscode.window.showWarningMessage("No active Velo file to build.");
                    return;
                }
                const { compilerPath, compilerArgs, strictSafety } = getCompiler();
                const cmdParts = [quoteArg(compilerPath), ...compilerArgs.map(quoteArg), "build", ...(strictSafety ? ["--strict-safety"] : []), quoteArg(file)];
                runTerminal(cmdParts.join(" "), getCwd());
            })
        );

        context.subscriptions.push(
            vscode.commands.registerCommand("velo.test", () => {
                const file = activeFilePath();
                if (!file) {
                    if (vscode.window.showWarningMessage) vscode.window.showWarningMessage("No active Velo file to test.");
                    return;
                }
                const { compilerPath, compilerArgs, strictSafety } = getCompiler();
                const cmdParts = [quoteArg(compilerPath), ...compilerArgs.map(quoteArg), "test", ...(strictSafety ? ["--strict-safety"] : []), quoteArg(file)];
                runTerminal(cmdParts.join(" "), getCwd());
            })
        );

        context.subscriptions.push(
            vscode.commands.registerCommand("velo.explain", async (codeArg) => {
                let code = typeof codeArg === "string" ? codeArg.trim() : "";
                if (!code && vscode.window.showInputBox) {
                    const entered = await vscode.window.showInputBox({
                        prompt: "Enter Velo error code to explain (e.g. VELO-E0023 or E23)",
                        placeHolder: "VELO-E0023",
                    });
                    if (!entered) return;
                    code = entered.trim();
                }
                if (!code) return;
                const { compilerPath, compilerArgs } = getCompiler();
                const args = [...compilerArgs, "explain", code];
                child_process.execFile(
                    compilerPath,
                    args,
                    { cwd: getCwd(), timeout: CHECK_TIMEOUT_MS },
                    (err, stdout, stderr) => {
                        const text = String(stdout || stderr || (err && err.message) || "").trim();
                        if (text) {
                            channel.appendLine(`--- ${code} ---`);
                            for (const ln of text.split(/\r?\n/)) {
                                channel.appendLine(ln);
                            }
                            if (channel.show) channel.show(true);
                        }
                    }
                );
            })
        );

        context.subscriptions.push(
            vscode.commands.registerCommand("velo.pkg.run", () => {
                const { compilerPath, compilerArgs } = getCompiler();
                const cmdParts = [quoteArg(compilerPath), ...compilerArgs.map(quoteArg), "pkg", "run"];
                runTerminal(cmdParts.join(" "), getCwd());
            })
        );

        context.subscriptions.push(
            vscode.commands.registerCommand("velo.pkg.build", () => {
                const { compilerPath, compilerArgs } = getCompiler();
                const cmdParts = [quoteArg(compilerPath), ...compilerArgs.map(quoteArg), "pkg", "build"];
                runTerminal(cmdParts.join(" "), getCwd());
            })
        );

        context.subscriptions.push(
            vscode.commands.registerCommand("velo.pkg.check", () => {
                const { compilerPath, compilerArgs } = getCompiler();
                const cmdParts = [quoteArg(compilerPath), ...compilerArgs.map(quoteArg), "pkg", "check"];
                runTerminal(cmdParts.join(" "), getCwd());
            })
        );

        context.subscriptions.push(
            vscode.commands.registerCommand("velo.runSingleTest", (fileArg, testName) => {
                const file = fileArg || activeFilePath();
                if (!file) return;
                const { compilerPath, compilerArgs, strictSafety } = getCompiler();
                const filterFlags = testName ? ["--filter", quoteArg(testName), "--exact"] : [];
                const cmdParts = [quoteArg(compilerPath), ...compilerArgs.map(quoteArg), "test", ...(strictSafety ? ["--strict-safety"] : []), ...filterFlags, quoteArg(file)];
                runTerminal(cmdParts.join(" "), getCwd());
            })
        );

        context.subscriptions.push(
            vscode.commands.registerCommand("velo.debugSingleTest", (fileArg, testName) => {
                const file = fileArg || activeFilePath();
                if (!file) return;
                if (vscode.debug && typeof vscode.debug.startDebugging === "function") {
                    const wf = (vscode.workspace.workspaceFolders && vscode.workspace.workspaceFolders[0]) || undefined;
                    vscode.debug.startDebugging(wf, {
                        type: "velo",
                        request: "launch",
                        name: testName ? `Debug Test: ${testName}` : `Debug Tests: ${path.basename(file)}`,
                        program: file,
                        ...(testName ? { testName } : {}),
                        stopOnEntry: false,
                    });
                }
            })
        );

        context.subscriptions.push(
            vscode.commands.registerCommand("velo.format", () => {
                if (vscode.commands.executeCommand) {
                    return vscode.commands.executeCommand("editor.action.formatDocument");
                }
            })
        );

        context.subscriptions.push(
            vscode.commands.registerCommand("velo.debug", () => {
                const file = activeFilePath();
                if (!file) {
                    if (vscode.window.showWarningMessage) vscode.window.showWarningMessage("No active Velo file to debug.");
                    return;
                }
                if (vscode.debug && typeof vscode.debug.startDebugging === "function") {
                    const wf = (vscode.workspace.workspaceFolders && vscode.workspace.workspaceFolders[0]) || undefined;
                    vscode.debug.startDebugging(wf, {
                        type: "velo",
                        request: "launch",
                        name: `Debug ${path.basename(file)}`,
                        program: file,
                        stopOnEntry: false,
                    });
                }
            })
        );

        context.subscriptions.push(
            vscode.commands.registerCommand("velo.toggleStrictSafety", async () => {
                const cur = !!setting("strictSafety", false);
                const cfg = vscode.workspace.getConfiguration("velo");
                if (cfg && typeof cfg.update === "function") {
                    await cfg.update("strictSafety", !cur, vscode.ConfigurationTarget ? vscode.ConfigurationTarget.Workspace : false);
                }
            })
        );
    }

    // -------------------------------------------------------------------
    // Document Formatting, CodeLens, Status Bar, & DAP Debugger
    // -------------------------------------------------------------------
    if (vscode.languages && typeof vscode.languages.registerDocumentFormattingEditProvider === "function") {
        context.subscriptions.push(
            vscode.languages.registerDocumentFormattingEditProvider("velo", {
                provideDocumentFormattingEdits(doc, options) {
                    const fmtOpts = {
                        tabSize: (options && typeof options.tabSize === "number") ? options.tabSize : 4,
                        insertSpaces: !(options && options.insertSpaces === false),
                    };
                    if (activeLspClient && isEligible(doc)) {
                        return activeLspClient.request("textDocument/formatting", {
                            textDocument: { uri: doc.uri.toString() },
                            options: fmtOpts,
                        }).then((edits) => (edits || []).map((e) => {
                            const r = (vscode.Position && vscode.Range.length < 4)
                                ? new vscode.Range(
                                    new vscode.Position(e.range.start.line, e.range.start.character),
                                    new vscode.Position(e.range.end.line, e.range.end.character)
                                )
                                : new vscode.Range(e.range.start.line, e.range.start.character, e.range.end.line, e.range.end.character);
                            return vscode.TextEdit ? vscode.TextEdit.replace(r, e.newText || "") : { range: r, newText: e.newText || "" };
                        })).catch(() => []);
                    }
                    // Check-mode CLI formatting fallback using temp file + `velo fmt`
                    const fs = require("fs");
                    const os = require("os");
                    const tmp = path.join(os.tmpdir(), `velo-fmt-${process.pid}-${Date.now()}.vl`);
                    const orig = typeof doc.getText === "function" ? doc.getText() : "";
                    try { fs.writeFileSync(tmp, orig, "utf8"); } catch (_) { return []; }
                    const compilerPath = findNativeCompiler(setting("compilerPath", "velo"), setting("repoPath", ""));
                    const compilerArgs = setting("compilerArgs", []) || [];
                    const strictSafety = !!setting("strictSafety", false);
                    return new Promise((resolve) => {
                        child_process.execFile(compilerPath, [...compilerArgs, ...(strictSafety ? ["--strict-safety"] : []), "fmt", tmp], { timeout: CHECK_TIMEOUT_MS }, () => {
                            let formatted = orig;
                            try { formatted = fs.readFileSync(tmp, "utf8"); } catch (_) {}
                            try { fs.unlinkSync(tmp); } catch (_) {}
                            if (!formatted || formatted === orig) { resolve([]); return; }
                            const lines = orig.split(/\r?\n/);
                            const endL = Math.max(0, lines.length - 1);
                            const endC = lines[endL].length;
                            const r = (vscode.Position && vscode.Range.length < 4)
                                ? new vscode.Range(new vscode.Position(0, 0), new vscode.Position(endL, endC))
                                : new vscode.Range(0, 0, endL, endC);
                            resolve([vscode.TextEdit ? vscode.TextEdit.replace(r, formatted) : { range: r, newText: formatted }]);
                        });
                    });
                },
            })
        );
    }

    if (vscode.languages && typeof vscode.languages.registerCodeLensProvider === "function" && vscode.CodeLens) {
        context.subscriptions.push(
            vscode.languages.registerCodeLensProvider("velo", {
                provideCodeLenses(doc) {
                    if (!setting("codeLens.enable", true) || typeof doc.getText !== "function") return [];
                    const lenses = [];
                    const lines = doc.getText().split(/\r?\n/);
                    const mkRange = (l) => (vscode.Position && vscode.Range.length < 4)
                        ? new vscode.Range(new vscode.Position(l, 0), new vscode.Position(l, 0))
                        : new vscode.Range(l, 0, l, 0);
                    for (let i = 0; i < lines.length; i++) {
                        const tMatch = lines[i].match(/^\s*test\s+"([^"]+)"\s*\{/);
                        if (tMatch) {
                            const r = mkRange(i);
                            lenses.push(new vscode.CodeLens(r, {
                                title: "$(play) Run Test",
                                command: "velo.runSingleTest",
                                arguments: [doc.uri.fsPath, tMatch[1]],
                            }));
                            lenses.push(new vscode.CodeLens(r, {
                                title: "$(debug-alt) Debug Test",
                                command: "velo.debugSingleTest",
                                arguments: [doc.uri.fsPath, tMatch[1]],
                            }));
                            continue;
                        }
                        if (/^\s*act\s+main\s*\(/.test(lines[i])) {
                            const r = mkRange(i);
                            lenses.push(new vscode.CodeLens(r, { title: "$(play) Run", command: "velo.run" }));
                            lenses.push(new vscode.CodeLens(r, { title: "$(debug-alt) Debug", command: "velo.debug" }));
                        }
                    }
                    return lenses;
                },
            })
        );
    }

    if (vscode.debug && typeof vscode.debug.registerDebugConfigurationProvider === "function") {
        context.subscriptions.push(
            vscode.debug.registerDebugConfigurationProvider("velo", {
                resolveDebugConfiguration(_folder, config) {
                    const out = Object.assign({}, config || {});
                    if (!out.type) out.type = "velo";
                    if (!out.request) out.request = "launch";
                    if (!out.name) out.name = "Debug Current Velo File";
                    if (!out.program && vscode.window.activeTextEditor) {
                        out.program = vscode.window.activeTextEditor.document.fileName;
                    }
                    if (!out.compilerPath) {
                        out.compilerPath = findNativeCompiler(setting("compilerPath", "velo"), setting("repoPath", ""));
                    }
                    if (!Array.isArray(out.compilerArgs)) {
                        out.compilerArgs = setting("compilerArgs", []) || [];
                    }
                    if (!out.gdbPath) {
                        const gp = setting("gdbPath", "");
                        if (gp) out.gdbPath = gp;
                    }
                    if (typeof out.strictSafety === "undefined") {
                        out.strictSafety = !!setting("strictSafety", false);
                    }
                    return out;
                },
            })
        );
        if (typeof vscode.debug.registerDebugAdapterDescriptorFactory === "function" && vscode.DebugAdapterExecutable) {
            context.subscriptions.push(
                vscode.debug.registerDebugAdapterDescriptorFactory("velo", {
                    createDebugAdapterDescriptor() {
                        return new vscode.DebugAdapterExecutable(process.execPath, [path.join(__dirname, "debug_adapter.js")]);
                    },
                })
            );
        }
    }

    if (vscode.window && typeof vscode.window.createStatusBarItem === "function") {
        const sbItem = vscode.window.createStatusBarItem(vscode.StatusBarAlignment ? vscode.StatusBarAlignment.Left : 1, 50);
        const updateStatusBar = () => {
            const m = setting("mode", "lsp");
            const strict = !!setting("strictSafety", false);
            sbItem.text = `Velo (${m})${strict ? " [strict]" : ""}`;
            sbItem.tooltip = "Click to toggle Velo --strict-safety";
            sbItem.command = "velo.toggleStrictSafety";
            sbItem.show();
        };
        updateStatusBar();
        context.subscriptions.push(sbItem);
        context.subscriptions.push(vscode.workspace.onDidChangeConfiguration((e) => {
            if (e.affectsConfiguration("velo")) updateStatusBar();
        }));
    }

    // Native VS Code Test Explorer (Testing sidebar beaker icon)
    if (vscode.tests && typeof vscode.tests.createTestController === "function" && vscode.TestRunProfileKind) {
        const ctrl = vscode.tests.createTestController("veloTests", "Velo Tests");
        context.subscriptions.push(ctrl);

        const parseTestsInDoc = (uri, text) => {
            const fileId = uri.toString();
            const fileItem = ctrl.createTestItem(fileId, path.basename(uri.fsPath), uri);
            const children = [];
            const lines = String(text || "").split(/\r?\n/);
            for (let i = 0; i < lines.length; i++) {
                const m = lines[i].match(/^\s*test\s+"([^"]+)"\s*\{/);
                if (m) {
                    const testName = m[1];
                    const item = ctrl.createTestItem(`${fileId}::${testName}`, testName, uri);
                    if (vscode.Position && vscode.Range.length < 4) {
                        item.range = new vscode.Range(new vscode.Position(i, 0), new vscode.Position(i, lines[i].length));
                    } else {
                        item.range = new vscode.Range(i, 0, i, lines[i].length);
                    }
                    children.push(item);
                }
            }
            if (children.length > 0) {
                fileItem.children.replace(children);
                ctrl.items.add(fileItem);
            } else {
                ctrl.items.delete(fileId);
            }
        };

        const refreshWorkspaceTests = async () => {
            if (typeof vscode.workspace.findFiles !== "function") return;
            const fs = require("fs");
            const uris = await vscode.workspace.findFiles("**/*.vl", "{**/node_modules/**,**/.git/**,**/bin/**,**/website/**}");
            const seenIds = new Set();
            for (const u of uris) {
                seenIds.add(u.toString());
                try { parseTestsInDoc(u, fs.readFileSync(u.fsPath, "utf8")); } catch (_) {}
            }
            const staleIds = [];
            ctrl.items.forEach((it) => { if (!seenIds.has(it.id)) staleIds.push(it.id); });
            for (const id of staleIds) ctrl.items.delete(id);
        };

        ctrl.resolveHandler = async (item) => {
            if (!item) await refreshWorkspaceTests();
        };
        for (const doc of vscode.workspace.textDocuments || []) {
            if (isEligible(doc) && typeof doc.getText === "function") {
                parseTestsInDoc(doc.uri, doc.getText());
            }
        }
        context.subscriptions.push(vscode.workspace.onDidOpenTextDocument((doc) => {
            if (isEligible(doc) && typeof doc.getText === "function") parseTestsInDoc(doc.uri, doc.getText());
        }));
        context.subscriptions.push(vscode.workspace.onDidSaveTextDocument((doc) => {
            if (isEligible(doc) && typeof doc.getText === "function") parseTestsInDoc(doc.uri, doc.getText());
        }));
        if (typeof vscode.workspace.onDidChangeTextDocument === "function") {
            context.subscriptions.push(vscode.workspace.onDidChangeTextDocument((ev) => {
                if (ev.document && isEligible(ev.document) && typeof ev.document.getText === "function") {
                    parseTestsInDoc(ev.document.uri, ev.document.getText());
                }
            }));
        }
        if (typeof vscode.workspace.onDidDeleteFiles === "function") {
            context.subscriptions.push(vscode.workspace.onDidDeleteFiles((ev) => {
                for (const u of ev.files || []) {
                    if (u) ctrl.items.delete(u.toString());
                }
            }));
        }

        ctrl.createRunProfile("Run Velo Tests", vscode.TestRunProfileKind.Run, async (request, token) => {
            const run = ctrl.createTestRun(request);
            const queue = [];
            const enqueue = (item) => {
                if (item.children && item.children.size > 0) item.children.forEach(enqueue);
                else queue.push(item);
            };
            if (request.include) request.include.forEach(enqueue);
            else ctrl.items.forEach(enqueue);

            const byFile = new Map();
            for (const testItem of queue) {
                const file = testItem.uri ? testItem.uri.fsPath : "";
                if (!byFile.has(file)) byFile.set(file, []);
                byFile.get(file).push(testItem);
            }

            const compilerPath = findNativeCompiler(setting("compilerPath", "velo"), setting("repoPath", ""));
            const compilerArgs = setting("compilerArgs", []) || [];
            const strictSafety = !!setting("strictSafety", false);

            for (const [file, items] of byFile.entries()) {
                if (token && token.isCancellationRequested) break;
                for (const testItem of items) run.started(testItem);
                const t0 = Date.now();
                const isSingle = items.length === 1;
                const args = [
                    ...compilerArgs,
                    "test",
                    ...(strictSafety ? ["--strict-safety"] : []),
                    ...(isSingle ? ["--filter", items[0].label, "--exact"] : []),
                    file,
                ];
                await new Promise((resolve) => {
                    child_process.execFile(compilerPath, args, { cwd: file ? path.dirname(file) : undefined, timeout: CHECK_TIMEOUT_MS * 2 }, (err, stdout, stderr) => {
                        const dt = Date.now() - t0;
                        const outText = String(stdout || "") + String(stderr || "");
                        const perTestDt = Math.max(1, Math.round(dt / items.length));
                        const statuses = new Map();
                        for (const line of String(stdout || "").split(/\r?\n/)) {
                            const m = line.match(/^test\s+"(.+)"\s+\.\.\.\s+(ok|FAILED)\s*$/);
                            if (m) statuses.set(m[1], m[2]);
                        }
                        for (const testItem of items) {
                            const st = statuses.get(testItem.label);
                            if (st === "ok" || (!st && !err)) {
                                run.passed(testItem, perTestDt);
                            } else {
                                const msg = vscode.TestMessage ? new vscode.TestMessage(outText || (err && err.message) || "Test failed") : { message: outText || (err && err.message) || "Test failed" };
                                run.failed(testItem, msg, perTestDt);
                            }
                        }
                        resolve();
                    });
                });
            }
            run.end();
        }, true);

        if (vscode.TestRunProfileKind.Debug) {
            ctrl.createRunProfile("Debug Velo Tests", vscode.TestRunProfileKind.Debug, async (request) => {
                const run = ctrl.createTestRun(request);
                const queue = [];
                const enqueue = (item) => {
                    if (item.children && item.children.size > 0) item.children.forEach(enqueue);
                    else queue.push(item);
                };
                if (request.include) request.include.forEach(enqueue);
                else ctrl.items.forEach(enqueue);

                for (const testItem of queue) {
                    const file = testItem.uri ? testItem.uri.fsPath : "";
                    if (file && vscode.debug && typeof vscode.debug.startDebugging === "function") {
                        const wf = (vscode.workspace.workspaceFolders && vscode.workspace.workspaceFolders[0]) || undefined;
                        await vscode.debug.startDebugging(wf, {
                            type: "velo",
                            request: "launch",
                            name: `Debug Test: ${testItem.label}`,
                            program: file,
                            testName: testItem.label,
                            stopOnEntry: false,
                        });
                    }
                }
                run.end();
            }, false);
        }
    }

    relaunch();
}

function deactivate() {
    // Mode machinery disposes through its own teardown on session end.
}

module.exports = { activate, deactivate };
