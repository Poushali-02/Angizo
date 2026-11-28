"""Speko Router speech (tools/speko.py), offline: every HTTP call goes to an in-memory handler."""

import asyncio
import base64
import json

import httpx
import pytest

import config
import tools.sarvam_tts as sarvam_module
from conftest import mock_httpx
from tools import speko
from tools.sarvam_stt import SarvamSTT
from tools.sarvam_tts import SarvamFillerTTS

ROUTE_HEADERS = {
    "Speko-Request-ID": "req_1",
    "Speko-Attempt-ID": "att_1",
    "Speko-Provider": "cartesia",
    "Speko-Model": "sonic-3",
    "Speko-Usage-Characters": "5",
}


@pytest.fixture
def speko_on(monkeypatch, sarvam_keys):
    monkeypatch.setattr(config, "SPEKO_API_KEY", "sk_test")
    monkeypatch.setattr(config, "SPEKO_BASE_URL", "https://router.speko.dev/v1")
    monkeypatch.setattr(config, "SPEECH_PROVIDER", "speko")
    monkeypatch.setattr(config, "SPEKO_TTS_VOICE", "")


@pytest.fixture
def sarvam_keys(monkeypatch):
    from tools.sarvam_key_manager import sarvam_key_manager
    monkeypatch.setattr(sarvam_key_manager, "keys", ["key-a"])
    monkeypatch.setattr(sarvam_key_manager, "current_index", 0)
    monkeypatch.setattr(sarvam_key_manager, "key_status", {
        "key-a": {"cooldown_until": 0, "consecutive_errors": 0, "total_requests": 0}})
    monkeypatch.setattr(config, "SARVAM_API_KEY", "key-a")


def test_base_url_takes_the_v1_suffix_or_not(monkeypatch):
    monkeypatch.setattr(config, "SPEKO_BASE_URL", "https://router.speko.dev/v1/")
    assert speko.base_url() == "https://router.speko.dev"
    monkeypatch.setattr(config, "SPEKO_BASE_URL", "https://router.speko.dev")
    assert speko.base_url() == "https://router.speko.dev"


def test_speko_is_off_without_a_key_or_when_sarvam_is_chosen(monkeypatch):
    monkeypatch.setattr(config, "SPEKO_API_KEY", "")
    assert not speko.enabled()
    monkeypatch.setattr(config, "SPEKO_API_KEY", "sk_test")
    monkeypatch.setattr(config, "SPEECH_PROVIDER", "sarvam")
    assert not speko.enabled()


def test_tts_sends_the_key_routing_and_audio_format_and_returns_wav(monkeypatch, speko_on):
    pcm = b"\x01\x00" * 800
    calls = mock_httpx(monkeypatch, sarvam_module, lambda req: httpx.Response(200, content=pcm, headers=ROUTE_HEADERS))

    audio = asyncio.run(SarvamFillerTTS().generate_filler_audio_base64("Hello"))

    assert audio.startswith("UklGR")  # a WAV file, which the panel plays as audio/wav
    assert base64.b64decode(audio)[44:] == pcm
    req = calls[0]
    assert str(req.url) == "https://router.speko.dev/v1/tts/speech"
    assert req.headers["Authorization"] == "Bearer sk_test"
    assert req.headers["Idempotency-Key"]
    body = json.loads(req.content)
    assert body["routing"] == {"mode": "auto", "objective": "balanced"}
    assert body["language"] == "en" and body["input"] == "Hello" and "voice" not in body
    assert body["audio"] == {"encoding": "pcm_s16le", "sample_rate_hz": 16000, "channels": 1}
    assert speko.speko_client.last_route["request_id"] == "req_1"
    assert speko.speko_client.last_route["attempt_id"] == "att_1"


def test_every_post_gets_its_own_idempotency_key(monkeypatch, speko_on):
    calls = mock_httpx(monkeypatch, sarvam_module, lambda req: httpx.Response(200, content=b"\0\0" * 10))
    asyncio.run(speko.speko_client.synthesize("one"))
    asyncio.run(speko.speko_client.synthesize("two"))
    assert calls[0].headers["Idempotency-Key"] != calls[1].headers["Idempotency-Key"]


def test_speko_tts_failure_falls_back_to_sarvam(monkeypatch, speko_on):
    def handler(req):
        if "speko" in req.url.host:
            return httpx.Response(503, json={"error": {"code": "unavailable", "message": "down", "hint": "retry", "retryable": True}})
        return httpx.Response(200, json={"audios": ["FROM_SARVAM"]})

    calls = mock_httpx(monkeypatch, sarvam_module, handler)
    assert asyncio.run(SarvamFillerTTS().generate_filler_audio_base64("hello")) == "FROM_SARVAM"
    assert [c.url.host for c in calls] == ["router.speko.dev", "api.sarvam.ai"]


def test_stt_sends_two_parts_request_then_audio(monkeypatch, speko_on):
    def handler(req):
        return httpx.Response(200, json={
            "text": " what is my git status ",
            "route": {"provider": "deepgram", "model": "nova-3", "region": "us-east-1", "attempt_id": "att_9"},
            "usage": {"duration_ms": 1000},
        }, headers={"Speko-Request-ID": "req_9"})

    calls = mock_httpx(monkeypatch, sarvam_module, handler)
    heard = asyncio.run(SarvamSTT().transcribe_pcm_bytes(b"\0\0" * 1600))

    assert heard == "what is my git status"
    req = calls[0]
    assert str(req.url) == "https://router.speko.dev/v1/stt/transcriptions"
    assert req.headers["Idempotency-Key"]
    body = req.content
    request_at = body.index(b'name="request"')
    audio_at = body.index(b'name="audio"')
    assert request_at < audio_at  # Speko hashes the parts in this order
    assert b'{"routing":{"mode":"auto","objective":"balanced"},"language":"en"}' in body
    assert b"RIFF" in body[audio_at:]
    assert speko.speko_client.last_route == {
        "provider": "deepgram", "model": "nova-3", "request_id": "req_9", "attempt_id": "att_9",
        "ms": speko.speko_client.last_route["ms"],
    }


def test_silence_from_speko_is_not_sent_to_sarvam_again(monkeypatch, speko_on):
    calls = mock_httpx(monkeypatch, sarvam_module, lambda req: httpx.Response(200, json={
        "text": "", "route": {"provider": "p", "model": "m", "region": "r", "attempt_id": "a"}, "usage": {}}))
    assert asyncio.run(SarvamSTT().transcribe_pcm_bytes(b"\0\0" * 1600)) == ""
    assert len(calls) == 1


def test_speko_stt_failure_falls_back_to_sarvam(monkeypatch, speko_on):
    def handler(req):
        if "speko" in req.url.host:
            return httpx.Response(401, json={"error": {"code": "unauthorized", "message": "bad key", "hint": "check", "retryable": False}})
        return httpx.Response(200, json={"transcript": "from sarvam"})

    calls = mock_httpx(monkeypatch, sarvam_module, handler)
    stt = SarvamSTT(api_key="key-a")
    assert asyncio.run(stt.transcribe_pcm_bytes(b"\0\0" * 1600)) == "from sarvam"
    assert [c.url.host for c in calls] == ["router.speko.dev", "api.sarvam.ai"]
