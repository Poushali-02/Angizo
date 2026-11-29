/**
 * angizo-extension/src/voice-mode.ts
 *
 * Who speaks for this window: the backend (on the computer's speaker) or the panel.
 * Exactly one, agreed with the backend on every connection (backend/api/voice_router.py):
 *
 *   this window -> {"type": "hello", "protocol": 2, "client": "angizo-vscode", "version": "0.3.0",
 *                   "voice": "backend" | "panel"}      (the angizo.voiceOutput setting)
 *   backend     -> {"type": "hello_ack", "voice": "backend" | "panel", "reason": "..."}
 *
 * Modes:
 *   "unknown"  connected, no answer yet: nothing is spoken twice because nothing that would
 *              need a voice decision is sent until the answer comes (see takes()).
 *   "backend"  the backend speaks; beeps and short lines the extension wants said go to it.
 *   "panel"    the panel speaks: when the backend agreed so, when there is no backend at all
 *              (it can still say "the backend is not running"), or with an older backend
 *              that never answers hello and never speaks.
 *
 * A backend from before this agreement (Angizo 0.2) answers hello with "Unknown message type"
 * but marks every message "voice": "backend" and speaks itself: that counts as "backend".
 */

import { EventEmitter } from "events";
import { AngizoWsClient } from "./ws-client";

export type VoiceMode = "unknown" | "backend" | "panel";

export const PROTOCOL = 2;
/** No hello_ack this long after connecting: the backend predates the agreement */
const ACK_TIMEOUT_MS = 3000;

export class VoiceAgreement extends EventEmitter {
  private current: VoiceMode = "panel"; // no backend yet: only the panel can speak
  private ackTimer: ReturnType<typeof setTimeout> | undefined;
  private reason = "not connected";

  constructor(private readonly ws: AngizoWsClient, private readonly makeHello: () => Record<string, unknown>) {
    super();
    ws.setHello(makeHello());
    ws.on("connected", () => {
      this.set("unknown", "waiting for the backend's answer");
      this.waitForAck();
    });
    ws.on("message", (m: { type?: string; voice?: string; reason?: string }) => {
      if (!m) return;
      if (m.type === "hello_ack") {
        this.clearTimer();
        this.set(m.voice === "backend" ? "backend" : "panel", m.reason || "");
      } else if (this.current !== "backend" && m.voice === "backend") {
        this.clearTimer();
        this.set("backend", "a backend from before the agreement, which speaks itself");
      }
    });
    ws.on("disconnected", () => {
      this.clearTimer();
      this.set("panel", "the backend is not connected");
    });
  }

  get mode(): VoiceMode {
    return this.current;
  }

  get why(): string {
    return this.reason;
  }

  /** The angizo.voiceOutput setting changed: ask again. */
  refresh(): void {
    this.ws.setHello(this.makeHello());
    if (this.ws.isConnected) {
      this.set("unknown", "asked again after a settings change");
      this.waitForAck();
    }
  }

  onChange(listener: (mode: VoiceMode, reason: string) => void): void {
    this.on("change", listener);
  }

  dispose(): void {
    this.clearTimer();
    this.removeAllListeners();
  }

  private waitForAck(): void {
    this.clearTimer();
    this.ackTimer = setTimeout(() => {
      this.ackTimer = undefined;
      if (this.current === "unknown") this.set("panel", "the backend did not answer hello");
    }, ACK_TIMEOUT_MS);
  }

  private clearTimer(): void {
    if (this.ackTimer) clearTimeout(this.ackTimer);
    this.ackTimer = undefined;
  }

  private set(mode: VoiceMode, reason: string): void {
    this.reason = reason;
    if (mode === this.current) return;
    this.current = mode;
    console.log(`[voice] ${mode}: ${reason}`);
    this.emit("change", mode, reason);
  }
}
