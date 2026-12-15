# Velo Language Support for VS Code (v1.0.0)

Full IDE support for the **Velo** systems programming language (`.vl`), `velo.pkg` manifests, and `velo.lock` lockfiles — zero-GC systems code with native C99/machine-code compilation.

This extension is **100% dependency-free** (no npm or pip packages required): it pairs a TextMate grammar and 59 snippets with Velo's **self-hosted native LSP server** (`velo lsp`), structured **`velo check --json` diagnostics** (`VELO-E0001`–`E0045`), a **built-in GDB/MI Debug Adapter**, **Test/Run CodeLens**, and **Quick Fixes**.

---

## Features

### 1. Native Language Server (`velo.mode: "lsp"`, default)
By default (`velo.lspServer: "auto"`), the extension launches Velo's self-hosted native LSP (`bin/velo.exe lsp`) with incremental text sync (`textDocumentSync: 2`) and automatically falls back to the bundled Python server (`_server/velo_lsp.py`) if needed:

* **Live Diagnostics (`VELO-E0001`–`E0045`):** Recomputed as you type with `diag.code` error badges (`VELO-E####`), full token/identifier underline ranges, clickable `relatedInformation` definition notes, and multi-file diagnostics.
* **Quick Fixes (`Ctrl+.`):**
  * Auto-import missing `use std.<module>` headers.
  * One-click typo fixes from `did you mean '...'?` suggestions.
  * `VELO-E0023` outcome fixes (`Propagate error with ' or return'`, `Wrap error context with ' or wrap'`, `Ignore outcome with 'let _ = ...'`).
  * `VELO-E0020` / `VELO-E0042` `--strict-safety` fixes (`Wrap statement in 'unsafe { ... }'`).
  * **`Explain Error VELO-E####`** action opening compiler explanations in the `Velo` output channel.
* **Format Document (`Shift+Alt+F` / Format on Save):** In-memory formatting via Velo's canonical formatter (`textDocument/formatting`, with CLI `velo fmt` fallback in `check` mode).
* **Navigation, Hierarchy, & Refactoring:**
  * **Go to Definition (`F12`)**, **Go to Type Definition**, **Go to Implementation**, **Call Hierarchy** (`incomingCalls` / `outgoingCalls`), **Find All References (`Shift+F12`)**, **Document Highlights**, & **Workspace Symbols (`Ctrl+T`)** across open tabs and closed `.vl` workspace files (lexer-token aware, ignoring strings/comments).
  * **Cross-File Rename (`F2`)** with `prepareRename` validation, local-scope containment vs workspace-wide renames, and **Document Outline (`Ctrl+Shift+O`)** (`act`, `data`, `kind`, `aka`, `pact`, `test`, `extern`).
  * **Folding Ranges** & **Smart Selection Range** (`Expand Selection`).
* **Editing Intelligence:**
  * **Hover (`Ctrl+K Ctrl+I`)** with inferred expression types, signatures, struct fields, variants, `aka` targets, workspace decls, and doc comments.
  * **Signature Help** triggered on `(` and `,` for both user `act`/`extern` decls and `std.*`/`sys.*` builtins (`io.println`, `str.len`, `fs_read_to_str`, `math.*`, `mem.*`).
  * **Inlay Hints** showing inferred `: Type` annotations on untyped `let`/`mut` bindings (expressions, calls, field access, casts) and parameter-name hints on call arguments.
  * **Auto-Completion** for keywords, primitives, declarations, and `io.`/`mem.`/`fs.`/`str.`/`math.`/`time.`/`os.`/`thread.` + struct/pointer member fields.
  * **Semantic Tokens** (`textDocument/semanticTokens/full`) refining function, struct, enum, variable, property, enum member, keyword, string, and number scopes.

### 2. Integrated Debugger (GDB/MI & LLDB-DAP)
Launch and debug `.vl` files directly (`F5` / **Run and Debug** / **`Debug Current File`**) with no external debugger extension required:
* Compiles the target with `velo build <file> --debug` and launches `gdb --interpreter=mi2` on Windows/Linux (auto-detecting `C:\msys64\ucrt64\bin\gdb.exe` or `gdb` on `PATH`, configurable via `velo.gdbPath`), or bridges `lldb-dap` on macOS.
* Supports source breakpoints, `stopOnEntry`, stepping (`Continue`, `Step Over`, `Step Into`, `Step Out`), call stack frames, local variables, and Debug Console/Hover watch evaluation.

### 3. Native Testing Sidebar, CodeLens, Commands, & Status Bar
* **Testing Sidebar (`TestController`):** Automatically discovers `test "..."` blocks across workspace `.vl` files (with live updates, deleted-file pruning, exact `--filter --exact` matching, batched file execution, and **Debug Test** profile via `velo build --test --debug`).
* **CodeLens:** Clickable **`Run`** / **`Debug`** lenses above `act main(...)` and **`Run Test`** / **`Debug Test`** above `test "..."` blocks.
* **Status Bar:** Live mode + `--strict-safety` indicator (`Velo (lsp) [strict]`) — click to toggle strict safety.
* **Commands (`Ctrl+Shift+P`):**
  * `Velo: Run Current File` (`Ctrl+F5`)
  * `Velo: Build Current File` (`Ctrl+Shift+B`)
  * `Velo: Run Current File Tests`
  * `Velo: Debug Current File`
  * `Velo: Format Current File`
  * `Velo: Explain Error Code` (`velo explain <code>`)
  * `Velo: Toggle Strict Safety (--strict-safety)`
  * `Velo: Run Package` / `Build Package` / `Check Package Manifest` (`velo pkg ...`)

