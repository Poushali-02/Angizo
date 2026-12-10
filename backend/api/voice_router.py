"""
backend/api/voice_router.py

Who speaks for a session: the backend (on this computer's speaker) or the VS Code panel.
Exactly one of them, decided with the window when it connects, so Angizo is never heard twice.

The agreement (protocol 2):
  window  -> {"type": "hello", "protocol": 2, "client": "angizo-vscode", "version": "0.3.0",
              "voice": "backend" | "panel"}            (what the window would like)
  backend -> {"type": "hello_ack", "protocol": 2, "voice": "backend" | "panel", "reason": "..."}

A window that never says hello (any Angizo before 0.3.0) gets "panel": the backend plays
nothing and leaves the audio in its messages, as before. The backend speaks only when the
window asked for it, ANGIZO_VOICE allows it, the window runs on this computer (a backend on
a server can't reach the user's speakers), and a speaker can be opened. A window may say
hello again at any time (its setting changed); the backend then switches, stopping its own
voice first if it hands over to the panel.

While the backend speaks, everything sent goes through VoiceRouter.send_json:
  - audio in a message (audio_base64, or a Speko stream: audio_stream + audio_chunk) is
    played by the Speaker and taken out; the text still goes to VS Code. Audio it can't
    play (an MP3 from ElevenLabs, the last fallback) is left in for the panel;
  - the beeps are played here: mic on and off (from mic_status), and a tick every 1.8 s
    while a command is being worked on (from its ack until the answer);
  - "speech_status" messages say when Angizo starts and stops talking (the floating cat and
    hands-free use them);
  - Stop (stop_speech) stops the whole reply: a reply is spoken in two parts (its first
    sentence, then "rest_of_reply"), and a rest that arrives after Stop isn't played. The
    next thing Angizo says on its own (an ack, an answer, a notice) is played as usual.
While the panel speaks, messages pass through unchanged.
"""

import asyncio
import base64
import logging
from typing import Callable, Optional

from tools import voice_out
from tools.voice_out import Speaker

logger = logging.getLogger("angizo.voice")

PROTOCOL = 2
TICK_EVERY_S = 1.8
ANSWER_TYPES = {"action_result", "confirmation_request"}
BACKEND, PANEL = "backend", "panel"


