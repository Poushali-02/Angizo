"""Hands-free mode (api/handsfree.py, tools/wake.py), offline: a fake microphone and a fake wake word model."""

import asyncio

import numpy as np
import pytest

from api import handsfree
from api.handsfree import HandsFree, build_greeting
from tools import wake


class FakePanel:
    def __init__(self):
        self.sent = []

    async def send_json(self, msg):
        self.sent.append(msg)


class FakeFeed:
    """Stands in for MicFeed: no sound card, blocks are pushed by the test."""
    device_name = "fake mic"

    def __init__(self, loop, on_idle, sample_rate=16000):
        self.on_idle = on_idle
        self.opened = False
        self.closed = False

    def open(self):
        self.opened = True

    def close(self):
        self.closed = True


class FakeDetector:
    def __init__(self):
        self.fed = 0
        self.fire = False

    def feed(self, samples):
        self.fed += len(samples)
        if self.fire:
            self.fire = False
            return True
        return False


def _hands_free(monkeypatch, said="review my diff", loader=None):
    """A HandsFree whose recordings return `said` (or "" for silence) without a microphone."""
    monkeypatch.setattr(handsfree, "MicFeed", FakeFeed)
    panel = FakePanel()
    recordings = []

    async def record(ws, session_id, feed=None, quiet_no_speech=False, no_speech_s=None, **kwargs):
        recordings.append({"feed": feed, "quiet": quiet_no_speech, "no_speech_s": no_speech_s, **kwargs})
        return said

    detector = FakeDetector()
    hf = HandsFree(panel, "s1", record, detector_loader=loader or (lambda: (detector, "")), mic_watch=None)
    return hf, panel, recordings, detector


def _block():
    return np.zeros((1280, 1), dtype=np.float32)


async def _settle():
    for _ in range(5):
        await asyncio.sleep(0)


def test_the_wake_phrase_starts_a_recording_from_the_open_stream(monkeypatch):
    hf, panel, recordings, detector = _hands_free(monkeypatch)

    async def run():
        assert await hf.start()
        hf.feed.on_idle(_block())          # ordinary sound: nothing happens
        detector.fire = True
        hf.feed.on_idle(_block())          # the phrase
        await _settle()

    asyncio.run(run())
    assert hf.feed.opened and detector.fed == 2560
    assert len(recordings) == 1 and recordings[0]["feed"] is hf.feed and recordings[0]["quiet"] is False
    assert {"type": "barge_in"} in panel.sent  # the phrase cuts Angizo off if it is talking
    assert panel.sent[0] == {"type": "hearing_status", "state": "waiting", "phrase": wake.wake_phrase()}


def test_after_an_answer_it_listens_again_without_the_phrase(monkeypatch):
    hf, panel, recordings, detector = _hands_free(monkeypatch)

    async def run():
        await hf.start()
        hf.listen()
        await _settle()
        hf.speech_done(busy=False)   # Angizo finished answering
        await _settle()

    asyncio.run(run())
    assert len(recordings) == 2
    follow_up = recordings[1]
    assert follow_up["quiet"] is True and follow_up["no_speech_s"] == handsfree.CONVERSATION_LISTEN_S
    assert sum(1 for m in panel.sent if m == {"type": "barge_in"}) == 1  # a follow-up does not cut anything off


def test_no_follow_up_while_the_agent_is_still_working(monkeypatch):
    hf, panel, recordings, detector = _hands_free(monkeypatch)

    async def run():
        await hf.start()
        hf.listen()
        await _settle()
        hf.speech_done(busy=True)   # only the "Reading your changes." acknowledgement finished
        await _settle()

    asyncio.run(run())
    assert len(recordings) == 1


def test_silence_in_a_follow_up_ends_the_conversation(monkeypatch):
    hf, panel, recordings, detector = _hands_free(monkeypatch, said="")

    async def run():
        await hf.start()
        hf.in_conversation = True
        hf.speech_done(busy=False)
        await _settle()
        hf.speech_done(busy=False)  # nothing was said: no further follow-up
        await _settle()

    asyncio.run(run())
    assert len(recordings) == 1 and hf.in_conversation is False