### 4. Syntax Highlighting & Snippets (59 `.vl` + `velo.pkg` templates)
* **Keywords & Contexts:** Complete canonical coverage (`act`, `data`, `kind`, `pact`, `view`, `unsafe`, `asm`, `zone`, `defer`, `loop`, `on`, `fail`, `or`, contextual `aka`, `or wrap`, `it`, SIMD `f32x4`/`i32x4`, `@` / `.@`).
* **Stdlib & Error Ergonomics:** Highlighting for `std.(io|fs|mem|path|os|str|time|math|json|fmt|coll|error)`, `fs_try_*`, `os_try_*`, `error_*`, and `.is_ok()` / `.is_err()` / `.unwrap()` / `.expect()` / `.unwrap_or()`.
* **Error-Handling Snippets:** `orret` (`or return`), `orwrap` (`or wrap`), `orerr` (`or |err| { ... }`), `orval` (`or fallback`), `expect`, `unwrap_or`, `useerror`, plus core `main`, `act`, `data`, `kind`, `onk`, `loop*`, `zone`, `simd*`, and `velo.pkg` templates.

### 5. Lightweight On-Save Mode (`velo.mode: "check"`)
Runs `velo check <file> [--strict-safety] --json` on open/save with multi-file diagnostic attribution, token-width ranges, Quick Fixes, and silent degradation if the compiler is missing.

---

## Settings

| Setting | Default | Description |
| :--- | :--- | :--- |
| `velo.mode` | `"lsp"` | `"lsp"` (live language server), `"check"` (`velo check --json` on save), or `"off"` (grammar & snippets only) |
| `velo.lspServer` | `"auto"` | `"auto"` (prefer native `velo lsp`, fallback Python), `"native"`, or `"python"` |
| `velo.compilerPath` | `"velo"` | Path to `velo` compiler binary (e.g. `C:/projects/easylang/bin/velo.exe`) |
| `velo.compilerArgs` | `[]` | Extra arguments placed before subcommands (e.g. `["velo.py"]` for Stage 1 Python) |
| `velo.strictSafety` | `false` | Pass `--strict-safety` to `check`, `run`, `build`, `test`, and debug builds (`VELO-E0020`, `VELO-E0042`) |
| `velo.inlayHints.enable` | `true` | Show inline `: Type` hints on untyped `let` / `mut` bindings |
| `velo.codeLens.enable` | `true` | Show clickable `Run` / `Debug` / `Run Test` CodeLens actions |
| `velo.semanticHighlighting.enable` | `true` | Enable LSP semantic token classification |
| `velo.gdbPath` | `""` | Custom path to `gdb` executable for integrated debugging |
| `velo.pythonPath` | `"python"` | Python interpreter when using the bundled Python fallback LSP |
| `velo.repoPath` | `""` | Repository root containing `velo/` when using the Python fallback LSP |

---

## Install & Package

Run from `editors/vscode`:

```powershell
# Windows
.\install.ps1
```

```bash
# Linux / macOS
./install.sh
```

This builds `velo-lang-1.0.0.vsix` via `python .\pack_vsix.py` (when needed) and installs it via `code --install-extension` (or copies directly into `$HOME\.vscode\extensions` / `$HOME\.antigravity-ide\extensions`). Reload the window via **`Ctrl+Shift+P`** → **`Developer: Reload Window`**.

To build the `.vsix` package manually:

```powershell
python .\pack_vsix.py
```

To uninstall:

```powershell
.\uninstall.ps1
```

---

## Tests

All extension tests run dependency-free using Node and Python stdlib:

```powershell
python .\tests\run_tests.py          # stub + server tiers (6 suites)
python .\tests\run_tests.py --quick  # stub tier only
python .\tests\run_tests.py --real   # all 7 suites, incl. real compilers
```

| Tier | Suites | Covers |
| :--- | :--- | :--- |
| stub | `parity_compiler.py`, `match_spotcheck.js`, `sim_extension.js`, `sim_debug.js` | Grammar↔compiler parity, syntax spot-checks, diagnostics/quick-fixes/CodeLens/StatusBar simulation, GDB/MI DAP debugger tests |
| server | `sim_lsp.js`, `sim_lsp_ext.js` | Bundled LSP server protocol probes & end-to-end client-server tests |
| real | `sim_real.js` | Real Stage 1 & Stage 2 compilers driving editor diagnostics |

Native compiler LSP protocol tests live in [`tests/test_native_lsp.py`](../../tests/test_native_lsp.py) and [`tests/test_native_lsp_phase3.py`](../../tests/test_native_lsp_phase3.py), and canonical grammar conformance is tested by [`tests/test_grammar_conformance.py`](../../tests/test_grammar_conformance.py).
