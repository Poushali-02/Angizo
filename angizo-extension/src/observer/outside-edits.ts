/**
 * angizo-extension/src/observer/outside-edits.ts
 *
 * Changes made to files by something outside the editor: Claude Code, an AI agent, a script,
 * or git. Such a tool writes straight to disk, so VS Code shows nothing for it unless the
 * file is open (then the editor reloads it, and CopilotWatcher sees the new text arrive).
 *
 * This watches the disk instead. A saved change counts when the file is not open in VS Code,
 * or is open with unsaved edits (VS Code then keeps the user's version and shows nothing).
 * Changes are gathered while the tool keeps writing; when it has been quiet for a moment,
 * they go to the backend as one "outside_edit" event: which files, how many lines were
 * added and removed, and the added lines themselves, so Angizo can say what changed.
 *
 * To count lines it keeps the last text it saw of each file: when it was opened or saved in
 * VS Code, created, or last changed. For a file it has never seen, the "before" is its last
 * committed version (git show HEAD:file), or empty if git doesn't know it.
 */

import * as cp from "child_process";
import * as fs from "fs";
import * as path from "path";
import * as vscode from "vscode";

/** Quiet this long (no more writes) before the batch is reported */
export const OUTSIDE_QUIET_MS = 2500;
/** Bigger files are not read (generated bundles, data) */
const MAX_FILE_BYTES = 512 * 1024;
const MAX_SNIPPET_CHARS = 2000;

export interface OutsideEditBatch {
  files: string[];
  linesAdded: number;
  linesRemoved: number;
  snippet: string;
}

/** Lines in `after` that weren't in `before` (as a multiset), and how many of `before`'s are gone. */
export function lineChanges(before: string, after: string): { added: string[]; removed: number } {
  const left = new Map<string, number>();
  for (const line of before.split(/\r?\n/)) {
    if (line.trim()) left.set(line, (left.get(line) ?? 0) + 1);
  }
  const added: string[] = [];
  for (const line of after.split(/\r?\n/)) {
    if (!line.trim()) continue;
    const n = left.get(line) ?? 0;
    if (n > 0) left.set(line, n - 1);
    else added.push(line);
  }
  let removed = 0;
  for (const n of left.values()) removed += n;
  return { added, removed };
}

type Pending = { added: string[]; removed: number };

export class OutsideEdits implements vscode.Disposable {
  private readonly seen = new Map<string, string>();     // relative path -> last text read
  private readonly pending = new Map<string, Pending>(); // relative path -> changes not yet reported
  private timer: ReturnType<typeof setTimeout> | undefined;
  private readonly busy = new Set<string>();             // files being read right now

  constructor(private readonly report: (batch: OutsideEditBatch) => void) {}

  /** A file opened in VS Code with no unsaved edits: what is on disk now is the baseline. */
  opened(doc: vscode.TextDocument): void {
    if (doc.uri.scheme === "file" && !doc.isDirty) this.seen.set(vscode.workspace.asRelativePath(doc.uri.fsPath), doc.getText());
  }

  /** True if this file's text has been seen (opened, saved, created or changed). */
  knows(rel: string): boolean {
    return this.seen.has(rel);
  }

  /** Drop what was seen of a file, so its next change is counted from its last commit. */
  forget(rel: string): void {
    this.seen.delete(rel);
  }

  /** True if git has a committed version of the file (it is not new). */
  async wasCommitted(uri: vscode.Uri): Promise<boolean> {
    return (await committedText(uri.fsPath, true)) !== "";
  }

  /** A file the editor knows was just created: its text is the baseline for later changes. */
  remember(uri: vscode.Uri): void {
    const rel = vscode.workspace.asRelativePath(uri.fsPath);
    const text = readText(uri.fsPath);
    if (text !== undefined) this.seen.set(rel, text);
  }

  /**
   * The file changed on disk. justCreated: it appeared a moment ago, so this is its first
   * text (reported as a new file), unless a later write has changed it since.
   */
  async changed(uri: vscode.Uri, justCreated = false): Promise<void> {
    if (uri.scheme !== "file") return;
    const rel = vscode.workspace.asRelativePath(uri.fsPath);
    if (!this.fromOutside(uri)) {
      // Saved in VS Code, or reloaded into a saved editor: not ours to report, but it is
      // the file's text now, so the next outside change is counted from here
      this.remember(uri);
      return;
    }
    if (justCreated && !this.seen.has(rel)) {
      this.remember(uri);
      return;
    }
    if (this.busy.has(rel)) return;
    this.busy.add(rel);
    try {
      const after = readText(uri.fsPath);
      if (after === undefined) return;
      const before = this.seen.has(rel) ? this.seen.get(rel)! : await committedText(uri.fsPath);
      this.seen.set(rel, after);
      const { added, removed } = lineChanges(before, after);
      if (!added.length && !removed) return; // saved again with the same text
      const p = this.pending.get(rel) ?? { added: [], removed: 0 };
      p.added.push(...added);
      p.removed += removed;
      this.pending.set(rel, p);
      if (this.timer) clearTimeout(this.timer);
      this.timer = setTimeout(() => this.flush(), OUTSIDE_QUIET_MS);
    } finally {
      this.busy.delete(rel);
    }
  }

  /** Report what has gathered now (also used when the quiet timer ends). */
  flush(): void {
    if (this.timer) clearTimeout(this.timer);
    this.timer = undefined;
    if (!this.pending.size) return;
    const files = [...this.pending.keys()];
    let linesAdded = 0;
    let linesRemoved = 0;
    const parts: string[] = [];
    for (const [file, p] of this.pending) {
      linesAdded += p.added.length;
      linesRemoved += p.removed;
      if (p.added.length) parts.push(`// ${file}\n${p.added.join("\n")}`);
    }
    this.pending.clear();
    this.report({ files, linesAdded, linesRemoved, snippet: parts.join("\n").slice(0, MAX_SNIPPET_CHARS) });
  }

  dispose(): void {
    if (this.timer) clearTimeout(this.timer);
  }

  /**
   * Did something other than this editor write it? An open, saved document is reloaded by
   * VS Code (CopilotWatcher reports that), and VS Code's own saves leave it open and saved.
   */
  private fromOutside(uri: vscode.Uri): boolean {
    const doc = vscode.workspace.textDocuments.find((d) => d.uri.fsPath === uri.fsPath);
    return !doc || doc.isDirty;
  }
}

function readText(file: string): string | undefined {
  try {
    const stat = fs.statSync(file);
    if (!stat.isFile() || stat.size > MAX_FILE_BYTES) return undefined;
    const text = fs.readFileSync(file, "utf8");
    return text.includes("\u0000") ? undefined : text; // binary
  } catch {
    return undefined;
  }
}

/** The file as last committed, or "" if git doesn't know it (with `exists`: "yes" if it does). */
function committedText(file: string, exists = false): Promise<string> {
  return new Promise((resolve) => {
    const dir = path.dirname(file);
    cp.execFile("git", ["rev-parse", "--show-toplevel"], { cwd: dir, windowsHide: true }, (err, top) => {
      if (err) return resolve("");
      const rel = path.relative(top.trim(), file).split(path.sep).join("/");
      cp.execFile("git", ["show", `HEAD:${rel}`], { cwd: dir, windowsHide: true, maxBuffer: MAX_FILE_BYTES * 2 },
        (err2, out) => resolve(err2 ? "" : exists ? "yes" : out));
    });
  });
}
