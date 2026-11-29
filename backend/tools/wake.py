"""
backend/tools/wake.py

Wake phrase detection for hands-free mode. Two engines (ANGIZO_WAKE_ENGINE):

- "speko" (default, the phrase is "Hey Angizo"): this computer decides when someone starts
  talking (a level gate, no network), and only that speech is transcribed by Speko's live
  stream; match_wake() then checks it starts with "Angizo". Silence is never sent, so it
  costs nothing while nobody talks (measured 2026-11-29: an open stream with no audio
  billed nothing; 20 s of silence billed 20 s). Speech in the room that is not for Angizo
  is still transcribed and billed, which is what Ctrl+Alt+H (hearing off) is for.
- "local": openWakeWord (Apache-2.0, ONNX, CPU) hears the phrase on this computer, so
  nothing at all is sent until it fires. It needs a model for the phrase:
      ANGIZO_WAKE_MODEL      a built-in name ("hey_jarvis") or a path to a custom .onnx
                             model (one trained for "hey angizo" can be switched in here)
      ANGIZO_WAKE_THRESHOLD  score from 0 to 1 that counts as the phrase (default 0.5)
"""

import logging
import os
import re
from typing import Optional

import numpy as np

logger = logging.getLogger("angizo.wake")

FRAME = 1280  # openWakeWord scores 80 ms frames of 16 kHz audio
DEFAULT_MODEL = "hey_jarvis"
NAME = "angizo"


def engine() -> str:
    return (os.getenv("ANGIZO_WAKE_ENGINE", "speko") or "speko").strip().lower()


def model_name() -> str:
    return os.getenv("ANGIZO_WAKE_MODEL", DEFAULT_MODEL) or DEFAULT_MODEL


# Words that may come before the name: "hey Angizo", "okay Angizo", "hi, Angizo"
_LEAD_WORDS = {"hey", "hi", "hello", "ok", "okay", "yo", "hay", "a", "oh"}
# How speech-to-text has spelled the name (live checks); anything close enough also counts
_KNOWN_SPELLINGS = {"angizo", "angiso", "anjizo", "angeezo", "angzo", "angisso", "anjiso", "angizzo",
                    "anguizo", "angie zo", "angi zo", "and gizo", "an gizo", "angel zo"}


def _sounds_like_name(candidate: str) -> bool:
    import difflib
    joined = candidate.replace(" ", "")
    if candidate in _KNOWN_SPELLINGS or joined in _KNOWN_SPELLINGS:
        return True
    return len(joined) >= 5 and difflib.SequenceMatcher(None, joined, NAME).ratio() >= 0.75


def match_wake(transcript: str):
    """
    If `transcript` is addressed to Angizo ("Hey Angizo, review my diff", "Angizo?"), return
    what follows the name ("review my diff", or "" for the name alone). Otherwise None.
    The name must open the sentence (after at most two words like "hey"), so a sentence
    that only mentions Angizo in passing ("I built Angizo") does not count.
    """
    words = re.findall(r"[a-z0-9']+", (transcript or "").lower())
    start = 0
    while start < len(words) and start < 2 and words[start] in _LEAD_WORDS:
        start += 1
    for n in (1, 2, 3):  # the name may be heard as one, two or three words ("angie zo")
        if start + n > len(words):
            break
        if _sounds_like_name(" ".join(words[start:start + n])):
            return " ".join(words[start + n:])
    return None


_CLOSINGS = {"thanks", "thank you", "thank you so much", "thanks a lot", "that's all", "that is all",
             "that's it", "that is it", "that will be all", "stop listening", "goodbye", "bye", "bye bye",
             "never mind", "nevermind", "nothing", "no thanks", "no thank you", "we're done", "we are done",
             "i'm done", "i am done", "done", "all done", "okay thanks", "ok thanks", "cool thanks"}


_NAMES = {"angizo", "angiezo", "anghizo", "anguizo"}


def is_closing(transcript: str) -> bool:
    """Does this end the conversation ("thanks", "that's all", "never mind")? Only on its own:
    "thanks, now push it" is a command."""
    text = (transcript or "").lower().replace("’", "'")
    text = re.sub(r"[^a-z' ]", " ", text)
    words = [w for w in text.split() if w not in _NAMES]  # "thanks Angizo" is "thanks"
    while words and words[0] in ("hey", "hi", "ok", "okay", "so", "well"):
        words.pop(0)
    phrase = " ".join(words)
    return phrase in _CLOSINGS or (bool(words) and words[0] in ("thanks", "thank") and len(words) <= 4)


