// Zero-dependency Debug Adapter Protocol (DAP) bridge over GDB/MI2 for Velo.
// Launches `velo build --debug` targets under gdb (or debugs a prebuilt executable),
// mapping DAP breakpoints, stepping, stack traces, locals, and watch expressions.
"use strict";

const { EventEmitter } = require("events");
const child_process = require("child_process");
const fs = require("fs");
const os = require("os");
const path = require("path");

function parseMiTuple(src, posRef) {
    const obj = {};
    while (posRef.i < src.length) {
        const ch = src[posRef.i];
        if (ch === "}" || ch === "]") { posRef.i++; break; }
        if (ch === ",") { posRef.i++; continue; }
        const eq = src.indexOf("=", posRef.i);
        if (eq === -1) break;
        const key = src.slice(posRef.i, eq).trim();
        posRef.i = eq + 1;
        obj[key] = parseMiValue(src, posRef);
    }
    return obj;
}

function parseMiList(src, posRef) {
    const arr = [];
    while (posRef.i < src.length) {
        const ch = src[posRef.i];
        if (ch === "]") { posRef.i++; break; }
        if (ch === ",") { posRef.i++; continue; }
        if (ch === "{" || ch === "[" || ch === "\"") {
            arr.push(parseMiValue(src, posRef));
        } else {
            const eq = src.indexOf("=", posRef.i);
            const comma = src.indexOf(",", posRef.i);
            const close = src.indexOf("]", posRef.i);
            if (eq !== -1 && (comma === -1 || eq < comma) && (close === -1 || eq < close)) {
                const k = src.slice(posRef.i, eq).trim();
                posRef.i = eq + 1;
                arr.push({ [k]: parseMiValue(src, posRef) });
            } else {
                arr.push(parseMiValue(src, posRef));
            }
        }
    }
    return arr;
}

function parseMiValue(src, posRef) {
    const ch = src[posRef.i];
    if (ch === "\"") {
        posRef.i++;
        let out = "";
        while (posRef.i < src.length) {
            const c = src[posRef.i++];
            if (c === "\\") {
                const esc = src[posRef.i++] || "";
                if (esc === "n") out += "\n";
                else if (esc === "r") out += "\r";
                else if (esc === "t") out += "\t";
                else out += esc;
            } else if (c === "\"") {
                break;
            } else {
                out += c;
            }
        }
        return out;
    }
    if (ch === "{") { posRef.i++; return parseMiTuple(src, posRef); }
    if (ch === "[") { posRef.i++; return parseMiList(src, posRef); }
    const start = posRef.i;
    while (posRef.i < src.length && !",}]".includes(src[posRef.i])) posRef.i++;
    return src.slice(start, posRef.i).trim();
}

function parseMiLine(raw) {
    const line = String(raw || "").trim();
    if (!line || line === "(gdb)") return null;
    if (line.startsWith("~\"") || line.startsWith("@\"") || line.startsWith("&\"")) {
        return { kind: "stream", stream: line[0], text: parseMiValue(line, { i: 1 }) };
    }
    const m = line.match(/^(\d*)([\^*+=])([a-zA-Z-]+)(?:,(.*))?$/);
    if (!m) return { kind: "console", text: line };
    const token = m[1] ? parseInt(m[1], 10) : null;
    const type = m[2];
    const cls = m[3];
    const body = m[4] ? parseMiTuple(m[4], { i: 0 }) : {};
    return { kind: type === "^" ? "result" : type === "*" ? "exec" : "notify", token, cls, body };
}

class GdbMiDebugSession extends EventEmitter {
    constructor(sendDapFn) {
        super();
        this._send = sendDapFn;
        this._seq = 1;
        this._miToken = 1;
        this._pendingMi = new Map();
        this._gdb = null;
        this._miBuf = "";
        this._breakpoints = new Map(); // normalized path -> [{ line, id }]
        this._vars = new Map(); // variablesReference -> [{ name, value, type }]
        this._nextVarRef = 10;
        this._exePath = null;
        this._ownsExe = false;
        this._initialized = false;
        this._initArgs = null;
        this._lldbProc = null;
        this._lldbBuf = Buffer.alloc(0);
        this._lldbInternalSeq = -1;
        this._lldbSwallowSeqs = new Set();
        this._lldbLaunchSent = false;
    }

