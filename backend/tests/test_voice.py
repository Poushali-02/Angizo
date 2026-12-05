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


HELLO = {"type": "hello", "protocol": 2, "client": "angizo-vscode", "version": "0.3.0", "voice": "backend"}


@pytest.fixture
def backend_allowed(monkeypatch):
    monkeypatch.setenv("ANGIZO_VOICE", "backend")


def speaking_router(speaker):
    r = VoiceRouter(FakeWs(), lambda: speaker)
    ack = r.negotiate(HELLO, client_is_local=True)
    assert ack["voice"] == "backend", ack
    return r


# ── Who speaks: the agreement with the window ────────────────────────────────

def test_a_window_that_never_says_hello_keeps_its_panel_voice(backend_allowed):
    """Any Angizo before 0.3.0: the backend stays silent and leaves the audio in, so one voice."""
    made = []
    r = VoiceRouter(FakeWs(), lambda: made.append(1) or FakeSpeaker())
    msg = {"type": "action_result", "detail": "ok", "audio_base64": "UklGRxxx"}
    assert r.route(msg) is msg
    assert not r.local and made == []  # no speaker is even opened


def test_a_local_window_asking_for_the_backend_gets_it(backend_allowed):
    r = VoiceRouter(FakeWs(), lambda: FakeSpeaker())
    ack = r.negotiate(HELLO, client_is_local=True)
    assert ack == {"type": "hello_ack", "protocol": 2, "voice": "backend",
                   "reason": "the backend plays it on this computer's speaker"}
    assert r.local


@pytest.mark.parametrize("hello, local, env, speaker, reason", [
    ({**HELLO, "voice": "panel"}, True, "backend", True, "the window asked for the panel"),
    (HELLO, True, "panel", True, "ANGIZO_VOICE=panel on the backend"),
    (HELLO, False, "backend", True, "the window is on another computer than the backend"),
    (HELLO, True, "backend", False, "the backend found no speaker"),
    ({"type": "hello"}, True, "backend", True, "the window asked for the panel"),
])
def test_every_other_case_leaves_the_voice_to_the_panel(monkeypatch, hello, local, env, speaker, reason):
    monkeypatch.setenv("ANGIZO_VOICE", env)
    r = VoiceRouter(FakeWs(), lambda: FakeSpeaker() if speaker else None)
    ack = r.negotiate(hello, client_is_local=local)
    assert (ack["voice"], ack["reason"]) == ("panel", reason)
    msg = {"type": "action_result", "detail": "ok", "audio_base64": "UklGRxxx"}
    assert r.route(msg) is msg  # the audio stays for the panel


def test_switching_to_the_panel_mid_session_silences_the_backend_first(backend_allowed):
    sp = FakeSpeaker()
    r = speaking_router(sp)
    r.route({"type": "action_result", "detail": "a long answer", "audio_base64": "UklGRxxx"})
    ack = r.negotiate({**HELLO, "voice": "panel"}, client_is_local=True)
    assert ack["voice"] == "panel" and ("stop",) in sp.calls
    msg = {"type": "action_result", "detail": "next", "audio_base64": "UklGRyyy"}
    assert r.route(msg) is msg  # from now on the panel plays it
    assert r.negotiate(HELLO, client_is_local=True)["voice"] == "backend"  # and back again


def test_messages_from_vscode_about_the_voice_are_ignored_while_the_panel_speaks(backend_allowed):
    sp = FakeSpeaker()
    r = VoiceRouter(FakeWs(), lambda: sp)
    r.negotiate({**HELLO, "voice": "panel"}, client_is_local=True)
    r.stop_speech()
    r.earcon("tick")
    assert sp.calls == []


# ── While the backend speaks ─────────────────────────────────────────────────

def test_router_plays_a_clip_and_keeps_the_text(backend_allowed):
    sp = FakeSpeaker()
    r = speaking_router(sp)
    out = r.route({"type": "action_result", "detail": "Committed.", "audio_base64": "UklGRxxx"})
    assert out == {"type": "action_result", "detail": "Committed.", "audio_base64": ""}
    assert sp.calls == [("clip", "UklGRxxx")]