def test_hearing_off_releases_the_mic_and_ignores_the_phrase(monkeypatch):
    hf, panel, recordings, detector = _hands_free(monkeypatch)

    async def run():
        await hf.start()
        feed = hf.feed
        await hf.stop()
        detector.fire = True
        feed.on_idle(_block())  # a late block after stop
        hf.speech_done(busy=False)
        await _settle()
        return feed

    feed = asyncio.run(run())
    assert feed.closed and recordings == [] and detector.fed == 0
    assert panel.sent[-1] == {"type": "hearing_status", "state": "off"}


def test_without_the_engine_it_says_why_and_opens_no_mic(monkeypatch):
    hf, panel, recordings, detector = _hands_free(monkeypatch, loader=lambda: (None, "the wake word engine is not installed"))
    assert asyncio.run(hf.start()) is False
    assert hf.feed is None and not hf.enabled
    assert panel.sent == [{"type": "hearing_status", "state": "unavailable",
                           "detail": "the wake word engine is not installed"}]


def test_only_one_recording_at_a_time(monkeypatch):
    hf, panel, recordings, detector = _hands_free(monkeypatch)

    async def run():
        await hf.start()
        first = hf.listen()
        second = hf.listen()
        await _settle()
        return first, second

    assert asyncio.run(run()) == (True, False)


# ── The wake word detector ──────────────────────────────────────────────────

class FakeModel:
    def __init__(self, scores):
        self.scores = list(scores)
        self.frames = []

    def predict(self, frame):
        self.frames.append(len(frame))
        return {"hey_jarvis": self.scores.pop(0) if self.scores else 0.0}

    def reset(self):
        pass


def test_detector_scores_80_ms_frames_and_fires_once():
    model = FakeModel([0.1, 0.9, 0.95])
    d = wake.WakeDetector(model, threshold=0.5)
    assert d.feed(np.zeros(1000, dtype=np.int16)) is False   # less than a frame: nothing scored yet
    assert d.feed(np.zeros(280, dtype=np.int16)) is False    # one full frame now, it scores 0.1
    assert model.frames == [1280]
    assert d.feed(np.zeros(1280, dtype=np.int16)) is True    # 0.9
    assert d.feed(np.zeros(1280 * 5, dtype=np.int16)) is False  # cooldown: the same phrase does not fire twice


def test_wake_phrase_is_read_from_the_model_name(monkeypatch):
    monkeypatch.setenv("ANGIZO_WAKE_ENGINE", "local")
    monkeypatch.setenv("ANGIZO_WAKE_MODEL", "hey_jarvis_v0.1")
    assert wake.wake_phrase() == "Hey Jarvis"
    monkeypatch.setenv("ANGIZO_WAKE_MODEL", r"C:\models\hey_angizo.onnx")
    assert wake.wake_phrase() == "Hey Angizo"


def test_missing_engine_is_reported_not_raised(monkeypatch):
    import builtins
    real_import = builtins.__import__

    def no_openwakeword(name, *args, **kwargs):
        if name.startswith("openwakeword"):
            raise ImportError("no module")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", no_openwakeword)
    monkeypatch.setenv("ANGIZO_WAKE_ENGINE", "local")
    detector, why = wake.load_detector()
    assert detector is None and "pip install openwakeword" in why


# ── The greeting ────────────────────────────────────────────────────────────

def test_greeting_says_hello_where_you_are_and_how_to_talk():
    status = {"branch": "main", "changed_files": ["auth.py", "app.ts"]}
    assert build_greeting("Poushali", status, True, "Hey Jarvis", hour=20) == (
        "Good evening, Poushali. You're on main, with 2 changed files. Say Hey Jarvis when you need me.")
    assert build_greeting("", {"branch": "v1", "changed_files": []}, False, "Hey Jarvis", hour=9) == (
        "Good morning. You're on v1, with no changed files. Press Control Alt Space to talk to me.")
    assert "not a git repository" in build_greeting("A", {"error": "Not a git repository"}, False, "x", hour=13)