    _findLldbDap(gdbPath) {
        if (gdbPath || process.platform !== "darwin") return null;
        for (const cand of ["lldb-dap", "/opt/homebrew/opt/llvm/bin/lldb-dap", "/usr/local/opt/llvm/bin/lldb-dap"]) {
            try {
                const res = child_process.spawnSync(cand, ["--version"], { stdio: "ignore" });
                if (res && !res.error) return cand;
            } catch (_) {}
        }
        return null;
    }

    sendResponse(req, body = {}, success = true, message = undefined) {
        const msg = { seq: this._seq++, type: "response", request_seq: req.seq, command: req.command, success };
        if (success) msg.body = body;
        else if (message) msg.message = message;
        this._send(msg);
    }

    sendEvent(event, body = {}) {
        this._send({ seq: this._seq++, type: "event", event, body });
    }

    miCommand(cmd) {
        if (!this._gdb || !this._gdb.stdin.writable) {
            return Promise.reject(new Error("gdb process not active"));
        }
        const tok = this._miToken++;
        return new Promise((resolve, reject) => {
            this._pendingMi.set(tok, { resolve, reject });
            this._gdb.stdin.write(`${tok}${cmd}\n`);
        });
    }

    _handleMiOutput(chunk) {
        this._miBuf += chunk.toString("utf8");
        let nl;
        while ((nl = this._miBuf.indexOf("\n")) !== -1) {
            const line = this._miBuf.slice(0, nl).replace(/\r$/, "");
            this._miBuf = this._miBuf.slice(nl + 1);
            const rec = parseMiLine(line);
            if (!rec) continue;
            if (rec.kind === "stream") {
                this.sendEvent("output", { category: "console", output: rec.text });
            } else if (rec.kind === "result" && rec.token != null && this._pendingMi.has(rec.token)) {
                const { resolve, reject } = this._pendingMi.get(rec.token);
                this._pendingMi.delete(rec.token);
                if (rec.cls === "error") reject(new Error(rec.body.msg || "gdb error"));
                else resolve(rec);
            } else if (rec.kind === "exec") {
                if (rec.cls === "stopped") {
                    const reasonRaw = rec.body.reason || "";
                    if (reasonRaw.startsWith("exited")) {
                        const code = parseInt(rec.body["exit-code"] || "0", 10) || 0;
                        this.sendEvent("exited", { exitCode: code });
                        this.sendEvent("terminated", {});
                    } else {
                        const reason = reasonRaw.includes("breakpoint") ? "breakpoint"
                            : reasonRaw.includes("end-stepping") ? "step" : "pause";
                        const tid = parseInt(rec.body["thread-id"] || "1", 10) || 1;
                        this.sendEvent("stopped", { reason, threadId: tid, allThreadsStopped: true });
                    }
                }
            }
        }
    }

