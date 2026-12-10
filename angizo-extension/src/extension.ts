/**
 * angizo-extension/src/extension.ts
 *
 * VS Code extension activation and command registration.
 * Registers the Angizo sidebar view (right side, see angizo-view.ts) and wires up the bridge.
 *
 * Architecture (DESIGN.md / 01-architecture.md):
 *   - Webview captures audio via AudioWorklet → postMessage → extension host
 *   - Extension host owns the WebSocket to the backend
 *   - Webview NEVER opens a WebSocket directly
 */

import * as vscode from "vscode";
import * as fs from "fs";
import * as path from "path";
import { AngizoWsClient } from "./ws-client";
import { WebviewBridge } from "./webview-bridge";
import { AngizoView } from "./angizo-view";
import { CopilotWatcher, CopilotObserverEvent } from "./observer/copilot-watcher";
import { ManualWatcher, ManualSyntaxErrorEvent } from "./observer/manual-watcher";
import { TerminalWatcher, TerminalRuntimeErrorEvent } from "./observer/terminal-watcher";
import { ObserverEarcon } from "./observer/observer-earcon";
import { ObserverStatusBar } from "./observer/observer-status-bar";
import { ObserverHud } from "./observer/observer-hud";
import { CatOverlay, findPython } from "./cat-overlay";
import { CatMood } from "./cat-mood";
import { PROTOCOL, VoiceAgreement, VoiceMode } from "./voice-mode";
import { EditorContext } from "./editor-context";

let view: AngizoView | undefined;
let wsClient: AngizoWsClient | undefined;
let bridge: WebviewBridge | undefined;

// --- Copilot Observer modules (live for the full extension lifetime) ---
let copilotWatcher: CopilotWatcher | undefined;
let manualWatcher: ManualWatcher | undefined;
let terminalWatcher: TerminalWatcher | undefined;
let observerEarcon: ObserverEarcon | undefined;
let observerStatusBar: ObserverStatusBar | undefined;
let observerHud: ObserverHud | undefined;

/** What activate() returns; the end-to-end test reads it. */
export interface AngizoApi {
  readonly viewReady: boolean;
  readonly panelVisible: boolean;
  readonly voiceMode: string;
}