def test_router_leaves_audio_it_cannot_play_for_the_panel(backend_allowed):
    r = speaking_router(FakeSpeaker(playable=False))
    out = r.route({"type": "audio_narration", "narration": "hi", "audio_base64": "SUQzmp3"})
    assert out["audio_base64"] == "SUQzmp3"


def test_router_plays_a_stream_and_sends_no_chunks(backend_allowed):
    sp = FakeSpeaker()
    r = speaking_router(sp)
    head = r.route({"type": "action_result", "detail": "Long answer", "audio_base64": "", "audio_stream": "s7"})
    assert head["audio_stream"] == "" and head["detail"] == "Long answer"
    pcm = base64.b64encode(b"\x01\x00" * 100).decode()
    assert r.route({"type": "audio_chunk", "stream": "s7", "sample_rate": 24000, "pcm_base64": pcm}) is None
    assert r.route({"type": "audio_chunk", "stream": "s7", "done": True, "audio_base64": ""}) is None
    assert sp.calls == [("open", "s7"), ("chunk", "s7", 200, 24000), ("end", "s7", "")]


def test_router_beeps_for_the_mic_and_stops_on_barge_in(backend_allowed):
    sp = FakeSpeaker()
    r = speaking_router(sp)
    r.route({"type": "mic_status", "state": "recording"})
    r.route({"type": "mic_status", "state": "recording"})
    r.route({"type": "mic_status", "state": "transcribing"})
    r.route({"type": "mic_status", "state": "idle"})
    r.route({"type": "barge_in"})
    assert sp.calls == [("earcon", "mic_on"), ("earcon", "mic_off"), ("stop",)]


def test_router_ticks_until_the_answer(monkeypatch, backend_allowed):
    monkeypatch.setattr("api.voice_router.TICK_EVERY_S", 0.02)
    sp = FakeSpeaker()

    async def run():
        r = speaking_router(sp)
        r.route({"type": "ack", "text": "On it.", "audio_base64": ""})
        await asyncio.sleep(0.3)  # about 15 ticks; a busy machine still fits 3
        r.route({"type": "action_result", "detail": "done"})
        ticks = sp.calls.count(("earcon", "tick"))
        await asyncio.sleep(0.1)
        return ticks

    ticks = asyncio.run(run())
    assert ticks >= 3
    assert sp.calls.count(("earcon", "tick")) == ticks  # no tick after the answer


def test_the_speaker_is_made_on_agreement_and_calls_back_on_the_event_loop(backend_allowed):
    seen = []

    async def run():
        loop = asyncio.get_running_loop()

        def make(on_start, on_done, on_stop):
            on_start()  # as the speaker thread would, from another thread
            return FakeSpeaker()

        r = attach_speaker(FakeWs(), loop, on_start=lambda: seen.append(threading.current_thread().name),
                           on_done=lambda: None, on_stop=lambda: None, make_speaker=make)
        assert seen == []  # nothing is opened before the window says hello
        r.negotiate(HELLO, client_is_local=True)
        await asyncio.sleep(0.01)
        return r

    r = asyncio.run(run())
    assert r.local and seen == [threading.main_thread().name]


# ── Over a real WebSocket session ────────────────────────────────────────────

def _session(monkeypatch, speaker, local=True):
    from fastapi.testclient import TestClient

    import api.ws as ws_module
    from main import app

    monkeypatch.setenv("ANGIZO_VOICE", "backend")
    monkeypatch.setattr(ws_module, "_make_speaker", lambda **callbacks: speaker)
    monkeypatch.setattr(ws_module, "_client_is_local", lambda ws: local)
    return TestClient(app)


