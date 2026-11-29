"""
backend/api/voice_router.py

The session's WebSocket, with Angizo's voice played here instead of in the VS Code panel.

Everything the backend sends goes through VoiceRouter.send_json. When a Speaker is attached:
  - audio in a message (audio_base64, or a Speko stream: audio_stream + audio_chunk) is
    played by the Speaker and taken out of the message; the text still goes to VS Code,
  - every message is marked "voice": "backend", so the panel knows not to play anything,
  - the beeps the panel used to make are played here too: mic on and off (from mic_status),
    and a tick every 1.8 s while a command is being worked on (from ack until the answer),
  - "speech_status" messages tell VS Code when Angizo starts and stops talking, so the
    floating cat can show it with the panel closed.
Audio the Speaker can't play (an MP3 from ElevenLabs, the last fallback) is left in the
message, and the panel plays it if it is open.

Without a Speaker (ANGIZO_VOICE=panel, or no sound device) messages pass through unchanged.
"""

import asyncio
import base64
import logging
from typing import Callable, Optional

from tools.voice_out import Speaker

logger = logging.getLogger("angizo.voice")

TICK_EVERY_S = 1.8
ANSWER_TYPES = {"action_result", "confirmation_request"}


class VoiceRouter:
    def __init__(self, ws, speaker: Optional[Speaker]):
        self._ws = ws
        self.speaker = speaker
        self._streams: set[str] = set()
        self._mic_on = False
        self._ticker: Optional[asyncio.Task] = None

    def __getattr__(self, name):
        return getattr(self._ws, name)  # receive_text, accept, client, ...

    @property
    def local(self) -> bool:
        return self.speaker is not None

    async def send_json(self, msg: dict):
        out = self.route(msg)
        if out is not None:
            await self._ws.send_json(out)

    def route(self, msg: dict) -> Optional[dict]:
        """Play what is to be played here; return what still goes to VS Code (None: nothing)."""
        sp = self.speaker
        if sp is None or not isinstance(msg, dict):
            return msg
        kind = msg.get("type")

        if kind == "audio_chunk":
            sid = msg.get("stream", "")
            if sid not in self._streams:
                return {**msg, "voice": "backend"}
            if msg.get("pcm_base64"):
                sp.stream_chunk(sid, base64.b64decode(msg["pcm_base64"]), int(msg.get("sample_rate") or 24000))
            if msg.get("done"):
                self._streams.discard(sid)
                sp.stream_end(sid, msg.get("audio_base64", ""))
            return None

        out = {**msg, "voice": "backend"}
        sid = msg.get("audio_stream")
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

    # ── Messages from VS Code about the voice ────────────────────────────────

    def stop_speech(self):
        if self.speaker is not None:
            self.speaker.stop()

    def earcon(self, name: str):
        if self.speaker is not None:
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
                   make_speaker: Optional[Callable[..., Speaker]] = None) -> VoiceRouter:
    """
    Wrap `ws`. The callbacks run on the event loop (the Speaker calls them from its thread).
    make_speaker returns None (or is None) when the voice should stay in the panel.
    """
    def on_loop(fn):
        return lambda: loop.call_soon_threadsafe(fn)

    speaker = make_speaker(on_start=on_loop(on_start), on_done=on_loop(on_done),
                           on_stop=on_loop(on_stop)) if make_speaker else None
    return VoiceRouter(ws, speaker)
