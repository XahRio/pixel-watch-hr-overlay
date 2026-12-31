#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Minimal BPM overlay: always-on-top, click-through heart-rate panel.

Shows only the heart rate in a small translucent panel over a game or the
desktop. It reads the local server (port 8787) and starts relay_client.py
by itself if nothing is listening.

    pythonw overlay.py
    pythonw overlay.py --port 8788 --pos 80,80

Hotkey: Ctrl+Alt+B locks / unlocks (click-through).
"""
from __future__ import annotations

import argparse
import ctypes
import json
import queue
import subprocess
import sys
import threading
import time
import urllib.request
from ctypes import wintypes
from pathlib import Path
import tkinter as tk
from tkinter import font as tkfont

BASE = Path(__file__).resolve().parent
CONF = BASE / "overlay.json"
KEY = "#ff00fe"          # colour key (transparent)

ZONES = [
    (59, "Rest", "#38bdf8"),
    (99, "Easy", "#34d399"),
    (139, "Active", "#fbbf24"),
    (169, "Hard", "#fb923c"),
    (999, "Max", "#f43f5e"),
]


def zone_of(bpm: int):
    for limit, label, color in ZONES:
        if bpm <= limit:
            return label, color
    return ZONES[-1][1], ZONES[-1][2]


# --------------------------------------------------------------------------
# State shared with the SSE reader thread
# --------------------------------------------------------------------------
state = {"bpm": None, "at": 0.0, "up": False}
_lock = threading.Lock()


def set_state(bpm, up):
    with _lock:
        if bpm is not None:
            state["bpm"] = bpm
            state["at"] = time.time()
        state["up"] = up


# --------------------------------------------------------------------------
# Serveur
# --------------------------------------------------------------------------
def server_up(port: int) -> bool:
    try:
        urllib.request.urlopen("http://127.0.0.1:%d/api/snapshot" % port, timeout=1.0).read()
        return True
    except Exception:  # noqa: BLE001
        return False


def start_server(port: int) -> None:
    flags = 0x00000008 | 0x08000000        # DETACHED_PROCESS | CREATE_NO_WINDOW
    subprocess.Popen(
        [sys.executable, str(BASE / "relay_client.py"), "--port", str(port)],
        cwd=str(BASE), creationflags=flags,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )


def ensure_server(port: int, auto: bool) -> None:
    if server_up(port):
        return
    if auto:
        start_server(port)
        for _ in range(20):
            time.sleep(0.5)
            if server_up(port):
                return
    set_state(None, False)


def sse_loop(port: int) -> None:
    url = "http://127.0.0.1:%d/events" % port
    while True:
        try:
            with urllib.request.urlopen(url, timeout=40) as resp:
                set_state(None, True)
                for raw in resp:
                    line = raw.decode("utf-8", "replace").strip()
                    if not line.startswith("data: "):
                        continue
                    try:
                        msg = json.loads(line[6:])
                    except ValueError:
                        continue
                    if msg.get("type") == "sample":
                        set_state(int(msg["bpm"]), True)
                    elif msg.get("type") == "hello":
                        samples = msg.get("samples") or []
                        set_state(int(samples[-1]["bpm"]) if samples else None, True)
                    elif msg.get("type") == "status":
                        if msg.get("status") not in ("connecte",):
                            set_state(None, msg.get("status") != "absent")
        except Exception:  # noqa: BLE001
            set_state(None, False)
            time.sleep(2.0)


# --------------------------------------------------------------------------
# Win32
# --------------------------------------------------------------------------
user32 = ctypes.windll.user32
GWL_EXSTYLE = -20
WS_EX_LAYERED = 0x00080000
WS_EX_TRANSPARENT = 0x00000020
WS_EX_NOACTIVATE = 0x08000000
WS_EX_TOOLWINDOW = 0x00000080
LONG_PTR = ctypes.c_ssize_t

user32.GetWindowLongPtrW.restype = LONG_PTR
user32.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
user32.SetWindowLongPtrW.restype = LONG_PTR
user32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, LONG_PTR]

MOD_ALT, MOD_CONTROL, MOD_NOREPEAT = 0x0001, 0x0002, 0x4000
WM_HOTKEY = 0x0312
HOTKEY_ID = 0xB0B


def set_clickthrough(hwnd, enable: bool) -> None:
    style = user32.GetWindowLongPtrW(hwnd, GWL_EXSTYLE)
    style |= WS_EX_LAYERED | WS_EX_TOOLWINDOW
    if enable:
        style |= WS_EX_TRANSPARENT | WS_EX_NOACTIVATE
    else:
        style &= ~(WS_EX_TRANSPARENT | WS_EX_NOACTIVATE)
    user32.SetWindowLongPtrW(hwnd, GWL_EXSTYLE, style)


# --------------------------------------------------------------------------
class Overlay:
    W, H = 182, 92

    def __init__(self, port: int, pos: tuple[int, int] | None):
        self.port = port
        self.locked = False
        self._drag = None
        self._last_draw = None
        self._hwnd = None
        self.hover = False

        self.root = tk.Tk()
        self.root.title("BPM")
        self.root.overrideredirect(True)
        self.root.attributes("-topmost", True)
        self.root.attributes("-alpha", 0.88)
        self.root.attributes("-transparentcolor", KEY)
        self.root.configure(bg=KEY)

        x, y = pos or self._saved_pos()
        self.root.geometry("%dx%d+%d+%d" % (self.W, self.H, x, y))

        self.cv = tk.Canvas(self.root, width=self.W, height=self.H, bg=KEY,
                            highlightthickness=0, bd=0)
        self.cv.pack()

        self.f_num = tkfont.Font(family="Segoe UI", size=30, weight="bold")
        self.f_lab = tkfont.Font(family="Segoe UI", size=8)
        self.f_zone = tkfont.Font(family="Segoe UI", size=8, weight="bold")

        self.root.update_idletasks()
        self._hwnd = user32.GetParent(self.root.winfo_id()) or self.root.winfo_id()
        set_clickthrough(self._hwnd, False)

        # context menu
        self.menu = tk.Menu(self.root, tearoff=0, bg="#111925", fg="#e8eef7",
                            activebackground="#1d2a3a", activeforeground="#fff",
                            bd=0, font=("Segoe UI", 9))
        self.menu.add_command(label="Lock  (Ctrl+Alt+B)", command=self.toggle_lock)
        self.menu.add_separator()
        self.menu.add_command(label="Quit", command=self.quit)

        self.cv.bind("<Button-1>", self._press)
        self.cv.bind("<B1-Motion>", self._move)
        self.cv.bind("<ButtonRelease-1>", self._release)
        self.cv.bind("<Button-3>", self._menu)
        self.cv.bind("<Enter>", lambda _e: self._set_hover(True))
        self.cv.bind("<Leave>", lambda _e: self._set_hover(False))
        self.root.bind("<Control-q>", lambda _e: self.quit())

        self._draw()
        self._tick()
        self._keep_top()

        threading.Thread(target=self._hotkey_loop, daemon=True).start()

    # ---- window -----------------------------------------------------
    def _saved_pos(self):
        try:
            data = json.loads(CONF.read_text(encoding="utf-8"))
            return int(data["x"]), int(data["y"])
        except Exception:  # noqa: BLE001
            sw = self.root.winfo_screenwidth()
            return sw - self.W - 40, 40

    def _save_pos(self):
        try:
            CONF.write_text(json.dumps({"x": self.root.winfo_x(),
                                        "y": self.root.winfo_y()}), encoding="utf-8")
        except OSError:
            pass

    def _press(self, e):
        self._drag = (e.x_root - self.root.winfo_x(), e.y_root - self.root.winfo_y())

    def _move(self, e):
        if self._drag:
            self.root.geometry("+%d+%d" % (e.x_root - self._drag[0], e.y_root - self._drag[1]))

    def _release(self, _e):
        self._drag = None
        self._save_pos()

    def _menu(self, e):
        try:
            self.menu.tk_popup(e.x_root, e.y_root)
        finally:
            self.menu.grab_release()

    def _keep_top(self):
        self.root.attributes("-topmost", True)
        self.root.after(2000, self._keep_top)

    # ---- lock ------------------------------------------------------
    def toggle_lock(self):
        self.locked = not self.locked
        set_clickthrough(self._hwnd, self.locked)
        if self.locked:
            self._save_pos()
        self._last_draw = None
        self._draw()

    def _set_hover(self, value: bool):
        if self.hover != value:
            self.hover = value
            self._last_draw = None
            self._draw()

    def _hotkey_loop(self):
        if not user32.RegisterHotKey(None, HOTKEY_ID, MOD_CONTROL | MOD_ALT | MOD_NOREPEAT, ord("B")):
            return
        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0):
            if msg.message == WM_HOTKEY:
                self.root.after(0, self.toggle_lock)

    # ---- rendering -------------------------------------------------------
    def _round_rect(self, x1, y1, x2, y2, r, **kw):
        pts = [x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r, x2, y2 - r, x2, y2,
               x2 - r, y2, x1 + r, y2, x1, y2, x1, y2 - r, x1, y1 + r, x1, y1]
        return self.cv.create_polygon(pts, smooth=True, **kw)

    def _draw(self):
        with _lock:
            bpm = state["bpm"] if state["up"] else None
            fresh = (time.time() - state["at"]) < 15
        if bpm is not None and not fresh:
            bpm = None

        if bpm is None:
            label, color = "offline", "#64748b"
            txt = "--"
        else:
            label, color = zone_of(bpm)
            txt = str(bpm)

        key = (txt, label, self.locked, self.hover)
        if key == self._last_draw:
            return
        self._last_draw = key

        cv = self.cv
        cv.delete("all")
        if self.locked:
            outline, width = "#141c27", 1
        elif self.hover:
            outline, width = "#3b82f6", 2
        else:
            outline, width = "#1e2937", 1
        self._round_rect(1, 1, self.W - 1, self.H - 1, 18,
                         fill="#0b1017", outline=outline, width=width)

        # zone dot
        cv.create_oval(18, 30, 28, 40, fill=color, outline="")
        # valeur
        cv.create_text(38, 35, text=txt, anchor="w", fill=color, font=self.f_num)
        # libelle
        cv.create_text(39, 68, text="BPM", anchor="w", fill="#7d8ea3", font=self.f_lab)
        # zone
        cv.create_text(self.W - 18, 68, text=label.upper(), anchor="e",
                       fill=color if bpm else "#4b5c70", font=self.f_zone)

    def _tick(self):
        self._draw()
        self.root.after(250, self._tick)

    def quit(self):
        self._save_pos()
        self.root.destroy()

    def run(self):
        self.root.mainloop()


def main() -> None:
    ap = argparse.ArgumentParser(description="Overlay BPM")
    ap.add_argument("--port", type=int, default=8787)
    ap.add_argument("--pos", default=None, help="position X,Y")
    ap.add_argument("--no-server", action="store_true", help="ne pas demarrer le serveur")
    args = ap.parse_args()

    # one instance at a time
    kernel32 = ctypes.windll.kernel32
    kernel32.CreateMutexW(None, False, "Local\\BPMOverlayPixelWatch")
    if kernel32.GetLastError() == 183:          # ERROR_ALREADY_EXISTS
        return

    # crisp text on scaled displays
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:  # noqa: BLE001
        try:
            user32.SetProcessDPIAware()
        except Exception:  # noqa: BLE001
            pass

    ensure_server(args.port, auto=not args.no_server)
    threading.Thread(target=sse_loop, args=(args.port,), daemon=True).start()

    pos = None
    if args.pos:
        a, b = args.pos.split(",")
        pos = (int(a), int(b))

    Overlay(args.port, pos).run()


if __name__ == "__main__":
    main()
