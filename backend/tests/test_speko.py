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
    monkeypatch.setattr(config, "SPEKO_TTS_STREAM", True)
    monkeypatch.setattr(config, "SPEKO_STT_STREAM", True)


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


# ── Streaming TTS (/v1/tts/stream) ─────────────────────────────────────────

class FakeSpekoSocket:
    """Stands in for the WebSocket: records what Angizo sends, replays scripted frames."""

    def __init__(self, frames):
        self.frames = list(frames)
        self.sent = []
        self.headers = None

    def __call__(self, url, additional_headers=None, **kwargs):
        self.url = url
        self.headers = additional_headers
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def send(self, data):
        self.sent.append(json.loads(data))

    async def recv(self):
        if not self.frames:
            raise ConnectionError("closed")
        return self.frames.pop(0)


READY = json.dumps({"type": "session.ready", "request_id": "req_s",
                    "route": {"provider": "cartesia", "model": "sonic-3", "region": "r", "attempt_id": "att_s"},
                    "audio": {"encoding": "pcm_s16le", "sample_rate_hz": 24000, "channels": 1}})


async def _collect(gen):
    return [c async for c in gen]


def test_stream_sends_configure_text_and_commit_and_yields_chunks(monkeypatch, speko_on):
    sock = FakeSpekoSocket([READY, json.dumps({"type": "utterance.started", "sequence": 1}),
                            b"\x01\x00" * 10, b"\x02\x00" * 10,
                            json.dumps({"type": "utterance.done", "sequence": 1})])
    monkeypatch.setattr(speko, "ws_connect", sock)

    chunks = asyncio.run(_collect(speko.speko_client.stream_speech("Hello there")))

    assert chunks == [b"\x01\x00" * 10, b"\x02\x00" * 10]
    assert sock.url == "wss://router.speko.dev/v1/tts/stream"
    assert sock.headers["Authorization"] == "Bearer sk_test" and sock.headers["Idempotency-Key"]
    configure, append, commit, close = sock.sent
    assert configure == {"type": "session.configure", "routing": {"mode": "auto", "objective": "balanced"},
                         "language": "en", "audio": {"encoding": "pcm_s16le", "sample_rate_hz": 24000, "channels": 1}}
    assert append == {"type": "input.append", "text": "Hello there"}
    assert commit == {"type": "input.commit"} and close == {"type": "session.close"}
    assert speko.speko_client.last_route["request_id"] == "req_s"
    assert speko.speko_client.last_route["provider"] == "cartesia"


def test_stream_error_before_audio_says_nothing_was_sent(monkeypatch, speko_on):
    err = json.dumps({"type": "error", "error": {"code": "provider_unavailable", "message": "down",
                                                 "hint": "retry", "retryable": True}})
    monkeypatch.setattr(speko, "ws_connect", FakeSpekoSocket([READY, err]))
    with pytest.raises(speko.SpekoStreamError) as info:
        asyncio.run(_collect(speko.speko_client.stream_speech("hi")))
    assert info.value.audio_sent is False


def test_stream_error_after_audio_says_audio_was_sent(monkeypatch, speko_on):
    monkeypatch.setattr(speko, "ws_connect", FakeSpekoSocket([READY, b"\x01\x00" * 4]))  # then the socket drops

    async def run():
        got = []
        with pytest.raises(speko.SpekoStreamError) as info:
            async for c in speko.speko_client.stream_speech("hi"):
                got.append(c)
        return got, info.value

    got, err = asyncio.run(run())
    assert got == [b"\x01\x00" * 4] and err.audio_sent is True


def test_stream_refuses_an_unexpected_audio_format(monkeypatch, speko_on):
    ready = json.loads(READY)
    ready["audio"]["sample_rate_hz"] = 16000
    monkeypatch.setattr(speko, "ws_connect", FakeSpekoSocket([json.dumps(ready)]))
    with pytest.raises(speko.SpekoStreamError):
        asyncio.run(_collect(speko.speko_client.stream_speech("hi")))


class FakePanel:
    def __init__(self):
        self.sent = []

    async def send_json(self, msg):
        self.sent.append(msg)


