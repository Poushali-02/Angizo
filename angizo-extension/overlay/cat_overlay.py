"""
angizo-extension/overlay/cat_overlay.py

The floating cat: a small see-through window that stays on top of VS Code. It sits in the
bottom-right corner at first; drag it anywhere and it stays there (the spot is saved in
~/.angizo/cat.json). VS Code extensions cannot draw over the editor, so the extension
starts this as its own window (src/cat-overlay.ts) and drives it through stdin.

    python cat_overlay.py <frames folder> [dark|light]

stdin, one command per line:
    state <idle|listening|thinking|speaking|waiting|error>
    theme <dark|light>
    show | hide
    badge <on|off>       a "Hands-free on/off" badge above the cat for about a second
    corner               move back to the bottom-right corner
    where                diagnostics: position, size, display scale
    quit
stdout, one event per line:
    ready
    click                the cat was clicked, not dragged (the extension toggles the mic)
    panel                the cat was right-clicked (the extension shows or hides the panel)
    moved <x> <y>
It exits when stdin closes, so it never outlives VS Code.

Frames come from scripts/render_cat_frames.py, drawn on a "key" colour that this window
makes see-through. Windows only for now (it uses -transparentcolor and Win32 styles).
"""

import json
import os
import queue
import sys
import threading
import tkinter as tk
from pathlib import Path

STATES = ["idle", "listening", "thinking", "speaking", "waiting", "error"]
KEYS = {"dark": "#1f1f20", "light": "#fefeff"}
FRAME_MS = 200
BADGE_MS = 1100
MARGIN = 24
DRAG_SLOP = 4  # pixels: less than this between press and release is a click
SETTINGS = Path.home() / ".angizo" / "cat.json"


def emit(line: str) -> None:
    try:
        sys.stdout.write(line + "\n")
        sys.stdout.flush()
    except Exception:
        pass


def _dpi_aware() -> None:
    try:
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass


def _work_area():
    """(left, top, right, bottom) of the main screen minus the taskbar, or None."""
    try:
        import ctypes
        from ctypes import wintypes
        rect = wintypes.RECT()
        if ctypes.windll.user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(rect), 0):  # SPI_GETWORKAREA
            return rect.left, rect.top, rect.right, rect.bottom
    except Exception:
        pass
    return None


def _no_activate(window: tk.Misc) -> None:
    """Clicking or dragging the cat must not take focus from VS Code, and it has no taskbar button."""
    try:
        import ctypes
        hwnd = int(window.wm_frame(), 16)
        GWL_EXSTYLE, WS_EX_NOACTIVATE, WS_EX_TOOLWINDOW, WS_EX_APPWINDOW = -20, 0x08000000, 0x00000080, 0x00040000
        user32 = ctypes.windll.user32
        style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
        user32.SetWindowLongW(hwnd, GWL_EXSTYLE, (style | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW) & ~WS_EX_APPWINDOW)
    except Exception:
        pass