export function activate(context: vscode.ExtensionContext): AngizoApi {
  console.log("Angizo extension activating");
  vscode.window.showInformationMessage("Angizo is listening.");

  // Create persistent WebSocket client immediately on extension startup
  // Backend port: ANGIZO_WS_PORT (used by the end-to-end tests), then the angizo setting, then 7001
  const wsPort =
    process.env.ANGIZO_WS_PORT ||
    String(vscode.workspace.getConfiguration("angizo").get<number>("backendPort", 7001));
  wsClient = new AngizoWsClient(`ws://localhost:${wsPort}/ws/session`);
  const workspaceFolders = vscode.workspace.workspaceFolders;
  if (workspaceFolders && workspaceFolders.length > 0) {
    wsClient.setWorkspacePath(workspaceFolders[0].uri.fsPath);
  }

  // The panel lives in the right sidebar, not in an editor tab. It never pops open or takes
  // focus by itself: messages wait until the view is ready (it is created once at startup).
  const angizoView = new AngizoView(
    (webview) => getWebviewContent(webview, context),
    [
      vscode.Uri.file(path.join(context.extensionPath, "src", "webview")),
      vscode.Uri.file(path.join(context.extensionPath, "out", "webview")),
    ]
  );
  view = angizoView;
  context.subscriptions.push(
    angizoView,
    vscode.window.registerWebviewViewProvider(AngizoView.viewId, angizoView, {
      webviewOptions: { retainContextWhenHidden: true },
    })
  );
  bridge = new WebviewBridge(angizoView, wsClient);
  observerEarcon = new ObserverEarcon(angizoView);

  // --- The floating cat: a draggable window over VS Code (src/cat-overlay.ts) ---
  const CAT_HIDDEN_KEY = "angizo.catHidden";
  const catOverlay = new CatOverlay(context.extensionPath, findPython);
  context.subscriptions.push(catOverlay);
  const catWanted = () =>
    vscode.workspace.getConfiguration("angizo").get<boolean>("floatingCat", true) &&
    !context.globalState.get<boolean>(CAT_HIDDEN_KEY, false);
  const syncCat = () => {
    const on = catWanted() ? catOverlay.start() : (catOverlay.stop(), false);
    // While the cat floats, the panel does not show a second one
    angizoView.postState("floating_cat", { type: "floating_cat", on });
  };
  syncCat();
  catOverlay.onClick(() => void vscode.commands.executeCommand("angizo.toggleMic"));
  catOverlay.onPanelRequest(() => void vscode.commands.executeCommand("angizo.togglePanel"));

  // --- What Angizo is doing (src/cat-mood.ts): one state for the floating cat, the panel and
  // the status bar, worked out here so it is right even while the panel is closed ---
  const mood = new CatMood();
  const statusItem = vscode.window.createStatusBarItem(vscode.StatusBarAlignment.Right, 100);
  statusItem.command = "angizo.togglePanel";
  const STATUS: Record<string, [string, string]> = {
    idle: ["$(circle-outline)", "ready"],
    listening: ["$(mic-filled)", "listening"],
    thinking: ["$(loading~spin)", "thinking"],
    speaking: ["$(unmute)", "speaking"],
    waiting: ["$(question)", "waiting for your yes or no"],
    error: ["$(error)", "something went wrong"],
  };
  const showMood = (state: string) => {
    const [icon, words] = STATUS[state] || STATUS.idle;
    const speaking = state === "speaking";
    statusItem.text = `${icon} Angizo`;
    // While it talks, a click stops it (Escape or Ctrl+Alt+S too); otherwise it shows the panel
    statusItem.command = speaking ? "angizo.stopSpeaking" : "angizo.togglePanel";
    statusItem.tooltip = speaking
      ? "Angizo is speaking. Click, or press Escape or Ctrl+Alt+S, to stop it."
      : `Angizo is ${words}. Click or press Ctrl+Alt+P to show or hide its panel.`;
    statusItem.accessibilityInformation = {
      label: speaking ? "Angizo is speaking. Stop speaking." : `Angizo is ${words}. Show or hide the panel.`,
    };
    void vscode.commands.executeCommand("setContext", "angizo.speaking", speaking);
  };
  showMood("idle");
  statusItem.show();
  mood.onChange((state) => {
    catOverlay.setState(state);
    angizoView.postState("cat_state", { type: "cat_state", state });
    showMood(state);
  });
  wsClient.on("message", (msg) => mood.fromBackend(msg));
  wsClient.on("disconnected", () => mood.disconnected());
  context.subscriptions.push(
    statusItem,
    new vscode.Disposable(() => mood.dispose()),
    angizoView.onDidReceiveMessage((msg: { type?: string }) => {
      // The panel plays the voice only when the backend can't
      if (msg && msg.type === "speech_start") mood.panelSpeech(true);
      else if (msg && msg.type === "speech_done") mood.panelSpeech(false);
      else if (msg && msg.type === "confirm_response") mood.answered();
      else if (msg && msg.type === "stop_speaking") void vscode.commands.executeCommand("angizo.stopSpeaking");
      // The panel's "Say it again" button: the backend (or the panel) says the line again
      else if (msg && msg.type === "say_again" && typeof (msg as { text?: unknown }).text === "string") {
        angizoView.postMessage({ type: "speak_text", text: (msg as { text: string }).text });
      }
    }),
    // The cat belongs to this VS Code window: it hides while another app is in front
    vscode.window.onDidChangeWindowState((e) => catOverlay.setVisible(e.focused)),
    vscode.window.onDidChangeActiveColorTheme(() => catOverlay.followTheme()),
    vscode.workspace.onDidChangeConfiguration((e) => {
      if (e.affectsConfiguration("angizo.floatingCat")) syncCat();
    }),
    vscode.commands.registerCommand("angizo.toggleFloatingCat", async () => {
      await context.globalState.update(CAT_HIDDEN_KEY, catOverlay.running);
      syncCat();
    }),
    vscode.commands.registerCommand("angizo.resetCatPosition", () => {
      if (!catOverlay.running) syncCat();
      catOverlay.toCorner();
    })
  );
  // --- Who speaks: the backend or the panel, agreed with the backend (src/voice-mode.ts) ---
  // Exactly one voice. While the backend speaks, the beeps and short lines the extension wants
  // said go to it, and the panel stays silent; while the panel speaks, they go to the panel.
  // Until the backend has answered, such lines wait, so none is said twice or lost.
  const voiceSetting = () =>
    vscode.workspace.getConfiguration("angizo").get<string>("voiceOutput", "backend") === "panel" ? "panel" : "backend";
  const voice = new VoiceAgreement(wsClient, () => ({
    type: "hello",
    protocol: PROTOCOL,
    client: "angizo-vscode",
    version: String(context.extension.packageJSON.version ?? "?"),
    voice: voiceSetting(),
  }));
  const waiting: unknown[] = []; // lines asked for before the backend answered
  const deliver = (message: unknown): boolean => {
    const m = message as { type?: string; earconType?: string; text?: string };
    if (voice.mode === "backend" && wsClient?.isConnected) {
      if (m.type === "play_earcon") wsClient.notify({ type: "earcon", name: m.earconType });
      else if (m.type === "speak_text") wsClient.notify({ type: "say", text: m.text });
      return true;
    }
    return false; // the panel says it
  };
  const showVoice = (mode: VoiceMode) => angizoView.postState("voice_mode", { type: "voice_mode", mode });
  showVoice(voice.mode);
  voice.onChange((mode) => {
    showVoice(mode);
    if (mode === "unknown") return;
    for (const message of waiting.splice(0)) if (!deliver(message)) angizoView.postMessage(message);
  });
  angizoView.setRouter((message) => {
    const m = message as { type?: string };
    if (!m) return false;
    if (m.type === "stop_speech") {
      if (voice.mode === "backend") wsClient?.notify({ type: "stop_speech" });
      waiting.length = 0;
      return false; // the panel stops too
    }
    if (m.type !== "play_earcon" && m.type !== "speak_text") return false;
    if (voice.mode === "unknown") {
      if (m.type === "speak_text") waiting.push(message); // a beep is only useful now; a sentence can wait
      return true;
    }
    return deliver(message);
  });
  // What the editor shows goes to the backend, so questions about "this function" or "this
  // error" are answered from the screen; it also answers the backend's symbol lookups.
  context.subscriptions.push(new EditorContext(wsClient));
  context.subscriptions.push(
    new vscode.Disposable(() => voice.dispose()),
    vscode.workspace.onDidChangeConfiguration((e) => {
      if (e.affectsConfiguration("angizo.voiceOutput")) voice.refresh();
    })
  );

  // --- The panel: closed until asked for (Ctrl+Alt+P, right-click on the cat, the status bar) ---
  async function togglePanel(): Promise<void> {
    if (angizoView.visible) {
      await vscode.commands.executeCommand("workbench.action.closeAuxiliaryBar");
    } else {
      await angizoView.reveal(true);
    }
  }
  context.subscriptions.push(vscode.commands.registerCommand("angizo.togglePanel", togglePanel));

  /** Push-to-talk: start listening, or stop and send what was said. Also cuts off any speech. */
  let micOn = false;
  wsClient.on("message", (msg: { type?: string; state?: string }) => {
    if (msg && msg.type === "mic_status") micOn = msg.state === "recording";
  });
  /** The mic needs the backend: say so out loud, show it on the cat, and offer to start it. */
  function reportBackendDown(): void {
    mood.flashError(6000);
    angizoView.postMessage({ type: "backend_down" });
    void vscode.window
      .showWarningMessage("Angizo: the backend is not running, so the mic cannot record.", "Start Backend")
      .then((choice) => {
        if (choice === "Start Backend") void startBackend();
      });
  }

  /** Runs the backend in a terminal. The WebSocket client reconnects to it by itself. */
  async function startBackend(): Promise<void> {
    const settings = vscode.workspace.getConfiguration("angizo");
    let dir = settings.get<string>("backendPath", "");
    if (!dir || !fs.existsSync(path.join(dir, "main.py"))) {
      const picked = await vscode.window.showOpenDialog({
        canSelectFolders: true,
        canSelectFiles: false,
        openLabel: "Use this backend folder",
        title: "Choose Angizo's backend folder (the one with main.py)",
      });
      if (!picked || !picked[0]) return;
      dir = picked[0].fsPath;
      if (!fs.existsSync(path.join(dir, "main.py"))) {
        void vscode.window.showErrorMessage("Angizo: that folder has no main.py.");
        return;
      }
      await settings.update("backendPath", dir, vscode.ConfigurationTarget.Global);
    }
    const venvPython = path.join(dir, ".venv", process.platform === "win32" ? "Scripts\\python.exe" : "bin/python");
    const python = fs.existsSync(venvPython) ? `& "${venvPython}"` : "python";
    const terminal = vscode.window.createTerminal({ name: "Angizo backend", cwd: dir });
    terminal.show(true);
    terminal.sendText(process.platform === "win32" ? `${python} main.py` : `${python.replace(/^& /, "")} main.py`);
  }
  context.subscriptions.push(vscode.commands.registerCommand("angizo.startBackend", () => startBackend()));

  function toggleMic(): void {
    if (!wsClient || !wsClient.isConnected) {
      reportBackendDown();
      return;
    }
    angizoView.postMessage({ type: "stop_speech" });
    angizoView.postMessage({ type: "mic_toggled", listening: !micOn });
    mood.micToggled(!micOn);
    wsClient.toggleBackendMic();
  }
  context.subscriptions.push(vscode.commands.registerCommand("angizo.toggleMic", toggleMic));

  // Stop: silence Angizo now, including the rest of the reply still on its way (the backend and
  // the panel both drop it); the next thing it says is heard as usual
  context.subscriptions.push(vscode.commands.registerCommand("angizo.stopSpeaking", () => {
    angizoView.postMessage({ type: "stop_speech" });
    mood.panelSpeech(false);
  }));

  // --- Hands-free hearing: the wake phrase, with no key to press ---
  // Off by default. Ctrl+Alt+H turns it on or off, and the choice is kept across restarts,
  // so during a pitch it stays off however often "Angizo" is said, until it is turned on again.
  const HEARING_KEY = "angizo.hearingOn";
  let hearingOn = context.globalState.get<boolean>(HEARING_KEY, false);
  let greeted = false;
  angizoView.postState("hearing", { type: "hearing_toggled", on: hearingOn }); // the panel's switch starts right
  const sayInPanel = (text: string) => angizoView.postMessage({ type: "speak_text", text });

  // Hands-free listens in one window at a time (the backend stops it in the others): the one
  // you're working in. It follows you when you switch windows.
  const listenHere = () => {
    if (hearingOn && vscode.window.state.focused && wsClient?.isConnected) {
      wsClient.notify({ type: "hands_free", enabled: true });
    }
  };
  context.subscriptions.push(vscode.window.onDidChangeWindowState((e) => {
    if (e.focused) listenHere();
  }));
  wsClient.on("connected", () => {
    // A restarted backend forgets hands-free mode: turn it back on if it was on (in this window
    // only if it's the one in front, so a window in the background doesn't take the mic)
    listenHere();
    const wantsGreeting = vscode.workspace.getConfiguration("angizo").get<boolean>("greeting", true);
    if (!greeted && wantsGreeting) {
      greeted = true; // once per VS Code window, not on every reconnect
      wsClient?.notify({ type: "greet", hearing_on: hearingOn });
    }
  });
  wsClient.on("message", (msg: { type?: string; state?: string; detail?: string }) => {
    if (msg && msg.type === "hearing_status" && msg.state === "unavailable") {
      sayInPanel(`Hands-free hearing is not available: ${msg.detail || "unknown reason"}. Push to talk still works.`);
    }
  });

  async function toggleHearing(): Promise<void> {
    hearingOn = !hearingOn;
    await context.globalState.update(HEARING_KEY, hearingOn);
    // A floating "Hands-free on/off" badge for about a second (in the status bar if there is no cat)
    if (!catOverlay.badge(hearingOn)) {
      vscode.window.setStatusBarMessage(`$(${hearingOn ? "unmute" : "mute"}) Angizo hands-free ${hearingOn ? "on" : "off"}`, 1500);
    }
    angizoView.postState("hearing", { type: "hearing_toggled", on: hearingOn });
    if (!wsClient || !wsClient.isConnected) {
      sayInPanel(hearingOn ? "Hearing will turn on when the backend starts." : "Hearing off.");
      return;
    }
    wsClient.notify({ type: "hands_free", enabled: hearingOn });
    sayInPanel(hearingOn ? "Hearing on." : "Hearing off. I won't hear anything until you turn it back on.");
  }
  context.subscriptions.push(vscode.commands.registerCommand("angizo.toggleHearing", toggleHearing));

  context.subscriptions.push(
    vscode.commands.registerCommand("angizo.showPanel", () => angizoView.reveal(false)),
    // Memory (backend/tools/memory.py): what was said and noticed in this project, kept across
    // restarts so "commit those" or "explain that error" make sense. This deletes it.
    vscode.commands.registerCommand("angizo.forgetMemory", async () => {
      const choice = await vscode.window.showWarningMessage(
        "Forget everything Angizo remembers about this project? This can't be undone.",
        { modal: true },
        "Forget"
      );
      if (choice !== "Forget") return;
      if (!wsClient || !wsClient.isConnected) {
        void vscode.window.showWarningMessage("Angizo: the backend is not running, so nothing was forgotten.");
        return;
      }
      wsClient.notify({ type: "forget_memory" });
    })
  );

  // --- Start Voice Input command ---
  const startCmd = vscode.commands.registerCommand(
    "angizo.startVoiceInput",
    () => {
      void angizoView.reveal(true);
      if (!micOn) toggleMic();
    }
  );

  // --- Run a Command: type a request without the panel's text box ---
  // From the Command Palette it asks in an input box (screen-reader friendly); scripts and
  // the demo pass the text directly: executeCommand("angizo.runCommand", "review my diff").
  const runCommandCmd = vscode.commands.registerCommand(
    "angizo.runCommand",
    async (text?: string) => {
      const command =
        typeof text === "string" && text.trim()
          ? text.trim()
          : (await vscode.window.showInputBox({
              prompt: "What should Angizo do?",
              placeHolder: "e.g. review my diff, commit my changes, push my branch",
            }))?.trim();
      if (!command) return;
      angizoView.postMessage({ type: "stop_speech" });
      angizoView.postMessage({ type: "command_sent", text: command });
      mood.commandSent();
      wsClient?.sendTextCommand(command);
    }
  );
  context.subscriptions.push(runCommandCmd);

  // --- Stop Voice Input command ---
  const stopCmd = vscode.commands.registerCommand(
    "angizo.stopVoiceInput",
    () => {
      wsClient?.stopBackendMic();
    }
  );

  // --- Confirm Action command ---
  const confirmCmd = vscode.commands.registerCommand(
    "angizo.confirm",
    () => {
      if (wsClient && wsClient.isConnected) {
        wsClient.sendConfirmResponse(true);
        mood.answered();
        vscode.window.showInformationMessage("Angizo: Action confirmed");
      } else {
        vscode.window.showWarningMessage("Angizo: WebSocket is not connected");
      }
    }
  );

  // --- Cancel Action command ---
  const cancelCmd = vscode.commands.registerCommand(
    "angizo.cancel",
    () => {
      if (wsClient && wsClient.isConnected) {
        wsClient.sendConfirmResponse(false);
        mood.answered();
        vscode.window.showInformationMessage("Angizo: Action cancelled");
      } else {
        vscode.window.showWarningMessage("Angizo: WebSocket is not connected");
      }
    }
  );

  // --- Toggle Manual Coding Stream command ---
  const toggleManualStreamCmd = vscode.commands.registerCommand(
    "angizo.toggleManualStream",
    () => {
      if (manualWatcher) {
        const newState = !manualWatcher.isEnabled();
        manualWatcher.setEnabled(newState);
        terminalWatcher?.setEnabled(newState);
        vscode.window.showInformationMessage(
          `Angizo: Manual Coding Stream ${newState ? "ENABLED ⚡" : "DISABLED ⏸️"}`
        );
      }
    }
  );

  context.subscriptions.push(startCmd, stopCmd, confirmCmd, cancelCmd, toggleManualStreamCmd);

  // ─── Copilot Observer ────────────────────────────────────────────────────
  // Observer starts watching immediately (does not require the webview panel)
  observerStatusBar = new ObserverStatusBar();
  observerHud = new ObserverHud();

  // ─── Manual Coding Streamer & Error Interceptors ─────────────────────────
  manualWatcher = new ManualWatcher((event: ManualSyntaxErrorEvent) => {
    const currentPanel = angizoView;
    if (event.isResolved) {
      observerEarcon?.play("complete", currentPanel);
      observerStatusBar?.setComplete(0, 0, event.file, "Manual");
      observerHud?.clearInlineError();
      observerHud?.show(`Angizo: Syntax error resolved in ${event.file}`);
      observerHud?.scheduleHide();
    } else {
      observerEarcon?.play("error", currentPanel);
      observerStatusBar?.setError(event.errorCount, "Manual");
      observerHud?.showInlineError(event.line);
      observerHud?.show(`Angizo extension found error: Syntax error detected in ${event.file}`);
    }
  }, wsClient);
  manualWatcher.activate(context);

  terminalWatcher = new TerminalWatcher((event: TerminalRuntimeErrorEvent) => {
    const currentPanel = angizoView;
    observerEarcon?.play("error", currentPanel);
    observerStatusBar?.setError(1, "Runtime");
    observerHud?.show(`Angizo Intercept: Runtime ${event.errorName} in ${event.file}`);
  }, wsClient);
  terminalWatcher.activate(context);

  /** Routes CopilotObserverEvents to earcon, HUD, status bar, and webview */
  function handleObserverEvent(event: CopilotObserverEvent): void {
    const currentPanel = angizoView;

    switch (event.type) {
      case "copilot_start": {
        const shortName = event.file ? event.file.split(/[\\/]/).pop() : "file";
        observerEarcon?.play("start", currentPanel);
        observerEarcon?.startTick(currentPanel);
        observerStatusBar?.setGenerating(event.file || "unknown file");
        observerHud?.show(`Angizo Observer: Copilot generating in ${event.file}... `);
        currentPanel.postMessage({
          type: "observer_status",
          state: "generating",
          file: event.file,
        });
        break;
      }
      case "copilot_complete": {
        const lines = event.linesAdded ?? 0;
        observerEarcon?.stopTick();
        observerEarcon?.play("complete", currentPanel);
        observerStatusBar?.setComplete(
          lines,
          event.errorCount ?? 0,
          event.file ?? "unknown"
        );
        observerHud?.show(`Angizo Observer: ${lines} lines added`);
        observerHud?.scheduleHide();
        currentPanel.postMessage({
          type: "observer_status",
          state: "complete",
          linesAdded: lines,
          file: event.file,
        });
        break;
      }
      case "file_created": {
        observerEarcon?.play("start", currentPanel);
        observerStatusBar?.setGenerating(`New file: ${event.file}`);
        observerHud?.show(
          `Angizo Observer: New file ${event.file}`
        );
        observerHud?.scheduleHide();
        currentPanel.postMessage({
          type: "observer_status",
          state: "file_created",
          file: event.file,
        });
        break;
      }
      case "outside_edit": {
        const files = event.modifiedFiles ?? [];
        const lines = event.linesAdded ?? 0;
        observerEarcon?.play("complete", currentPanel);
        observerStatusBar?.setComplete(lines, event.errorCount ?? 0, files.join(", "), "outside");
        observerHud?.show(
          `Angizo Observer: changed outside the editor: ${files.length === 1 ? files[0] : files.length + " files"}`
        );
        observerHud?.scheduleHide();
        break;
      }
      case "dependency_updated": {
        observerEarcon?.play("tick", currentPanel);
        observerStatusBar?.setGenerating(`Dependency updated: ${event.dependencyFile}`);
        observerHud?.show(`Angizo Observer: Dependency file updated — ${event.dependencyFile}`);
        observerHud?.scheduleHide();
        break;
      }
      case "diagnostic_result": {
        if ((event.errorCount ?? 0) > 0) {
          observerEarcon?.play("error", currentPanel);
          observerStatusBar?.setError(event.errorCount ?? 0);
        } else {
          observerStatusBar?.setComplete(0, 0, event.file ?? "");
        }
        break;
      }
    }
  }

  copilotWatcher = new CopilotWatcher(handleObserverEvent, wsClient);
  copilotWatcher.activate(context);

  // --- Toggle Observer command ---
  const toggleObserverCmd = vscode.commands.registerCommand(
    "angizo.toggleObserver",
    () => {
      if (!copilotWatcher || !observerEarcon || !observerStatusBar) return;
      const nowMuted = !copilotWatcher.isMuted();
      copilotWatcher.setMuted(nowMuted);
      observerEarcon.setMuted(nowMuted);
      if (nowMuted) {
        observerStatusBar.setMuted();
        observerHud?.hide();
        vscode.window.showInformationMessage("Angizo Observer: Muted");
      } else {
        observerStatusBar.setIdle();
        vscode.window.showInformationMessage("Angizo Observer: Active");
      }
    }
  );

  // --- Announce Observer Status command (Screen Reader Hotkey Ctrl+Shift+S) ---
  const announceStatusCmd = vscode.commands.registerCommand(
    "angizo.announceStatus",
    () => {
      if (!observerStatusBar) return;
      const label = observerStatusBar.getAccessibleLabel();
      vscode.window.showInformationMessage(`Angizo: ${label}`);
      angizoView.postMessage({ type: "speak_text", text: label });
    }
  );

  context.subscriptions.push(toggleObserverCmd, announceStatusCmd);

  // Guard .env file access for screen-reader (blind/low-vision) users
  function checkEnvAccess(editor: vscode.TextEditor | undefined) {
    if (editor && editor.document) {
      const fileName = editor.document.fileName;
      if (fileName.endsWith(".env") || fileName.split(/[\\/]/).pop() === ".env") {
        const config = vscode.workspace.getConfiguration("angizo");
        const simulateBlindMode = config.get<boolean>("simulateBlindMode", false);
        const isScreenReaderActive = simulateBlindMode || (vscode.env as any).accessibilitySupport === 3;
        if (isScreenReaderActive) {
          angizoView.postMessage({
            type: "speak_text",
            text: "Warning: You are trying to access a dot env file containing sensitive credentials. Do you want to open it? Press Alt+Y to confirm or Alt+N to reject.",
          });
          vscode.window.showWarningMessage(
            "Warning: You are trying to access a .env file containing sensitive credentials. Do you want to open it? Press Alt+Y to confirm or Alt+N to reject.",
            "Yes",
            "No"
          ).then(selection => {
            if (selection !== "Yes") {
              vscode.commands.executeCommand("workbench.action.closeActiveEditor");
            }
          });
        }
      }
    }
  }

  const editorListener = vscode.window.onDidChangeActiveTextEditor(editor => {
    checkEnvAccess(editor);
  });
  context.subscriptions.push(editorListener);
  checkEnvAccess(vscode.window.activeTextEditor);

  context.subscriptions.push(observerStatusBar, observerHud);

  return {
    get viewReady() {
      return angizoView.isReady;
    },
    get panelVisible() {
      return angizoView.visible;
    },
    get voiceMode() {
      return voice.mode;
    },
  };
}

