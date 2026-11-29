"""
backend/api/handsfree.py

Hands-free mode: open VS Code, hear a greeting, and talk to Angizo without pressing a key.

- One microphone stream stays open while hearing is on (MicFeed). Its audio goes to the
  wake word detector on this computer; nothing is sent anywhere until the phrase is heard.
- After the phrase, a blip plays and the next sentence is recorded and transcribed exactly
  like push-to-talk (api.ws.record_backend_audio, reading from the same stream).
- When Angizo has finished answering (the panel reports speech_done), it listens once more
  without the wake phrase, so a follow-up ("now push it", or "yes" to a question) needs no
  phrase. Silence ends that window quietly and it goes back to waiting for the phrase.
- Hearing off (Ctrl+Alt+H in the extension) closes the stream: the microphone is released
  and nothing is heard at all, however often the wake phrase is said.
"""

import asyncio
import contextlib
import logging
from datetime import datetime
from typing import Callable, Optional

import numpy as np

from tools import wake

logger = logging.getLogger("angizo.handsfree")

FOLLOW_UP_NO_SPEECH_S = 5.0  # how long a follow-up waits for you to start talking


class MicFeed:
    """One open microphone stream. Blocks go to the active capture if there is one, else to on_idle."""

    def __init__(self, loop, on_idle: Callable[[np.ndarray], None], sample_rate: int = 16000):
        self.loop = loop
        self.on_idle = on_idle
        self.sample_rate = sample_rate
        self.device_name = "default"
        self._capture = None
        self._stream = None

    def open(self):
        import sounddevice as sd
        from tools.vad import pick_input_device
        device, self.device_name = pick_input_device()
        self._stream = sd.InputStream(device=device, samplerate=self.sample_rate, channels=1,
                                      dtype="float32", callback=self._callback)
        self._stream.__enter__()
        logger.info(f"[HandsFree] Microphone open: {self.device_name}")

    def close(self):
        if self._stream is not None:
            with contextlib.suppress(Exception):
                self._stream.__exit__(None, None, None)
            self._stream = None
            logger.info("[HandsFree] Microphone released.")

    def _callback(self, indata, frames, time_info, status):
        block = indata.copy()
        capture = self._capture
        if capture is not None:
            capture(block, frames, time_info, status)  # record_backend_audio's own callback
        else:
            self.loop.call_soon_threadsafe(self.on_idle, block)

    @contextlib.contextmanager
    def capture(self, callback):
        """While inside, blocks go to `callback` (same signature as a sounddevice callback)."""
        self._capture = callback
        try:
            yield self
        finally:
            self._capture = None


class HandsFree:
    """Hands-free listening for one VS Code window (one WebSocket session)."""

    def __init__(self, ws, session_id, record, detector_loader=wake.load_detector):
        self.ws = ws
        self.session_id = session_id
        self.record = record  # api.ws.record_backend_audio
        self.detector_loader = detector_loader
        self.detector = None
        self.feed: Optional[MicFeed] = None
        self.enabled = False
        self.capturing = False
        self.follow_up = False  # listen once more, without the phrase, when Angizo stops talking
        self._task = None

    async def start(self) -> bool:
        if self.enabled:
            return True
        self.detector, why = self.detector_loader()
        if self.detector is None:
            await self.ws.send_json({"type": "hearing_status", "state": "unavailable", "detail": why})
            return False
        self.feed = MicFeed(asyncio.get_running_loop(), self._on_idle_audio)
        try:
            self.feed.open()
        except Exception as e:
            logger.error(f"[HandsFree] Could not open the microphone: {e}")
            await self.ws.send_json({"type": "hearing_status", "state": "unavailable",
                                     "detail": f"the microphone could not be opened ({e})"})
            self.feed = None
            return False
        self.enabled = True
        await self.ws.send_json({"type": "hearing_status", "state": "waiting", "phrase": wake.wake_phrase()})
        return True

    async def stop(self):
        self.enabled = False
        self.follow_up = False
        if self._task is not None and not self._task.done():
            from api.ws import active_mic_tasks
            if self.session_id in active_mic_tasks:
                active_mic_tasks[self.session_id]["recording"] = False
        if self.feed is not None:
            self.feed.close()
            self.feed = None
        await self.ws.send_json({"type": "hearing_status", "state": "off"})

    def _on_idle_audio(self, block: np.ndarray):
        """Audio while no sentence is being recorded: only the wake word detector hears it."""
        if not self.enabled or self.capturing or self.detector is None:
            return
        samples = (block[:, 0] * 32767).astype(np.int16)
        if self.detector.feed(samples):
            self.listen(reason="wake")

    def listen(self, reason: str = "wake") -> bool:
        """Record one sentence from the open stream. Returns False if one is already being recorded."""
        if not self.enabled or self.capturing:
            return False
        self.capturing = True
        self._task = asyncio.get_running_loop().create_task(self._capture(reason))
        return True

    async def _capture(self, reason: str):
        follow_up = reason == "follow_up"
        try:
            if not follow_up:
                # The phrase interrupts Angizo if it is talking, like pressing the mic key
                await self.ws.send_json({"type": "barge_in"})
            heard = await self.record(self.ws, self.session_id, feed=self.feed,
                                      quiet_no_speech=follow_up,
                                      no_speech_s=FOLLOW_UP_NO_SPEECH_S if follow_up else None)
            self.follow_up = bool(heard)  # a command was given: listen for a follow-up after the answer
        except Exception as e:
            logger.error(f"[HandsFree] Capture failed: {e}")
            self.follow_up = False
        finally:
            self.capturing = False
            if self.enabled:
                await self.ws.send_json({"type": "hearing_status", "state": "waiting",
                                         "phrase": wake.wake_phrase()})

    def speech_done(self, busy: bool):
        """The panel finished speaking. If a conversation is going on, listen for the next turn."""
        if self.enabled and self.follow_up and not busy and not self.capturing:
            self.follow_up = False
            self.listen(reason="follow_up")


# ── The greeting ────────────────────────────────────────────────────────────

def _part_of_day(hour: int) -> str:
    if 5 <= hour < 12:
        return "Good morning"
    if 12 <= hour < 17:
        return "Good afternoon"
    return "Good evening"


def first_name(repo_path: str) -> str:
    """The first name in the repo's git user.name, or ""."""
    try:
        import git
        repo = git.Repo(repo_path, search_parent_directories=True)
        name = repo.config_reader().get_value("user", "name", "")
        return str(name).split()[0] if str(name).strip() else ""
    except Exception:
        return ""


def build_greeting(name: str, status: dict, hearing_on: bool, phrase: str, hour: int = None) -> str:
    hour = datetime.now().hour if hour is None else hour
    hello = _part_of_day(hour) + (f", {name}." if name else ".")
    if status.get("error") or not status.get("branch"):
        where = "This folder is not a git repository."
    else:
        n = len(status.get("changed_files") or [])
        files = "no changed files" if n == 0 else f"1 changed file" if n == 1 else f"{n} changed files"
        where = f"You're on {status['branch']}, with {files}."
    if hearing_on:
        hint = f"Say {phrase} when you need me."
    else:
        hint = "Press Control Alt Space to talk to me."
    return f"{hello} {where} {hint}"