    async handleRequest(req) {
        try {
            if (this._lldbProc && this._lldbProc.stdin.writable) {
                const body = Buffer.from(JSON.stringify(req), "utf8");
                this._lldbProc.stdin.write(`Content-Length: ${body.length}\r\n\r\n`);
                this._lldbProc.stdin.write(body);
                return;
            }
            switch (req.command) {
                case "initialize":
                    this._initArgs = req.arguments || {};
                    this.sendResponse(req, {
                        supportsConfigurationDoneRequest: true,
                        supportsEvaluateForHovers: true,
                        supportsTerminateRequest: true,
                    });
                    this.sendEvent("initialized");
                    this._initialized = true;
                    break;
                case "launch":
                    await this._onLaunch(req);
                    break;
                case "setBreakpoints":
                    await this._onSetBreakpoints(req);
                    break;
                case "configurationDone":
                    this.sendResponse(req);
                    await this.miCommand("-exec-run").catch((e) => {
                        this.sendEvent("output", { category: "stderr", output: `${e.message}\n` });
                        this.sendEvent("terminated");
                    });
                    break;
                case "threads":
                    this.sendResponse(req, { threads: [{ id: 1, name: "main" }] });
                    break;
                case "stackTrace":
                    await this._onStackTrace(req);
                    break;
                case "scopes": {
                    const frameId = (req.arguments && typeof req.arguments.frameId === "number") ? req.arguments.frameId : 0;
                    this.sendResponse(req, {
                        scopes: [{ name: "Locals", variablesReference: frameId + 1, expensive: false }],
                    });
                    break;
                }
                case "variables":
                    await this._onVariables(req);
                    break;
                case "evaluate":
                    await this._onEvaluate(req);
                    break;
                case "continue":
                    this.sendResponse(req, { allThreadsContinued: true });
                    await this.miCommand("-exec-continue");
                    break;
                case "next":
                    this.sendResponse(req);
                    await this.miCommand("-exec-next");
                    break;
                case "stepIn":
                    this.sendResponse(req);
                    await this.miCommand("-exec-step");
                    break;
                case "stepOut":
                    this.sendResponse(req);
                    await this.miCommand("-exec-finish");
                    break;
                case "pause":
                    this.sendResponse(req);
                    await this.miCommand("-exec-interrupt");
                    break;
                case "disconnect":
                case "terminate":
                    this._cleanup();
                    this.sendResponse(req);
                    break;
                default:
                    this.sendResponse(req, {});
            }
        } catch (err) {
            this.sendResponse(req, {}, false, err.message);
        }
    }

