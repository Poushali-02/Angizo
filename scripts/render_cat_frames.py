"""
Render the floating cat's frames from the panel's own cat (angizo-extension/src/extension.ts).

    python scripts/render_cat_frames.py

For each theme (dark, light) and state (idle, listening, thinking, speaking, waiting, error)
it captures FRAMES pictures of the SVG with its CSS animations paused at evenly spaced
moments, plus the hands-free badge, into angizo-extension/overlay/frames/. The pictures are
drawn on a "key" colour that the floating window makes see-through, chosen close to the
theme's editor background so the anti-aliased edges blend in. Needs Microsoft Edge.
Run it again whenever the cat's SVG or CSS changes.
"""

import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "angizo-extension" / "src" / "extension.ts"
OUT = ROOT / "angizo-extension" / "overlay" / "frames"
EDGE = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"

STATES = ["idle", "listening", "thinking", "speaking", "waiting", "error"]
FRAMES = 8
STEP_MS = 200
SCALE = 2                 # pictures at 2x; the window shrinks them on 100-150 % displays
CAT_W, CAT_H = 130, 119   # CSS pixels (the panel's cat is 160 x 147)
PAD = 4

# key: made see-through by the window. ink: lines and text. bubble: speech bubble fill.
THEMES = {
    "dark": {"key": "#1f1f20", "ink": "#d4d4d4", "bubble": "#2b2b2b", "muted": "#9d9d9d"},
    "light": {"key": "#fefeff", "ink": "#3b3b3b", "bubble": "#ffffff", "muted": "#6f6f6f"},
}


def cat_parts():
    src = SRC.read_text(encoding="utf-8")
    css_start = src.index("    .cat { width:")
    css_end = src.index("    @media (prefers-reduced-motion: reduce)", css_start)
    css = src[css_start:css_end]
    caption = css.index("    .cat-caption {")
    css = css[:caption] + css[css.index("}", caption) + 1:]
    svg_start = src.index('<svg id="cat"')
    svg = src[svg_start:src.index("</svg>", svg_start) + len("</svg>")]
    return css, svg


def page(css, svg, theme, state, t_ms):
    c = THEMES[theme]
    return f"""<!DOCTYPE html><html><head><style>
:root {{ --vscode-foreground: {c['ink']}; --vscode-sideBar-background: {c['bubble']};
        --vscode-descriptionForeground: {c['muted']}; --vscode-font-family: "Segoe UI", sans-serif; }}
html, body {{ margin: 0; background: {c['key']}; overflow: hidden; }}
body {{ padding: {PAD}px; width: {CAT_W}px; height: {CAT_H}px; }}
{css}
.cat {{ width: {CAT_W}px; height: {CAT_H}px; }}
</style></head><body>{svg.replace('data-state="idle"', f'data-state="{state}"')}
<script>
  // Pause every animation at the same moment, so this frame is one instant of the loop
  document.getAnimations().forEach(a => {{ a.pause(); a.currentTime = {t_ms}; }});
</script></body></html>"""


def badge(theme, on):
    c = THEMES[theme]
    text = "Hands-free on" if on else "Hands-free off"
    accent = "#73c991" if on else c["muted"]
    slash = "" if on else f'<line x1="3" y1="3" x2="21" y2="21" stroke="{accent}" stroke-width="2.4"/>'
    return f"""<!DOCTYPE html><html><head><style>
html, body {{ margin: 0; background: {c['key']}; overflow: hidden; }}
.pill {{ display: inline-flex; align-items: center; gap: 7px; margin: 3px; padding: 6px 12px;
        border-radius: 16px; background: {c['bubble']}; border: 1.5px solid {accent};
        font: 600 12.5px "Segoe UI", sans-serif; color: {c['ink']}; white-space: nowrap; }}
</style></head><body><div class="pill">
<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="{accent}" stroke-width="2.2"
 stroke-linecap="round" stroke-linejoin="round"><path d="M6 8.5a6 6 0 0 1 12 0c0 3.5-3 4.5-3 7.5a3 3 0 0 1-5.5 1.6"/>
<path d="M9.5 8.5a2.5 2.5 0 0 1 5 0"/>{slash}</svg>{text}</div></body></html>"""


def shoot(html: str, png: Path, width: int, height: int, workdir: Path):
    page_file = workdir / (png.stem + ".html")
    page_file.write_text(html, encoding="utf-8")
    subprocess.run([EDGE, "--headless=new", "--disable-gpu", "--hide-scrollbars",
                    f"--force-device-scale-factor={SCALE}", f"--window-size={width},{height}",
                    "--virtual-time-budget=300", f"--screenshot={png}", page_file.as_uri()],
                   check=True, capture_output=True, timeout=60)


def main():
    if not os.path.exists(EDGE):
        sys.exit(f"Microsoft Edge not found at {EDGE}")
    css, svg = cat_parts()
    w, h = CAT_W + 2 * PAD, CAT_H + 2 * PAD
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        for theme in THEMES:
            folder = OUT / theme
            folder.mkdir(parents=True, exist_ok=True)
            for state in STATES:
                for i in range(FRAMES):
                    shoot(page(css, svg, theme, state, i * STEP_MS), folder / f"{state}_{i}.png", w, h, tmp)
                print(f"{theme}/{state}: {FRAMES} frames")
            for on in (True, False):
                shoot(badge(theme, on), folder / f"badge_{'on' if on else 'off'}.png", 150, 36, tmp)
    print(f"Written to {OUT}")


if __name__ == "__main__":
    main()
