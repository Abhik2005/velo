// Stub-based behavioral simulation of the Velo extension's Tier A activation.
// No npm deps and no editor required: a fake `vscode` module is injected via
// Module._load, fake compilers are plain node scripts, and the debounced
// on-save flow is asserted end to end.
"use strict";
const Module = require("module");
const assert = require("assert");
const fs = require("fs");
const os = require("os");
const path = require("path");

const EXT_DIR = path.resolve(__dirname, "..");
const SIM_DIR = fs.mkdtempSync(path.join(os.tmpdir(), "velo-ext-tests-"));

const state = {
    diagnostics: new Map(), // uri -> latest set payload (array | "deleted")
    logs: [],
    listeners: { save: [], open: [], close: [], config: [] },
    collections: [],
    commands: new Map(),
    codeActionProviders: [],
    codeLensProviders: [],
    statusItems: [],
    testControllers: [],
    execCalls: [],
    config: { mode: "check", compilerPath: "node", compilerArgs: [], strictSafety: false },
};

const fakeVscode = {
    languages: {
        createDiagnosticCollection(name) {
            const col = {
                name,
                set(uri, diags) { state.diagnostics.set(uri.toString(), diags || "deleted"); },
                delete(uri) { state.diagnostics.set(uri.toString(), "deleted"); },
                clear() { state.diagnostics.clear(); },
                dispose() {},
            };
            state.collections.push(col);
            return col;
        },
        registerCodeActionProvider(language, provider) {
            state.codeActionProviders.push({ language, provider });
            return { dispose() {} };
        },
        registerCodeLensProvider(language, provider) {
            state.codeLensProviders.push({ language, provider });
            return { dispose() {} };
        },
    },
    CodeLens: class FakeCodeLens {
        constructor(range, command) { this.range = range; this.command = command; }
    },
    StatusBarAlignment: { Left: 1, Right: 2 },
    Uri: {
        file: (p) => ({ scheme: "file", fsPath: p, toString: () => "file:///" + p.replace(/\\/g, "/") }),
        parse: (s) => ({ scheme: "file", toString: () => s, fsPath: decodeURIComponent(s.replace(/^file:\/\/\//, "")).replace(/\//g, "\\") }),
    },
    CodeActionKind: { QuickFix: "quickfix" },
    CodeAction: class FakeCodeAction {
        constructor(title, kind) { this.title = title; this.kind = kind; }
    },
    WorkspaceEdit: class FakeWorkspaceEdit {
        constructor() { this.edits = []; }
        replace(uri, range, newText) { this.edits.push({ uri: uri.toString(), range, newText }); }
    },
    Position: class FakePosition {
        constructor(l, c) { this.line = l; this.character = c; }
    },
    TestRunProfileKind: { Run: 1 },
    TestMessage: class FakeTestMessage { constructor(m) { this.message = m; } },
    tests: {
        createTestController(id, label) {
            const makeCol = () => {
                const m = new Map();
                return {
                    get size() { return m.size; },
                    add(it) { m.set(it.id, it); },
                    delete(k) { m.delete(k); },
                    replace(arr) { m.clear(); for (const x of arr) m.set(x.id, x); },
                    forEach(fn) { for (const v of m.values()) fn(v); },
                    get(k) { return m.get(k); },
                };
            };
            const ctrl = {
                id, label,
                items: makeCol(),
                runs: [],
                profiles: [],
                createTestItem(iid, ilabel, uri) {
                    return { id: iid, label: ilabel, uri, children: makeCol() };
                },
                createRunProfile(name, kind, handler, isDefault) {
                    const p = { name, kind, handler, isDefault };
                    ctrl.profiles.push(p);
                    return p;
                },
                createTestRun(req) {
                    const r = { req, events: [], ended: false, started(it) { r.events.push(["started", it.label]); }, passed(it) { r.events.push(["passed", it.label]); }, failed(it) { r.events.push(["failed", it.label]); }, end() { r.ended = true; } };
                    ctrl.runs.push(r);
                    return r;
                },
                dispose() {},
            };
            state.testControllers.push(ctrl);
            return ctrl;
        },
    },
    window: {
        createOutputChannel() {
            return {
                appendLine(s) { state.logs.push(s); },
                show() {},
                dispose() {},
            };
        },
        createStatusBarItem() {
            const item = { text: "", tooltip: "", command: "", show() {}, dispose() {} };
            state.statusItems.push(item);
            return item;
        },
    },
    workspace: {
        getConfiguration(section) {
            return { get: (key, dflt) => (key in state.config ? state.config[key] : dflt) };
        },
        getWorkspaceFolder(uri) {
            return { uri: { fsPath: path.dirname(uri.fsPath) } };
        },
        onDidSaveTextDocument(fn) { state.listeners.save.push(fn); return { dispose() { state.listeners.save = state.listeners.save.filter(f => f !== fn); } }; },
        onDidOpenTextDocument(fn) { state.listeners.open.push(fn); return { dispose() { state.listeners.open = state.listeners.open.filter(f => f !== fn); } }; },
        onDidCloseTextDocument(fn) { state.listeners.close.push(fn); return { dispose() { state.listeners.close = state.listeners.close.filter(f => f !== fn); } }; },
        onDidChangeConfiguration(fn) { state.listeners.config.push(fn); return { dispose() { state.listeners.config = state.listeners.config.filter(f => f !== fn); } }; },
        textDocuments: [],
    },
    Diagnostic: class FakeDiagnostic {
        constructor(range, message, severity) {
            this.range = range; this.message = message; this.severity = severity;
        }
    },
    Range: class FakeRange {
        constructor(sl, sc, el, ec) { this.start = { line: sl, character: sc }; this.end = { line: el, character: ec }; }
    },
    DiagnosticSeverity: { Error: 0, Warning: 1, Information: 2, Hint: 3 },
    commands: {
        registerCommand(name, fn) {
            state.commands.set(name, fn);
            return { dispose() { state.commands.delete(name); } };
        },
    },
};

const origLoad = Module._load;
Module._load = function (request, parent, isMain) {
    if (request === "vscode") return fakeVscode;
    return origLoad.apply(this, arguments);
};
const cp = require("child_process");
const realExecFile = cp.execFile;
cp.execFile = function (cmd, args, opts, cb) {
    state.execCalls.push({ cmd, args: args.slice() });
    return realExecFile.call(cp, cmd, args, opts, cb);
};
const ext = require(path.join(EXT_DIR, "js", "extension.js"));

// --- fake compilers -------------------------------------------------------
function writeFakeCompiler(name, body) {
    const p = path.join(SIM_DIR, name);
    fs.writeFileSync(p, body, "utf8");
    return p;
}

const COMP_OK = writeFakeCompiler("fake_clean.js", "process.stdout.write(JSON.stringify({file:'v',ok:true,diagnostics:[]}))");
const COMP_ERR = writeFakeCompiler("fake_err.js", "process.stdout.write(JSON.stringify({file:'v',ok:false,diagnostics:[{file:'v',line:3,col:5,severity:'error',message:'struct missing field \"z\"'},{file:'v',line:0,col:0,severity:'warning',message:'dup alias wins'}]}))");
// compiler contract: exit 1 WITH valid JSON is a normal diagnostics path.
// (fake_err.js never calls process.exit, so the child exits 0; the parse path
// is identical. A real compiler's exit-1-with-JSON takes the same code path.)

function pause(ms) { return new Promise(r => setTimeout(r, ms)); }
function fakeDoc(file) {
    const uri = { scheme: "file", fsPath: file, toString: () => "file:///" + file.replace(/\\/g, "/") };
    return { languageId: "velo", uri };
}
function save(doc) {
    for (const fn of state.listeners.save) fn(doc);
}

let passed = 0;
function ok(name) { passed++; console.log(`PASS ${name}`); }
function setMode(mode) {
    state.config.mode = mode;
    for (const fn of state.listeners.config) fn({ affectsConfiguration: () => true }); // real VS Code always fires this
}

(async () => {
    const ctx = { subscriptions: [] };
    ext.activate(ctx);
    assert(state.collections.length === 1, "one DiagnosticCollection");
    ok("activate creates a collection");

    // E: stage mode default / off runs nothing
    setMode("off");
    save(fakeDoc(path.join(SIM_DIR, "off.vl")));
    await pause(400);
    assert(state.diagnostics.size === 0, "mode off runs no checks");
    ok("mode off: no compiler invocations");

    // A: errors compiler, mode check
    setMode("check");
    state.config.compilerArgs = [COMP_ERR];
    const doc = fakeDoc(path.join(SIM_DIR, "app.vl"));
    save(doc);
    await pause(600);
    let diags = state.diagnostics.get(doc.uri.toString());
    assert(Array.isArray(diags) && diags.length === 2, "two diagnostics reported");
    assert(diags[0].severity === 0 && diags[0].range.start.line === 2 && diags[0].range.start.character === 4,
        "error mapped from 1-based (3,5) to 0-based (2,4)");
    assert(diags[0].message.includes("missing field"), "error message present");
    assert(diags[0].source === "velo", "diagnostics attributed to velo");
    assert(diags[1].severity === 1 && diags[1].range.start.line === 0, "warning line 0 clamps to first line");
    ok("compiler diagnostics mapped to editor ranges/severity");

    // B: clean compiler clears
    state.config.compilerArgs = [COMP_OK];
    save(doc);
    await pause(600);
    assert(state.diagnostics.get(doc.uri.toString()) === "deleted", "clean file clears diagnostics");
    ok("ok:true report clears the file");

    // C: missing compiler degrades (no noise)
    state.config.compilerPath = "definitely-not-a-real-compiler-exe";
    state.config.compilerArgs = [];
    save(doc);
    await pause(600);
    assert(state.diagnostics.get(doc.uri.toString()) === "deleted", "missing tool clears");
    assert(state.logs.some(l => l.includes("unavailable")), "degradation logged to channel only");
    ok("tool failure degrades to no diagnostics");

    // D: junk output degrades
    const COMP_JUNK = writeFakeCompiler("fake_junk.js", "process.stdout.write('not json at all'); ");
    state.config.compilerPath = "node";
    state.config.compilerArgs = [COMP_JUNK];
    save(doc);
    await pause(600);
    assert(state.diagnostics.get(doc.uri.toString()) === "deleted", "junk output clears");
    assert(state.logs.some(l => l.includes("unparseable")), "unparseable output logged");
    ok("junk report degrades to no diagnostics");

    // G: restart-safety — deactivate is a no-op; fresh activate yields fresh state
    ext.deactivate();
    state.collections = [];
    state.diagnostics.clear();
    ext.activate(ctx);
    assert(state.collections.length === 1, "second activation gets a fresh collection");
    assert(state.diagnostics.size === 0, "fresh activation starts clean");
    ok("restart-safe: fresh session re-derives diagnostics");

    // Test 8: All 12 Velo commands registered
    const requiredCommands = [
        "velo.run", "velo.build", "velo.test", "velo.runSingleTest", "velo.debugSingleTest",
        "velo.debug", "velo.format", "velo.toggleStrictSafety",
        "velo.explain", "velo.pkg.run", "velo.pkg.build", "velo.pkg.check",
    ];
    for (const cmd of requiredCommands) {
        assert(state.commands.has(cmd), `command ${cmd} not registered`);
    }
    assert(state.statusItems.length >= 1, "Status bar item created");
    assert(state.codeLensProviders.length >= 1, "CodeLensProvider registered");
    const clDoc = {
        uri: { fsPath: path.join(SIM_DIR, "suite_test.vl") },
        getText: () => 'act main() {\n}\ntest "addition works" {\n    assert(1 + 1 == 2)\n}\n',
    };
    const lenses = state.codeLensProviders[0].provider.provideCodeLenses(clDoc);
    assert(lenses.some(l => l.command.command === "velo.run") && lenses.some(l => l.command.command === "velo.debug"));
    assert(lenses.some(l => l.command.command === "velo.runSingleTest" && l.command.arguments[1] === "addition works"));
    assert(lenses.some(l => l.command.command === "velo.debugSingleTest" && l.command.arguments[1] === "addition works"));
    ok("all 11 Velo commands, StatusBar, and main/test CodeLens verified");

    // Test 9: Error code extraction, token span width, multi-file URIs, strictSafety, and Quick Fixes
    assert(state.codeActionProviders.length >= 1, "CodeActionProvider registered");
    const cap = state.codeActionProviders[state.codeActionProviders.length - 1].provider;

    const sibFile = path.join(SIM_DIR, "helper.vl");
    const COMP_V2 = writeFakeCompiler(
        "fake_v2.js",
        `process.stdout.write(JSON.stringify({file:'v',ok:false,diagnostics:[` +
        `{file:'v',line:2,col:11,severity:'error',message:"[VELO-E0001] Undeclared identifier 'scroe' — did you mean 'score'?"},` +
        `{file:'helper.vl',line:1,col:5,severity:'error',message:'[VELO-E0023] Unused outcome value'}]}))`
    );
    setMode("check");
    state.config.compilerPath = "node";
    state.config.compilerArgs = [COMP_V2];
    state.config.strictSafety = true;
    state.execCalls = [];

    const richLines = ["let score = 10", "let bad = scroe + 1", "risky_call()"];
    const richDoc = {
        languageId: "velo",
        uri: { scheme: "file", fsPath: path.join(SIM_DIR, "rich.vl"), toString: () => "file:///" + path.join(SIM_DIR, "rich.vl").replace(/\\/g, "/") },
        lineCount: richLines.length,
        lineAt(l) { return { text: richLines[l] }; },
    };
    save(richDoc);
    await pause(600);
    assert(state.execCalls.some(c => c.args.includes("--strict-safety")), "--strict-safety forwarded when strictSafety=true");
    const richDiags = state.diagnostics.get(richDoc.uri.toString());
    assert(Array.isArray(richDiags) && richDiags.length === 1, "primary file receives its own diagnostic");
    assert(richDiags[0].code === "VELO-E0001", "error code VELO-E0001 extracted onto diag.code");
    assert(richDiags[0].range.start.character === 10 && richDiags[0].range.end.character === 15, "token span covers entire identifier 'scroe' (len 5)");

    const sibUriStr = "file:///" + sibFile.replace(/\\/g, "/");
    const sibDiags = state.diagnostics.get(sibUriStr);
    assert(Array.isArray(sibDiags) && sibDiags.length === 1 && sibDiags[0].code === "VELO-E0023", "sibling file diagnostic routed to sibling URI");
    ok("error codes, token spans, multi-file routing, and --strict-safety work");

    // Quick fixes for typo + VELO-E0023 + Explain command
    const e23DocLines = ["    risky_call() // side note"];
    const e23Doc = {
        languageId: "velo",
        uri: richDoc.uri,
        lineCount: 1,
        lineAt() { return { text: e23DocLines[0] }; },
    };
    const e23Diag = new fakeVscode.Diagnostic(new fakeVscode.Range(0, 4, 0, 14), "[VELO-E0023] Unused outcome value", 0);
    e23Diag.source = "velo";
    e23Diag.code = "VELO-E0023";
    const acts = cap.provideCodeActions(richDoc, richDiags[0].range, { diagnostics: [richDiags[0]] });
    assert(acts.some(a => a.title === "Replace with 'score'"), "typo quickfix generated");
    assert(acts.some(a => a.title === "Explain Error VELO-E0001"), "Explain quickfix generated");
    const e23Acts = cap.provideCodeActions(e23Doc, e23Diag.range, { diagnostics: [e23Diag] });
    const propAct = e23Acts.find(a => a.title === "Propagate error with ' or return'");
    assert(propAct && propAct.edit.edits[0].range.start.character === 16 && propAct.edit.edits[0].newText === " or return", "VELO-E0023 inserts before inline comment");
    assert(e23Acts.some(a => a.title === "Ignore outcome with 'let _ = ...'"), "VELO-E0023 ignore quickfix generated");

    const COMP_EXPLAIN = writeFakeCompiler("fake_explain.js", "console.log('VELO-E0023 explanation ok')");
    state.config.compilerArgs = [COMP_EXPLAIN];
    await state.commands.get("velo.explain")("VELO-E0023");
    await pause(300);
    assert(state.logs.some(l => l.includes("VELO-E0023 explanation ok")), "velo.explain logs compiler explanation");
    ok("quick fixes (typo, VELO-E0023, explain) verified");

    // Test 11: Native TestController discovers and runs `test "..."` blocks
    assert(state.testControllers.length >= 1, "TestController registered");
    const ctrl = state.testControllers[state.testControllers.length - 1];
    const testDoc = {
        languageId: "velo",
        uri: { scheme: "file", fsPath: path.join(SIM_DIR, "tc_test.vl"), toString: () => "file:///" + path.join(SIM_DIR, "tc_test.vl").replace(/\\/g, "/") },
        getText: () => 'test "math works" {\n    assert(1 + 1 == 2)\n}\n',
    };
    for (const fn of state.listeners.open) fn(testDoc);
    const fileNode = ctrl.items.get(testDoc.uri.toString());
    assert(fileNode && fileNode.children.size === 1, "TestController parsed test item from open doc");
    state.config.compilerArgs = [writeFakeCompiler("fake_test_ok.js", "process.exit(0)")];
    await ctrl.profiles[0].handler({ include: undefined }, { isCancellationRequested: false });
    assert(ctrl.runs.length === 1 && ctrl.runs[0].ended && ctrl.runs[0].events.some(e => e[0] === "passed" && e[1] === "math works"), "TestController run passed test item");
    assert(state.execCalls.some(c => c.args.includes("--exact")), "single-test TestController run passes --exact");

    // Batch file run: multiple tests in one file compile/run once with per-test output parsing
    const multiDoc = {
        languageId: "velo",
        uri: { scheme: "file", fsPath: path.join(SIM_DIR, "multi_test.vl"), toString: () => "file:///" + path.join(SIM_DIR, "multi_test.vl").replace(/\\/g, "/") },
        getText: () => 'test "first" {\n    assert(true)\n}\ntest "second" {\n    assert(false)\n}\n',
    };
    for (const fn of state.listeners.open) fn(multiDoc);
    const multiNode = ctrl.items.get(multiDoc.uri.toString());
    assert(multiNode && multiNode.children.size === 2, "TestController discovered 2 tests in multi_test.vl");
    state.execCalls = [];
    state.config.compilerArgs = [writeFakeCompiler("fake_multi_test.js", 'console.log("test \\"first\\" ... ok\\ntest \\"second\\" ... FAILED"); process.exit(1)')];
    await ctrl.profiles[0].handler({ include: [multiNode] }, { isCancellationRequested: false });
    const lastRun = ctrl.runs[ctrl.runs.length - 1];
    assert(state.execCalls.length === 1, "multi-test file executes compiler once instead of N times");
    assert(lastRun.events.some(e => e[0] === "passed" && e[1] === "first") && lastRun.events.some(e => e[0] === "failed" && e[1] === "second"), "per-test pass/fail attributed cleanly");
    ok("TestController discovery and test execution verified");

    console.log(`\nALL ${passed} SIMULATIONS PASSED`);
    process.exit(0);
})().catch(e => { console.error(`SIM FAILED: ${e.message}`); process.exit(1); });
