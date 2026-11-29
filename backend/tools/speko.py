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
- stream_speech(text): the WebSocket /v1/tts/stream. Audio arrives in small binary
  chunks while it is still being made, so a reply starts playing in a fraction of the
  time the one-shot call takes. api/ws.py forwards each chunk to the panel as it comes.

Every POST carries a fresh Idempotency-Key (Speko rejects a POST without one).
Speko-Request-ID and Speko-Attempt-ID are logged with every call: they tie a call to
its line on the Speko invoice.

Both methods return None when Speko fails, so the caller can fall back to Sarvam.
"""

import asyncio
import base64
import json
import logging
import time
import uuid
from typing import AsyncIterator, Optional

import httpx
from websockets.asyncio.client import connect as ws_connect

import config

logger = logging.getLogger("angizo.speko")

ROUTING = {"mode": "auto", "objective": "balanced"}
LANGUAGE = "en"
TTS_SAMPLE_RATE = 16000  # every TTS model in Speko's catalog offers 16 kHz mono pcm_s16le
# The stream asks for 24 kHz: older Router versions ignore the requested format and always
# stream 24 kHz mono, so asking for it is the one way to be sure what the chunks hold.
STREAM_SAMPLE_RATE = 24000
STREAM_READY_TIMEOUT_S = 5.0   # connect + session.ready
STREAM_CHUNK_TIMEOUT_S = 8.0   # longest silence between two frames before giving up


class SpekoStreamError(Exception):
    """The stream failed. `audio_sent` says whether any audio had already been yielded."""

    def __init__(self, message: str, audio_sent: bool = False):
        super().__init__(message)
        self.audio_sent = audio_sent


def stream_enabled() -> bool:
    return enabled() and getattr(config, "SPEKO_TTS_STREAM", True)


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


    async def stream_speech(self, text: str) -> AsyncIterator[bytes]:
        """
        Yield raw pcm_s16le mono audio at STREAM_SAMPLE_RATE, chunk by chunk, as Speko makes it.
        Raises SpekoStreamError on failure (its audio_sent tells the caller whether anything
        was yielded first, so it knows whether a fallback can still be played instead).
        """
        url = base_url().replace("https://", "wss://", 1).replace("http://", "ws://", 1) + "/v1/tts/stream"
        configure = {
            "type": "session.configure",
            "routing": ROUTING,
            "language": LANGUAGE,
            "audio": {"encoding": "pcm_s16le", "sample_rate_hz": STREAM_SAMPLE_RATE, "channels": 1},
        }
        voice = getattr(config, "SPEKO_TTS_VOICE", "")
        if voice:
            configure["voice"] = voice
        started = time.perf_counter()
        first_audio_ms = None
        audio_sent = False
        total = 0
        try:
            async with ws_connect(url, additional_headers=self._headers(), open_timeout=STREAM_READY_TIMEOUT_S,
                                  max_size=None) as ws:
                await ws.send(json.dumps(configure, separators=(",", ":")))
                ready = json.loads(await asyncio.wait_for(ws.recv(), STREAM_READY_TIMEOUT_S))
                if ready.get("type") != "session.ready":
                    raise SpekoStreamError(f"expected session.ready, got {_event_error(ready)}")
                route = ready.get("route") or {}
                fmt = ready.get("audio") or {}
                if fmt and (fmt.get("encoding") != "pcm_s16le" or fmt.get("sample_rate_hz") != STREAM_SAMPLE_RATE
                            or fmt.get("channels") != 1):
                    raise SpekoStreamError(f"unexpected audio format {fmt}")
                await ws.send(json.dumps({"type": "input.append", "text": text}))
                await ws.send(json.dumps({"type": "input.commit"}))
                while True:
                    frame = await asyncio.wait_for(ws.recv(), STREAM_CHUNK_TIMEOUT_S)
                    if isinstance(frame, (bytes, bytearray)):
                        if frame:
                            if first_audio_ms is None:
                                first_audio_ms = round((time.perf_counter() - started) * 1000)
                            total += len(frame)
                            audio_sent = True
                            yield bytes(frame)
                        continue
                    event = json.loads(frame)
                    kind = event.get("type")
                    if kind == "utterance.done":
                        break
                    if kind in ("error", "session.closed"):
                        raise SpekoStreamError(f"stream ended early: {_event_error(event)}", audio_sent)
                await ws.send(json.dumps({"type": "session.close"}))  # Speko answers with session.closed
        except SpekoStreamError as e:
            e.audio_sent = e.audio_sent or audio_sent
            logger.warning(f"[Speko TTS stream] {e}")
            raise
        except Exception as e:
            logger.warning(f"[Speko TTS stream] {type(e).__name__}: {e}")
            raise SpekoStreamError(str(e) or type(e).__name__, audio_sent) from e
        self.last_route = {
            "provider": route.get("provider", ""), "model": route.get("model", ""),
            "request_id": ready.get("request_id", ""), "attempt_id": route.get("attempt_id", ""),
            "ms": round((time.perf_counter() - started) * 1000), "first_audio_ms": first_audio_ms,
        }
        r = self.last_route
        logger.info(
            f"[Speko TTS stream] {r['provider']}/{r['model']}: first audio in {first_audio_ms} ms, "
            f"done in {r['ms']} ms, {total / 2 / STREAM_SAMPLE_RATE:.2f} s of audio "
            f"request={r['request_id']} attempt={r['attempt_id']}"
        )


def _event_error(event: dict) -> str:
    err = event.get("error") or {}
    if err:
        return f"{err.get('code')}: {err.get('message')} (hint: {err.get('hint')})"
    return str(event.get("type"))


speko_client = SpekoClient()
