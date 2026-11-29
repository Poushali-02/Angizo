/**
 * angizo-extension/src/angizo-view.ts
 *
 * The Angizo panel as a view in the right (secondary) sidebar, instead of an editor tab.
 *
 * The backend plays Angizo's voice (backend/api/voice_router.py), so the panel stays closed
 * until the user opens it (Ctrl+Alt+P, a right-click on the floating cat, or the status bar):
 *   - messages sent before the webview's script is ready are queued and delivered once it says
 *     "webview_ready" (nothing is lost while it loads, or while the panel was never opened);
 *   - a router can take a message elsewhere first: beeps and spoken lines go to the backend;
 *   - only when the panel has to play something itself (the backend can't, or isn't running)
 *     does ensureResolved() create it, handing focus straight back to the editor;
 *   - retainContextWhenHidden keeps it (and any audio) alive when the sidebar is closed.
 */

import * as vscode from "vscode";

const MAX_QUEUED = 100;

/** True if the webview has to play this message's sound itself. */
export function needsPanelAudio(message: unknown): boolean {
  const m = message as { type?: string; payload?: { type?: string; audio_base64?: string; audio_stream?: string } };
  if (!m || typeof m !== "object") return false;
  if (m.type === "play_earcon" || m.type === "speak_text" || m.type === "backend_down") return true;
  if (m.type !== "backend_message" || !m.payload) return false;
  const p = m.payload;
  return !!p.audio_base64 || !!p.audio_stream || p.type === "audio_chunk";
}

export class AngizoView implements vscode.WebviewViewProvider, vscode.Disposable {
  static readonly viewId = "angizo.view";

  private view: vscode.WebviewView | undefined;
  private ready = false;
  private queue: unknown[] = [];
  private resolving: Promise<void> | undefined;
  private router: ((message: unknown) => boolean) | undefined;
  private readonly states = new Map<string, unknown>(); // latest of each, sent first on every load
  private readonly received = new vscode.EventEmitter<any>();
  private readonly disposables: vscode.Disposable[] = [this.received];

  /** Messages from the webview (except the internal "webview_ready"). */
  readonly onDidReceiveMessage = this.received.event;

  constructor(
    private readonly renderHtml: (webview: vscode.Webview) => string,
    private readonly localResourceRoots: vscode.Uri[]
  ) {}

  get isResolved(): boolean {
    return !!this.view;
  }

  get isReady(): boolean {
    return this.ready;
  }

  /** True while the panel is on screen. */
  get visible(): boolean {
    return !!this.view && this.view.visible;
  }

  /** `route` sees every message first; returning true means it was handled elsewhere. */
  setRouter(route: (message: unknown) => boolean): void {
    this.router = route;
  }

  resolveWebviewView(view: vscode.WebviewView): void {
    this.view = view;
    this.ready = false;
    view.webview.options = { enableScripts: true, localResourceRoots: this.localResourceRoots };
    this.disposables.push(
      view.webview.onDidReceiveMessage((msg) => {
        if (msg && msg.type === "webview_ready") {
          this.ready = true;
          for (const state of this.states.values()) void view.webview.postMessage(state);
          this.flush();
          return;
        }
        this.received.fire(msg);
      }),
      view.onDidDispose(() => {
        this.view = undefined;
        this.ready = false;
      })
    );
    view.webview.html = this.renderHtml(view.webview);
  }

  /**
   * A state the webview must always know (who speaks, the cat's state): kept, and sent again
   * first whenever the webview loads, so it can't be lost from the queue or arrive late.
   */
  postState(key: string, message: unknown): void {
    this.states.set(key, message);
    if (this.view && this.ready) void this.view.webview.postMessage(message);
  }

  /** Send a message to the webview, or queue it until the webview is ready. */
  postMessage(message: unknown): void {
    if (this.router && this.router(message)) return;
    if (this.view && this.ready) {
      void this.view.webview.postMessage(message);
      return;
    }
    const m = message as { type?: string; earconType?: string };
    // A progress tick is only useful live; don't replay a backlog of them.
    if (m && m.type === "play_earcon" && m.earconType === "tick") return;
    this.queue.push(message);
    if (this.queue.length > MAX_QUEUED) this.queue.shift();
    // Open the panel only if it must play this itself; otherwise it waits for the user
    if (needsPanelAudio(message)) void this.ensureResolved();
  }

  /** Create the view if it doesn't exist yet, without leaving focus in it. */
  ensureResolved(): Promise<void> {
    if (this.view) return Promise.resolve();
    if (!this.resolving) {
      this.resolving = (async () => {
        const hadEditor = !!vscode.window.activeTextEditor;
        try {
          await vscode.commands.executeCommand(`${AngizoView.viewId}.focus`);
        } finally {
          if (hadEditor) {
            await vscode.commands.executeCommand("workbench.action.focusActiveEditorGroup");
          }
          this.resolving = undefined;
        }
      })();
    }
    return this.resolving;
  }

  /** Show the sidebar view (the user asked for it, so focus may move there). */
  async reveal(preserveFocus: boolean): Promise<void> {
    if (this.view) {
      this.view.show(preserveFocus);
    } else if (preserveFocus) {
      await this.ensureResolved();
    } else {
      await vscode.commands.executeCommand(`${AngizoView.viewId}.focus`);
    }
  }

  private flush(): void {
    const pending = this.queue;
    this.queue = [];
    for (const message of pending) void this.view?.webview.postMessage(message);
  }

  dispose(): void {
    for (const d of this.disposables) d.dispose();
    this.disposables.length = 0;
  }
}
