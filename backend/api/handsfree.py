"""
backend/api/handsfree.py

Hands-free mode: open VS Code, hear a greeting, and talk to Angizo without pressing a key.

- One microphone stream stays open while hearing is on (MicFeed). Nothing is sent
  anywhere while nobody talks (see HandsFree for how "Hey Angizo" is heard).
- After "Hey Angizo", the command in the same breath is run; "Hey Angizo" alone gets a blip
  and the next sentence is recorded like push-to-talk (api.ws.record_backend_audio,
  reading from the same stream).
- Conversation mode: after "Hey Angizo", Angizo stays in the conversation. Each time it
  finishes answering, it listens again without the wake phrase ("now push it", "explain
  that error", "yes"), for as long as you keep talking. The conversation ends when you say
  nothing for CONVERSATION_LISTEN_S after an answer, or say "thanks", "that's all" and the
  like. With memory (tools/memory.py), "it", "that" and "those" mean what was just said.
- While another app is taking sound from the microphone (you are talking to Claude, Copilot,
  or on a call), hands-free steps aside: what is said is not taken as "Hey Angizo", and a
  conversation ends. It comes back by itself when the other app stops (tools/mic_users.py).
  Pressing the mic key (Ctrl+Alt+Space) is always for Angizo, other app or not. Speech that is
  set aside because of another app is never dropped silently: Angizo says why.
- Only one VS Code window listens at a time: turning hearing on in one stops it in others.
- Hearing off (Ctrl+Alt+H in the extension) closes the stream: the microphone is released
  and nothing is heard at all, however often the wake phrase is said.
"""

import asyncio
import contextlib
import logging
import time
from collections import deque
from datetime import datetime
from typing import Callable, Optional

import numpy as np

from tools import mic_users, wake

logger = logging.getLogger("angizo.handsfree")