    async _onLaunch(req) {
        const args = req.arguments || {};
        const program = args.program;
        if (!program) throw new Error("Missing 'program' in launch configuration");
        const cwd = args.cwd || path.dirname(program);
        const veloPath = args.compilerPath || "velo";
        const compilerArgs = Array.isArray(args.compilerArgs) ? args.compilerArgs : [];
        const gdbPath = args.gdbPath || (fs.existsSync("C:\\msys64\\ucrt64\\bin\\gdb.exe") ? "C:\\msys64\\ucrt64\\bin\\gdb.exe" : "gdb");

        const progArgs = Array.isArray(args.args)
            ? args.args.slice()
            : (args.testName ? ["--filter", String(args.testName), "--exact"] : []);

        if (program.endsWith(".vl")) {
            const outBin = path.join(os.tmpdir(), `velo-dbg-${process.pid}-${Date.now()}${process.platform === "win32" ? ".exe" : ""}`);
            const buildArgs = [...compilerArgs, "build", ...(args.testName ? ["--test"] : []), program, "--debug", ...(args.strictSafety ? ["--strict-safety"] : []), "-o", outBin];
            await new Promise((resolve, reject) => {
                child_process.execFile(veloPath, buildArgs, { cwd, timeout: 30000 }, (err, stdout, stderr) => {
                    if (stdout) this.sendEvent("output", { category: "stdout", output: stdout });
                    if (stderr) this.sendEvent("output", { category: "stderr", output: stderr });
                    if (err) reject(new Error(`Build failed: ${stderr || err.message}`));
                    else resolve();
                });
            });
            this._exePath = outBin;
            this._ownsExe = true;
        } else {
            this._exePath = program;
        }

        const lldbBin = this._findLldbDap(args.gdbPath);
        if (lldbBin) {
            this._lldbProc = child_process.spawn(lldbBin, [], { cwd, stdio: ["pipe", "pipe", "pipe"] });
            const forwardDap = (m) => {
                if (!this._lldbProc || !this._lldbProc.stdin.writable) return;
                const b = Buffer.from(JSON.stringify(m), "utf8");
                this._lldbProc.stdin.write(`Content-Length: ${b.length}\r\n\r\n`);
                this._lldbProc.stdin.write(b);
            };
            const launchArgs = Object.assign({}, args, { program: this._exePath, args: progArgs });
            const initSeq = this._lldbInternalSeq--;
            this._lldbSwallowSeqs.add(initSeq);
            const launchReq = Object.assign({}, req, { arguments: launchArgs });
            this._lldbProc.stdout.on("data", (d) => {
                this._lldbBuf = Buffer.concat([this._lldbBuf, d]);
                while (true) {
                    const sep = this._lldbBuf.indexOf("\r\n\r\n");
                    if (sep === -1) break;
                    const m = this._lldbBuf.slice(0, sep).toString("ascii").match(/Content-Length:\s*(\d+)/i);
                    if (!m) { this._lldbBuf = this._lldbBuf.slice(sep + 4); continue; }
                    const len = parseInt(m[1], 10);
                    if (this._lldbBuf.length < sep + 4 + len) break;
                    const body = this._lldbBuf.slice(sep + 4, sep + 4 + len).toString("utf8");
                    this._lldbBuf = this._lldbBuf.slice(sep + 4 + len);
                    try {
                        const msg = JSON.parse(body);
                        if (msg.type === "response" && this._lldbSwallowSeqs.has(msg.request_seq)) {
                            this._lldbSwallowSeqs.delete(msg.request_seq);
                            if (msg.request_seq === initSeq && !this._lldbLaunchSent) {
                                this._lldbLaunchSent = true;
                                for (const [filePath, bps] of this._breakpoints.entries()) {
                                    const bpSeq = this._lldbInternalSeq--;
                                    this._lldbSwallowSeqs.add(bpSeq);
                                    forwardDap({
                                        seq: bpSeq, type: "request", command: "setBreakpoints",
                                        arguments: { source: { path: filePath }, breakpoints: bps.map((b) => ({ line: b.line })) },
                                    });
                                }
                                forwardDap(launchReq);
                            }
                            continue;
                        }
                        if (msg.type === "event" && msg.event === "initialized") {
                            continue;
                        }
                        msg.seq = this._seq++;
                        this._send(msg);
                    } catch (_) {}
                }
            });
            this._lldbProc.on("exit", () => this.sendEvent("terminated"));
            forwardDap({ seq: initSeq, type: "request", command: "initialize", arguments: this._initArgs || {} });
            return;
        }

        this._gdb = child_process.spawn(gdbPath, ["--interpreter=mi2", "--quiet", this._exePath], { cwd, stdio: ["pipe", "pipe", "pipe"] });
        this._gdb.stdout.on("data", (d) => this._handleMiOutput(d));
        this._gdb.stderr.on("data", (d) => this.sendEvent("output", { category: "stderr", output: d.toString("utf8") }));
        this._gdb.on("exit", () => this.sendEvent("terminated"));
        this._gdb.on("error", (err) => {
            this.sendEvent("output", { category: "stderr", output: `Failed to start gdb (${gdbPath}): ${err.message}\n` });
            this.sendEvent("terminated");
        });
        await this.miCommand("-gdb-set mi-async off").catch(() => {});
        if (progArgs.length > 0) {
            const quotedArgs = progArgs.map((a) => `"${String(a).replace(/"/g, '\\"')}"`).join(" ");
            await this.miCommand(`-exec-arguments ${quotedArgs}`).catch(() => {});
        }
        if (args.env && typeof args.env === "object") {
            for (const [k, v] of Object.entries(args.env)) {
                await this.miCommand(`-gdb-set environment ${k}=${String(v)}`).catch(() => {});
            }
        }
        if (args.stopOnEntry) {
            await this.miCommand("-break-insert -t main").catch(() => {});
        }
        for (const [file, bps] of this._breakpoints.entries()) {
            for (const bp of bps) {
                const bres = await this.miCommand(`-break-insert "${file.replace(/\\/g, "/")}:${bp.line}"`).catch(() => null);
                bp.verified = !!bres;
                if (bres && bres.body && bres.body.bkpt && bres.body.bkpt.line) {
                    bp.line = parseInt(bres.body.bkpt.line, 10) || bp.line;
                }
            }
        }
        this.sendResponse(req);
    }

