"""Hands-free mode (api/handsfree.py, tools/wake.py), offline: a fake microphone and a fake wake word model."""

import asyncio

import numpy as np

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

    async def record(ws, session_id, feed=None, quiet_no_speech=False, no_speech_s=None):
        recordings.append({"feed": feed, "quiet": quiet_no_speech, "no_speech_s": no_speech_s})
        return said

    detector = FakeDetector()
    hf = HandsFree(panel, "s1", record, detector_loader=loader or (lambda: (detector, "")))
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


def test_after_an_answer_it_listens_once_more_without_the_phrase(monkeypatch):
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
    assert follow_up["quiet"] is True and follow_up["no_speech_s"] == handsfree.FOLLOW_UP_NO_SPEECH_S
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
        hf.follow_up = True
        hf.speech_done(busy=False)
        await _settle()
        hf.speech_done(busy=False)  # nothing was said: no further follow-up
        await _settle()

    asyncio.run(run())
    assert len(recordings) == 1 and hf.follow_up is False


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
