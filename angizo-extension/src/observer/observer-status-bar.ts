/**
 * angizo-extension/src/observer/observer-status-bar.ts
 *
 * Accessible VS Code Status Bar item for the observer (Copilot, other AI tools, outside edits).
 *
 * Screen readers (NVDA, JAWS, VoiceOver) can read this on-demand
 * via standard shortcuts (Ctrl+Shift+S / Insert+F12).
 *
 * States:
 *   idle        - "$(pulse) Angizo Observer"
 *   generating  - "$(loading~spin) Code coming into {file}..."
 *   complete    - "$(check) {lines} lines added · {errors} errors"
 *   error       - "$(warning) Edit: {errors} errors introduced"
 *   muted       - "$(mute) Angizo Observer [Muted]"
 */

import * as vscode from "vscode";

export class ObserverStatusBar {
  private item: vscode.StatusBarItem;

  constructor() {
    this.item = vscode.window.createStatusBarItem(
      vscode.StatusBarAlignment.Left,
      100
    );
    this.item.command = "angizo.toggleObserver";
    this.item.tooltip = "Angizo Observer — click to toggle mute";
    this.setIdle();
    this.item.show();
  }

  setIdle(): void {
    this.item.text = "$(pulse) Angizo Observer";
    this.item.backgroundColor = undefined;
    this.item.accessibilityInformation = {
      label: "Angizo Observer idle",
      role: "button",
    };
  }

  setGenerating(fileName: string): void {
    this.item.text = `$(loading~spin) Code coming into ${this.shortName(fileName)}...`;
    this.item.backgroundColor = undefined;
    this.item.accessibilityInformation = {
      label: `Code is being written in ${fileName}`,
      role: "status",
    };
  }

  /**
   * An edit finished. source: "Edit" (code arrived in the editor, from Copilot or any AI
   * extension or a paste), "outside" (a tool outside the editor saved the files), or the
   * name of another observer ("Manual").
   */
  setComplete(linesAdded: number, errorCount: number, fileName: string, source: string = "Edit"): void {
    const errText = errorCount === 0
      ? "0 errors"
      : `${errorCount} error${errorCount > 1 ? "s" : ""}`;

    if (source === "Edit") {
      this.item.text = `$(check) ${linesAdded} lines added · ${errText}`;
    } else if (source === "outside") {
      this.item.text = `$(check) Changed outside: ${linesAdded} lines added · ${errText}`;
    } else {
      this.item.text = `$(check) ${source}: ${errText}`;
    }

    this.item.backgroundColor = errorCount > 0
      ? new vscode.ThemeColor("statusBarItem.warningBackground")
      : undefined;
    this.item.accessibilityInformation = {
      label: source === "Edit"
        ? `${linesAdded} lines added to ${fileName} with ${errText}`
        : source === "outside"
          ? `Changed outside the editor: ${linesAdded} lines added to ${fileName} with ${errText}`
          : `${source} finished in ${fileName} with ${errText}`,
      role: "status",
    };
  }

  setError(errorCount: number, source: string = "Edit"): void {
    const errorText = `${errorCount} error${errorCount > 1 ? "s" : ""}`;
    this.item.text = `$(warning) ${source}: ${errorText} introduced`;
    this.item.backgroundColor = new vscode.ThemeColor(
      "statusBarItem.warningBackground"
    );
    this.item.accessibilityInformation = {
      label: `Warning: ${source} introduced ${errorText}`,
      role: "status",
    };
  }

  setMuted(): void {
    this.item.text = "$(mute) Angizo Observer [Muted]";
    this.item.backgroundColor = undefined;
    this.item.accessibilityInformation = {
      label: "Angizo Observer is muted. Click to unmute.",
      role: "button",
    };
  }

  getAccessibleLabel(): string {
    return this.item.accessibilityInformation?.label || this.item.text.replace(/\$\([^\)]+\)\s*/g, "");
  }

  private shortName(filePath: string): string {
    return filePath.split(/[\\/]/).pop() || filePath;
  }

  dispose(): void {
    this.item.dispose();
  }
}
