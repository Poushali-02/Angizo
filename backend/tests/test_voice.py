"""
Angizo's voice played by the backend (tools/voice_out.py, api/voice_router.py).
A fake output records what would have gone to the speakers: nothing is played.
"""

import asyncio
import base64
import io
import threading
import time
import wave

import numpy as np
import pytest

from api.voice_router import VoiceRouter, attach_speaker
from tools import voice_out
from tools.voice_out import Speaker, decode_wav, earcon_samples


def wav_b64(seconds=0.3, rate=16000, channels=1, value=1000):
    samples = np.full(int(seconds * rate) * channels, value, dtype="<i2")
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(samples.tobytes())
    return base64.b64encode(buf.getvalue()).decode("ascii")


class FakeOut:
    """Stands in for a speaker stream. Writing takes real time, like a speaker, but 20x faster."""
    log = []

    def __init__(self, rate):
        self.rate = rate
        self.samples = 0
        self.cut = None
        FakeOut.log.append(self)

    def write(self, samples):
        self.samples += len(samples)
        time.sleep(len(samples) / self.rate / 20)

    def finish(self, cut):
        self.cut = cut


@pytest.fixture(autouse=True)
def fresh_log():
    FakeOut.log = []


def wait_for(cond, timeout=3.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.01)
    return False


class Events:
    def __init__(self):
        self.seen = []
        self.done = threading.Event()

    def speaker(self):
        return Speaker(on_start=lambda: self.seen.append("start"),
                       on_done=lambda: (self.seen.append("done"), self.done.set()),
                       on_stop=lambda: self.seen.append("stop"), output=FakeOut)


# ── Decoding ─────────────────────────────────────────────────────────────────

def test_decode_wav_mono_and_stereo():
    samples, rate = decode_wav(wav_b64(0.1, 16000))
    assert rate == 16000 and len(samples) == 1600
    samples, rate = decode_wav(wav_b64(0.1, 22050, channels=2))
    assert rate == 22050 and len(samples) == 2205  # mixed down to one channel


def test_decode_refuses_what_is_not_a_wav():
    assert decode_wav(base64.b64encode(b"ID3 an mp3").decode()) is None
    assert decode_wav("not base64 at all!!") is None


def test_every_earcon_is_short_and_audible():
    for name in voice_out.EARCONS:
        s = earcon_samples(name)
        assert 0 < len(s) < voice_out.EARCON_RATE  # under a second
        assert np.abs(s).max() > 1000
    assert earcon_samples("nonsense") is None


def test_panel_setting_turns_it_off(monkeypatch):
    monkeypatch.setenv("ANGIZO_VOICE", "panel")
    assert not voice_out.wanted()
    monkeypatch.setenv("ANGIZO_VOICE", "backend")
    assert voice_out.wanted()


# ── The speaker ──────────────────────────────────────────────────────────────

def test_clips_play_in_order_then_done_once():
    ev = Events()
    sp = ev.speaker()
    assert sp.say_clip(wav_b64(0.3, 16000))
    assert sp.say_clip(wav_b64(0.2, 24000))
    assert ev.done.wait(3)
    assert ev.seen == ["start", "done"]
    assert [(o.rate, o.samples, o.cut) for o in FakeOut.log] == [(16000, 4800, False), (24000, 4800, False)]


def test_an_mp3_is_refused_so_the_panel_can_play_it():
    sp = Events().speaker()
    assert not sp.say_clip(base64.b64encode(b"ID3....").decode())
    assert FakeOut.log == []


def test_stream_plays_chunks_as_they_arrive():
    ev = Events()
    sp = ev.speaker()
    sp.open_stream("s1")
    pcm = np.full(2400, 500, dtype="<i2").tobytes()
    for _ in range(3):
        sp.stream_chunk("s1", pcm, 24000)
        time.sleep(0.02)
    assert not ev.done.is_set()  # still open: more may come
    sp.stream_end("s1")
    assert ev.done.wait(3)
    assert len(FakeOut.log) == 1 and FakeOut.log[0].samples == 7200 and FakeOut.log[0].cut is False