    async _onSetBreakpoints(req) {
        const args = req.arguments || {};
        const file = (args.source && args.source.path) ? args.source.path : "";
        const norm = file.replace(/\\/g, "/");
        const requested = args.breakpoints || [];
        const list = requested.map((b, idx) => ({ id: idx + 1, line: b.line, verified: true }));
        this._breakpoints.set(norm, list);
        if (this._gdb) {
            await this.miCommand("-break-delete").catch(() => {});
            for (const [f, bps] of this._breakpoints.entries()) {
                for (const bp of bps) {
                    const res = await this.miCommand(`-break-insert "${f}:${bp.line}"`).catch(() => null);
                    bp.verified = !!res;
                    if (res && res.body && res.body.bkpt && res.body.bkpt.line) {
                        bp.line = parseInt(res.body.bkpt.line, 10) || bp.line;
                    }
                }
            }
        }
        this.sendResponse(req, { breakpoints: list });
    }

    async _onStackTrace(req) {
        const res = await this.miCommand("-stack-list-frames");
        const frames = (res.body.stack || []).map((entry, idx) => {
            const f = entry.frame || entry;
            return {
                id: parseInt(f.level || idx, 10) || idx,
                name: f.func || "unknown",
                source: f.fullname || f.file ? { path: f.fullname || f.file, name: path.basename(f.fullname || f.file) } : undefined,
                line: parseInt(f.line || "0", 10) || 0,
                column: 1,
            };
        });
        this.sendResponse(req, { stackFrames: frames, totalFrames: frames.length });
    }

    async _onVariables(req) {
        const ref = (req.arguments && typeof req.arguments.variablesReference === "number") ? req.arguments.variablesReference : 1;
        const miCmd = ref > 1
            ? `-stack-list-variables --thread 1 --frame ${ref - 1} --all-values`
            : "-stack-list-variables --all-values";
        const res = await this.miCommand(miCmd).catch(() => ({ body: { variables: [] } }));
        const vars = (res.body.variables || []).map((v) => ({
            name: String(v.name || ""),
            value: String(v.value || ""),
            variablesReference: 0,
        }));
        this.sendResponse(req, { variables: vars });
    }

    async _onEvaluate(req) {
        const args = req.arguments || {};
        if (typeof args.frameId === "number" && args.frameId > 0) {
            await this.miCommand(`-stack-select-frame ${args.frameId}`).catch(() => {});
        }
        const expr = args.expression || "";
        const res = await this.miCommand(`-data-evaluate-expression "${expr.replace(/"/g, '\\"')}"`);
        this.sendResponse(req, { result: String(res.body.value || ""), variablesReference: 0 });
    }

    _cleanup() {
        if (this._lldbProc) {
            try { this._lldbProc.kill(); } catch (_) {}
            this._lldbProc = null;
        }
        if (this._gdb) {
            try { this._gdb.stdin.write("-gdb-exit\n"); } catch (_) {}
            try { this._gdb.kill(); } catch (_) {}
            this._gdb = null;
        }
        if (this._ownsExe && this._exePath && fs.existsSync(this._exePath)) {
            try { fs.unlinkSync(this._exePath); } catch (_) {}
        }
    }
}

if (require.main === module) {
    let rawBuf = Buffer.alloc(0);
    const send = (msg) => {
        const body = Buffer.from(JSON.stringify(msg), "utf8");
        process.stdout.write(`Content-Length: ${body.length}\r\n\r\n`);
        process.stdout.write(body);
    };
    const session = new GdbMiDebugSession(send);
    process.stdin.on("data", (chunk) => {
        rawBuf = Buffer.concat([rawBuf, chunk]);
        while (true) {
            const sep = rawBuf.indexOf("\r\n\r\n");
            if (sep === -1) break;
            const hdr = rawBuf.slice(0, sep).toString("ascii");
            const m = hdr.match(/Content-Length:\s*(\d+)/i);
            if (!m) { rawBuf = rawBuf.slice(sep + 4); continue; }
            const len = parseInt(m[1], 10);
            if (rawBuf.length < sep + 4 + len) break;
            const body = rawBuf.slice(sep + 4, sep + 4 + len).toString("utf8");
            rawBuf = rawBuf.slice(sep + 4 + len);
            try { session.handleRequest(JSON.parse(body)); } catch (_) {}
        }
    });
}

module.exports = { GdbMiDebugSession, parseMiLine, parseMiValue };