def test_hello_over_the_socket_and_answering_stops_the_question(monkeypatch, git_repo, fake_llm, fake_voice):
    """Alt+Y, Alt+N, the panel's buttons or a spoken yes cut off the rest of the question."""
    speaker = FakeSpeaker()
    with _session(monkeypatch, speaker) as client:
        with client.websocket_connect("/ws/session") as socket:
            socket.send_json(HELLO)
            assert socket.receive_json()["voice"] == "backend"
            socket.send_json({"type": "set_workspace", "workspace_path": str(git_repo)})
            assert socket.receive_json()["type"] == "workspace_ack"
            socket.send_json({"type": "confirm_response", "confirmed": False})
            socket.receive_json()  # whatever it answers (nothing was waiting)
    assert ("stop",) in speaker.calls


def test_an_old_window_over_the_socket_gets_the_audio_and_no_backend_voice(monkeypatch, git_repo, fake_llm,
                                                                         fake_voice):
    speaker = FakeSpeaker()
    with _session(monkeypatch, speaker) as client:
        with client.websocket_connect("/ws/session") as socket:
            socket.send_json({"type": "set_workspace", "workspace_path": str(git_repo)})
            assert socket.receive_json()["type"] == "workspace_ack"
            socket.send_json({"type": "say", "text": "Hearing on."})
            msg = socket.receive_json()
            assert msg["type"] == "audio_narration" and msg["audio_base64"]  # the panel plays it
    assert speaker.calls == []


def test_a_window_on_another_computer_keeps_its_panel_voice(monkeypatch, git_repo, fake_llm, fake_voice):
    speaker = FakeSpeaker()
    with _session(monkeypatch, speaker, local=False) as client:
        with client.websocket_connect("/ws/session") as socket:
            socket.send_json(HELLO)
            ack = socket.receive_json()
            assert ack["voice"] == "panel" and "another computer" in ack["reason"]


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


# ── Stop: the whole reply, not just the sentence playing ─────────────────────

def test_stop_also_silences_the_rest_of_the_reply(backend_allowed):
    sp = FakeSpeaker()
    r = speaking_router(sp)
    r.route({"type": "action_result", "detail": "Three files changed. ...", "audio_base64": "first"})
    r.stop_speech()
    rest = r.route({"type": "audio_narration", "channel": "agent_continuation", "rest_of_reply": True,
                    "narration": "The rest of it.", "audio_base64": "rest"})
    assert rest["narration"] == "The rest of it." and rest["audio_base64"] == ""  # shown, not heard
    streamed = r.route({"type": "audio_narration", "channel": "agent_continuation", "rest_of_reply": True,
                        "narration": "More.", "audio_stream": "s9"})
    assert streamed["audio_stream"] == ""
    pcm = base64.b64encode(b"\x01\x00" * 10).decode()
    assert r.route({"type": "audio_chunk", "stream": "s9", "pcm_base64": pcm}) is None
    assert r.route({"type": "audio_chunk", "stream": "s9", "done": True}) is None
    assert sp.calls == [("clip", "first"), ("stop",)]
    # The next thing Angizo says is heard again
    r.route({"type": "audio_narration", "channel": "observer", "narration": "Saved.", "audio_base64": "ack"})
    r.route({"type": "audio_narration", "channel": "agent_continuation", "rest_of_reply": True,
             "narration": "x", "audio_base64": "rest2"})
    assert sp.calls[-2:] == [("clip", "ack"), ("clip", "rest2")]


def test_without_stop_the_rest_of_the_reply_plays(backend_allowed):
    sp = FakeSpeaker()
    r = speaking_router(sp)
    r.route({"type": "action_result", "detail": "a", "audio_base64": "first"})
    r.route({"type": "audio_narration", "rest_of_reply": True, "narration": "b", "audio_base64": "rest"})
    assert sp.calls == [("clip", "first"), ("clip", "rest")]


def test_pressing_the_mic_after_stop_lets_angizo_speak_again(backend_allowed):
    sp = FakeSpeaker()
    r = speaking_router(sp)
    r.stop_speech()
    r.route({"type": "mic_status", "state": "recording"})
    r.route({"type": "audio_narration", "rest_of_reply": True, "narration": "b", "audio_base64": "rest"})
    assert ("clip", "rest") in sp.calls