def test_greeting_is_spoken_with_the_workspace_status(monkeypatch, tmp_path):
    import subprocess
    from api import ws as ws_api

    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "config", "user.name", "Poushali Bhattacharyya"], check=True)
    (tmp_path / "a.py").write_text("x = 1\n")
    spoken = []

    async def fake_send_spoken(ws, message, text):
        spoken.append((message, text))

    monkeypatch.setattr(ws_api, "send_spoken", fake_send_spoken)
    monkeypatch.setitem(ws_api.session_workspaces, "g1", str(tmp_path))
    asyncio.run(ws_api.greet(FakePanel(), "g1", hearing_on=False))

    message, text = spoken[0]
    assert message["channel"] == "greeting"
    assert ", Poushali." in text and "with 1 changed file." in text


def test_greeting_without_workspace_says_no_directory_selected(monkeypatch):
    from api import ws as ws_api

    spoken = []

    async def fake_send_spoken(ws, message, text):
        spoken.append((message, text))

    monkeypatch.setattr(ws_api, "send_spoken", fake_send_spoken)
    asyncio.run(ws_api.greet(FakePanel(), "no-ws", hearing_on=False))

    message, text = spoken[0]
    assert message["channel"] == "greeting"
    assert "No directory is selected." in text


# ── "Hey Angizo" through Speko: the speech gate, silent sentences, match_wake ──

def _speko_hands_free(monkeypatch, heard, mic_users=None):
    """A Speko-engine HandsFree whose silent recordings return the strings in `heard`, in order."""
    monkeypatch.setattr(handsfree, "MicFeed", FakeFeed)
    panel = FakePanel()
    recordings, delivered = [], []
    answers = list(heard)

    async def record(ws, session_id, **kwargs):
        recordings.append(kwargs)
        return answers.pop(0) if answers else ""

    async def deliver(ws, session_id, transcript):
        delivered.append(transcript)

    hf = HandsFree(panel, "s1", record, deliver=deliver, detector_loader=lambda: (wake.SPEKO, ""),
                   mic_watch=(lambda: mic_users) if mic_users is not None else None)
    return hf, panel, recordings, delivered


def _level(value):
    return np.full((1600, 1), value, dtype=np.float32)


async def _talk(hf, quiet=0.002, loud=0.05):
    for _ in range(6):
        hf.feed.on_idle(_level(quiet))   # the room
    hf.feed.on_idle(_level(loud))        # someone starts talking...
    hf.feed.on_idle(_level(loud))        # ...for 0.2 s: that counts
    await _settle()


def test_a_sentence_addressed_to_angizo_runs_the_command_in_it(monkeypatch):
    hf, panel, recordings, delivered = _speko_hands_free(monkeypatch, ["Hey, Angiezo, review my diff."])

    async def run():
        await hf.start()
        await _talk(hf)

    asyncio.run(run())
    first = recordings[0]
    assert first["silent"] is True and first["deliver"] is False and first["feed"] is hf.feed
    assert len(first["prebuffer"]) == 5            # the half second before speech, so "Hey" is kept
    assert first["detector"].threshold == hf.gate.threshold
    assert delivered == ["review my diff"]
    assert {"type": "barge_in"} in panel.sent and hf.in_conversation is True


def test_talk_that_is_not_for_angizo_is_dropped_without_a_sound(monkeypatch):
    hf, panel, recordings, delivered = _speko_hands_free(monkeypatch, ["I built Angizo for blind developers."])

    async def run():
        await hf.start()
        await _talk(hf)

    asyncio.run(run())
    assert len(recordings) == 1 and delivered == []
    assert {"type": "barge_in"} not in panel.sent and hf.in_conversation is False


