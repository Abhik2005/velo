// Dependency-free unit + protocol tests for Velo's GDB/MI Debug Adapter.
"use strict";
const assert = require("assert");
const path = require("path");
const { GdbMiDebugSession, parseMiLine } = require(path.join(__dirname, "..", "js", "debug_adapter.js"));

let passed = 0;
function ok(name) { passed++; console.log(`PASS ${name}`); }

(async () => {
    // 1. Parse MI stream, result, and exec stopped records
    const streamRec = parseMiLine('~"Hello debugger\\n"');
    assert(streamRec && streamRec.kind === "stream" && streamRec.text === "Hello debugger\n");
    const stopRec = parseMiLine('*stopped,reason="breakpoint-hit",disp="keep",bkptno="1",frame={addr="0x123",func="main",file="app.vl",line="12"},thread-id="1"');
    assert(stopRec && stopRec.kind === "exec" && stopRec.cls === "stopped");
    assert(stopRec.body.reason === "breakpoint-hit" && stopRec.body.frame.func === "main" && stopRec.body.frame.line === "12");
    ok("MI parser decodes stream, nested frame tuples, and stopped events");

    // 2. DAP initialize handshake & breakpoint storage
    const sent = [];
    const sess = new GdbMiDebugSession((m) => sent.push(m));
    await sess.handleRequest({ seq: 1, type: "request", command: "initialize" });
    assert(sent[0].success === true && sent[0].body.supportsEvaluateForHovers === true);
    assert(sent[1].event === "initialized");
    ok("DAP initialize emits capabilities and initialized event");

    await sess.handleRequest({
        seq: 2,
        type: "request",
        command: "setBreakpoints",
        arguments: { source: { path: "c:\\proj\\app.vl" }, breakpoints: [{ line: 5 }, { line: 9 }] },
    });
    const bpResp = sent[2];
    assert(bpResp.success && bpResp.body.breakpoints.length === 2 && bpResp.body.breakpoints[1].line === 9);
    ok("DAP setBreakpoints registers normalized file breakpoints");

    // 3. Mock GDB/MI responses for stackTrace, variables, evaluate, and stopped notification
    const writes = [];
    sess._gdb = {
        stdin: { writable: true, write(s) { writes.push(s); } },
        kill() {},
    };

    const stPromise = sess.handleRequest({ seq: 3, type: "request", command: "stackTrace", arguments: { threadId: 1 } });
    const stTok = parseInt(writes[0], 10);
    sess._handleMiOutput(Buffer.from(`${stTok}^done,stack=[frame={level="0",func="compute",fullname="c:/proj/app.vl",line="7"}]\n`));
    await stPromise;
    const stResp = sent.find((m) => m.command === "stackTrace");
    assert(stResp && stResp.body.stackFrames[0].name === "compute" && stResp.body.stackFrames[0].line === 7);
    ok("DAP stackTrace translates GDB/MI frames cleanly");

    const varPromise = sess.handleRequest({ seq: 4, type: "request", command: "variables", arguments: { variablesReference: 1 } });
    const varTok = parseInt(writes[1], 10);
    sess._handleMiOutput(Buffer.from(`${varTok}^done,variables=[{name="score",value="42"}]\n`));
    await varPromise;
    const varResp = sent.find((m) => m.command === "variables");
    assert(varResp && varResp.body.variables[0].name === "score" && varResp.body.variables[0].value === "42");
    ok("DAP variables translates GDB/MI locals cleanly");

    const evalPromise = sess.handleRequest({ seq: 5, type: "request", command: "evaluate", arguments: { expression: "score + 1" } });
    const evalTok = parseInt(writes[2], 10);
    sess._handleMiOutput(Buffer.from(`${evalTok}^done,value="43"\n`));
    await evalPromise;
    const evalResp = sent.find((m) => m.command === "evaluate");
    assert(evalResp && evalResp.body.result === "43");
    ok("DAP evaluate evaluates expressions cleanly");

    sess._handleMiOutput(Buffer.from('*stopped,reason="exited-normally"\n'));
    assert(sent.some((m) => m.event === "exited") && sent.some((m) => m.event === "terminated"));
    ok("DAP translates exited-normally into exited + terminated events");

    // 4. Scopes & frame-aware variables inspect non-zero frames
    await sess.handleRequest({ seq: 6, type: "request", command: "scopes", arguments: { frameId: 2 } });
    const scopeResp = sent.find((m) => m.command === "scopes");
    assert(scopeResp && scopeResp.body.scopes[0].variablesReference === 3);
    const varFramePromise = sess.handleRequest({ seq: 7, type: "request", command: "variables", arguments: { variablesReference: 3 } });
    assert(writes[3].includes("--frame 2"));
    const vfTok = parseInt(writes[3], 10);
    sess._handleMiOutput(Buffer.from(`${vfTok}^done,variables=[{name="caller_x",value="99"}]\n`));
    await varFramePromise;
    ok("DAP scopes & frame-aware GDB variables work cleanly");

    console.log(`\nALL ${passed} DEBUG ADAPTER TESTS PASSED`);
    process.exit(0);
})().catch((e) => {
    console.error(`DEBUG TEST FAILED: ${e.stack || e.message}`);
    process.exit(1);
});
