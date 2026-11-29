"""
backend/tools/wake.py

Wake-word detection for hands-free mode, on this computer: no audio leaves it until the
wake phrase is heard, so an always-open microphone costs nothing and sends nothing.

The engine is openWakeWord (Apache-2.0, ONNX models, runs on the CPU). It is optional:
`pip install openwakeword` adds it. Without it, hands-free mode reports that it is
unavailable and push-to-talk keeps working.

    ANGIZO_WAKE_MODEL      the model: a built-in name (default "hey_jarvis") or a path to
                           a custom .onnx file, e.g. one trained for "hey angizo"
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


def model_name() -> str:
    return os.getenv("ANGIZO_WAKE_MODEL", DEFAULT_MODEL) or DEFAULT_MODEL


def wake_phrase() -> str:
    """How the phrase is said out loud: "hey_jarvis" -> "Hey Jarvis"."""
    # Either separator: a Windows path in .env must work on any OS
    name = os.path.splitext(re.split(r"[\\/]", model_name())[-1])[0]
    name = name.split("_v")[0] if "_v" in name else name  # "hey_jarvis_v0.1" -> "hey_jarvis"
    return " ".join(w.capitalize() for w in name.replace("-", "_").split("_") if w)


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
    """(detector, "") or (None, why it is unavailable)."""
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
