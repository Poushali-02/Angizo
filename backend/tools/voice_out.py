"""
backend/tools/voice_out.py

Angizo's voice on this computer's speakers.

The VS Code panel used to play every reply, so Angizo stayed silent until VS Code had built
the panel. The backend runs on the same computer as the user (it already records the mic),
so it plays the voice itself: the panel can stay closed.

Speaker plays one thing after another, in order, on a thread of its own:
  - whole clips (WAV, as base64; anything else is refused, and the panel plays it instead),
  - streams of raw 16-bit PCM that are still arriving from Speko,
  - short earcons (beeps) that play at once, over any speech.

ANGIZO_VOICE=panel switches this off, and the panel plays everything as before. It is off
by itself when no speaker can be opened (no sound device, or PortAudio missing, as in CI).
"""

import base64
import io
import logging
import os
import threading
import time
import wave
from collections import deque
from typing import Callable, Optional

import numpy as np

logger = logging.getLogger("angizo.voice")

BLOCK_S = 0.1              # write in pieces this long, so stop() cuts in within about 0.1 s
STREAM_STALL_S = 20.0      # a stream with no news for this long is given up
EARCON_RATE = 24000

# One computer, one voice: every session's Speaker plays its clips and streams one at a time,
# so two VS Code windows never talk over each other. (Earcons are short and may overlap.)
_TURN = threading.Lock()


def wanted() -> bool:
    """False when ANGIZO_VOICE=panel: the panel plays the voice, as before."""
    return os.getenv("ANGIZO_VOICE", "backend").strip().lower() != "panel"


def decode_wav(audio_b64: str) -> Optional[tuple[np.ndarray, int]]:
    """A base64 WAV as mono 16-bit samples and its rate, or None if it is not a 16-bit WAV."""
    try:
        raw = base64.b64decode(audio_b64)
        if not raw.startswith(b"RIFF"):
            return None  # MP3 (ElevenLabs) and other formats: the panel can play those
        with wave.open(io.BytesIO(raw)) as w:
            if w.getsampwidth() != 2:
                return None
            channels, rate = w.getnchannels(), w.getframerate()
            samples = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2")
    except Exception:
        return None
    if channels > 1:
        samples = samples[: len(samples) - len(samples) % channels].reshape(-1, channels)
        samples = samples.mean(axis=1).astype("<i2")
    return samples, rate


# The same beeps as the panel's (angizo-extension/src/webview/main.js, playEarcon):
# (start in seconds, frequency, length in seconds, wave, loudness)
EARCONS = {
    "start": [(0.0, 440, 0.12, "sine", 0.15), (0.1, 523, 0.18, "sine", 0.12)],
    "tick": [(0.0, 850, 0.06, "sine", 0.35), (0.025, 1200, 0.04, "triangle", 0.25)],
    "complete": [(0.0, 523, 0.15, "sine", 0.15), (0.13, 659, 0.25, "sine", 0.12)],
    "error": [(0.0, 200, 0.2, "sawtooth", 0.14), (0.22, 160, 0.2, "sawtooth", 0.12)],
    "mic_on": [(0.0, 660, 0.08, "sine", 0.2), (0.07, 880, 0.1, "sine", 0.18)],
    "mic_off": [(0.0, 880, 0.08, "sine", 0.18), (0.07, 587, 0.12, "sine", 0.16)],
}


def earcon_samples(name: str, rate: int = EARCON_RATE) -> Optional[np.ndarray]:
    """The earcon as 16-bit samples, or None for an unknown name."""
    tones = EARCONS.get(name)
    if not tones:
        return None
    total = max(start + length for start, _, length, _, _ in tones)
    mix = np.zeros(int(total * rate) + 1)
    for start, freq, length, shape, gain in tones:
        t = np.arange(int(length * rate)) / rate
        phase = (t * freq) % 1.0
        if shape == "sine":
            wave_ = np.sin(2 * np.pi * t * freq)
        elif shape == "triangle":
            wave_ = 4 * np.abs(phase - 0.5) - 1
        else:  # sawtooth
            wave_ = 2 * phase - 1
        envelope = gain * (0.001 / gain) ** (t / length)  # exponential fade, like the panel's
        begin = int(start * rate)
        mix[begin: begin + len(t)] += wave_ * envelope
    return (np.clip(mix, -1, 1) * 32767).astype("<i2")


class _SoundDeviceOut:
    """One output stream on the default speaker."""

    def __init__(self, rate: int):
        import sounddevice as sd
        self._stream = sd.OutputStream(samplerate=rate, channels=1, dtype="int16")
        self._stream.start()

    def write(self, samples: np.ndarray):
        self._stream.write(samples.reshape(-1, 1))

    def finish(self, cut: bool):
        try:
            if cut:
                self._stream.abort()  # stop now
            else:
                self._stream.stop()   # let what is buffered play out
        finally:
            self._stream.close()


def open_speaker(rate: int):
    return _SoundDeviceOut(rate)


def speaker_available() -> bool:
    """True if the default speaker can be opened."""
    try:
        import sounddevice as sd
        sd.query_devices(kind="output")
        return True
    except Exception as e:
        logger.info(f"[Voice] No speaker, the panel will play the voice: {e}")
        return False


class _Clip:
    def __init__(self, samples: np.ndarray, rate: int):
        self.samples, self.rate = samples, rate


class _Stream:
    def __init__(self, sid: str):
        self.sid = sid
        self.chunks: deque = deque()   # (samples, rate)
        self.done = False
        self.fallback = ""             # a one-shot clip, if the stream failed before any audio


