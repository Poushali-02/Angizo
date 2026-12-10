/**
 * angizo-extension/src/editor-context.ts
 *
 * What the editor shows, sent to the backend as it changes, so "what does this function do?",
 * "why is this line red?" or "explain the selected code" are answered from what is on screen
 * (backend/tools/editor_bridge.py, backend/tools/code_agent.py):
 *
 *   {"type": "editor_context", "file": "backend/api/ws.py", "language": "python", "line": 120,
 *    "around": "105: ...\n106: ...", "selection": "...",
 *    "diagnostics": [{"line": 42, "severity": "error", "message": "..."}], "dirty": false,
 *    "can": ["symbols", "context"]}
 *
 * Sent at most every DEBOUNCE_MS while the cursor moves or the file changes, and once on every
 * connection. A secrets file (.env and the like) is named, never its content.
 *
 * It also answers the backend's questions about the code from VS Code's language servers:
 *   <- {"type": "editor_request", "id": 7, "op": "symbols", "query": "match_wake"}
 *   -> {"type": "editor_response", "id": 7, "result": [{"name", "kind", "file", "line", "container"}]}
 *   <- {"type": "editor_request", "id": 8, "op": "context"}
 *   -> {"type": "editor_response", "id": 8, "result": {...the snapshot, with "symbol": "VoiceRouter.negotiate"}}
 * The function around the cursor ("symbol") is only looked up when the backend asks (a question
 * is being answered): asking the language server after every keystroke delayed its own errors.
 */

import * as path from "path";
import * as vscode from "vscode";
import { AngizoWsClient } from "./ws-client";

const AROUND = 12;            // lines either side of the cursor
const MAX_SELECTION = 2000;   // characters of the selection
const MAX_DIAGNOSTICS = 10;
const DEBOUNCE_MS = 400;
const SYMBOL_TIMEOUT_MS = 1500;

export class EditorContext implements vscode.Disposable {
  private timer: ReturnType<typeof setTimeout> | undefined;
  private readonly disposables: vscode.Disposable[] = [];
  private symbolCache: { key: string; symbols: vscode.DocumentSymbol[] } | undefined;

  constructor(private readonly ws: AngizoWsClient) {
    const changed = () => this.schedule();
    this.disposables.push(
      vscode.window.onDidChangeActiveTextEditor(changed),
      vscode.window.onDidChangeTextEditorSelection((e) => {
        if (e.textEditor === vscode.window.activeTextEditor) changed();
      }),
      vscode.workspace.onDidChangeTextDocument((e) => {
        if (e.document === vscode.window.activeTextEditor?.document) changed();
      }),
      vscode.languages.onDidChangeDiagnostics((e) => {
        const active = vscode.window.activeTextEditor?.document.uri.toString();
        if (active && e.uris.some((u) => u.toString() === active)) changed();
      })
    );
    ws.on("connected", () => void this.sendNow());
    ws.on("message", (m: { type?: string; id?: number; op?: string; query?: string }) => {
      if (m && m.type === "editor_request") void this.answer(m);
    });
  }

  dispose(): void {
    if (this.timer) clearTimeout(this.timer);
    for (const d of this.disposables) d.dispose();
  }

  private schedule(): void {
    if (this.timer) clearTimeout(this.timer);
    this.timer = setTimeout(() => void this.sendNow(), DEBOUNCE_MS);
  }

  private async sendNow(): Promise<void> {
    if (!this.ws.isConnected) return;
    this.ws.notify(await this.snapshot());
  }