class VoiceRouter:
    def __init__(self, ws, make_speaker: Optional[Callable[[], Optional[Speaker]]] = None):
        self._ws = ws
        self._make_speaker = make_speaker
        self.speaker: Optional[Speaker] = None
        self.mode = PANEL          # until the window says hello and the backend agrees
        self.client = "unknown (no hello)"
        self._streams: set[str] = set()
        self._mic_on = False
        self._ticker: Optional[asyncio.Task] = None
        self._hushed = False       # Stop was pressed: the rest of the current reply isn't played
        self._dropped: set[str] = set()  # streams of that rest, whose chunks are thrown away

    def __getattr__(self, name):
        return getattr(self._ws, name)  # receive_text, accept, client, ...

    @property
    def local(self) -> bool:
        """True while the backend is the voice."""
        return self.mode == BACKEND

    # ── The agreement ────────────────────────────────────────────────────────

    def negotiate(self, hello: dict, client_is_local: bool) -> dict:
        """Decide who speaks for this window; returns the hello_ack to send back."""
        self.client = f"{hello.get('client') or 'unknown client'} {hello.get('version') or '?'}"
        wanted = str(hello.get("voice") or PANEL).lower()
        if wanted != BACKEND:
            mode, reason = PANEL, "the window asked for the panel"
        elif not voice_out.wanted():
            mode, reason = PANEL, "ANGIZO_VOICE=panel on the backend"
        elif not client_is_local:
            mode, reason = PANEL, "the window is on another computer than the backend"
        else:
            if self.speaker is None and self._make_speaker is not None:
                self.speaker = self._make_speaker()
            if self.speaker is None:
                mode, reason = PANEL, "the backend found no speaker"
            else:
                mode, reason = BACKEND, "the backend plays it on this computer's speaker"
        if mode == PANEL and self.mode == BACKEND:
            self._hand_over()
        self.mode = mode
        logger.info(f"[Voice] {self.client}: the {mode} speaks ({reason})")
        return {"type": "hello_ack", "protocol": PROTOCOL, "voice": mode, "reason": reason}

    def _hand_over(self):
        """Stop the backend's voice before the panel takes over."""
        self._stop_ticking()
        self._streams.clear()
        if self.speaker is not None:
            self.speaker.stop()

    # ── Sending ──────────────────────────────────────────────────────────────

    async def send_json(self, msg: dict):
        out = self.route(msg)
        if out is not None:
            await self._ws.send_json(out)

    def route(self, msg: dict) -> Optional[dict]:
        """Play what is to be played here; return what still goes to VS Code (None: nothing)."""
        sp = self.speaker
        if self.mode != BACKEND or sp is None or not isinstance(msg, dict):
            return msg
        kind = msg.get("type")

        if kind == "audio_chunk":
            sid = msg.get("stream", "")
            if sid in self._dropped:
                if msg.get("done"):
                    self._dropped.discard(sid)
                return None
            if sid not in self._streams:
                return msg  # a stream that started before the backend became the voice
            if msg.get("pcm_base64"):
                sp.stream_chunk(sid, base64.b64decode(msg["pcm_base64"]), int(msg.get("sample_rate") or 24000))
            if msg.get("done"):
                self._streams.discard(sid)
                sp.stream_end(sid, msg.get("audio_base64", ""))
            return None

        out = dict(msg)
        sid = msg.get("audio_stream")
        if msg.get("rest_of_reply") and self._hushed:
            # The rest of a reply that was stopped: its text still goes to VS Code, unheard
            if sid:
                self._dropped.add(sid)
            out["audio_stream"], out["audio_base64"] = "", ""
            return out
        if sid or msg.get("audio_base64") or kind == "ack":
            self._hushed = False  # something new to say
        if sid:
            sp.open_stream(sid)
            self._streams.add(sid)
            out["audio_stream"] = ""
        elif msg.get("audio_base64") and sp.say_clip(msg["audio_base64"]):
            out["audio_base64"] = ""

        if kind == "barge_in":
            sp.stop()
        elif kind == "mic_status":
            state = msg.get("state")
            if state == "recording":
                self._hushed = False
            if state == "recording" and not self._mic_on:
                sp.earcon("mic_on")
            elif state in ("transcribing", "idle") and self._mic_on:
                sp.earcon("mic_off")
            self._mic_on = state == "recording"
        elif kind == "ack":
            self._start_ticking()
        elif kind in ANSWER_TYPES or (kind == "audio_narration" and msg.get("channel") != "agent_continuation"):
            self._stop_ticking()
        return out

    # ── Messages from VS Code about the voice (they only matter while the backend speaks) ──

    def stop_speech(self):
        """Stop talking now, including the rest of the reply still to come."""
        if self.local and self.speaker is not None:
            self._hushed = True
            self.speaker.stop()

    def earcon(self, name: str):
        if self.local and self.speaker is not None:
            self.speaker.earcon(name)

    def shutdown(self):
        """The session ended: stop the tick and the speaker."""
        self._stop_ticking()
        if self.speaker is not None:
            self.speaker.close()

    # ── The tick while waiting for an answer ─────────────────────────────────

    def _start_ticking(self):
        if self._ticker is None or self._ticker.done():
            self._ticker = asyncio.create_task(self._tick())

    def _stop_ticking(self):
        if self._ticker is not None:
            self._ticker.cancel()
            self._ticker = None

    async def _tick(self):
        try:
            for _ in range(int(120 / TICK_EVERY_S)):  # never tick for more than 2 minutes
                await asyncio.sleep(TICK_EVERY_S)
                self.earcon("tick")
        except asyncio.CancelledError:
            pass


def attach_speaker(ws, loop: asyncio.AbstractEventLoop, on_start: Callable[[], None],
                   on_done: Callable[[], None], on_stop: Callable[[], None],
                   make_speaker: Optional[Callable[..., Optional[Speaker]]] = None) -> VoiceRouter:
    """
    Wrap `ws`. The speaker is only made once the window and the backend agree that the
    backend speaks; its callbacks then run on the event loop (the Speaker calls them from
    its own thread).
    """
    def on_loop(fn):
        return lambda: loop.call_soon_threadsafe(fn)

    def make() -> Optional[Speaker]:
        if make_speaker is None:
            return None
        return make_speaker(on_start=on_loop(on_start), on_done=on_loop(on_done), on_stop=on_loop(on_stop))

    return VoiceRouter(ws, make)
