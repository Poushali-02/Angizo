"""
backend/tools/speko.py

Speko Router (https://router.speko.dev) for speech-to-text and text-to-speech.

Speko is one API in front of many speech providers. It ranks them on benchmarks and
falls over to the next one when a provider fails, so Angizo calls one endpoint and
Speko picks the provider and model. Every request sends the same routing, the one the
project key was created for: auto mode, the "balanced" objective, English.

- transcribe(pcm): POST /v1/stt/transcriptions, a multipart body with exactly two
  parts, "request" (JSON) and "audio" (a WAV file).
- synthesize(text): POST /v1/tts/speech. The answer is raw 16-bit PCM, which is
  wrapped in a WAV header here, so the panel plays it the same way as Sarvam's audio.

Every POST carries a fresh Idempotency-Key (Speko rejects a POST without one).
Speko-Request-ID and Speko-Attempt-ID are logged with every call: they tie a call to
its line on the Speko invoice.

Both methods return None when Speko fails, so the caller can fall back to Sarvam.
"""

import base64
import json
import logging
import time
import uuid
from typing import Optional

import httpx

import config

logger = logging.getLogger("angizo.speko")

ROUTING = {"mode": "auto", "objective": "balanced"}
LANGUAGE = "en"
TTS_SAMPLE_RATE = 16000  # every TTS model in Speko's catalog offers 16 kHz mono pcm_s16le


def base_url() -> str:
    """The Router's root. SPEKO_BASE_URL may be given with or without the /v1 suffix."""
    url = (getattr(config, "SPEKO_BASE_URL", "") or "https://router.speko.dev").strip().rstrip("/")
    return url[: -len("/v1")] if url.endswith("/v1") else url


def enabled() -> bool:
    """Speko is used when its key is set and ANGIZO_SPEECH_PROVIDER is not "sarvam"."""
    return bool(getattr(config, "SPEKO_API_KEY", "")) and getattr(config, "SPEECH_PROVIDER", "speko") == "speko"


def pcm_to_wav(pcm: bytes, sample_rate: int = 16000, channels: int = 1, bits: int = 16) -> bytes:
    """A 44-byte WAV header in front of raw little-endian PCM."""
    block_align = channels * bits // 8
    header = b"".join([
        b"RIFF", (36 + len(pcm)).to_bytes(4, "little"), b"WAVE",
        b"fmt ", (16).to_bytes(4, "little"), (1).to_bytes(2, "little"),
        channels.to_bytes(2, "little"), sample_rate.to_bytes(4, "little"),
        (sample_rate * block_align).to_bytes(4, "little"), block_align.to_bytes(2, "little"),
        bits.to_bytes(2, "little"),
        b"data", len(pcm).to_bytes(4, "little"),
    ])
    return header + pcm


def _error_text(res: httpx.Response) -> str:
    try:
        err = res.json().get("error", {})
        return f"{err.get('code')}: {err.get('message')} (hint: {err.get('hint')})"
    except Exception:
        return res.text[:200]


class SpekoClient:
    def __init__(self, timeout: float = 15.0):
        self.timeout = timeout
        self.last_route: dict = {}  # provider, model, request_id, attempt_id of the last call

    def _headers(self) -> dict:
        return {
            "Authorization": f"Bearer {config.SPEKO_API_KEY}",
            "Idempotency-Key": str(uuid.uuid4()),
        }

    def _log_route(self, what: str, res: httpx.Response, started: float, extra: str = "", route: dict = None) -> None:
        route = route or {}  # the STT body repeats the route; headers win when both are there
        self.last_route = {
            "provider": res.headers.get("Speko-Provider") or route.get("provider", ""),
            "model": res.headers.get("Speko-Model") or route.get("model", ""),
            "request_id": res.headers.get("Speko-Request-ID", ""),
            "attempt_id": res.headers.get("Speko-Attempt-ID") or route.get("attempt_id", ""),
            "ms": round((time.perf_counter() - started) * 1000),
        }
        r = self.last_route
        logger.info(
            f"[Speko {what}] {r['provider']}/{r['model']} in {r['ms']} ms {extra}"
            f"request={r['request_id']} attempt={r['attempt_id']}"
        )

    async def transcribe(self, pcm: bytes, sample_rate: int = 16000) -> Optional[str]:
        """The words in 16-bit mono PCM audio ("" for silence), or None if Speko failed."""
        request_part = json.dumps({"routing": ROUTING, "language": LANGUAGE}, separators=(",", ":"))
        files = {
            "request": (None, request_part, "application/json"),
            "audio": ("command.wav", pcm_to_wav(pcm, sample_rate), "application/octet-stream"),
        }
        started = time.perf_counter()
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                res = await client.post(f"{base_url()}/v1/stt/transcriptions", headers=self._headers(), files=files)
        except Exception as e:
            logger.warning(f"[Speko STT] Network error: {e}")
            return None
        if res.status_code != 200:
            logger.warning(f"[Speko STT] {res.status_code} {_error_text(res)}")
            return None
        body = res.json()
        text = (body.get("text") or "").strip()
        self._log_route("STT", res, started, f"heard '{text}' ", body.get("route"))
        return text

    async def synthesize(self, text: str) -> Optional[str]:
        """Base64 WAV audio of `text`, or None if Speko failed."""
        payload = {
            "routing": ROUTING,
            "input": text,
            "language": LANGUAGE,
            "audio": {"encoding": "pcm_s16le", "sample_rate_hz": TTS_SAMPLE_RATE, "channels": 1},
        }
        voice = getattr(config, "SPEKO_TTS_VOICE", "")
        if voice:
            payload["voice"] = voice
        started = time.perf_counter()
        try:
            # A spoken reply that takes longer than this is better said by Sarvam instead.
            async with httpx.AsyncClient(timeout=min(self.timeout, 8.0)) as client:
                res = await client.post(f"{base_url()}/v1/tts/speech", headers=self._headers(), json=payload)
        except Exception as e:
            logger.warning(f"[Speko TTS] Network error: {e}")
            return None
        if res.status_code != 200:
            logger.warning(f"[Speko TTS] {res.status_code} {_error_text(res)}")
            return None
        if len(res.content) < 2:
            logger.warning("[Speko TTS] 200 response without audio.")
            return None
        chars = res.headers.get("Speko-Usage-Characters", "?")
        self._log_route("TTS", res, started, f"{chars} chars ")
        return base64.b64encode(pcm_to_wav(res.content, TTS_SAMPLE_RATE)).decode("ascii")


speko_client = SpekoClient()