CONVERSATION_LISTEN_S = 8.0   # after an answer, how long Angizo waits for you to say the next thing
OTHER_APP_WINDOW_S = 2.0      # another app using the mic this recently: the speech was for it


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
                                      dtype="float32", blocksize=self.sample_rate // 10,
                                      callback=self._callback)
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
    """
    Hands-free listening for one VS Code window (one WebSocket session).

    Two ways to hear the phrase (tools/wake.py):
    - "speko" ("Hey Angizo"): a level gate here notices someone start talking; that sentence
      is recorded silently (with the half second before it) and transcribed by a Speko
      stream that is already connected (free while idle). If it opens with "Angizo", what
      follows is run as a command; "Hey Angizo" alone gets a blip and the next sentence.
      Anything else is dropped without a sound.
    - "local": openWakeWord hears the phrase here; then a blip and the next sentence.
    """

    PREBUFFER_BLOCKS = 5     # 0.5 s kept from before speech started, so "Hey" is not cut off
    STANDBY_REFRESH_S = 30   # reconnect the waiting Speko stream this often (an idle one costs nothing)

    def __init__(self, ws, session_id, record, deliver=None, detector_loader=wake.load_detector,
                 mic_watch=mic_users.watcher, say=None):
        self.ws = ws
        self.session_id = session_id
        self.record = record    # api.ws.record_backend_audio
        self.deliver = deliver  # api.ws.handle_voice_transcript
        self.say = say          # api.ws.say: a short spoken line
        self.detector_loader = detector_loader
        self.detector = None
        self.gate: Optional[wake.SpeechGate] = None
        self.feed: Optional[MicFeed] = None
        self.enabled = False
        self.capturing = False
        self.speaking = False        # Angizo's voice is playing
        self.in_conversation = False  # after an answer, listen again without the phrase
        self.paused_for: Optional[str] = None  # another app that is using the microphone
        self._mic_watch = mic_watch
        self.mic_users: Optional[mic_users.MicUsers] = None
        self._watch_task = None
        self._sentence_started = 0.0
        self._recent = deque(maxlen=self.PREBUFFER_BLOCKS)
        self._standby = None
        self._standby_at = 0.0
        self._task = None

    @property
    def uses_speko(self) -> bool:
        return self.detector == wake.SPEKO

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
        self.gate = wake.SpeechGate() if self.uses_speko else None
        self.enabled = True
        self.mic_users = self._mic_watch() if self._mic_watch else None
        if self.mic_users is not None:
            self._watch_task = asyncio.get_running_loop().create_task(self._watch_other_apps())
        self._refresh_standby()
        await self.ws.send_json({"type": "hearing_status", "state": "waiting", "phrase": wake.wake_phrase()})
        return True

    async def stop(self, state: str = "off", detail: str = ""):
        """Stop listening. state "elsewhere": another VS Code window listens now."""
        self.enabled = False
        self.in_conversation = False
        self.paused_for = None
        if self._watch_task is not None:
            self._watch_task.cancel()
            self._watch_task = None
        if self._task is not None and not self._task.done():
            from api.ws import active_mic_tasks
            if self.session_id in active_mic_tasks:
                active_mic_tasks[self.session_id]["recording"] = False
        if self.feed is not None:
            self.feed.close()
            self.feed = None
        await self._drop_standby()
        message = {"type": "hearing_status", "state": state}
        if detail:
            message["detail"] = detail
        await self.ws.send_json(message)

    # ── A Speko stream kept connected, so the first words are transcribed at once ──

    def _refresh_standby(self):
        from tools import speko
        if not (self.enabled and self.uses_speko and speko.stt_stream_enabled()):
            return
        if self._standby is not None:
            asyncio.get_running_loop().create_task(self._standby.abort())
        self._standby = speko.LiveTranscriber()
        self._standby.start()
        self._standby_at = time.monotonic()

    async def _drop_standby(self):
        if self._standby is not None:
            await self._standby.abort()
            self._standby = None

    def _take_standby(self):
        live, self._standby = self._standby, None
        return live

    # ── Audio while no sentence is being recorded ─────────────────────────────

    def _on_idle_audio(self, block: np.ndarray):
        if not self.enabled or self.capturing:
            return
        self._recent.append(block)
        if self.paused_for:
            return  # someone is talking to another app
        if self.uses_speko:
            if self.speaking:
                return  # Angizo's own voice from the speakers is not someone talking
            level = float(np.sqrt(np.mean(block[:, 0].astype("float64") ** 2))) if block.size else 0.0
            if self.gate.feed(level):
                self._sentence_started = time.monotonic()
                self._start(self._addressed_sentence())
            elif time.monotonic() - self._standby_at > self.STANDBY_REFRESH_S:
                self._refresh_standby()
            return
        if self.detector is None:
            return
        samples = (block[:, 0] * 32767).astype(np.int16)
        if self.detector.feed(samples):
            self.listen(reason="wake")

    def _start(self, coro) -> bool:
        if not self.enabled or self.capturing:
            coro.close()
            return False
        self.capturing = True
        self._task = asyncio.get_running_loop().create_task(self._run(coro))
        return True

    async def _run(self, coro):
        try:
            await coro
        except Exception as e:
            logger.error(f"[HandsFree] Capture failed: {e}")
            self.in_conversation = False
        finally:
            self.capturing = False
            if self.enabled and not self.paused_for:
                self._refresh_standby()
                await self.ws.send_json({"type": "hearing_status",
                                         "state": "conversation" if self.in_conversation else "waiting",
                                         "phrase": wake.wake_phrase()})

    async def _addressed_sentence(self):
        """Someone started talking: record it silently, and act only if it is for Angizo."""
        from tools.vad import SilenceDetector
        detector = SilenceDetector(calibrate_ms=0)
        detector.threshold = self.gate.threshold  # already tuned to the room
        prebuffer = list(self._recent)
        self._recent.clear()
        heard = await self.record(self.ws, self.session_id, feed=self.feed, prebuffer=prebuffer,
                                  detector=detector, silent=True, deliver=False, quiet_no_speech=True,
                                  live=self._take_standby())
        command = wake.match_wake(heard)
        if command is None:
            if heard:
                logger.info(f"[HandsFree] Not for Angizo, ignored: '{heard}'")
            return
        other = self._other_app_since(self._sentence_started)
        if other:
            logger.info(f"[HandsFree] '{heard}' was said while {other} was using the microphone: not for Angizo")
            return
        logger.info(f"[HandsFree] Addressed: '{heard}'")
        await self.ws.send_json({"type": "barge_in"})
        if command:
            await self.ws.send_json({"type": "mic_status", "state": "idle", "transcript": heard})
            await self._run_command(command)
        else:
            # "Hey Angizo" on its own: a blip, then listen for the command
            await self._next_sentence("wake")

    # ── Recording the next sentence (after the phrase, a key press, or for a follow-up) ──

    def listen(self, reason: str = "wake") -> bool:
        """Record one sentence from the open stream. Returns False if one is already being recorded."""
        return self._start(self._next_sentence(reason))

    async def _next_sentence(self, reason: str):
        follow_up = reason == "follow_up"
        by_key = reason == "key"  # the mic key was pressed: this sentence is for Angizo whatever else is open
        if not follow_up:
            # The phrase interrupts Angizo if it is talking, like pressing the mic key
            await self.ws.send_json({"type": "barge_in"})
        started = time.monotonic()
        heard = await self.record(self.ws, self.session_id, feed=self.feed, deliver=False,
                                  quiet_no_speech=follow_up,
                                  no_speech_s=CONVERSATION_LISTEN_S if follow_up else None)
        if not heard:
            if follow_up:
                self._end_conversation("you said nothing after the answer")
            return
        other = None if by_key else self._other_app_since(started)
        if other:
            self._end_conversation(f"{other} was using the microphone")
            logger.info(f"[HandsFree] '{heard}' was said while {other} was using the microphone: not acted on")
            await self._tell(f"I didn't act on that, because {app_name(other)} is using the microphone. "
                             "Press Control Alt Space to talk to me anyway.")
            return
        if wake.is_closing(heard):
            self._end_conversation(f"you said '{heard}'")
            self._earcon("complete")
            return
        command = wake.match_wake(heard)
        if command == "":  # "Hey Angizo" on its own, or again mid-conversation: still listening
            # (recorded right here: this capture is still running, so listen() would refuse)
            self.in_conversation = True
            await self._next_sentence("key" if by_key else "follow_up")
            return
        await self._run_command(command if command else heard)

    async def _run_command(self, command: str):
        """Run what was said, and stay in the conversation for the next turn."""
        self.in_conversation = True
        if self.deliver is not None:
            await self.deliver(self.ws, self.session_id, command)

    def _end_conversation(self, why: str):
        if self.in_conversation:
            logger.info(f"[HandsFree] Conversation ended: {why}")
        self.in_conversation = False

    def speech_done(self, busy: bool):
        """Angizo finished speaking. In a conversation, listen for the next turn."""
        if self.enabled and self.in_conversation and not busy and not self.capturing and not self.paused_for:
            self.listen(reason="follow_up")

    # ── Another app using the microphone ──────────────────────────────────────

    def _other_app_since(self, started: float) -> Optional[str]:
        if self.mic_users is None:
            return None
        return self.mic_users.other_app(within=time.monotonic() - started + OTHER_APP_WINDOW_S)

    async def _watch_other_apps(self):
        """Step aside while another app uses the microphone; come back when it stops."""
        try:
            while self.enabled:
                other = self.mic_users.other_app(within=OTHER_APP_WINDOW_S) if self.mic_users else None
                if other and not self.paused_for:
                    self.paused_for = other
                    self._end_conversation(f"{other} is using the microphone")
                    logger.info(f"[HandsFree] Paused: {other} is using the microphone")
                    await self.ws.send_json({"type": "hearing_status", "state": "paused",
                                             "detail": f"{other} is using the microphone"})
                elif not other and self.paused_for:
                    logger.info(f"[HandsFree] {self.paused_for} let go of the microphone: listening again")
                    self.paused_for = None
                    if self.gate is not None:
                        self.gate = wake.SpeechGate()  # the room may have changed: learn it again
                    await self.ws.send_json({"type": "hearing_status", "state": "waiting",
                                             "phrase": wake.wake_phrase()})
                await asyncio.sleep(0.5)
        except asyncio.CancelledError:
            pass

    async def _tell(self, text: str):
        if self.say is not None:
            await self.say(self.ws, text)

    def _earcon(self, name: str):
        play = getattr(self.ws, "earcon", None)
        if callable(play):
            play(name)


def app_name(process: str) -> str:
    """"brave.exe" -> "Brave": how to say another app's name."""
    name = str(process or "").strip()
    name = name[:-4] if name.lower().endswith(".exe") else name
    return name[:1].upper() + name[1:] if name else "another app"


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


def build_greeting(name: str, status: dict, hearing_on: bool, phrase: str, hour: int = None,
                   last: str = "") -> str:
    hour = datetime.now().hour if hour is None else hour
    hello = _part_of_day(hour) + (f", {name}." if name else ".")
    if status.get("no_workspace"):
        where = "No directory is selected. Open a project folder in VS Code."
    elif status.get("error") or not status.get("branch"):
        where = "This folder is not a git repository."
    else:
        n = len(status.get("changed_files") or [])
        files = "no changed files" if n == 0 else f"1 changed file" if n == 1 else f"{n} changed files"
        where = f"You're on {status['branch']}, with {files}."
    if hearing_on:
        hint = f"Say {phrase} when you need me."
    else:
        hint = "Press Control Alt Space to talk to me."
    # From memory: where you left off in an earlier session
    earlier = f" Last time, you asked: {last.rstrip('.?!')}." if last else ""
    return f"{hello} {where}{earlier} {hint}"