class CatOverlay:
    def __init__(self, root: tk.Tk, frames_dir: Path, theme: str):
        self.root = root
        self.frames_dir = frames_dir
        self.state = "idle"
        self.frame = 0
        self.visible = True
        self.inbox: "queue.Queue[str]" = queue.Queue()
        self.scale = root.winfo_fpixels("1i") / 96.0
        self._press = None

        root.overrideredirect(True)
        root.attributes("-topmost", True)
        self.canvas = tk.Canvas(root, highlightthickness=0, bd=0)
        self.canvas.pack()
        self.item = self.canvas.create_image(0, 0, anchor="nw")

        self.badge = tk.Toplevel(root)
        self.badge.overrideredirect(True)
        self.badge.attributes("-topmost", True)
        self.badge_canvas = tk.Canvas(self.badge, highlightthickness=0, bd=0)
        self.badge_canvas.pack()
        self.badge_item = self.badge_canvas.create_image(0, 0, anchor="nw")
        self.badge.withdraw()
        self._badge_hide = None

        self.canvas.bind("<ButtonPress-1>", self.on_press)
        self.canvas.bind("<B1-Motion>", self.on_drag)
        self.canvas.bind("<ButtonRelease-1>", self.on_release)
        self.canvas.bind("<ButtonRelease-3>", lambda _e: emit("panel"))  # right-click: show or hide the panel

        self.set_theme(theme)
        self.place(self.saved_position())
        root.update_idletasks()
        _no_activate(root)
        _no_activate(self.badge)
        self.animate()
        self.poll()

    # ── Pictures ─────────────────────────────────────────────────────────────

    def load(self, name: str) -> tk.PhotoImage:
        image = tk.PhotoImage(file=str(self.frames_dir / self.theme / f"{name}.png"))
        return image if self.scale >= 1.75 else image.subsample(2)  # frames are drawn at 2x

    def set_theme(self, theme: str) -> None:
        self.theme = theme if theme in KEYS else "dark"
        key = KEYS[self.theme]
        self.images = {s: [self.load(f"{s}_{i}") for i in range(8)] for s in STATES}
        self.badges = {on: self.load(f"badge_{on}") for on in ("on", "off")}
        w, h = self.images["idle"][0].width(), self.images["idle"][0].height()
        for window, canvas in ((self.root, self.canvas), (self.badge, self.badge_canvas)):
            window.configure(bg=key)
            window.attributes("-transparentcolor", key)
            canvas.configure(bg=key)
        self.canvas.configure(width=w, height=h)
        self.size = (w, h)
        self.show_frame()

    def show_frame(self) -> None:
        frames = self.images.get(self.state) or self.images["idle"]
        self.canvas.itemconfigure(self.item, image=frames[self.frame % len(frames)])

    def animate(self) -> None:
        self.frame = (self.frame + 1) % 8
        self.show_frame()
        self.root.after(FRAME_MS, self.animate)

    # ── Where it sits ────────────────────────────────────────────────────────

    def corner(self):
        area = _work_area() or (0, 0, self.root.winfo_screenwidth(), self.root.winfo_screenheight())
        w, h = self.size
        return area[2] - w - MARGIN, area[3] - h - MARGIN

    def saved_position(self):
        try:
            data = json.loads(SETTINGS.read_text(encoding="utf-8"))
            x, y = int(data["x"]), int(data["y"])
            # Still on a screen? (a monitor may have been unplugged)
            vx, vy = self.root.winfo_vrootx(), self.root.winfo_vrooty()
            vw, vh = self.root.winfo_vrootwidth(), self.root.winfo_vrootheight()
            if vx - 40 <= x <= vx + vw - 40 and vy - 40 <= y <= vy + vh - 40:
                return x, y
        except Exception:
            pass
        return self.corner()

    def save_position(self) -> None:
        # The position last asked for: winfo_x/y can still report the old spot until Tk catches up
        x, y = self.pos
        try:
            SETTINGS.parent.mkdir(parents=True, exist_ok=True)
            SETTINGS.write_text(json.dumps({"x": x, "y": y}), encoding="utf-8")
        except Exception:
            pass
        emit(f"moved {x} {y}")

    def place(self, xy) -> None:
        self.pos = (int(xy[0]), int(xy[1]))
        self.root.geometry(f"+{self.pos[0]}+{self.pos[1]}")

    def to_corner(self) -> None:
        self.place(self.corner())
        self.save_position()

    # ── Mouse ────────────────────────────────────────────────────────────────

    def on_press(self, event) -> None:
        self._press = (event.x_root, event.y_root, self.pos[0], self.pos[1])

    def on_drag(self, event) -> None:
        if self._press:
            sx, sy, wx, wy = self._press
            self.place((wx + event.x_root - sx, wy + event.y_root - sy))
            self.badge.withdraw()

    def on_release(self, event) -> None:
        if not self._press:
            return
        sx, sy, _, _ = self._press
        self._press = None
        if abs(event.x_root - sx) < DRAG_SLOP and abs(event.y_root - sy) < DRAG_SLOP:
            emit("click")
        else:
            self.save_position()

    # ── Showing and hiding ───────────────────────────────────────────────────

    def show(self) -> None:
        if not self.visible:
            self.visible = True
            self.root.deiconify()
            self.root.attributes("-topmost", True)

    def hide(self) -> None:
        if self.visible:
            self.visible = False
            self.root.withdraw()
            self.badge.withdraw()

    def show_badge(self, on: bool) -> None:
        image = self.badges["on" if on else "off"]
        self.badge_canvas.configure(width=image.width(), height=image.height())
        self.badge_canvas.itemconfigure(self.badge_item, image=image)
        cat_w, _ = self.size
        x = self.pos[0] + (cat_w - image.width()) // 2
        y = self.pos[1] - image.height() - 4
        if not self.visible:  # the cat is hidden: show the badge in the corner instead
            cx, cy = self.corner()
            x, y = cx + (cat_w - image.width()) // 2, cy + self.size[1] - image.height()
        self.badge.geometry(f"+{x}+{y}")
        self.badge.deiconify()
        self.badge.attributes("-topmost", True)
        if self._badge_hide:
            self.root.after_cancel(self._badge_hide)
        self._badge_hide = self.root.after(BADGE_MS, self.badge.withdraw)

    # ── Commands from the extension ──────────────────────────────────────────

    def poll(self) -> None:
        try:
            while True:
                line = self.inbox.get_nowait()
                if line is None or line == "quit":
                    self.close()
                    return
                self.handle(line)
        except queue.Empty:
            pass
        self.root.after(50, self.poll)

    def handle(self, line: str) -> None:
        parts = line.split()
        if not parts:
            return
        cmd, arg = parts[0], (parts[1] if len(parts) > 1 else "")
        if cmd == "state" and arg in STATES:
            if arg != self.state:
                self.state, self.frame = arg, 0
                self.show_frame()
        elif cmd == "theme":
            self.set_theme(arg)
        elif cmd == "show":
            self.show()
        elif cmd == "hide":
            self.hide()
        elif cmd == "badge":
            self.show_badge(arg == "on")
        elif cmd == "corner":
            self.to_corner()
        elif cmd == "where":  # diagnostics
            self.root.update_idletasks()
            emit(f"where x={self.root.winfo_x()} y={self.root.winfo_y()} size={self.size} scale={self.scale:.2f} "
                 f"corner={self.corner()} screen={self.root.winfo_screenwidth()}x{self.root.winfo_screenheight()} "
                 f"area={_work_area()} visible={self.visible} mapped={self.root.winfo_ismapped()}")

    def close(self) -> None:
        if not getattr(self, "_closed", False):
            self._closed = True
            self.root.destroy()


def read_stdin(inbox: "queue.Queue") -> None:
    for line in sys.stdin:
        inbox.put(line.strip())
    inbox.put(None)  # VS Code is gone: close


def main() -> None:
    frames_dir = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).parent / "frames"
    theme = sys.argv[2] if len(sys.argv) > 2 else "dark"
    _dpi_aware()
    root = tk.Tk()
    overlay = CatOverlay(root, frames_dir, theme)
    threading.Thread(target=read_stdin, args=(overlay.inbox,), daemon=True).start()
    emit("ready")
    root.mainloop()


if __name__ == "__main__":
    main()