  /** The editor state, as the backend wants it; withSymbol adds the function around the cursor. */
  async snapshot(withSymbol = false): Promise<Record<string, unknown>> {
    const base: Record<string, unknown> = { type: "editor_context", can: ["symbols", "context"] };
    const editor = vscode.window.activeTextEditor;
    if (!editor || editor.document.uri.scheme !== "file") return base;
    const doc = editor.document;
    const file = vscode.workspace.asRelativePath(doc.uri, false).replace(/\\/g, "/");
    const name = path.basename(doc.fileName).toLowerCase();
    if (name.startsWith(".env") || name.endsWith(".env")) return { ...base, file, sensitive: true };

    const cursor = editor.selection.active;
    const lo = Math.max(0, cursor.line - AROUND);
    const hi = Math.min(doc.lineCount - 1, cursor.line + AROUND);
    const around: string[] = [];
    for (let n = lo; n <= hi; n++) around.push(`${n + 1}: ${doc.lineAt(n).text}`);
    const diagnostics = vscode.languages
      .getDiagnostics(doc.uri)
      .filter((d) => d.severity <= vscode.DiagnosticSeverity.Warning)
      .slice(0, MAX_DIAGNOSTICS)
      .map((d) => ({
        line: d.range.start.line + 1,
        severity: d.severity === vscode.DiagnosticSeverity.Error ? "error" : "warning",
        message: d.message,
      }));
    return {
      ...base,
      file,
      language: doc.languageId,
      line: cursor.line + 1,
      ...(withSymbol ? { symbol: await this.enclosingSymbol(doc, cursor) } : {}),
      around: around.join("\n"),
      selection: editor.selection.isEmpty ? "" : doc.getText(editor.selection).slice(0, MAX_SELECTION),
      diagnostics,
      dirty: doc.isDirty,
    };
  }

  /** "VoiceRouter.negotiate": the innermost symbol around the cursor, from the language server. */
  private async enclosingSymbol(doc: vscode.TextDocument, at: vscode.Position): Promise<string> {
    const key = `${doc.uri.toString()}@${doc.version}`;
    let symbols = this.symbolCache?.key === key ? this.symbolCache.symbols : undefined;
    if (!symbols) {
      symbols = (await withTimeout(
        vscode.commands.executeCommand<vscode.DocumentSymbol[]>("vscode.executeDocumentSymbolProvider", doc.uri),
        SYMBOL_TIMEOUT_MS
      )) ?? [];
      this.symbolCache = { key, symbols };
    }
    const chain: string[] = [];
    let level: vscode.DocumentSymbol[] = symbols.filter((s) => s && (s as vscode.DocumentSymbol).range);
    for (;;) {
      const inside = level.find((s) => s.range.contains(at));
      if (!inside) break;
      chain.push(inside.name);
      level = inside.children ?? [];
    }
    return chain.join(".");
  }

  /** An editor_request from the backend. */
  private async answer(m: { id?: number; op?: string; query?: string }): Promise<void> {
    let result: unknown = null;
    if (m.op === "context") {
      const { type: _type, can: _can, ...state } = await this.snapshot(true);
      result = state;
    } else if (m.op === "symbols" && m.query) {
      const found = (await withTimeout(
        vscode.commands.executeCommand<vscode.SymbolInformation[]>("vscode.executeWorkspaceSymbolProvider", m.query),
        SYMBOL_TIMEOUT_MS
      )) ?? [];
      result = found
        .filter((s) => s.location.uri.scheme === "file" && !/(^|[\\/])\.env/i.test(s.location.uri.fsPath))
        .slice(0, 50)
        .map((s) => ({
          name: s.name,
          kind: vscode.SymbolKind[s.kind]?.toLowerCase() ?? "symbol",
          file: vscode.workspace.asRelativePath(s.location.uri, false).replace(/\\/g, "/"),
          line: s.location.range.start.line + 1,
          container: s.containerName,
        }));
    }
    this.ws.notify({ type: "editor_response", id: m.id, result });
  }
}

function withTimeout<T>(work: Thenable<T>, ms: number): Promise<T | undefined> {
  return Promise.race([
    Promise.resolve(work).catch(() => undefined),
    new Promise<undefined>((resolve) => setTimeout(() => resolve(undefined), ms)),
  ]);
}