export function deactivate() {
  wsClient?.close();
  bridge?.dispose();
  view?.dispose();
  copilotWatcher?.dispose();
  observerEarcon?.dispose();
  observerStatusBar?.dispose();
  observerHud?.dispose();
}

/**
 * Generates the webview HTML content with proper CSP and nonces.
 *
 * CSP allows:
 *   - Scripts from the webview's own origin (nonce-gated)
 *   - blob: URIs for AudioWorklet module loading
 *   - Media (microphone) capture
 */
function getWebviewContent(
  webview: vscode.Webview,
  context: vscode.ExtensionContext
): string {
  const nonce = getNonce();

  // URI for the pcm-processor.js AudioWorklet module
  const processorUri = webview.asWebviewUri(
    vscode.Uri.file(
      path.join(context.extensionPath, "src", "webview", "pcm-processor.js")
    )
  );

  // URI for the main webview client script
  const mainScriptUri = webview.asWebviewUri(
    vscode.Uri.file(
      path.join(context.extensionPath, "src", "webview", "main.js")
    )
  );

  return /* html */ `<!DOCTYPE html>

<html lang="en">

<head>

  <meta charset="UTF-8">

  <meta
    name="viewport"
    content="width=device-width, initial-scale=1.0"
  >

  <meta
    http-equiv="Content-Security-Policy"
    content="
      default-src 'none';

      script-src
        'nonce-${nonce}'
        ${webview.cspSource}
        'unsafe-eval';

      style-src
        ${webview.cspSource}
        'unsafe-inline'
        https://fonts.googleapis.com;

      img-src
        ${webview.cspSource}
        https:
        data:;

      font-src
        ${webview.cspSource}
        https://fonts.gstatic.com;

      media-src
        *
        blob:
        data:;

      worker-src
        blob:
        ${webview.cspSource};
    "
  >

  <title>Angizo</title>


  <style>
    /* ===== The panel: what Angizo is doing, drawn like the cat (thick rounded outlines).
       Every colour comes from the VS Code theme, so light, dark and high contrast all work. ===== */
    *, *::before, *::after { box-sizing: border-box; }
    :root {
      --ink: var(--vscode-foreground);
      --muted: var(--vscode-descriptionForeground);
      --paper: var(--vscode-sideBar-background, var(--vscode-editor-background));
      --soft: var(--vscode-editorWidget-background, var(--vscode-input-background));
      --warn: var(--vscode-editorWarning-foreground, #cca700);
      --bad: var(--vscode-errorForeground, #f48771);
      --good: var(--vscode-testing-iconPassed, #73c991);
      --line: 2px solid var(--ink);
    }
    html, body { margin: 0; padding: 0; }
    body {
      background: var(--paper);
      color: var(--ink);
      font-family: var(--vscode-font-family);
      font-size: var(--vscode-font-size, 13px);
      line-height: 1.45;
      overflow-x: hidden;
    }
    .board { display: flex; flex-direction: column; gap: 10px; padding: 12px; height: 100vh; }
    .board > * { flex-shrink: 0; }
    .board > .events { flex: 1 1 auto; }
    .sr-only { position: absolute; width: 1px; height: 1px; overflow: hidden; clip: rect(0 0 0 0); white-space: nowrap; }
    kbd {
      font-family: var(--vscode-editor-font-family, monospace);
      font-size: 0.85em;
      border: 1.5px solid currentColor;
      border-radius: 5px;
      padding: 0 4px;
      white-space: nowrap;
    }
    button { font: inherit; color: inherit; cursor: pointer; }
    button:focus-visible, .event:focus-visible, summary:focus-visible, input:focus-visible {
      outline: 2px solid var(--vscode-focusBorder);
      outline-offset: 2px;
    }

    /* Now: the cat (hidden while it floats over the editor) and what it is doing */
    .now { display: flex; align-items: center; gap: 12px; }
    .now .cat-stage { flex-shrink: 0; padding: 0; }
    body.floating-cat .now .cat-stage { display: none; }
    .now-text { min-width: 0; }
    .label { font-size: 11px; letter-spacing: 0.4px; color: var(--muted); }
    .now-state { font-size: 18px; font-weight: 600; line-height: 1.25; }
    .now-hint { font-size: 12px; color: var(--muted); margin-top: 2px; }

    /* What Angizo is saying, live, for people around who can't hear it */
    .saying {
      border: var(--line);
      border-radius: 14px;
      border-top-left-radius: 4px;
      padding: 8px 11px;
    }
    .saying[hidden] { display: none; }
    .saying .stop { margin-left: auto; font: inherit; font-size: 11px; padding: 1px 8px; cursor: pointer;
      color: var(--vscode-button-foreground); background: var(--vscode-button-background);
      border: 1px solid var(--vscode-button-border, transparent); border-radius: 3px; }
    .saying .stop:hover { background: var(--vscode-button-hoverBackground); }
    .saying .stop[hidden] { display: none; }
    .saying .label { display: flex; align-items: center; gap: 4px; margin-bottom: 2px; }

    /* The yes/no question: the only coloured box */
    .ask {
      border: 2px solid var(--warn);
      border-radius: 14px;
      padding: 9px 11px;
      background: color-mix(in srgb, var(--warn) 14%, var(--paper));
    }
    .ask-title { font-weight: 600; color: var(--warn); margin: 0 0 8px; }
    .btns { display: flex; gap: 8px; flex-wrap: wrap; }
    .btn {
      border: var(--line);
      border-radius: 10px;
      padding: 3px 10px;
      font-weight: 600;
      background: transparent;
    }
    .btn.yes { background: var(--ink); color: var(--paper); }

    .observer { font-size: 12px; color: var(--muted); padding: 0 2px; }

    /* What it noticed: events, newest at the bottom */
    .sect {
      font-size: 11px;
      font-weight: 400;
      letter-spacing: 0.4px;
      color: var(--muted);
      margin: 2px 0 0;
      padding-bottom: 3px;
      border-bottom: var(--line);
    }
    .events { list-style: none; margin: 0; padding: 0; flex: 1; overflow-y: auto; min-height: 80px; }
    .events:empty::before {
      content: "Nothing yet. Errors, Copilot's edits and git actions show up here.";
      display: block;
      color: var(--muted);
      font-size: 12px;
      padding: 8px 2px;
    }
    .event {
      display: flex;
      align-items: flex-start;
      gap: 9px;
      padding: 7px 2px;
      border-bottom: 1.5px dashed color-mix(in srgb, var(--muted) 45%, transparent);
    }
    .event .icon {
      width: 26px;
      height: 26px;
      border: var(--line);
      border-radius: 8px;
      display: flex;
      align-items: center;
      justify-content: center;
      flex-shrink: 0;
    }
    .event .body { flex: 1; min-width: 0; overflow-wrap: anywhere; }
    .event .who { font-weight: 600; }
    .event .when { font-size: 11px; color: var(--muted); }
    .event.error .icon, .event.error .who { color: var(--bad); border-color: var(--bad); }
    .event.you { opacity: 0.85; }
    .event.system { color: var(--muted); }
    .event.system .icon { border-color: var(--muted); }
    .replay {
      background: transparent;
      border: none;
      color: var(--muted);
      padding: 4px;
      border-radius: 6px;
    }
    .replay:hover { color: var(--ink); }

    /* Switches */
    .controls {
      border-top: var(--line);
      padding-top: 8px;
      display: flex;
      flex-direction: column;
      gap: 8px;
    }
    .row { display: flex; align-items: center; justify-content: space-between; gap: 8px; }
    .switch {
      width: 32px;
      height: 18px;
      border: var(--line);
      border-radius: 10px;
      position: relative;
      background: transparent;
      padding: 0;
      flex-shrink: 0;
    }
    .switch::after {
      content: "";
      position: absolute;
      top: 2px;
      left: 2px;
      width: 10px;
      height: 10px;
      border-radius: 50%;
      background: var(--ink);
    }
    .switch[aria-checked="true"] { background: var(--ink); }
    .switch[aria-checked="true"]::after { left: 16px; background: var(--paper); }
    .switch.unavailable { opacity: 0.5; }
    .mic-btn {
      display: inline-flex;
      align-items: center;
      gap: 6px;
      border: var(--line);
      border-radius: 12px;
      padding: 4px 10px;
      background: transparent;
    }
    .mic-btn.recording { background: var(--ink); color: var(--paper); }
    details.type summary {
      color: var(--vscode-textLink-foreground);
      cursor: pointer;
      font-size: 12px;
      width: max-content;
    }
    .input-row { display: flex; gap: 6px; margin-top: 6px; }
    .input-row input {
      flex: 1;
      min-width: 0;
      border: var(--line);
      border-radius: 12px;
      padding: 5px 10px;
      background: var(--vscode-input-background);
      color: var(--vscode-input-foreground);
      font: inherit;
    }
    .input-row button {
      border: var(--line);
      border-radius: 12px;
      padding: 4px 10px;
      background: transparent;
    }

    /* ===== The cat: shows what Angizo is doing. Decorative only (aria-hidden);
       every state is also spoken or played as an earcon. Same pose in every state:
       only the face, ears, paw, tail and the extras change. ===== */
    .cat-stage {
      display: flex;
      flex-direction: column;
      align-items: center;
      padding: 8px 0 2px;
    }
    .cat { width: 160px; height: 147px; overflow: visible; }
    @media (max-height: 640px) { .cat { width: 112px; height: 103px; } .cat-stage { padding-top: 4px; } }
    .cat * { transform-box: view-box; }
    .cat .ink { fill: none; stroke: var(--vscode-foreground, #ccc); stroke-width: 3.2; stroke-linecap: round; stroke-linejoin: round; }
    .cat .ink-fill { fill: var(--vscode-foreground, #ccc); }
    .cat .bubble { fill: var(--vscode-sideBar-background, #fff); stroke: var(--vscode-foreground, #ccc); stroke-width: 3.2; }
    .cat text { font-family: var(--vscode-font-family, "Segoe UI", sans-serif); font-weight: 800; }
    .cat .z1 { font-size: 18px; } .cat .z2 { font-size: 13px; }
    .cat .qmark { font-size: 20px; } .cat .bang { font-size: 40px; font-weight: 900; }
    .cat .purr { font-size: 12px; font-weight: 400; fill: var(--vscode-descriptionForeground, #999); }
    .cat .term text { font-family: Consolas, "Courier New", monospace; font-size: 12.5px; font-weight: 700; fill: #e6e6e6; }
    .cat .term .t-error { fill: #ff8a80; }

    /* Hidden unless a state shows them */
    .cat .tail-up, .cat .ears-down, .cat .eyes-open, .cat .eyes-closed, .cat .eyes-happy, .cat .eyes-up, .cat .eyes-wide,
    .cat .mouth-open, .cat .mouth-o, .cat .paw-up,
    .cat .x-zzz, .cat .x-listen, .cat .x-think, .cat .x-talk, .cat .x-wait, .cat .x-error,
    .cat .term text { display: none; }

    .cat .head { transform-origin: 120px 120px; transition: transform .3s ease; }
    .cat .ear-l { transform-origin: 90px 56px; }
    .cat .ear-r { transform-origin: 150px 56px; }
    .cat .tail-up { transform-origin: 178px 145px; }
    .cat .paw-up { transform-origin: 150px 140px; }
    .cat .mouth-open { transform-origin: 120px 103px; }
    .cat .breath { transform-origin: 120px 152px; }
    .cat-caption {
      margin-top: 2px;
      font-size: 11px;
      color: var(--vscode-descriptionForeground, #999);
      letter-spacing: .02em;
    }

    /* idle: asleep, ears down, slow breathing, z z floats up */
    .cat[data-state="idle"] .ears-down, .cat[data-state="idle"] .eyes-closed,
    .cat[data-state="idle"] .x-zzz, .cat[data-state="idle"] .t-idle { display: inline; }
    .cat[data-state="idle"] .ears-up { display: none; }
    .cat[data-state="idle"] .head { transform: rotate(-6deg); }
    .cat[data-state="idle"] .breath { animation: cat-breathe 3.2s ease-in-out infinite; }
    .cat[data-state="idle"] .x-zzz { animation: cat-float 2.8s ease-in-out infinite; }

    /* listening: eyes open, ears twitch, sound arcs pulse toward the headphones */
    .cat[data-state="listening"] .eyes-open, .cat[data-state="listening"] .x-listen,
    .cat[data-state="listening"] .t-listening { display: inline; }
    .cat[data-state="listening"] .ear-l { animation: cat-ear-l 1.4s ease-in-out infinite; }
    .cat[data-state="listening"] .ear-r { animation: cat-ear-r 1.4s ease-in-out infinite .2s; }
    .cat[data-state="listening"] .arc1 { animation: cat-pulse 1.2s ease-in-out infinite; }
    .cat[data-state="listening"] .arc2 { animation: cat-pulse 1.2s ease-in-out infinite .3s; }

    /* thinking: eyes look up, tail swishes, dots blink */
    .cat[data-state="thinking"] .eyes-up, .cat[data-state="thinking"] .tail-up,
    .cat[data-state="thinking"] .x-think, .cat[data-state="thinking"] .t-thinking { display: inline; }
    .cat[data-state="thinking"] .tail-down { display: none; }
    .cat[data-state="thinking"] .head { transform: rotate(5deg); }
    .cat[data-state="thinking"] .tail-up { animation: cat-swish .9s ease-in-out infinite alternate; }
    .cat[data-state="thinking"] .d1 { animation: cat-blink 1.2s infinite; }
    .cat[data-state="thinking"] .d2 { animation: cat-blink 1.2s infinite .2s; }
    .cat[data-state="thinking"] .d3 { animation: cat-blink 1.2s infinite .4s; }

    /* speaking: happy eyes, mouth moving, notes drift */
    .cat[data-state="speaking"] .eyes-happy, .cat[data-state="speaking"] .mouth-open,
    .cat[data-state="speaking"] .x-talk, .cat[data-state="speaking"] .t-speaking { display: inline; }
    .cat[data-state="speaking"] .mouth-w { display: none; }
    .cat[data-state="speaking"] .mouth-open { animation: cat-talk .26s ease-in-out infinite alternate; }
    .cat[data-state="speaking"] .note1 { animation: cat-float 2s ease-in-out infinite; }
    .cat[data-state="speaking"] .note2 { animation: cat-float 2s ease-in-out infinite .7s; }

    /* waiting for a yes: looks at you, paw waves, the ? bobs */
    .cat[data-state="waiting"] .eyes-open, .cat[data-state="waiting"] .paw-up,
    .cat[data-state="waiting"] .x-wait, .cat[data-state="waiting"] .t-waiting { display: inline; }
    .cat[data-state="waiting"] .paw-down { display: none; }
    .cat[data-state="waiting"] .paw-up { animation: cat-wave 1.3s ease-in-out infinite; }
    .cat[data-state="waiting"] .x-wait { animation: cat-bob 1.6s ease-in-out infinite; }

    /* error: wide eyes, worried brows, ears down, one startled hop, shock lines flash */
    .cat[data-state="error"] .eyes-wide, .cat[data-state="error"] .ears-down, .cat[data-state="error"] .mouth-o,
    .cat[data-state="error"] .x-error, .cat[data-state="error"] .t-error { display: inline; }
    .cat[data-state="error"] .ears-up, .cat[data-state="error"] .mouth-w, .cat[data-state="error"] .mic { display: none; }
    .cat[data-state="error"] .breath { animation: cat-hop .4s ease-out 1; }
    .cat[data-state="error"] .shock { animation: cat-blink .5s ease-in-out 3; }

    @keyframes cat-breathe { 0%,100% { transform: scale(1, 1); } 50% { transform: scale(1.012, 1.03); } }
    @keyframes cat-float { 0%,100% { opacity: .35; transform: translateY(3px); } 50% { opacity: 1; transform: translateY(-4px); } }
    @keyframes cat-ear-l { 0%,70%,100% { transform: rotate(0); } 80% { transform: rotate(-9deg); } }
    @keyframes cat-ear-r { 0%,70%,100% { transform: rotate(0); } 80% { transform: rotate(9deg); } }
    @keyframes cat-pulse { 0%,100% { opacity: .25; } 50% { opacity: 1; } }
    @keyframes cat-swish { from { transform: rotate(-10deg); } to { transform: rotate(8deg); } }
    @keyframes cat-blink { 0%,100% { opacity: .25; } 50% { opacity: 1; } }
    @keyframes cat-talk { from { transform: scaleY(.35); } to { transform: scaleY(1); } }
    @keyframes cat-wave { 0%,100% { transform: rotate(0); } 50% { transform: rotate(-10deg); } }
    @keyframes cat-bob { 0%,100% { transform: translateY(0); } 50% { transform: translateY(-4px); } }
    @keyframes cat-hop { 0% { transform: translateY(0); } 40% { transform: translateY(-10px); } 100% { transform: translateY(0); } }
    @media (prefers-reduced-motion: reduce) {
      .cat *, .cat { animation: none !important; transition: none !important; }
    }
    /* In the panel's "Now" row the cat is small, and its little screen says nothing */
    .now .cat { width: 84px; height: 77px; }
    .now .cat .term { display: none; }
  </style>
</head>
<body>
  <div class="board">

    <!-- Now: what Angizo is doing. The state line is announced to screen readers. -->
    <section class="now" aria-label="What Angizo is doing">
      <div class="cat-stage" aria-hidden="true">
      <svg id="cat" class="cat" data-state="idle" viewBox="0 0 240 220" focusable="false">
        <g class="breath">
          <!-- tail: resting, and raised (thinking) -->
          <g class="tail-down"><path d="M178 150 C206 152 222 132 214 112 C211 104 201 106 204 114 C208 128 198 138 178 138" fill="#d6d6d6" stroke="#1c1c1c" stroke-width="3.2" stroke-linejoin="round" stroke-linecap="round"/><path d="M209 118 l8 -2 M206 130 l8 3" stroke="#1c1c1c" stroke-width="3.2" stroke-linejoin="round" stroke-linecap="round"/></g>
          <g class="tail-up"><path d="M178 150 C204 146 212 120 200 100 C196 92 186 96 190 104 C198 120 192 134 176 136" fill="#d6d6d6" stroke="#1c1c1c" stroke-width="3.2" stroke-linejoin="round" stroke-linecap="round"/><path d="M196 112 l8 -3 M195 124 l9 0" stroke="#1c1c1c" stroke-width="3.2" stroke-linejoin="round" stroke-linecap="round"/></g>
          <!-- body -->
          <path d="M52 152 C52 120 84 110 120 110 C156 110 188 120 188 152 Z" fill="#d6d6d6" stroke="#1c1c1c" stroke-width="3.2" stroke-linejoin="round" stroke-linecap="round"/>
          <path d="M70 128 l10 6 M66 140 l11 3 M170 128 l-10 6 M174 140 l-11 3" stroke="#1c1c1c" stroke-width="3.2" stroke-linejoin="round" stroke-linecap="round"/>
          <!-- head -->
          <g class="head">
            <g class="ears-up">
              <g class="ear-l"><path d="M72 64 L80 18 L108 48 Z" fill="#d6d6d6" stroke="#1c1c1c" stroke-width="3.2" stroke-linejoin="round" stroke-linecap="round"/><path d="M80 56 L84 32 L99 49 Z" fill="#bcbcbc"/></g>
              <g class="ear-r"><path d="M132 48 L160 18 L168 64 Z" fill="#d6d6d6" stroke="#1c1c1c" stroke-width="3.2" stroke-linejoin="round" stroke-linecap="round"/><path d="M141 49 L156 32 L160 56 Z" fill="#bcbcbc"/></g>
            </g>
            <g class="ears-down"><path d="M70 70 L72 30 L104 52 Z" fill="#d6d6d6" stroke="#1c1c1c" stroke-width="3.2" stroke-linejoin="round" stroke-linecap="round"/><path d="M78 62 L79 40 L96 53 Z" fill="#bcbcbc"/><path d="M136 52 L168 30 L170 70 Z" fill="#d6d6d6" stroke="#1c1c1c" stroke-width="3.2" stroke-linejoin="round" stroke-linecap="round"/><path d="M144 53 L161 40 L162 62 Z" fill="#bcbcbc"/></g>
            <ellipse cx="120" cy="88" rx="54" ry="44" fill="#d6d6d6" stroke="#1c1c1c" stroke-width="3.2" stroke-linejoin="round" stroke-linecap="round"/>
            <path d="M110 46 v11 M120 44 v13 M130 46 v11" stroke="#1c1c1c" stroke-width="3.2" stroke-linejoin="round" stroke-linecap="round"/>
            <ellipse cx="120" cy="104" rx="25" ry="15" fill="#f4f4f4"/>
            <ellipse cx="90" cy="100" rx="8" ry="4.6" fill="#b8b8b8"/><ellipse cx="150" cy="100" rx="8" ry="4.6" fill="#b8b8b8"/>
            <g class="eyes-open"><circle cx="102" cy="85" r="7" fill="#1c1c1c"/><circle cx="138" cy="85" r="7" fill="#1c1c1c"/><circle cx="104.5" cy="82" r="2.6" fill="#fff"/><circle cx="140.5" cy="82" r="2.6" fill="#fff"/></g>
            <g class="eyes-closed"><path d="M94 86 q8 6 16 0 M130 86 q8 6 16 0" fill="none" stroke="#1c1c1c" stroke-width="3.2" stroke-linejoin="round" stroke-linecap="round"/></g>
            <g class="eyes-happy"><path d="M94 88 q8 -9 16 0 M130 88 q8 -9 16 0" fill="none" stroke="#1c1c1c" stroke-width="3.2" stroke-linejoin="round" stroke-linecap="round"/></g>
            <g class="eyes-up"><circle cx="102" cy="84" r="6.5" fill="#1c1c1c"/><circle cx="138" cy="84" r="6.5" fill="#1c1c1c"/><circle cx="105" cy="80" r="2.4" fill="#fff"/><circle cx="141" cy="80" r="2.4" fill="#fff"/><path d="M95 72 l13 -2 M132 70 l13 2" fill="none" stroke="#1c1c1c" stroke-width="3.2" stroke-linejoin="round" stroke-linecap="round"/></g>
            <g class="eyes-wide"><circle cx="102" cy="84" r="9" fill="#fff" stroke="#1c1c1c" stroke-width="3.2" stroke-linejoin="round" stroke-linecap="round"/><circle cx="138" cy="84" r="9" fill="#fff" stroke="#1c1c1c" stroke-width="3.2" stroke-linejoin="round" stroke-linecap="round"/><circle cx="102" cy="85" r="4" fill="#1c1c1c"/><circle cx="138" cy="85" r="4" fill="#1c1c1c"/><path d="M92 73 l14 -5 M148 73 l-14 -5" fill="none" stroke="#1c1c1c" stroke-width="3.2" stroke-linejoin="round" stroke-linecap="round"/></g>
            <path d="M115 95 h10 l-5 5 z" fill="#1c1c1c" stroke="#1c1c1c" stroke-width="3.2" stroke-linejoin="round" stroke-linecap="round"/>
            <path class="mouth-w" d="M112 102 q4 5 8 0 q4 5 8 0" fill="none" stroke="#1c1c1c" stroke-width="3.2" stroke-linejoin="round" stroke-linecap="round"/>
            <path class="mouth-open" d="M113 103 q7 12 14 0 z" fill="#1c1c1c" stroke="#1c1c1c" stroke-width="3.2" stroke-linejoin="round" stroke-linecap="round"/>
            <ellipse class="mouth-o" cx="120" cy="107" rx="3.6" ry="4.4" fill="#1c1c1c"/>
            <!-- headphones -->
            <path d="M70 66 A54 50 0 0 1 170 66" fill="none" stroke="#1c1c1c" stroke-width="10" stroke-linecap="round"/>
            <path d="M70 66 A54 50 0 0 1 170 66" fill="none" stroke="#6e6e6e" stroke-width="4" stroke-linecap="round"/>
            <rect x="56" y="70" width="22" height="38" rx="10" fill="#2a2a2a" stroke="#1c1c1c" stroke-width="3.2" stroke-linejoin="round" stroke-linecap="round"/><rect x="61" y="77" width="9" height="24" rx="4.5" fill="#6e6e6e"/>
            <rect x="162" y="70" width="22" height="38" rx="10" fill="#2a2a2a" stroke="#1c1c1c" stroke-width="3.2" stroke-linejoin="round" stroke-linecap="round"/><rect x="170" y="77" width="9" height="24" rx="4.5" fill="#6e6e6e"/>
          </g>
          <!-- paws: both down, or the right one raised (waiting for a yes) -->
          <ellipse cx="104" cy="142" rx="12" ry="8.5" fill="#f4f4f4" stroke="#1c1c1c" stroke-width="3.2" stroke-linejoin="round" stroke-linecap="round"/><path d="M100 138 v6 M108 138 v6" stroke="#1c1c1c" stroke-width="3.2" stroke-linejoin="round" stroke-linecap="round"/>
          <g class="paw-down"><ellipse cx="136" cy="142" rx="12" ry="8.5" fill="#f4f4f4" stroke="#1c1c1c" stroke-width="3.2" stroke-linejoin="round" stroke-linecap="round"/><path d="M132 138 v6 M140 138 v6" stroke="#1c1c1c" stroke-width="3.2" stroke-linejoin="round" stroke-linecap="round"/></g>
          <g class="paw-up">
            <path d="M150 140 C158 124 170 112 182 104" fill="none" stroke="#1c1c1c" stroke-width="20" stroke-linecap="round"/>
            <path d="M150 140 C158 124 170 112 182 104" fill="none" stroke="#d6d6d6" stroke-width="13.6" stroke-linecap="round"/>
            <ellipse cx="186" cy="100" rx="11" ry="10" fill="#f4f4f4" stroke="#1c1c1c" stroke-width="3.2" stroke-linejoin="round" stroke-linecap="round"/><path d="M182 93 v5 M188 92 v5" stroke="#1c1c1c" stroke-width="3.2" stroke-linejoin="round" stroke-linecap="round"/>
          </g>
          <!-- mic -->
          <g class="mic"><path d="M120 130 v9" stroke="#1c1c1c" stroke-width="3.2" stroke-linejoin="round" stroke-linecap="round"/><rect x="113" y="114" width="14" height="18" rx="7" fill="#6e6e6e" stroke="#1c1c1c" stroke-width="3.2" stroke-linejoin="round" stroke-linecap="round"/><path d="M114 120 h12 M114 125 h12" stroke="#f4f4f4" stroke-width="1.6"/></g>
        </g>
        <!-- extras: drawn in the theme's text colour so they show on light and dark themes -->
        <g class="x-zzz"><text class="ink-fill z1" x="176" y="34">z</text><text class="ink-fill z2" x="192" y="20">z</text></g>
        <g class="x-listen"><path class="ink arc1" d="M44 76 q-8 13 0 26 M196 76 q8 13 0 26"/><path class="ink arc2" d="M34 70 q-12 19 0 38 M206 70 q12 19 0 38"/></g>
        <g class="x-think"><circle class="bubble" cx="200" cy="34" r="20"/><circle class="bubble" cx="180" cy="58" r="4"/><circle class="ink-fill d1" cx="191" cy="34" r="2.6"/><circle class="ink-fill d2" cx="200" cy="34" r="2.6"/><circle class="ink-fill d3" cx="209" cy="34" r="2.6"/><path class="ink" d="M216 98 l9 -6 M219 110 l10 -2"/></g>
        <g class="x-talk"><g class="note1"><path class="ink" d="M40 40 v-20 l14 -4 v20"/><ellipse class="ink-fill" cx="36" cy="40" rx="5" ry="4"/><ellipse class="ink-fill" cx="50" cy="36" rx="5" ry="4"/></g><g class="note2"><path class="ink" d="M200 36 v-18"/><ellipse class="ink-fill" cx="196" cy="36" rx="5" ry="4"/></g><text class="purr" x="186" y="58">purr~</text></g>
        <g class="x-wait"><circle class="bubble" cx="194" cy="36" r="17"/><circle class="bubble" cx="178" cy="58" r="3.5"/><text class="ink-fill qmark" x="188" y="43">?</text></g>
        <g class="x-error"><text class="ink-fill bang" x="190" y="52">!</text><path class="ink shock" d="M48 28 l10 10 M38 46 l13 3 M62 18 l2 13"/></g>
        <!-- terminal -->
        <rect x="30" y="150" width="180" height="62" rx="10" fill="#1e1e1e" stroke="#1c1c1c" stroke-width="3.2" stroke-linejoin="round" stroke-linecap="round"/>
        <circle cx="44" cy="161" r="3" fill="#ddd"/><circle cx="54" cy="161" r="3" fill="#999"/><circle cx="64" cy="161" r="3" fill="#666"/>
        <g class="term">
          <text class="t-idle" x="42" y="182">&gt; _</text>
          <text class="t-listening" x="42" y="182">&gt; listening…</text>
          <text class="t-thinking" x="42" y="182">&gt; thinking…</text>
          <text class="t-speaking" x="42" y="182">&gt; speaking</text>
          <text class="t-waiting" x="42" y="182">&gt; yes? Alt+Y / Alt+N</text>
          <text class="t-error" x="42" y="182">! something failed</text>
        </g>
        <rect x="42" y="191" width="96" height="5" rx="2.5" fill="#555"/><rect x="42" y="200" width="60" height="5" rx="2.5" fill="#555"/><rect x="106" y="200" width="26" height="5" rx="2.5" fill="#999"/>
      </svg>
      </div>
      <div class="now-text">
        <div class="label">Now</div>
        <div id="catCaption" class="now-state" role="status" aria-live="polite">Ready</div>
        <div id="catHint" class="now-hint">Ctrl+Alt+Space to talk</div>
      </div>
    </section>

    <!-- What Angizo is saying out loud (or said last) -->
    <section id="saying" class="saying" aria-label="What Angizo said" hidden>
      <div class="label"><span id="sayingLabel">Saying</span>
        <button id="stopBtn" class="stop" type="button" title="Stop speaking (Escape or Ctrl+Alt+S)" hidden>&#9632; Stop</button>
      </div>
      <div id="sayingText"></div>
    </section>

    <!-- The yes/no question, only while one is open -->
    <section id="confirmArea" class="ask" role="group" aria-labelledby="confirmPrompt" style="display: none">
      <p id="confirmPrompt" class="ask-title"></p>
      <div class="btns">
        <button id="yesBtn" class="btn yes" type="button">Yes <kbd>Alt+Y</kbd></button>
        <button id="noBtn" class="btn" type="button">No <kbd>Alt+N</kbd></button>
      </div>
    </section>

    <div id="observerStrip" class="observer" style="display: none"><span id="observerText"></span></div>

    <!-- What it noticed: one line per event, each can be said again -->
    <h2 class="sect" id="eventsTitle">What it noticed</h2>
    <ol id="log" class="events" role="log" aria-live="polite" aria-relevant="additions" aria-labelledby="eventsTitle" tabindex="0"></ol>

    <!-- Switches -->
    <section class="controls" aria-label="Controls">
      <div class="row">
        <span id="hearLabel">Hands-free: off</span>
        <button id="hearBtn" class="switch" type="button" role="switch" aria-checked="false"
          aria-label="Hands-free: off. Control Alt H switches it."></button>
      </div>
      <div class="row">
        <span>Talk</span>
        <button id="micBtn" class="mic-btn" type="button" aria-pressed="false"
          title="Start or stop listening (Ctrl+Alt+Space)" aria-label="Microphone: start or stop listening, Control Alt Space">
          <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 2a3 3 0 0 0-3 3v7a3 3 0 0 0 6 0V5a3 3 0 0 0-3-3z"/><path d="M19 10v2a7 7 0 0 1-14 0v-2"/><line x1="12" y1="19" x2="12" y2="22"/></svg>
          <kbd>Ctrl+Alt+Space</kbd>
        </button>
      </div>
      <details class="type">
        <summary>Type instead</summary>
        <div class="input-row">
          <input type="text" id="textInput" placeholder="review my diff" aria-label="Type a command for Angizo">
          <button id="sendBtn" type="button">Run</button>
        </div>
      </details>
      <div id="status" class="sr-only" aria-live="polite"></div>
    </section>

  </div>

  <script nonce="${nonce}">

    window.processorUri =
      "${processorUri.toString()}";

  </script>


  <script
    nonce="${nonce}"
    src="${mainScriptUri.toString()}"
  ></script>

</body>

</html>`;
}

function getNonce(): string {
  let text = "";
  const chars =
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789";
  for (let i = 0; i < 32; i++) {
    text += chars.charAt(Math.floor(Math.random() * chars.length));
  }
  return text;
}