def test_stream_that_failed_before_any_audio_plays_its_fallback():
    ev = Events()
    sp = ev.speaker()
    sp.open_stream("s2")
    sp.stream_end("s2", wav_b64(0.1, 16000))
    assert ev.done.wait(3)
    assert [(o.rate, o.samples) for o in FakeOut.log] == [(16000, 1600)]


def test_stop_cuts_off_and_forgets_the_queue():
    ev = Events()
    sp = ev.speaker()
    sp.say_clip(wav_b64(4.0, 16000))  # 0.2 s with the fake's speed-up
    sp.say_clip(wav_b64(4.0, 16000))
    assert wait_for(lambda: FakeOut.log and FakeOut.log[0].samples > 0)
    sp.stop()
    assert wait_for(lambda: FakeOut.log[0].cut is not None)
    time.sleep(0.1)
    assert FakeOut.log[0].cut is True and FakeOut.log[0].samples < 64000
    assert len(FakeOut.log) == 1        # the second clip never started
    assert ev.seen == ["start", "stop"]  # cut off is not "done": no follow-up listening
    assert not sp.playing
    # It talks again afterwards
    sp.say_clip(wav_b64(0.1, 16000))
    assert ev.done.wait(3)
    assert ev.seen == ["start", "stop", "start", "done"]


# ── The router ───────────────────────────────────────────────────────────────

class FakeWs:
    def __init__(self):
        self.sent = []

    async def send_json(self, msg):
        self.sent.append(msg)


class FakeSpeaker:
    def __init__(self, playable=True):
        self.calls = []
        self.playable = playable

    def say_clip(self, b64):
        self.calls.append(("clip", b64))
        return self.playable

    def open_stream(self, sid):
        self.calls.append(("open", sid))

    def stream_chunk(self, sid, pcm, rate):
        self.calls.append(("chunk", sid, len(pcm), rate))

    def stream_end(self, sid, fallback=""):
        self.calls.append(("end", sid, fallback))

    def earcon(self, name):
        self.calls.append(("earcon", name))

    def stop(self):
        self.calls.append(("stop",))

    def close(self):
        self.calls.append(("close",))


def test_router_without_a_speaker_changes_nothing():
    r = VoiceRouter(FakeWs(), None)
    msg = {"type": "action_result", "detail": "ok", "audio_base64": "UklGRxxx"}
    assert r.route(msg) is msg
    assert not r.local


def test_router_plays_a_clip_and_keeps_the_text():
    sp = FakeSpeaker()
    r = VoiceRouter(FakeWs(), sp)
    out = r.route({"type": "action_result", "detail": "Committed.", "audio_base64": "UklGRxxx"})
    assert out == {"type": "action_result", "detail": "Committed.", "audio_base64": "", "voice": "backend"}
    assert sp.calls == [("clip", "UklGRxxx")]


def test_router_leaves_audio_it_cannot_play_for_the_panel():
    r = VoiceRouter(FakeWs(), FakeSpeaker(playable=False))
    out = r.route({"type": "audio_narration", "narration": "hi", "audio_base64": "SUQzmp3"})
    assert out["audio_base64"] == "SUQzmp3" and out["voice"] == "backend"


def test_router_plays_a_stream_and_sends_no_chunks():
    sp = FakeSpeaker()
    r = VoiceRouter(FakeWs(), sp)
    head = r.route({"type": "action_result", "detail": "Long answer", "audio_base64": "", "audio_stream": "s7"})
    assert head["audio_stream"] == "" and head["detail"] == "Long answer"
    pcm = base64.b64encode(b"\x01\x00" * 100).decode()
    assert r.route({"type": "audio_chunk", "stream": "s7", "sample_rate": 24000, "pcm_base64": pcm}) is None
    assert r.route({"type": "audio_chunk", "stream": "s7", "done": True, "audio_base64": ""}) is None
    assert sp.calls == [("open", "s7"), ("chunk", "s7", 200, 24000), ("end", "s7", "")]