def _fake_stream(chunks, fail_after=None):
    async def gen(text):
        for i, c in enumerate(chunks):
            if fail_after is not None and i == fail_after:
                raise speko.SpekoStreamError("dropped", audio_sent=i > 0)
            yield c
        if fail_after is not None and fail_after >= len(chunks):
            raise speko.SpekoStreamError("dropped", audio_sent=bool(chunks))
    return gen


def test_reply_is_streamed_to_the_panel_then_cached(monkeypatch, speko_on):
    from api import ws as ws_api
    monkeypatch.setattr(sarvam_module.sarvam_tts_client, "_audio_cache", {})
    monkeypatch.setattr(speko.speko_client, "stream_speech", _fake_stream([b"\x01\x00" * 3000] * 4))
    panel = FakePanel()
    reply = "On main, 1 changed file. It adds retries."

    asyncio.run(ws_api.send_spoken(panel, {"type": "action_result", "status": "success", "detail": "x"}, reply))

    header, *chunks, done = panel.sent
    assert header["type"] == "action_result" and header["audio_base64"] == "" and header["audio_stream"]
    assert chunks and all(c["type"] == "audio_chunk" and c["stream"] == header["audio_stream"] for c in chunks)
    assert sum(len(base64.b64decode(c["pcm_base64"])) for c in chunks) == 24000
    assert all(c["sample_rate"] == 24000 for c in chunks)
    assert done == {"type": "audio_chunk", "stream": header["audio_stream"], "done": True}

    # The same reply again comes from the cache, as one ordinary message
    panel2 = FakePanel()
    asyncio.run(ws_api.send_spoken(panel2, {"type": "action_result", "status": "success", "detail": "x"}, reply))
    assert len(panel2.sent) == 1 and panel2.sent[0]["audio_base64"].startswith("UklGR")


def test_stream_failing_before_audio_sends_a_one_shot_clip_instead(monkeypatch, speko_on):
    from api import ws as ws_api
    monkeypatch.setattr(sarvam_module.sarvam_tts_client, "_audio_cache", {})
    monkeypatch.setattr(speko.speko_client, "stream_speech", _fake_stream([], fail_after=0))

    async def fallback(text):
        return "FALLBACK_WAV"

    monkeypatch.setattr(sarvam_module.sarvam_tts_client, "generate_filler_audio_base64", fallback)
    panel = FakePanel()
    asyncio.run(ws_api.send_spoken(panel, {"type": "action_result", "detail": "x"}, "Done."))

    header, done = panel.sent
    assert done["done"] is True and done["failed"] is True and done["audio_base64"] == "FALLBACK_WAV"


def test_stream_failing_midway_keeps_what_arrived(monkeypatch, speko_on):
    from api import ws as ws_api
    monkeypatch.setattr(sarvam_module.sarvam_tts_client, "_audio_cache", {})
    monkeypatch.setattr(speko.speko_client, "stream_speech", _fake_stream([b"\x01\x00" * 100], fail_after=1))
    panel = FakePanel()
    asyncio.run(ws_api.send_spoken(panel, {"type": "action_result", "detail": "x"}, "Done for now."))

    header, chunk, done = panel.sent
    assert len(base64.b64decode(chunk["pcm_base64"])) == 200
    assert done["failed"] is True and done["audio_base64"] == ""


def test_streaming_off_uses_the_one_shot_path(monkeypatch, speko_on):
    from api import ws as ws_api
    monkeypatch.setattr(config, "SPEKO_TTS_STREAM", False)

    async def one_shot(text):
        return "WAV_" + text

    monkeypatch.setattr(sarvam_module.sarvam_tts_client, "generate_filler_audio_base64", one_shot)
    panel = FakePanel()
    asyncio.run(ws_api.send_spoken(panel, {"type": "action_result", "detail": "x"}, "Done."))
    assert panel.sent[0]["audio_base64"] == "WAV_Done." and "audio_stream" not in panel.sent[0]


