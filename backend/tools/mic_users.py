"""
backend/tools/mic_users.py

Which other apps are using the microphone right now, so hands-free Angizo can step aside
while you talk to Claude, Copilot or anyone else.

Windows keeps an audio session for every app that has a microphone open; the volume mixer
reads the same list. A session counts when it belongs to another process and is actually
taking in sound: its state is "active", or its level meter is above PEAK_FLOOR. (An app
that merely keeps an idle session, as Steam does, does not count. The state flag alone is
not reliable for capture sessions: a session that is capturing can read "inactive".)

A thread checks this every POLL_S and remembers when each app was last heard, so the
question "did another app use the mic in the last few seconds?" is answered at once.

Windows only (pycaw, comtypes, psutil). Elsewhere, or if those are missing, available()
is False and hands-free behaves as before.
"""

import logging
import os
import sys
import threading
import time
from typing import Optional

logger = logging.getLogger("angizo.mic_users")

POLL_S = 0.5
PEAK_FLOOR = 0.0001     # a capturing mic picks up at least room noise; an idle session reads 0.0
ACTIVE = 1              # AudioSessionStateActive


def available() -> bool:
    if sys.platform != "win32":
        return False
    try:
        import comtypes  # noqa: F401
        import psutil  # noqa: F401
        import pycaw.pycaw  # noqa: F401
        return True
    except Exception:
        return False


def capturing_apps(own_pids: set[int]) -> list[str]:
    """Names of the other processes taking in sound from any microphone right now (Windows)."""
    import comtypes
    import psutil
    from comtypes import CLSCTX_ALL
    from pycaw.pycaw import AudioUtilities, IAudioMeterInformation, IAudioSessionControl2, IAudioSessionManager2

    names: list[str] = []
    devices = AudioUtilities.GetDeviceEnumerator().EnumAudioEndpoints(1, 1)  # capture, active devices
    for i in range(devices.GetCount()):
        manager = devices.Item(i).Activate(IAudioSessionManager2._iid_, CLSCTX_ALL, None)
        sessions = manager.QueryInterface(IAudioSessionManager2).GetSessionEnumerator()
        for j in range(sessions.GetCount()):
            session = sessions.GetSession(j)
            control = session.QueryInterface(IAudioSessionControl2)
            pid = control.GetProcessId()
            if not pid or pid in own_pids:
                continue
            try:
                peak = session.QueryInterface(IAudioMeterInformation).GetPeakValue()
            except comtypes.COMError:
                peak = 0.0
            if control.GetState() != ACTIVE and peak <= PEAK_FLOOR:
                continue  # an idle session (an app that could listen, but isn't)
            try:
                names.append(psutil.Process(pid).name())
            except psutil.Error:
                names.append(f"process {pid}")
    return names


class MicUsers:
    """Watches, in a thread, which other apps use the microphone; ask with other_app()."""

    def __init__(self, scan=None, own_pids: Optional[set[int]] = None):
        self._scan = scan or capturing_apps
        self._own = own_pids if own_pids is not None else {os.getpid()}
        self._last_heard: dict[str, float] = {}
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._failures = 0

    def start(self) -> "MicUsers":
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name="angizo-mic-users", daemon=True)
            self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()

    def other_app(self, within: float) -> Optional[str]:
        """The app that most recently used the mic in the last `within` seconds, if any."""
        since = time.monotonic() - within
        with self._lock:
            heard = [(at, name) for name, at in self._last_heard.items() if at >= since]
        return max(heard)[1] if heard else None

    def check_now(self) -> None:
        """One scan (the thread calls this; tests call it directly)."""
        names = self._scan(self._own)
        now = time.monotonic()
        with self._lock:
            for name in names:
                self._last_heard[name] = now

    def _run(self) -> None:
        com = None
        try:
            import comtypes
            comtypes.CoInitialize()
            com = comtypes
        except Exception:
            pass
        try:
            while not self._stop.is_set():
                try:
                    self.check_now()
                    self._failures = 0
                except Exception as e:
                    self._failures += 1
                    if self._failures in (1, 20):  # say it once, and again if it keeps failing
                        logger.warning(f"[MicUsers] Could not read the microphone's sessions: {e}")
                self._stop.wait(POLL_S)
        finally:
            if com is not None:
                com.CoUninitialize()


_watcher: Optional[MicUsers] = None
_watcher_lock = threading.Lock()


def watcher() -> Optional[MicUsers]:
    """The one watcher for the whole backend (started on first use), or None where it can't run."""
    global _watcher
    with _watcher_lock:
        if _watcher is None and available():
            _watcher = MicUsers().start()
            logger.info("[MicUsers] Watching which other apps use the microphone")
        return _watcher
