"""
Which other apps use the microphone (tools/mic_users.py). The Windows part is replaced by
a fake scan here; a real check needs a microphone and runs on Windows only (last test).
"""

import subprocess
import sys
import time

import pytest

from tools import mic_users
from tools.mic_users import MicUsers


def test_an_app_heard_recently_is_named_and_then_forgotten(monkeypatch):
    found = ["claude.exe"]
    users = MicUsers(scan=lambda own: list(found), own_pids={1})
    users.check_now()
    assert users.other_app(within=1.0) == "claude.exe"
    found.clear()
    clock = time.monotonic() + 5
    monkeypatch.setattr(mic_users.time, "monotonic", lambda: clock)
    users.check_now()
    assert users.other_app(within=1.0) is None


def test_the_most_recent_app_is_the_one_named():
    order = iter([["Code.exe"], ["claude.exe"]])
    users = MicUsers(scan=lambda own: next(order), own_pids=set())
    users.check_now()
    time.sleep(0.01)
    users.check_now()
    assert users.other_app(within=5) == "claude.exe"


def test_its_own_process_is_left_out_of_the_scan():
    seen = []
    users = MicUsers(scan=lambda own: seen.append(set(own)) or [], own_pids={4242})
    users.check_now()
    assert seen == [{4242}]


def test_elsewhere_than_windows_it_is_not_available(monkeypatch):
    monkeypatch.setattr(mic_users.sys, "platform", "linux")
    assert mic_users.available() is False


def test_a_failing_scan_does_not_stop_the_watcher():
    calls = []

    def scan(own):
        calls.append(1)
        raise OSError("no audio service")

    users = MicUsers(scan=scan).start()
    time.sleep(1.2)
    users.stop()
    assert len(calls) >= 2 and users.other_app(within=5) is None


@pytest.mark.skipif(not mic_users.available(), reason="needs Windows, pycaw and a microphone")
def test_on_windows_an_app_holding_the_mic_is_seen():
    sd = pytest.importorskip("sounddevice")
    try:
        sd.query_devices(kind="input")
    except Exception:
        pytest.skip("no microphone")
    users = MicUsers().start()
    child = subprocess.Popen([sys.executable, "-c",
                              "import sounddevice as sd, time\nwith sd.InputStream(samplerate=16000, channels=1): time.sleep(3)"])
    try:
        seen = set()
        for _ in range(6):
            time.sleep(0.5)
            seen.add(users.other_app(within=1.0))
    finally:
        child.wait()
        users.stop()
    assert "python.exe" in seen