def wake_phrase() -> str:
    """How the phrase is said out loud: "Hey Angizo", or the local model's ("hey_jarvis" -> "Hey Jarvis")."""
    if engine() != "local":
        return "Hey Angizo"
    # Either separator: a Windows path in .env must work on any OS
    name = os.path.splitext(re.split(r"[\\/]", model_name())[-1])[0]
    name = name.split("_v")[0] if "_v" in name else name  # "hey_jarvis_v0.1" -> "hey_jarvis"
    return " ".join(w.capitalize() for w in name.replace("-", "_").split("_") if w)


SPEKO = "speko"  # load_detector()'s marker for the speech-gate engine


class SpeechGate:
    """
    Says when someone starts talking, from the sound level alone (no network). The room's
    level is learned from the first 0.5 s and then follows it slowly while it is quiet.
    Speech is two 0.1 s blocks in a row above the threshold, so a click does not count.
    """

    def __init__(self, calibrate_blocks: int = 5, min_level: float = None, factor: float = None):
        from tools.vad import MIN_LEVEL, NOISE_FACTOR
        self.min_level = MIN_LEVEL if min_level is None else min_level
        self.factor = NOISE_FACTOR if factor is None else factor
        self.calibrate_blocks = calibrate_blocks
        self._levels: list = []
        self.noise = 0.0
        self._loud = 0

    @property
    def threshold(self) -> float:
        return max(self.min_level, self.factor * self.noise)

    def feed(self, level: float) -> bool:
        if len(self._levels) < self.calibrate_blocks:
            self._levels.append(level)
            self.noise = sum(self._levels) / len(self._levels)
            return False
        if level >= self.threshold:
            self._loud += 1
            if self._loud >= 2:
                self._loud = 0
                return True
            return False
        self._loud = 0
        self.noise = 0.95 * self.noise + 0.05 * level  # follow the room while it is quiet
        return False


class WakeDetector:
    """Feed it 16 kHz int16 audio in any block size; feed() returns True when the phrase is heard."""

    def __init__(self, model=None, threshold: float = None):
        self.threshold = threshold if threshold is not None else float(os.getenv("ANGIZO_WAKE_THRESHOLD", "0.5"))
        self._model = model
        self._pending = np.zeros(0, dtype=np.int16)
        self._cooldown = 0  # frames to ignore after a detection, so one phrase fires once

    def feed(self, samples: np.ndarray) -> bool:
        self._pending = np.concatenate([self._pending, samples.astype(np.int16, copy=False)])
        heard = False
        while len(self._pending) >= FRAME:
            frame, self._pending = self._pending[:FRAME], self._pending[FRAME:]
            if self._cooldown:
                self._cooldown -= 1
                continue
            scores = self._model.predict(frame)
            if max(scores.values(), default=0.0) >= self.threshold:
                logger.info(f"[Wake] Heard the wake phrase (score {max(scores.values()):.2f}).")
                heard = True
                self._cooldown = 25  # 2 s
                self._pending = np.zeros(0, dtype=np.int16)
                if hasattr(self._model, "reset"):
                    self._model.reset()
                break
        return heard


def load_detector() -> tuple[Optional[WakeDetector], str]:
    """
    (detector, "") or (None, why it is unavailable). With the "speko" engine there is no
    local model: (SPEKO, "") is returned and hands-free uses the speech gate instead.
    """
    if engine() != "local":
        from tools import speko
        if not speko.enabled():
            return None, "the Hey Angizo phrase needs Speko (set SPEKO_API_KEY), or set ANGIZO_WAKE_ENGINE=local"
        return SPEKO, ""
    try:
        from openwakeword.model import Model  # optional dependency
    except ImportError:
        return None, "the wake word engine is not installed (pip install openwakeword)"
    try:
        name = model_name()
        model = Model(wakeword_models=[name], inference_framework="onnx")
        logger.info(f"[Wake] Loaded wake word model: {name}")
        return WakeDetector(model), ""
    except Exception as e:  # missing model files, bad path
        logger.warning(f"[Wake] Could not load the wake word model: {e}")
        return None, f"the wake word model could not be loaded ({e})"
