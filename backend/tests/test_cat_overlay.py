"""
The floating cat window (angizo-extension/overlay/cat_overlay.py), driven over stdin as the
extension drives it. It opens a real (see-through) window for about a second, so it runs
only on Windows, where the overlay is used; CI (Linux) skips it.
"""

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "angizo-extension" / "overlay" / "cat_overlay.py"
FRAMES = ROOT / "angizo-extension" / "overlay" / "frames"

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="the floating cat is a Windows window")


def _run(commands, home):
    env = {**__import__("os").environ, "USERPROFILE": str(home), "HOME": str(home)}
    proc = subprocess.run([sys.executable, str(SCRIPT), str(FRAMES), "dark"], input="\n".join(commands) + "\nquit\n",
                          capture_output=True, text=True, timeout=30, env=env)
    return proc.returncode, proc.stdout.splitlines(), proc.stderr


def test_frames_exist_for_every_state_and_theme():
    for theme in ("dark", "light"):
        for state in ("idle", "listening", "thinking", "speaking", "waiting", "error"):
            for i in range(8):
                assert (FRAMES / theme / f"{state}_{i}.png").exists(), (theme, state, i)
        assert (FRAMES / theme / "badge_on.png").exists() and (FRAMES / theme / "badge_off.png").exists()


def test_overlay_takes_every_command_and_exits_cleanly(tmp_path):
    code, out, err = _run(["state speaking", "badge on", "state waiting", "theme light", "hide", "badge off",
                           "show", "state nonsense", "where"], tmp_path)
    assert code == 0, err
    assert out[0] == "ready"
    assert any(line.startswith("where ") and "visible=True" in line for line in out)
    assert err.strip() == ""


def test_corner_is_saved_where_it_was_put(tmp_path):
    code, out, err = _run(["corner"], tmp_path)
    assert code == 0, err
    moved = [line for line in out if line.startswith("moved ")]
    assert moved, out
    x, y = map(int, moved[0].split()[1:])
    saved = json.loads((tmp_path / ".angizo" / "cat.json").read_text(encoding="utf-8"))
    assert saved == {"x": x, "y": y}


def test_a_saved_spot_is_used_next_time(tmp_path):
    (tmp_path / ".angizo").mkdir()
    (tmp_path / ".angizo" / "cat.json").write_text(json.dumps({"x": 200, "y": 150}), encoding="utf-8")
    code, out, err = _run(["where"], tmp_path)
    assert code == 0, err
    assert any("where x=200 y=150" in line for line in out), out
