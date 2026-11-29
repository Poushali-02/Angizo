/**
 * angizo-extension/src/cat-mood.ts
 *
 * What Angizo is doing, as one of the cat's states, worked out here in the extension from
 * the backend's messages. The panel used to work it out, so the floating cat only moved
 * while the panel existed; now the panel can stay closed. The floating cat, the panel's cat
 * and the status bar item all show this one state.
 *
 * Most important first: error, listening, speaking, waiting (for a yes), thinking, idle.
 */

export type CatState = "idle" | "listening" | "thinking" | "speaking" | "waiting" | "error";

type Msg = { type?: string; state?: string; status?: string; channel?: string; speaking?: boolean };

export class CatMood {
  private listening = false;
  private transcribing = false;
  private pending = false;       // a command is being worked on (from its ack to the answer)
  private waiting = false;       // a yes/no question is open
  private backendSpeaking = false;
  private panelSpeaking = false;
  private errorUntil = 0;
  private errorTimer: ReturnType<typeof setTimeout> | undefined;
  private last: CatState = "idle";
  private readonly listeners: Array<(state: CatState) => void> = [];

  get state(): CatState {
    return this.last;
  }

  onChange(listener: (state: CatState) => void): void {
    this.listeners.push(listener);
  }

  /** A message from the backend. */
  fromBackend(msg: Msg): void {
    switch (msg.type) {
      case "mic_status":
        this.listening = msg.state === "recording";
        this.transcribing = msg.state === "transcribing";
        break;
      case "ack":
        this.pending = true;
        break;
      case "confirmation_request":
        this.pending = false;
        this.waiting = true;
        break;
      case "action_result":
        this.pending = false;
        this.waiting = false;
        if (msg.status === "failure" || msg.status === "error") this.flashError();
        break;
      case "audio_narration":
        if (msg.channel !== "agent_continuation") this.pending = false;
        break;
      case "speech_status":
        this.backendSpeaking = !!msg.speaking;
        break;
    }
    this.update();
  }

  /** The mic key was pressed: show it at once, before the backend confirms. */
  micToggled(listening: boolean): void {
    this.listening = listening;
    this.update();
  }

  /** A typed command went out. */
  commandSent(): void {
    this.pending = true;
    this.update();
  }

  /** Alt+Y or Alt+N answered the question. */
  answered(): void {
    this.waiting = false;
    this.update();
  }

  /** The panel started or stopped playing the voice (when the backend can't). */
  panelSpeech(on: boolean): void {
    this.panelSpeaking = on;
    this.update();
  }

  /** The backend went away: nothing it started is going on any more. */
  disconnected(): void {
    this.listening = this.transcribing = this.pending = this.waiting = this.backendSpeaking = false;
    this.update();
  }

  flashError(ms = 1600): void {
    this.errorUntil = Date.now() + ms;
    if (this.errorTimer) clearTimeout(this.errorTimer);
    this.errorTimer = setTimeout(() => this.update(), ms + 20);
    this.update();
  }

  dispose(): void {
    if (this.errorTimer) clearTimeout(this.errorTimer);
  }

  private compute(): CatState {
    if (Date.now() < this.errorUntil) return "error";
    if (this.listening) return "listening";
    if (this.backendSpeaking || this.panelSpeaking) return "speaking";
    if (this.waiting) return "waiting";
    if (this.transcribing || this.pending) return "thinking";
    return "idle";
  }

  private update(): void {
    const state = this.compute();
    if (state === this.last) return;
    this.last = state;
    for (const listener of this.listeners) listener(state);
  }
}