def test_hey_angizo_alone_gets_a_blip_and_listens_for_the_command(monkeypatch):
    hf, panel, recordings, delivered = _speko_hands_free(monkeypatch, ["Hey, anguizo.", "what is my git status"])

    async def run():
        await hf.start()
        await _talk(hf)

    asyncio.run(run())
    assert len(recordings) == 2
    second = recordings[1]
    assert not second.get("silent")                      # an ordinary, visible recording
    assert delivered == ["what is my git status"] and hf.in_conversation is True


def test_angizos_own_voice_does_not_open_the_gate(monkeypatch):
    hf, panel, recordings, delivered = _speko_hands_free(monkeypatch, ["Hey Angizo review my diff"])

    async def run():
        await hf.start()
        hf.speaking = True
        await _talk(hf)

    asyncio.run(run())
    assert recordings == []


def test_speech_gate_needs_two_loud_blocks_and_follows_the_room():
    gate = wake.SpeechGate()
    for _ in range(5):
        assert gate.feed(0.002) is False          # learning the room
    assert gate.threshold == max(gate.min_level, gate.factor * 0.002)
    assert gate.feed(0.05) is False               # one loud block: a click
    assert gate.feed(0.001) is False
    assert gate.feed(0.05) is False and gate.feed(0.05) is True
    before = gate.noise
    gate.feed(0.003)
    assert gate.noise > before                    # a louder room raises the threshold slowly


def test_match_wake_finds_the_name_only_at_the_start():
    cases = {
        "Hey, Angiezo, what is my Git status?": "what is my git status",   # heard live
        "Anghizo, review my diff.": "review my diff",                       # heard live
        "Hey, anguizo.": "",                                                # heard live
        "okay and gizo commit my changes": "commit my changes",
        "I built Angizo for blind developers.": None,                       # heard live: a mention, not a call
        "hey jarvis review": None,
        "Angela, review my diff": None,
        "": None,
    }
    for said, expected in cases.items():
        assert wake.match_wake(said) == expected, said


def test_hey_angizo_needs_speko(monkeypatch):
    import config
    monkeypatch.delenv("ANGIZO_WAKE_ENGINE", raising=False)
    monkeypatch.setattr(config, "SPEKO_API_KEY", "")
    detector, why = wake.load_detector()
    assert detector is None and "Speko" in why
    monkeypatch.setattr(config, "SPEKO_API_KEY", "sk_test")
    monkeypatch.setattr(config, "SPEECH_PROVIDER", "speko")
    assert wake.load_detector() == (wake.SPEKO, "")
    assert wake.wake_phrase() == "Hey Angizo"


