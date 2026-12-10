/**
 * Runs inside the VS Code extension host (see run.js). Drives the real editor, terminal and
 * commands, then checks the messages the Angizo extension sent to the fake backend.
 * Any failed check throws, which makes VS Code exit with code 1.
 */

const assert = require("assert");
const fs = require("fs");
const path = require("path");
const vscode = require("vscode");

const LOG = process.env.ANGIZO_E2E_LOG;
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

function messages() {
  return fs.readFileSync(LOG, "utf8").split("\n").filter(Boolean).map((l) => JSON.parse(l));
}

/** Wait until a recorded message matches, or fail with what was received. */
async function waitFor(description, predicate, timeoutMs = 15000) {
  const end = Date.now() + timeoutMs;
  while (Date.now() < end) {
    const hit = messages().find(predicate);
    if (hit) return hit;
    await sleep(200);
  }
  const seen = messages().map((m) => `${m.type}/${m.event_type || ""}`).join(", ");
  throw new Error(`Timed out waiting for ${description}. Backend received: ${seen || "nothing"}`);
}

function countWhere(predicate) {
  return messages().filter(predicate).length;
}

async function typeSlowly(text) {
  for (const ch of text) {
    await vscode.commands.executeCommand("type", { text: ch });
    await sleep(40);
  }
}

const results = [];
async function check(name, fn) {
  const started = Date.now();
  try {
    await fn();
    results.push(`✔ ${name} (${((Date.now() - started) / 1000).toFixed(1)}s)`);
    console.log(`[e2e] ✔ ${name}`);
  } catch (err) {
    results.push(`✘ ${name}: ${err.message}`);
    console.log(`[e2e] ✘ ${name}: ${err.message}`);
  }
}