def test_prefetch_is_skipped_while_streaming(monkeypatch, speko_on):
    from tools import speech
    called = []

    async def one_shot(text):
        called.append(text)
        return "X"

    monkeypatch.setattr(sarvam_module.sarvam_tts_client, "generate_filler_audio_base64", one_shot)

    async def run():
        speech.prefetch_speech("On main.")
        await asyncio.sleep(0)

    asyncio.run(run())
    assert called == []


# ── Streaming STT (/v1/stt/stream) and the reused HTTPS client ──────────────

STT_READY = {"type": "session.ready", "request_id": "req_l", "commit_ids": True,
             "route": {"provider": "deepgram", "model": "nova-3", "region": "r", "attempt_id": "att_l"}}


class FakeSttSocket:
    """A live-transcription socket: answers input.commit with a final, session.close with closed."""

    def __init__(self, ready=None, early_finals=(), answer="what is my git status", commit_ids=True,
                 fail_connect=False, never_answer=False):
        self.ready = dict(ready or STT_READY, commit_ids=commit_ids)
        self.early_finals = list(early_finals)
        self.answer = answer
        self.fail_connect = fail_connect
        self.never_answer = never_answer
        self.text_sent = []
        self.audio = bytearray()
        self.inbox = None

    def __call__(self, url, additional_headers=None, **kwargs):
        if self.fail_connect:
            raise OSError("connection refused")
        self.url = url
        self.headers = additional_headers
        return self

    async def __aenter__(self):
        self.inbox = asyncio.Queue()
        self.inbox.put_nowait(json.dumps(self.ready))
        return self

    async def __aexit__(self, *exc):
        return False

    async def send(self, data):
        if isinstance(data, (bytes, bytearray)):
            self.audio += data
            while self.early_finals:  # a final Speko sends on its own during a pause
                self.inbox.put_nowait(json.dumps({"type": "transcript.final", "text": self.early_finals.pop(0)}))
            return
        msg = json.loads(data)
        self.text_sent.append(msg)
        if msg["type"] == "input.commit" and not self.never_answer:
            final = {"type": "transcript.final", "text": self.answer}
            if self.ready["commit_ids"]:
                final["commit_id"] = msg["commit_id"]
            self.inbox.put_nowait(json.dumps(final))
        elif msg["type"] == "session.close":
            self.inbox.put_nowait(json.dumps({"type": "session.closed", "usage": {"duration_ms": 1000}}))

    async def recv(self):
        return await self.inbox.get()


def _live_run(sock, chunks, monkeypatch, finish=True):
    """Feed (pcm, speech_heard) chunks to a LiveTranscriber, then finish or abort it."""
    monkeypatch.setattr(speko, "ws_connect", sock)

    async def run():
        live = speko.LiveTranscriber()
        live.start()
        for pcm, heard in chunks:
            live.offer(pcm, heard)
            await asyncio.sleep(0)
        await asyncio.sleep(0.01)
        if finish:
            return await live.finish()
        await live.abort()
        return None

    return asyncio.run(run())


def test_live_stt_holds_audio_until_speech_then_sends_it_all(monkeypatch, speko_on):
    sock = FakeSttSocket()
    text = _live_run(sock, [(b"\x00\x00" * 100, False), (b"\x01\x00" * 100, True), (b"\x02\x00" * 100, True)],
                     monkeypatch)

    assert text == "what is my git status"
    assert sock.url == "wss://router.speko.dev/v1/stt/stream"
    assert sock.headers["Idempotency-Key"]
    assert bytes(sock.audio) == b"\x00\x00" * 100 + b"\x01\x00" * 100 + b"\x02\x00" * 100  # backlog included
    configure = sock.text_sent[0]
    assert configure == {"type": "session.configure", "routing": {"mode": "auto", "objective": "balanced"},
                         "language": "en", "audio": {"encoding": "pcm_s16le", "sample_rate_hz": 16000, "channels": 1}}
    assert {"type": "input.commit", "commit_id": "angizo-end"} in sock.text_sent
    assert speko.speko_client.last_route["request_id"] == "req_l"


def test_live_stt_joins_finals_sent_during_pauses(monkeypatch, speko_on):
    sock = FakeSttSocket(early_finals=["commit my changes"], answer="and push them")
    text = _live_run(sock, [(b"\x01\x00" * 100, True)], monkeypatch)
    assert text == "commit my changes and push them"