def test_a_silent_recording_tells_the_panel_nothing(monkeypatch):
    import sys
    import types
    from api import ws as ws_module
    from tools import sarvam_stt
    from tools.vad import SilenceDetector

    rate = 16000
    speech = (0.2 * np.sin(np.arange(rate // 10) / 3)).astype(np.float32).reshape(-1, 1)
    quiet = np.full((rate // 10, 1), 0.0005, dtype=np.float32)

    class Feed:
        device_name = "fake"

        def capture(self, callback):
            import contextlib

            @contextlib.contextmanager
            def ctx():
                for block in [speech] * 5 + [quiet] * 20:
                    callback(block, len(block), None, None)
                yield self
            return ctx()

    uploads, ran = [], []

    async def fake_upload(pcm, sample_rate=16000):
        uploads.append(len(pcm))
        return "Hey Angizo review my diff"

    async def fake_agent(ws, session_id, transcript):
        ran.append(transcript)

    monkeypatch.setitem(sys.modules, "sounddevice", types.SimpleNamespace())
    monkeypatch.setattr(sarvam_stt.sarvam_stt_client, "transcribe_pcm_bytes", fake_upload)
    monkeypatch.setattr(ws_module, "handle_voice_transcript", fake_agent)
    detector = SilenceDetector(calibrate_ms=0)
    detector.threshold = 0.01
    panel = FakePanel()
    heard = asyncio.run(ws_module.record_backend_audio(panel, "s2", feed=Feed(), prebuffer=[speech] * 3,
                                                       detector=detector, silent=True, deliver=False))
    assert heard == "Hey Angizo review my diff"
    assert panel.sent == [] and ran == []
    # prebuffer (3) + speech (5) + the 1.2 s of quiet that ends it (12), as 16-bit samples
    assert uploads == [(3 + 5 + 12) * 1600 * 2]


# ── Conversation mode ────────────────────────────────────────────────────────

def _converse(monkeypatch, heard, mic_users=None):
    """Start with "Hey Angizo ...", then let Angizo "answer" after every command."""
    hf, panel, recordings, delivered = _speko_hands_free(monkeypatch, heard, mic_users)

    async def run():
        await hf.start()
        await _talk(hf)
        for _ in range(len(heard) + 2):
            hf.speech_done(busy=False)  # Angizo finished answering
            await _settle()

    asyncio.run(run())
    return hf, panel, recordings, delivered


def test_a_conversation_keeps_going_without_the_phrase(monkeypatch):
    hf, panel, recordings, delivered = _converse(monkeypatch, [
        "Hey Angizo, what is my git status?", "now commit them", "and push it", ""])
    assert delivered == ["what is my git status", "now commit them", "and push it"]
    follow_ups = recordings[1:]
    assert all(r["quiet_no_speech"] and r["no_speech_s"] == handsfree.CONVERSATION_LISTEN_S and r["deliver"] is False
               for r in follow_ups)
    assert hf.in_conversation is False  # the silence at the end closed it
    assert sum(1 for m in panel.sent if m == {"type": "barge_in"}) == 1  # turns don't cut anything off


def test_thanks_ends_the_conversation_and_is_not_a_command(monkeypatch):
    hf, panel, recordings, delivered = _converse(monkeypatch, [
        "Hey Angizo, review my diff", "Thanks, Angizo.", "this should never be heard"])
    assert delivered == ["review my diff"]
    assert len(recordings) == 2 and hf.in_conversation is False


def test_saying_hey_angizo_again_in_a_conversation_just_keeps_listening(monkeypatch):
    hf, panel, recordings, delivered = _converse(monkeypatch, [
        "Hey Angizo, what is my git status", "Hey Angizo.", "push it", ""])
    assert delivered == ["what is my git status", "push it"]


@pytest.mark.parametrize("said, closing", [
    ("Thanks.", True), ("thank you Angizo", True), ("That's all.", True), ("never mind", True),
    ("okay thanks", True), ("Done.", True),
    ("thanks, now push it to origin please", False), ("push it", False), ("explain that error", False),
])
def test_closing_phrases(said, closing):
    assert wake.is_closing(said) is closing


# ── Another app using the microphone ─────────────────────────────────────────

class FakeMicUsers:
    def __init__(self, app=None):
        self.app = app

    def other_app(self, within):
        return self.app


def test_hey_angizo_said_to_another_app_is_not_taken(monkeypatch):
    """Dictating "Hey Angizo is ready" to Claude while Claude has the mic: Angizo stays out of it."""
    hf, panel, recordings, delivered = _speko_hands_free(
        monkeypatch, ["Hey Angizo, push my branch"], mic_users=FakeMicUsers("claude.exe"))

    async def run():
        await hf.start()
        hf.paused_for = None  # the watcher hasn't run yet: the check at the end of the sentence decides
        await _talk(hf)

    asyncio.run(run())
    assert delivered == [] and {"type": "barge_in"} not in panel.sent


def test_it_pauses_while_another_app_uses_the_mic_and_comes_back(monkeypatch):
    users = FakeMicUsers("Code.exe")
    hf, panel, recordings, delivered = _speko_hands_free(monkeypatch, ["Hey Angizo, push my branch"], users)

    async def run():
        await hf.start()
        await asyncio.sleep(0.05)            # the watcher sees Code.exe
        assert hf.paused_for == "Code.exe"
        await _talk(hf)                       # talking now goes to Code.exe, not Angizo
        assert recordings == []
        users.app = None
        await asyncio.sleep(0.6)              # Code.exe let go
        assert hf.paused_for is None
        await _talk(hf)
        await hf.stop()

    asyncio.run(run())
    statuses = [m for m in panel.sent if m.get("type") == "hearing_status"]
    paused = statuses.index({"type": "hearing_status", "state": "paused", "detail": "Code.exe is using the microphone"})
    assert statuses[paused + 1]["state"] == "waiting"   # listening again once Code.exe let go
    assert delivered == ["push my branch"]


def test_a_conversation_ends_when_another_app_takes_the_mic(monkeypatch):
    users = FakeMicUsers(None)
    hf, panel, recordings, delivered = _speko_hands_free(monkeypatch, ["Hey Angizo, review my diff", "push it"], users)

    async def run():
        await hf.start()
        await _talk(hf)
        assert hf.in_conversation
        users.app = "Copilot"
        await asyncio.sleep(0.6)
        assert hf.in_conversation is False
        hf.speech_done(busy=False)  # the answer finishes while Copilot has the mic: no listening
        await _settle()
        await hf.stop()

    asyncio.run(run())
    assert delivered == ["review my diff"] and len(recordings) == 1


# ── One window listens at a time ─────────────────────────────────────────────

def test_turning_hearing_on_in_one_window_stops_it_in_the_other(monkeypatch):
    from fastapi.testclient import TestClient
    import api.ws as ws_module
    from main import app

    monkeypatch.setattr(handsfree, "MicFeed", FakeFeed)
    real = ws_module.HandsFree
    monkeypatch.setattr(ws_module, "HandsFree", lambda *a, **k: real(
        *a, **k, detector_loader=lambda: (wake.SPEKO, ""), mic_watch=None))
    monkeypatch.setattr(HandsFree, "_refresh_standby", lambda self: None)
    with TestClient(app) as client:
        with client.websocket_connect("/ws/session") as first, client.websocket_connect("/ws/session") as second:
            first.send_json({"type": "hands_free", "enabled": True})
            assert first.receive_json()["state"] == "waiting"
            second.send_json({"type": "hands_free", "enabled": True})
            assert first.receive_json() == {"type": "hearing_status", "state": "elsewhere",
                                            "detail": "another VS Code window is listening"}
            assert second.receive_json()["state"] == "waiting"


# ── The mic key is always for Angizo; nothing is dropped without a word ──────

def _key_press(monkeypatch, heard, app="brave.exe", reason="key"):
    hf, panel, recordings, delivered = _speko_hands_free(monkeypatch, heard, mic_users=FakeMicUsers(app))
    told = []

    async def say(ws, text):
        told.append(text)

    hf.say = say

    async def run():
        await hf.start()
        await asyncio.sleep(0.05)  # the watcher sees the other app and pauses hands-free
        assert hf.paused_for == app
        hf.listen(reason=reason)
        for _ in range(4):
            await _settle()
        await hf.stop()

    asyncio.run(run())
    return delivered, told, recordings


def test_the_mic_key_works_while_another_app_has_the_mic(monkeypatch):
    """Brave holding the mic must not swallow a command you pressed Ctrl+Alt+Space for."""
    delivered, told, _ = _key_press(monkeypatch, ["what is my git status"])
    assert delivered == ["what is my git status"] and told == []


def test_the_mic_key_then_hey_angizo_alone_still_gets_the_command(monkeypatch):
    delivered, told, recordings = _key_press(monkeypatch, ["Hey, Angizo,", "what is my git status"])
    assert delivered == ["what is my git status"] and told == []
    assert len(recordings) == 2


def test_speech_set_aside_for_another_app_is_explained_out_loud(monkeypatch):
    delivered, told, _ = _key_press(monkeypatch, ["what is my git status"], reason="wake")
    assert delivered == []
    assert told == ["I didn't act on that, because Brave is using the microphone. "
                    "Press Control Alt Space to talk to me anyway."]


@pytest.mark.parametrize("process, said", [("brave.exe", "Brave"), ("Code.exe", "Code"), ("Copilot", "Copilot"),
                                           ("", "another app")])
def test_app_names_are_said_without_exe(process, said):
    assert handsfree.app_name(process) == said
