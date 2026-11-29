/**
 * angizo-extension/src/cat-overlay.ts
 *
 * The floating cat: overlay/cat_overlay.py, a small see-through window on top of VS Code
 * that can be dragged anywhere. VS Code extensions cannot draw over the editor, so it is a
 * separate Python/Tk window, driven over stdin (see that file for the commands).
 *
 * It mirrors the panel's cat state, follows the colour theme, shows the hands-free badge,
 * hides while VS Code is not the focused window, a click on it works like the mic key, and a
 * right-click shows or hides the panel.
 * Windows only for now; elsewhere start() returns false and the panel's cat is used.
 */

import * as cp from "child_process";
import * as fs from "fs";
import * as path from "path";
import * as vscode from "vscode";

import type { CatState } from "./cat-mood";

export type { CatState };

export class CatOverlay implements vscode.Disposable {
  private proc: cp.ChildProcess | undefined;
  private buffer = "";
  private state: CatState = "idle";
  private visible = true;
  private stopping = false;
  private readonly clickHandlers: Array<() => void> = [];
  private readonly panelHandlers: Array<() => void> = [];

  constructor(private readonly extensionPath: string, private readonly findPython: () => string | undefined) {}

  get running(): boolean {
    return !!this.proc && this.proc.exitCode === null;
  }

  onClick(handler: () => void): void {
    this.clickHandlers.push(handler);
  }

  /** A right-click on the cat: show or hide the panel. */
  onPanelRequest(handler: () => void): void {
    this.panelHandlers.push(handler);
  }

  /** Start the window. Returns false where it cannot run (not Windows, no Python, no frames). */
  start(): boolean {
    if (this.running) return true;
    if (process.platform !== "win32") return false;
    const python = this.findPython();
    const script = path.join(this.extensionPath, "overlay", "cat_overlay.py");
    const frames = path.join(this.extensionPath, "overlay", "frames");
    if (!python || !fs.existsSync(script) || !fs.existsSync(frames)) return false;

    this.stopping = false;
    const proc = cp.spawn(python, [script, frames, themeName()], { windowsHide: true, stdio: ["pipe", "pipe", "pipe"] });
    this.proc = proc;
    proc.stdout?.on("data", (chunk: Buffer) => this.onOutput(chunk.toString()));
    proc.stderr?.on("data", (chunk: Buffer) => console.warn("[cat-overlay]", chunk.toString().trim()));
    proc.on("error", (err) => {
      console.warn("[cat-overlay] could not start:", err.message);
      this.proc = undefined;
    });
    proc.on("exit", (code) => {
      if (this.proc === proc) this.proc = undefined;
      if (!this.stopping && code) console.warn(`[cat-overlay] exited with ${code}`);
    });
    // The window starts as the panel's cat is now, and hidden if VS Code is not in front
    this.send(`state ${this.state}`);
    if (!this.visible || !vscode.window.state.focused) this.send("hide");
    return true;
  }

  setState(state: CatState): void {
    this.state = state;
    this.send(`state ${state}`);
  }

  setVisible(visible: boolean): void {
    if (visible === this.visible) return;
    this.visible = visible;
    this.send(visible ? "show" : "hide");
  }

  /** "Hands-free on/off" above the cat for about a second. */
  badge(on: boolean): boolean {
    return this.send(`badge ${on ? "on" : "off"}`);
  }

  followTheme(): void {
    this.send(`theme ${themeName()}`);
  }

  toCorner(): void {
    this.send("corner");
  }

  stop(): void {
    if (!this.proc) return;
    this.stopping = true;
    this.send("quit");
    const proc = this.proc;
    setTimeout(() => { if (proc.exitCode === null) proc.kill(); }, 1500);
    this.proc = undefined;
  }

  dispose(): void {
    this.stop();
  }

  private send(line: string): boolean {
    if (!this.proc || !this.proc.stdin || this.proc.stdin.destroyed) return false;
    try {
      this.proc.stdin.write(line + "\n");
      return true;
    } catch {
      return false;
    }
  }

  private onOutput(text: string): void {
    this.buffer += text;
    let newline: number;
    while ((newline = this.buffer.indexOf("\n")) >= 0) {
      const line = this.buffer.slice(0, newline).trim();
      this.buffer = this.buffer.slice(newline + 1);
      if (line === "click") this.clickHandlers.forEach((h) => h());
      else if (line === "panel") this.panelHandlers.forEach((h) => h());
    }
  }
}

function themeName(): "dark" | "light" {
  const kind = vscode.window.activeColorTheme.kind;
  return kind === vscode.ColorThemeKind.Light || kind === vscode.ColorThemeKind.HighContrastLight ? "light" : "dark";
}

/**
 * A Python that has Tk: the angizo.pythonPath setting, else the backend's venv (from the
 * angizo.backendPath setting, or a backend folder in the open workspace), else "python".
 */
export function findPython(): string | undefined {
  const settings = vscode.workspace.getConfiguration("angizo");
  const configured = settings.get<string>("pythonPath", "");
  if (configured) return configured;
  const venvPython = (dir: string) => path.join(dir, ".venv", "Scripts", "python.exe");
  const backend = settings.get<string>("backendPath", "");
  if (backend && fs.existsSync(venvPython(backend))) return venvPython(backend);
  for (const folder of vscode.workspace.workspaceFolders ?? []) {
    const candidate = path.join(folder.uri.fsPath, "backend");
    if (fs.existsSync(venvPython(candidate))) return venvPython(candidate);
  }
  return "python";
}