class Speaker:
    """
    Plays clips and streams in order. on_start is called when it starts talking after being
    quiet, on_done when everything queued has been played, on_stop when stop() cut it off.
    The callbacks run on the speaker's thread.
    """

    def __init__(self, on_start: Callable[[], None] = lambda: None, on_done: Callable[[], None] = lambda: None,
                 on_stop: Callable[[], None] = lambda: None, output: Callable[[int], object] = open_speaker):
        self.on_start, self.on_done, self.on_stop = on_start, on_done, on_stop
        self._output = output
        self._items: deque = deque()
        self._streams: dict[str, _Stream] = {}
        self._cv = threading.Condition()
        self._gen = 0                  # bumped by stop(): whatever is playing must end
        self._playing = False
        self._closed = False
        self._thread: Optional[threading.Thread] = None

    @property
    def playing(self) -> bool:
        return self._playing

    # ── What to say ──────────────────────────────────────────────────────────

    def say_clip(self, audio_b64: str) -> bool:
        """Queue a WAV clip. False if it can't be played here (not a 16-bit WAV)."""
        decoded = decode_wav(audio_b64)
        if decoded is None:
            return False
        self._push(_Clip(*decoded))
        return True

    def open_stream(self, sid: str):
        """Queue a stream whose audio will come in through stream_chunk()."""
        st = _Stream(sid)
        with self._cv:
            self._streams[sid] = st
        self._push(st)

    def stream_chunk(self, sid: str, pcm: bytes, rate: int):
        with self._cv:
            st = self._streams.get(sid)
            if st is not None and pcm:
                st.chunks.append((np.frombuffer(pcm[: len(pcm) - len(pcm) % 2], dtype="<i2"), rate))
                self._cv.notify_all()

    def stream_end(self, sid: str, fallback_b64: str = ""):
        with self._cv:
            st = self._streams.get(sid)
            if st is not None:
                st.done = True
                st.fallback = fallback_b64 or ""
                self._cv.notify_all()

    def earcon(self, name: str):
        """Play a beep now, over any speech, on a short stream of its own."""
        samples = earcon_samples(name)
        if samples is None:
            return

        def play():
            try:
                out = self._output(EARCON_RATE)
                out.write(samples)
                out.finish(cut=False)
            except Exception as e:
                logger.debug(f"[Voice] Earcon failed: {e}")
        threading.Thread(target=play, name="angizo-earcon", daemon=True).start()

    def stop(self):
        """Stop talking now and forget everything queued, including streams still arriving."""
        with self._cv:
            was_playing = self._playing or bool(self._items)
            self._gen += 1
            self._items.clear()
            self._streams.clear()
            self._cv.notify_all()
        if was_playing:
            self.on_stop()

    def close(self):
        with self._cv:
            self._closed = True
            self._gen += 1
            self._items.clear()
            self._streams.clear()
            self._cv.notify_all()

    # ── The player thread ────────────────────────────────────────────────────

    def _push(self, item):
        with self._cv:
            if self._closed:
                return
            self._items.append(item)
            self._cv.notify_all()
            if self._thread is None:
                self._thread = threading.Thread(target=self._run, name="angizo-voice", daemon=True)
                self._thread.start()

    def _run(self):
        while True:
            with self._cv:
                while not self._items and not self._closed:
                    self._cv.wait()
                if self._closed:
                    return
                item = self._items.popleft()
                gen = self._gen
                starting = not self._playing
                self._playing = True
            if starting:
                self._call(self.on_start)
            try:
                with _TURN:  # wait while another window's Angizo is talking
                    if gen != self._gen:
                        pass  # stopped while waiting: skip it
                    elif isinstance(item, _Clip):
                        self._play_clip(item, gen)
                    else:
                        self._play_stream(item, gen)
            except Exception as e:
                logger.warning(f"[Voice] Could not play: {e}")
            with self._cv:
                if isinstance(item, _Stream):
                    self._streams.pop(item.sid, None)
                stopped = gen != self._gen
                finished = not stopped and not self._items
                if stopped or finished:
                    self._playing = False
            if finished:
                self._call(self.on_done)

    def _call(self, callback):
        try:
            callback()
        except Exception as e:
            logger.warning(f"[Voice] Callback failed: {e}")

    def _write(self, out, samples: np.ndarray, rate: int, gen: int) -> bool:
        """Write in short pieces; False as soon as stop() was called."""
        step = max(1, int(rate * BLOCK_S))
        for i in range(0, len(samples), step):
            if gen != self._gen:
                return False
            out.write(samples[i: i + step])
        return gen == self._gen

    def _play_clip(self, clip: _Clip, gen: int):
        out = self._output(clip.rate)
        ok = False
        try:
            ok = self._write(out, clip.samples, clip.rate, gen)
        finally:
            out.finish(cut=not ok)

    def _play_stream(self, st: _Stream, gen: int):
        out, rate, played, ok = None, None, False, True
        last_news = time.monotonic()
        try:
            while True:
                with self._cv:
                    while not st.chunks and not st.done and gen == self._gen:
                        if time.monotonic() - last_news > STREAM_STALL_S:
                            logger.warning(f"[Voice] Stream {st.sid} stalled, giving up")
                            return
                        self._cv.wait(timeout=0.2)
                    if gen != self._gen:
                        ok = False
                        return
                    if not st.chunks:  # done
                        break
                    samples, chunk_rate = st.chunks.popleft()
                    last_news = time.monotonic()
                if out is None or chunk_rate != rate:
                    if out is not None:
                        out.finish(cut=False)
                    out, rate = self._output(chunk_rate), chunk_rate
                played = True
                if not self._write(out, samples, chunk_rate, gen):
                    ok = False
                    return
        finally:
            if out is not None:
                out.finish(cut=not ok)
        if not played and st.fallback:
            decoded = decode_wav(st.fallback)
            if decoded is not None:
                self._play_clip(_Clip(*decoded), gen)