def test_router_beeps_for_the_mic_and_stops_on_barge_in():
    sp = FakeSpeaker()
    r = VoiceRouter(FakeWs(), sp)
    r.route({"type": "mic_status", "state": "recording"})
    r.route({"type": "mic_status", "state": "recording"})
    r.route({"type": "mic_status", "state": "transcribing"})
    r.route({"type": "mic_status", "state": "idle"})
    r.route({"type": "barge_in"})
    assert sp.calls == [("earcon", "mic_on"), ("earcon", "mic_off"), ("stop",)]


def test_router_ticks_until_the_answer(monkeypatch):
    monkeypatch.setattr("api.voice_router.TICK_EVERY_S", 0.02)
    sp = FakeSpeaker()

    async def run():
        r = VoiceRouter(FakeWs(), sp)
        r.route({"type": "ack", "text": "On it.", "audio_base64": ""})
        await asyncio.sleep(0.3)  # about 15 ticks; a busy machine still fits 3
        r.route({"type": "action_result", "detail": "done"})
        ticks = sp.calls.count(("earcon", "tick"))
        await asyncio.sleep(0.1)
        return ticks

    ticks = asyncio.run(run())
    assert ticks >= 3
    assert sp.calls.count(("earcon", "tick")) == ticks  # no tick after the answer


def test_attach_speaker_runs_callbacks_on_the_event_loop():
    seen = []

    async def run():
        loop = asyncio.get_running_loop()

        def make(on_start, on_done, on_stop):
            on_start()  # as the speaker thread would, from another thread
            return FakeSpeaker()

        r = attach_speaker(FakeWs(), loop, on_start=lambda: seen.append(threading.current_thread().name),
                           on_done=lambda: None, on_stop=lambda: None, make_speaker=make)
        await asyncio.sleep(0.01)
        return r

    r = asyncio.run(run())
    assert r.local and seen == [threading.main_thread().name]


def test_answering_a_question_stops_angizo_reading_it(monkeypatch, git_repo, fake_llm, fake_voice):
    """Alt+Y, Alt+N, the panel's buttons or a spoken yes cut off the rest of the question."""
    from fastapi.testclient import TestClient

    import api.ws as ws_module
    from main import app

    speaker = FakeSpeaker()
    monkeypatch.setattr(ws_module, "_make_speaker", lambda **callbacks: speaker)
    with TestClient(app) as client:
        with client.websocket_connect("/ws/session") as socket:
            socket.send_json({"type": "set_workspace", "workspace_path": str(git_repo)})
            assert socket.receive_json()["voice"] == "backend"
            socket.send_json({"type": "confirm_response", "confirmed": False})
            socket.receive_json()  # whatever it answers (nothing was waiting)
    assert ("stop",) in speaker.calls


def test_two_windows_take_turns_instead_of_talking_together():
    spans = []

    class TimedOut(FakeOut):
        def __init__(self, rate):
            super().__init__(rate)
            self.start = time.monotonic()

        def finish(self, cut):
            super().finish(cut)
            spans.append((self.start, time.monotonic()))

    a, b = Events(), Events()
    sp_a = Speaker(on_done=a.done.set, output=TimedOut)
    sp_b = Speaker(on_done=b.done.set, output=TimedOut)
    sp_a.say_clip(wav_b64(3.0, 16000))  # about 0.15 s each with the fake's speed-up
    sp_b.say_clip(wav_b64(3.0, 16000))
    assert a.done.wait(5) and b.done.wait(5)
    (s1, e1), (s2, e2) = sorted(spans)
    assert s2 >= e1 - 0.01, f"the second started at {s2 - s1:.3f}s, before the first ended at {e1 - s1:.3f}s"