def test_live_stt_without_commit_ids_takes_the_first_final_after_the_commit(monkeypatch, speko_on):
    sock = FakeSttSocket(early_finals=["review"], answer="my diff", commit_ids=False)
    text = _live_run(sock, [(b"\x01\x00" * 100, True)], monkeypatch)
    assert text == "review my diff"


def test_live_stt_streams_nothing_when_nobody_spoke(monkeypatch, speko_on):
    sock = FakeSttSocket()
    _live_run(sock, [(b"\x00\x00" * 100, False)] * 5, monkeypatch, finish=False)
    assert bytes(sock.audio) == b"" and not any(m["type"] == "input.commit" for m in sock.text_sent)


def test_live_stt_that_cannot_connect_returns_none_for_the_fallback(monkeypatch, speko_on):
    assert _live_run(FakeSttSocket(fail_connect=True), [(b"\x01\x00" * 100, True)], monkeypatch) is None


def test_live_stt_with_no_final_in_time_returns_none(monkeypatch, speko_on):
    monkeypatch.setattr(speko.LiveTranscriber, "FINAL_TIMEOUT_S", 0.05)
    assert _live_run(FakeSttSocket(never_answer=True), [(b"\x01\x00" * 100, True)], monkeypatch) is None


def _record_with(monkeypatch, sock):
    """The real record_backend_audio with a fake mic, a fake Speko socket and a fake agent."""
    import sys
    import types

    import numpy as np
    from api import ws as ws_module
    from tools import sarvam_stt

    rate = 16000
    quiet = lambda: np.full(rate // 10, 0.0005, dtype=np.float32)  # noqa: E731
    speech = lambda: (0.2 * np.sin(np.arange(rate // 10) / 3)).astype(np.float32)  # noqa: E731
    blocks = [quiet()] * 5 + [speech()] * 10 + [quiet()] * 20

    class InputStream:
        def __init__(self, samplerate, channels, dtype, callback, device=None):
            self.callback = callback

        def __enter__(self):
            for block in blocks:
                self.callback(block.reshape(-1, 1), len(block), None, None)
            return self

        def __exit__(self, *exc):
            return False

    uploads, heard = [], []

    async def fake_upload(pcm, sample_rate=16000):
        uploads.append(len(pcm))
        return "from the upload"

    async def fake_agent(ws, session_id, transcript):
        heard.append(transcript)

    monkeypatch.setitem(sys.modules, "sounddevice", types.SimpleNamespace(InputStream=InputStream))
    monkeypatch.setattr(speko, "ws_connect", sock)
    monkeypatch.setattr(sarvam_stt.sarvam_stt_client, "transcribe_pcm_bytes", fake_upload)
    monkeypatch.setattr(ws_module, "handle_voice_transcript", fake_agent)
    panel = FakePanel()
    asyncio.run(ws_module.record_backend_audio(panel, "s1"))
    return heard, uploads


def test_recording_is_transcribed_live_without_an_upload(monkeypatch, speko_on):
    sock = FakeSttSocket(answer="what is my git status")
    heard, uploads = _record_with(monkeypatch, sock)
    assert heard == ["what is my git status"] and uploads == []
    assert len(sock.audio) > 0


def test_recording_falls_back_to_the_upload_when_the_stream_fails(monkeypatch, speko_on):
    heard, uploads = _record_with(monkeypatch, FakeSttSocket(fail_connect=True))
    assert heard == ["from the upload"] and len(uploads) == 1


def test_https_client_is_reused_between_calls(monkeypatch, speko_on):
    made = []
    real = httpx.AsyncClient

    def counting(*args, **kwargs):
        made.append(1)
        kwargs["transport"] = httpx.MockTransport(lambda req: httpx.Response(200, content=b"\0\0" * 10))
        return real(*args, **kwargs)

    monkeypatch.setattr(speko.httpx, "AsyncClient", counting)

    async def two_calls():
        client = speko.SpekoClient()
        await client.synthesize("one")
        await client.synthesize("two")

    asyncio.run(two_calls())
    assert len(made) == 1