exports.run = async function run() {
  const root = vscode.workspace.workspaceFolders[0].uri;
  const file = (name) => vscode.Uri.joinPath(root, name);

  await check("extension connects and sends the workspace path", async () => {
    const msg = await waitFor("set_workspace", (m) => m.type === "set_workspace", 20000);
    assert.strictEqual(path.resolve(msg.workspace_path), path.resolve(root.fsPath));
  });

  await check("the editor's state goes to the backend: file, line, code around the cursor", async () => {
    const doc = await vscode.workspace.openTextDocument(file("sample.ts"));
    const editor = await vscode.window.showTextDocument(doc);
    editor.selection = new vscode.Selection(0, 6, 0, 6);
    const msg = await waitFor("editor_context for sample.ts", (m) => m.type === "editor_context" && m.file === "sample.ts"
      && m.line === 1, 10000);
    assert.ok(msg.around.startsWith("1: const ok = 1;"), msg.around);
    assert.strictEqual(msg.language, "typescript");
    assert.deepStrictEqual(msg.can, ["symbols", "context"]);
    assert.ok(!("symbol" in msg), "the language server is not asked on every change");
  });

  await check("it answers the backend's symbol lookups from VS Code's language servers", async () => {
    const msg = await waitFor("editor_response", (m) => m.type === "editor_response" && m.id === 1, 10000);
    assert.ok(Array.isArray(msg.result), JSON.stringify(msg.result));
    console.log("[e2e] symbols for 'ok': " + JSON.stringify(msg.result));
  });

  await check("asked for the context, it adds the function around the cursor", async () => {
    const msg = await waitFor("editor_response 2", (m) => m.type === "editor_response" && m.id === 2, 10000);
    assert.strictEqual(msg.result.file, "sample.ts");
    assert.strictEqual(typeof msg.result.symbol, "string");
    console.log("[e2e] symbol at the cursor: " + JSON.stringify(msg.result.symbol));
  });

  await check("the forget-memory command is there", async () => {
    const commands = await vscode.commands.getCommands(true);
    assert.ok(commands.includes("angizo.forgetMemory"));
  });

  await check("the panel stays closed until asked for, then opens in the right sidebar, never as an editor tab", async () => {
    const ext = vscode.extensions.getExtension("angizo-team.angizo");
    assert.strictEqual(ext.exports.panelVisible, false, "the panel opened by itself");
    const bindings = ext.packageJSON.contributes.keybindings;
    assert.ok(bindings.some((b) => b.command === "angizo.togglePanel" && b.key === "ctrl+alt+p"));
    await vscode.commands.executeCommand("angizo.togglePanel");
    const end = Date.now() + 15000;
    while (!(ext.exports && ext.exports.viewReady)) {
      if (Date.now() > end) throw new Error("the Angizo sidebar view never became ready");
      await sleep(200);
    }
    const tabs = vscode.window.tabGroups.all.flatMap((g) => g.tabs);
    const angizoTabs = tabs.filter((t) => t.input instanceof vscode.TabInputWebview || t.label === "Angizo");
    assert.strictEqual(angizoTabs.length, 0, "found an Angizo editor tab: " + angizoTabs.map((t) => t.label).join(", "));
    assert.strictEqual(ext.exports.panelVisible, true);
    await vscode.commands.executeCommand("angizo.togglePanel");
    await sleep(500);
    assert.strictEqual(ext.exports.panelVisible, false, "Ctrl+Alt+P did not hide the panel");
  });

  await check("a window says hello first, and the backend's answer decides who speaks", async () => {
    const ext = vscode.extensions.getExtension("angizo-team.angizo");
    const first = messages()[0];
    assert.strictEqual(first.type, "hello", "the first message was " + first.type);
    assert.strictEqual(first.protocol, 2);
    assert.strictEqual(first.client, "angizo-vscode");
    assert.strictEqual(first.version, ext.packageJSON.version);
    assert.strictEqual(first.voice, "backend");
    const end = Date.now() + 5000;
    while (ext.exports.voiceMode !== "backend" && Date.now() < end) await sleep(100);
    assert.strictEqual(ext.exports.voiceMode, "backend");
  });

  await check("while the backend speaks, lines and beeps go to it, not to the panel", async () => {
    const before = countWhere((m) => m.type === "say");
    await vscode.commands.executeCommand("angizo.announceStatus"); // asks for a spoken line
    await waitFor("say", () => countWhere((m) => m.type === "say") > before);
  });

  await check("changing angizo.voiceOutput asks again, and the panel takes over", async () => {
    const ext = vscode.extensions.getExtension("angizo-team.angizo");
    const config = vscode.workspace.getConfiguration("angizo");
    await config.update("voiceOutput", "panel", vscode.ConfigurationTarget.Global);
    try {
      await waitFor("hello asking for the panel", (m) => m.type === "hello" && m.voice === "panel");
      const end = Date.now() + 5000;
      while (ext.exports.voiceMode !== "panel" && Date.now() < end) await sleep(100);
      assert.strictEqual(ext.exports.voiceMode, "panel");
      const before = countWhere((m) => m.type === "say");
      await vscode.commands.executeCommand("angizo.announceStatus");
      await sleep(1000);
      assert.strictEqual(countWhere((m) => m.type === "say"), before, "the backend was asked to speak too");
    } finally {
      await config.update("voiceOutput", undefined, vscode.ConfigurationTarget.Global);
    }
    const end = Date.now() + 5000;
    while (ext.exports.voiceMode !== "backend" && Date.now() < end) await sleep(100);
    assert.strictEqual(ext.exports.voiceMode, "backend");
  });

  await check("Stop (Escape while speaking, or Ctrl+Alt+S) tells the backend to stop talking", async () => {
    const bindings = vscode.extensions.getExtension("angizo-team.angizo").packageJSON.contributes.keybindings;
    assert.ok(bindings.some((b) => b.command === "angizo.stopSpeaking" && b.key === "ctrl+alt+s"));
    assert.ok(bindings.some((b) => b.command === "angizo.stopSpeaking" && b.key === "escape" &&
      /angizo\.speaking/.test(b.when || "")), "Escape must only stop Angizo while it is speaking");
    const before = countWhere((m) => m.type === "stop_speech");
    await vscode.commands.executeCommand("angizo.stopSpeaking");
    await waitFor("stop_speech", () => countWhere((m) => m.type === "stop_speech") > before);
  });

  await check("the mic shortcut (Ctrl+Alt+Space) starts and stops the backend mic", async () => {
    const bindings = vscode.extensions.getExtension("angizo-team.angizo").packageJSON.contributes.keybindings;
    assert.ok(bindings.some((b) => b.command === "angizo.toggleMic" && b.key === "ctrl+alt+space"));
    const before = countWhere((m) => m.type === "toggle_backend_mic");
    await vscode.commands.executeCommand("angizo.toggleMic");
    await vscode.commands.executeCommand("angizo.toggleMic");
    const end = Date.now() + 5000;
    while (countWhere((m) => m.type === "toggle_backend_mic") < before + 2) {
      if (Date.now() > end) throw new Error("toggle_backend_mic was not sent twice");
      await sleep(200);
    }
  });

  await check("manual stream: a syntax error is reported when the cursor leaves its line", async () => {
    const doc = await vscode.workspace.openTextDocument(file("sample.ts"));
    const editor = await vscode.window.showTextDocument(doc);
    editor.selection = new vscode.Selection(1, 0, 1, 0);
    await typeSlowly("const a = ;");
    // Wait for the TypeScript server to flag the error (a cold start can take several seconds)
    const end = Date.now() + 60000; // a cold TypeScript server can take over 30 s on first use
    while (!vscode.languages.getDiagnostics(doc.uri).some((d) => d.severity === vscode.DiagnosticSeverity.Error)) {
      if (Date.now() > end) throw new Error("TypeScript never reported the syntax error");
      await sleep(250);
    }
    await sleep(500);
    assert.strictEqual(countWhere((m) => m.event_type === "syntax_error"), 0, "must stay quiet while typing on the line");

    editor.selection = new vscode.Selection(0, 0, 0, 0);
    const msg = await waitFor("syntax_error", (m) => m.event_type === "syntax_error" && !m.is_resolved);
    assert.strictEqual(msg.file, "sample.ts");
    assert.strictEqual(msg.line, 2);
    assert.match(msg.error_message, /Expression expected/);
  });

  await check("manual stream: fixing the error announces it is resolved", async () => {
    const editor = vscode.window.activeTextEditor;
    await editor.edit((e) => e.insert(new vscode.Position(1, 10), "1"));
    await editor.document.save();
    await waitFor("resolved syntax_error", (m) => m.event_type === "syntax_error" && m.is_resolved === true);
  });

  await check("manual stream: an error on a line you are not on is announced after a pause", async () => {
    // The cursor opens on line 1; the language server flags line 3 later. Nobody leaves line 3.
    fs.writeFileSync(path.join(root.fsPath, "late.ts"), "const fine = 1;\n\nconst broken = ;\n");
    const doc = await vscode.workspace.openTextDocument(file("late.ts"));
    await vscode.window.showTextDocument(doc);
    const msg = await waitFor("late syntax_error", (m) => m.event_type === "syntax_error" && m.file === "late.ts", 30000);
    assert.strictEqual(msg.line, 3);
    assert.ok(!msg.is_summary);
    assert.match(msg.error_message, /Expression expected/);
  });

  await check("manual stream: several new errors become one summary, said once", async () => {
    fs.writeFileSync(path.join(root.fsPath, "many.ts"), "const m1 = 1;\n\nconst m2 = ;\n\nconst m3 = ;\n\nconst m4 = ;\n");
    const doc = await vscode.workspace.openTextDocument(file("many.ts"));
    await vscode.window.showTextDocument(doc);
    const msg = await waitFor("summary syntax_error", (m) => m.event_type === "syntax_error" && m.file === "many.ts", 30000);
    assert.strictEqual(msg.is_summary, true);
    assert.strictEqual(msg.error_count, 3);
    assert.strictEqual(msg.line, 3);
    await sleep(4000); // nothing changed: it must not be repeated
    assert.strictEqual(countWhere((m) => m.event_type === "syntax_error" && m.file === "many.ts" && !m.is_resolved), 1);
  });

  await check("manual stream: a fixed error that comes back is announced again", async () => {
    const editor = await vscode.window.showTextDocument(await vscode.workspace.openTextDocument(file("late.ts")));
    const broken = editor.document.lineAt(2).range;
    await editor.edit((e) => e.replace(broken, "const broken = 2;"));
    await waitFor("late.ts resolved", (m) => m.file === "late.ts" && m.is_resolved === true, 20000);
    await editor.edit((e) => e.replace(editor.document.lineAt(2).range, "const broken = ;"));
    editor.selection = new vscode.Selection(0, 0, 0, 0);
    await waitFor("late.ts error again", () =>
      countWhere((m) => m.event_type === "syntax_error" && m.file === "late.ts" && !m.is_resolved) === 2, 30000);
  });

  await check("Copilot stream: fast multi-line inserts send the code and the error count", async () => {
    const doc = await vscode.workspace.openTextDocument(file("generated.ts"));
    const editor = await vscode.window.showTextDocument(doc);
    const chunks = [
      "export function charge(amount: number): number {\n",
      "  if (amount <= 0) { throw new Error('amount must be positive'); }\n",
      "  return amount * ;\n}\n", // deliberate syntax error
    ];
    for (const c of chunks) {
      await editor.edit((e) => e.insert(doc.lineAt(doc.lineCount - 1).range.end, c));
      await sleep(300);
    }
    const msg = await waitFor(
      "copilot_complete for generated.ts",
      (m) => m.event_type === "copilot_complete" && m.file === "generated.ts",
      20000
    );
    assert.strictEqual(msg.file, "generated.ts");
    assert.match(msg.code_snippet, /export function charge/);
    assert.ok(msg.lines_added >= 3, `lines_added was ${msg.lines_added}`);
    assert.ok(msg.error_count >= 1, `error_count was ${msg.error_count}; the inserted code has a syntax error`);
  });

  await check("a file you create is announced once, and not credited to Copilot", async () => {
    await sleep(4500); // well past the last AI insert
    fs.writeFileSync(path.join(root.fsPath, "notes.md"), "# notes\n");
    const msg = await waitFor("file_created", (m) => m.event_type === "file_created" && m.file === "notes.md");
    assert.strictEqual(msg.by_ai, false);
    await sleep(3500);
    assert.strictEqual(countWhere((m) => m.event_type === "file_created" && m.file === "notes.md"), 1, "announced twice");
  });

  await check("terminal: a crashing command is caught and sent for explanation", async () => {
    const terminal = vscode.window.createTerminal({ name: "angizo-e2e", cwd: root.fsPath });
    terminal.show();
    const shell = await new Promise((resolve, reject) => {
      if (terminal.shellIntegration) return resolve(terminal.shellIntegration);
      const timer = setTimeout(() => reject(new Error("shell integration never activated in the terminal")), 20000);
      const sub = vscode.window.onDidChangeTerminalShellIntegration((e) => {
        if (e.terminal === terminal) {
          clearTimeout(timer);
          sub.dispose();
          resolve(e.shellIntegration);
        }
      });
    });
    shell.executeCommand('node -e "const o = null; o.x"');
    const msg = await waitFor("runtime_error", (m) => m.event_type === "runtime_error", 20000);
    assert.strictEqual(msg.error_name, "TypeError");
    assert.match(msg.error_message, /Cannot read properties of null/);
    assert.strictEqual(msg.file, "[eval]"); // node -e code has no file name
    assert.strictEqual(msg.line, 1);
  });

  await check("terminal: a command that succeeds is never reported", async () => {
    const before = countWhere((m) => m.event_type === "runtime_error");
    const terminal = vscode.window.activeTerminal;
    terminal.shellIntegration.executeCommand('node -e "console.log(\'TypeError: just text\')"');
    await sleep(5000);
    assert.strictEqual(countWhere((m) => m.event_type === "runtime_error"), before);
  });

  await check("Alt+Y and Alt+N send the confirmation answer to the backend", async () => {
    await vscode.commands.executeCommand("angizo.confirm");
    await waitFor("confirm yes", (m) => m.type === "confirm_response" && m.confirmed === true);
    await vscode.commands.executeCommand("angizo.cancel");
    await waitFor("confirm no", (m) => m.type === "confirm_response" && m.confirmed === false);
  });

  await check("the observer mute command silences the Copilot stream", async () => {
    await vscode.commands.executeCommand("angizo.toggleObserver"); // mute
    const before = countWhere((m) => m.event_type === "copilot_complete");
    const doc = await vscode.workspace.openTextDocument(file("generated.ts"));
    const editor = await vscode.window.showTextDocument(doc);
    await editor.edit((e) => e.insert(doc.lineAt(doc.lineCount - 1).range.end, "// a long comment from the AI\n"));
    await sleep(3000);
    assert.strictEqual(countWhere((m) => m.event_type === "copilot_complete"), before);
    await vscode.commands.executeCommand("angizo.toggleObserver"); // unmute again
  });

  // --- A tool outside VS Code (Claude Code, an agent, a script) writing files to disk ---
  const FN = (name) => `\nexport function ${name}(a: number, b: number): number {\n  const total = a + b;\n  return total * 2;\n}\n`;
  const outsideEdits = () => messages().filter((m) => m.event_type === "outside_edit");

  await check("an outside tool's changes to closed files become one summary, with the added code", async () => {
    const lib = path.join(root.fsPath, "lib.ts");
    fs.writeFileSync(lib, "export const version = 1;\n"); // a new file: announced as created
    await waitFor("lib.ts created", (m) => m.event_type === "file_created" && m.file === "lib.ts");
    const before = outsideEdits().length;
    fs.appendFileSync(lib, FN("double"));                                // 4 lines
    fs.appendFileSync(path.join(root.fsPath, ".gitignore"), "dist/\n");  // 1 line, against git's copy
    await waitFor("one outside_edit", () => outsideEdits().length > before, 15000);
    const msg = outsideEdits()[before];
    assert.deepStrictEqual([...msg.modified_files].sort(), [".gitignore", "lib.ts"]);
    assert.strictEqual(msg.lines_added, 5);
    assert.ok(msg.code_snippet.includes("export function double"), msg.code_snippet);
    await sleep(3500);
    assert.strictEqual(outsideEdits().length, before + 1, "reported more than once");
  });

  await check("an outside change to an open file with unsaved edits is reported", async () => {
    const doc = await vscode.workspace.openTextDocument(file("generated.ts"));
    const editor = await vscode.window.showTextDocument(doc);
    await editor.edit((e) => e.insert(new vscode.Position(0, 0), "// "));
    assert.ok(doc.isDirty);
    const before = outsideEdits().length;
    fs.appendFileSync(doc.uri.fsPath, FN("triple"));
    await waitFor("outside_edit for generated.ts", () => outsideEdits().slice(before).some(
      (m) => m.modified_files.includes("generated.ts")), 15000);
  });

  await check("a safe save (temp file renamed over the real one) reports the change, not the temp file", async () => {
    const target = path.join(root.fsPath, "app_atomic.ts");
    fs.writeFileSync(target, "export const a = 1;\n");
    await waitFor("app_atomic.ts created", (m) => m.event_type === "file_created" && m.file === "app_atomic.ts");
    const before = messages().length;
    const tmp = target + ".tmp.20436.1d21946322ce";
    fs.writeFileSync(tmp, fs.readFileSync(target, "utf8") + FN("refund"));
    fs.renameSync(tmp, target);
    await waitFor("outside_edit for app_atomic.ts", (m) => m.event_type === "outside_edit"
      && m.modified_files.includes("app_atomic.ts"), 15000);
    await sleep(2500);
    const tmpNews = messages().slice(before).filter((m) => (m.file || "").includes(".tmp."));
    assert.strictEqual(tmpNews.length, 0, "announced the temp file: " + JSON.stringify(tmpNews));
  });

  await check("saving a file in VS Code is not reported as an outside change", async () => {
    const doc = await vscode.workspace.openTextDocument(file("lib.ts"));
    const editor = await vscode.window.showTextDocument(doc);
    await editor.edit((e) => e.insert(new vscode.Position(0, 0), "// saved from the editor\n"));
    const before = outsideEdits().length;
    await doc.save();
    await sleep(4500);
    assert.strictEqual(outsideEdits().length, before);
  });

  console.log("\n[e2e] Results:\n" + results.map((r) => "[e2e]   " + r).join("\n"));
  const failed = results.filter((r) => r.startsWith("✘"));
  if (failed.length) throw new Error(`${failed.length} of ${results.length} checks failed`);
};
