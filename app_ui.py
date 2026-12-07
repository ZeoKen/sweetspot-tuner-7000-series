"""RX 7000 Sweet-Spot Tuner – desktop UI (tkinter only, no extra dependencies)."""
import ctypes
import json
import time
import os
import subprocess
import sys
import threading
import tkinter as tk
import tkinter.font as tkfont
import urllib.parse
import webbrowser
from tkinter import messagebox

from autotuner import (APP_NAME, AUTOSTART_TASKS, BRIDGE_EXE, LOG_FILE, PLACEHOLDER_GPU, WORK_DIR, RDNA3AutoTuner,
                       detect_radeon_gpu_name, is_admin, list_radeon_gpus, pick_default_gpu, power_limit_range)
import ai_pack
import i18n
import preflight
from i18n import _
import smart_engine

CREATE_NO_WINDOW = 0x08000000

APP_VERSION = "v4.0.0"
APP_AUTHOR = "Patrik Mozejko (SpawnItems)"
APP_COPYRIGHT = "© 2026 Patrik Mozejko · MIT License"
GITLAB_REPO_URL = "https://gitlab.com/spawnitems-group/sweetspot-tuner"
KOFI_URL = "https://ko-fi.com/spawnitems"

# ---------------------------------------------------------------- design tokens (matching spawnitems-group.gitlab.io)
THEMES = {
    "dark": {
        "CANVAS": "#090B0E",
        "SURFACE": "#12161D",
        "RAISED": "#171C25",
        "SUNKEN": "#1E2531",
        "LINE": "#242C39",
        "LINE_STRONG": "#344052",
        "TEXT": "#EDF1F7",
        "MUTED": "#94A0B2",
        "FAINT": "#616D7F",
        "ACCENT": "#22D3EE",
        "ACCENT_HI": "#06B6D4",
        "ACCENT_INK": "#67E8F9",
        "ACCENT_SOFT": "#0F2933",
        "ACCENT_SOFT_HI": "#153846",
        "PRIMARY_FG": "#061217",
        "LED_OK": "#34D399",
        "LED_WARN": "#FBBF24",
        "LED_BAD": "#FB7185",
        "LED_OFF": "#3E4858",
        "HALO_OK": "#103229",
        "HALO_WARN": "#342912",
        "HALO_BAD": "#361822",
        "LOG_BG": "#0D1015",
        "LOG_FG": "#BCC6D4",
        "TAG_OK": "#34D399",
        "TAG_ERR": "#FB7185",
        "TAG_WARN": "#FBBF24",
        "TAG_TELE": "#67E8F9",
        "TIP_BG": "#171C25",
        "TIP_FG": "#EDF1F7",
        "TIP_BORDER": "#344052",
        "TOGGLE_THUMB": "#061217",
        "TOGGLE_THUMB_OFF": "#94A0B2",
        "LOGO_TOP": "#22D3EE",
        "LOGO_LEFT": "#273142",
        "LOGO_RIGHT": "#0E7490",
        "LOGO_CORE_TOP": "#67E8F9",
        "LOGO_CORE_LEFT": "#FB7185",
        "TITLEBAR_BGR": 0x000E0B09,
    },
    "light": {
        "CANVAS": "#F6F7F9",
        "SURFACE": "#FFFFFF",
        "RAISED": "#F2F4F8",
        "SUNKEN": "#E7ECF3",
        "LINE": "#D8DFE8",
        "LINE_STRONG": "#B8C3D2",
        "TEXT": "#10151C",
        "MUTED": "#546072",
        "FAINT": "#798596",
        "ACCENT": "#0891B2",
        "ACCENT_HI": "#0E7490",
        "ACCENT_INK": "#0E7490",
        "ACCENT_SOFT": "#E0F4F8",
        "ACCENT_SOFT_HI": "#C9EAF1",
        "PRIMARY_FG": "#FFFFFF",
        "LED_OK": "#059669",
        "LED_WARN": "#D97706",
        "LED_BAD": "#E11D48",
        "LED_OFF": "#B5BCC5",
        "HALO_OK": "#D1FAE5",
        "HALO_WARN": "#FEF3C7",
        "HALO_BAD": "#FFE4E6",
        "LOG_BG": "#ECEFF4",
        "LOG_FG": "#333E4E",
        "TAG_OK": "#059669",
        "TAG_ERR": "#BE123C",
        "TAG_WARN": "#B45309",
        "TAG_TELE": "#0E7490",
        "TIP_BG": "#171C25",
        "TIP_FG": "#EDF1F7",
        "TIP_BORDER": "#344052",
        "TOGGLE_THUMB": "#FFFFFF",
        "TOGGLE_THUMB_OFF": "#FFFFFF",
        "LOGO_TOP": "#0891B2",
        "LOGO_LEFT": "#10151C",
        "LOGO_RIGHT": "#0E7490",
        "LOGO_CORE_TOP": "#E0F4F8",
        "LOGO_CORE_LEFT": "#E11D48",
        "TITLEBAR_BGR": 0x00F9F7F6,
    },
}

CURRENT_THEME = "dark"
CANVAS = SURFACE = RAISED = SUNKEN = LINE = LINE_STRONG = TEXT = MUTED = FAINT = ""
ACCENT = ACCENT_HI = ACCENT_INK = ACCENT_SOFT = ACCENT_SOFT_HI = PRIMARY_FG = ""
LED_OK = LED_WARN = LED_BAD = LED_OFF = HALO_OK = HALO_WARN = HALO_BAD = ""
LOG_BG = LOG_FG = TAG_OK = TAG_ERR = TAG_WARN = TAG_TELE = ""
TIP_BG = TIP_FG = TIP_BORDER = TOGGLE_THUMB = TOGGLE_THUMB_OFF = ""
LOGO_TOP = LOGO_LEFT = LOGO_RIGHT = LOGO_CORE_TOP = LOGO_CORE_LEFT = ""
TITLEBAR_BGR = 0


def apply_palette(name="dark"):
    global CURRENT_THEME
    CURRENT_THEME = name if name in THEMES else "dark"
    g = globals()
    g.update(THEMES[CURRENT_THEME])
    if "Led" in g:
        Led.HALO = {LED_OK: HALO_OK, LED_WARN: HALO_WARN, LED_BAD: HALO_BAD, LED_OFF: SURFACE}


apply_palette(os.environ.get("RDNA3_THEME") or i18n.saved_theme())

F_TITLE = ("Bahnschrift", 19, "bold")
F_HEAD = ("Bahnschrift", 11, "bold")
F_BODY = ("Segoe UI", 10)
F_BODY_B = ("Segoe UI Semibold", 10)
F_SMALL = ("Segoe UI", 9)
F_VALUE = ("Bahnschrift", 16, "bold")
F_MONO = ("Cascadia Mono", 9)

GOALS = [
    ("gamer", "Max FPS", _("Fastest – uses more power.")),
    ("balanced", _("Balanced"), _("Recommended – best speed per watt.")),
    ("efficiency", _("Quiet & cool"), _("Much less power, heat and noise – up to 10 % slower.")),
]
PRESETS = [
    ("rock_solid", _("Safest"), _("Biggest safety margin – for daily gaming and AI.")),
    ("balanced", _("Standard"), _("Recommended – error-free with a solid margin.")),
    ("aggressive", _("Maximum"), _("Closest to the limit – for benchmarks.")),
]
PHASES = [("baseline", _("Measure")), ("undervolt", _("Voltage")), ("vram", _("Memory")), ("power", _("Power")),
          ("ai_hardening", _("Safety test")), ("completed", _("Done"))]
PHASE_PROGRESS = {"baseline": 0.08, "undervolt": 0.28, "vram": 0.50, "power": 0.68, "ai_hardening": 0.85, "completed": 1.0}
TILES = [("uv_mv", _("Voltage offset")), ("vram_mhz", _("VRAM clock")), ("gfx_mhz", _("Core clock")), ("hotspot_c", _("Hotspot")),
         ("power_w", _("Board power")), ("fan_rpm", _("Fan")), ("gflops", _("Compute")), ("eff", _("Efficiency"))]
TILES_SHOWN = [("hotspot_c", _("Temperature")), ("power_w", _("Power draw")), ("uv_mv", _("Voltage offset")), ("vram_mhz", _("Memory clock"))]
PHASE_TEXT = {"baseline": (_("Measuring your card"), _("First the factory values: speed, power and a self-check of all tests.")),
              "undervolt": (_("Finding the lowest safe voltage"), _("Lowering the voltage step by step and checking every result – the card is kept hot.")),
              "vram": (_("Testing the graphics memory"), _("Raising the memory clock while every stored bit stays correct and the speed keeps rising.")),
              "power": (_("Choosing the power limit"), _("Looking for the limit that saves power without costing speed.")),
              "ai_hardening": (_("Final safety test"), _("Everything again with a safety margin, hot and cold, game-like and AI-like loads.")),
              "completed": (_("Done"), "")}


def apply_titlebar_theme(win, dark=None):
    """Sync Windows 10/11 titlebar (DWM dark mode + Win11 caption color) with the active theme."""
    if os.name != "nt":
        return
    if dark is None:
        dark = CURRENT_THEME == "dark"
    try:
        win.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(win.winfo_id()) or win.winfo_id()
        val = ctypes.c_int(1 if dark else 0)
        dwm = ctypes.windll.dwmapi.DwmSetWindowAttribute
        if dwm(hwnd, 20, ctypes.byref(val), ctypes.sizeof(val)) != 0:
            dwm(hwnd, 19, ctypes.byref(val), ctypes.sizeof(val))
        cap = ctypes.c_int(TITLEBAR_BGR)
        dwm(hwnd, 35, ctypes.byref(cap), ctypes.sizeof(cap))
    except Exception:
        pass


class AppleProgressBar(tk.Canvas):
    """Smooth, rounded Apple-style pill progress bar."""

    def __init__(self, parent, height=12, bg=None, track=None, fill=None):
        bg = SURFACE if bg is None else bg
        track = SUNKEN if track is None else track
        fill = ACCENT if fill is None else fill
        super().__init__(parent, height=height, bg=bg, highlightthickness=0)
        self.bar_h = height
        self.track_color = track
        self.fill_color = fill
        self.current = 0.0
        self.target = 0.0
        self._animating = False
        self.bind("<Configure>", lambda _e: self._draw())

    def set(self, fraction):
        self.target = max(0.0, min(1.0, float(fraction)))
        if not self._animating:
            self._animating = True
            self._animate()

    def _animate(self):
        diff = self.target - self.current
        if abs(diff) < 0.003:
            self.current = self.target
            self._draw()
            self._animating = False
            return
        self.current += diff * 0.18
        self._draw()
        self.after(16, self._animate)

    def _pill(self, x1, y1, x2, y2, color):
        r = (y2 - y1) / 2
        if x2 - x1 < y2 - y1:
            x2 = x1 + (y2 - y1)
        self.create_oval(x1, y1, x1 + 2 * r, y2, fill=color, outline=color)
        self.create_oval(x2 - 2 * r, y1, x2, y2, fill=color, outline=color)
        self.create_rectangle(x1 + r, y1, x2 - r, y2, fill=color, outline=color)

    def _draw(self):
        self.delete("all")
        w = max(self.winfo_width(), 20)
        h = self.bar_h
        self._pill(1, 1, w - 1, h - 1, self.track_color)
        if self.current > 0.005:
            fw = max(h, int((w - 2) * self.current))
            self._pill(1, 1, fw, h - 1, self.fill_color)


class Toggle(tk.Canvas):
    """Anti-aliased pill switch (34x18). .get() -> bool, .set_enabled(bool)"""

    def __init__(self, parent, value=False, command=None, bg=None):
        bg = SURFACE if bg is None else bg
        super().__init__(parent, width=34, height=18, bg=bg, highlightthickness=0, cursor="hand2")
        self.value, self.command, self.enabled, self._bg = bool(value), command, True, bg
        self.bind("<Button-1>", self._click)
        self._draw()

    def _draw(self):
        """Pure tkinter (no Pillow – keeps the exe small and dependency-free)."""
        self.delete("all")
        track = (ACCENT if self.value else LINE_STRONG) if self.enabled else SUNKEN
        thumb = (TOGGLE_THUMB if self.value else TOGGLE_THUMB_OFF) if self.enabled else FAINT
        self.create_oval(1, 1, 17, 17, fill=track, outline=track)
        self.create_oval(16, 1, 33, 17, fill=track, outline=track)
        self.create_rectangle(9, 1, 25, 17, fill=track, outline=track)
        x = 18 if self.value else 3
        self.create_oval(x, 3, x + 12, 15, fill=thumb, outline="")

    def _click(self, _event=None):
        if not self.enabled:
            return
        self.value = not self.value
        self._draw()
        if self.command:
            self.command(self.value)

    def set_enabled(self, on):
        self.enabled = bool(on)
        self.config(cursor="hand2" if on else "arrow")
        self._draw()

    def get(self):
        return self.value


class RoundButton(tk.Canvas):
    """v3.5.15 (owner: rounded corners on every button): a flat button with rounded corners, drawn on a canvas.
    Understands the tk.Button options the app uses: text, command, state, bg, fg, activebackground, activeforeground,
    font – via config()/configure()/cget(). Hover = activebackground; click fires on release inside the button."""
    _OWN = ("text", "command", "state", "bg", "background", "fg", "foreground", "activebackground", "activeforeground", "font")

    def __init__(self, parent, text="", command=None, bg=None, fg=None, activebackground=None, activeforeground=None,
                 font=F_BODY, radius=10, pady=9, padx=14, border=None, state="normal", fixed_width=None, **_ignored):
        bg = SURFACE if bg is None else bg
        fg = TEXT if fg is None else fg
        try:
            pbg = parent.cget("bg")
        except Exception:
            pbg = CANVAS
        self._o = {"text": text, "command": command, "state": state, "bg": bg, "fg": fg,
                   "activebackground": activebackground or bg, "activeforeground": activeforeground or fg, "font": font}
        self._r, self._pady, self._padx, self._border, self._hover = radius, pady, padx, border, False
        self._fixed = fixed_width
        f = tkfont.Font(font=font)
        super().__init__(parent, height=f.metrics("linespace") + 2 * pady, width=fixed_width or (f.measure(text) + 2 * padx),
                         bg=pbg, highlightthickness=0, bd=0, cursor="hand2")
        self.bind("<Configure>", lambda _e: self._draw(), add="+")
        self.bind("<Enter>", lambda _e: self._set_hover(True), add="+")
        self.bind("<Leave>", lambda _e: self._set_hover(False), add="+")
        self.bind("<ButtonRelease-1>", self._release, add="+")
        # keyboard: Tab reaches every button, Enter / Space presses it, a thin accent ring shows the focus
        self._focus = False
        tk.Canvas.configure(self, takefocus=1)
        self.bind("<FocusIn>", lambda _e: self._set_focus(True), add="+")
        self.bind("<FocusOut>", lambda _e: self._set_focus(False), add="+")
        for key in ("<Return>", "<space>"):
            self.bind(key, lambda _e: self._o["command"]() if self._o["command"] and self._o["state"] != "disabled" else None, add="+")

    def _set_focus(self, on):
        self._focus = on
        self._draw()

    def _set_hover(self, on):
        self._hover = on
        self._draw()

    def _release(self, e):
        if self._o["state"] == "disabled" or not self._o["command"]:
            return
        if 0 <= e.x <= self.winfo_width() and 0 <= e.y <= self.winfo_height():
            self._o["command"]()

    def _draw(self):
        self.delete("all")
        w, h = max(self.winfo_width(), 4), max(self.winfo_height(), 4)
        off = self._o["state"] == "disabled"
        fill = self._o["activebackground"] if (self._hover and not off) else self._o["bg"]
        fg = FAINT if off else (self._o["activeforeground"] if self._hover else self._o["fg"])
        r = min(self._r, h / 2, w / 2)
        x1, y1, x2, y2 = 0, 0, w - 1, h - 1
        pts = [x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r, x2, y2 - r, x2, y2, x2 - r, y2, x1 + r, y2, x1, y2, x1, y2 - r,
               x1, y1 + r, x1, y1]
        self.create_polygon(pts, smooth=True, fill=fill, outline=ACCENT if self._focus else (self._border or fill),
                            width=2 if self._focus else 1)
        self.create_text(w / 2, h / 2, text=self._o["text"], fill=fg, font=self._o["font"])

    def configure(self, cnf=None, **kw):
        if cnf:
            kw.update(cnf)
        own = {}
        for k in list(kw):
            if k in self._OWN:
                v = kw.pop(k)
                own[{"background": "bg", "foreground": "fg"}.get(k, k)] = v
        if own:
            if "bg" in own and "activebackground" not in own and self._o["activebackground"] == self._o["bg"]:
                own["activebackground"] = own["bg"]
            self._o.update(own)
            if ("text" in own or "font" in own) and not self._fixed:
                f = tkfont.Font(font=self._o["font"])
                tk.Canvas.configure(self, width=f.measure(self._o["text"]) + 2 * self._padx)
            tk.Canvas.configure(self, cursor="arrow" if self._o["state"] == "disabled" else "hand2")
            self._draw()
        if kw:
            return tk.Canvas.configure(self, **kw)

    config = configure

    def cget(self, key):
        k = {"background": "bg", "foreground": "fg"}.get(key, key)
        return self._o[k] if k in self._o else tk.Canvas.cget(self, key)


class Led(tk.Canvas):
    """Small status lamp with a soft halo."""
    HALO = {LED_OK: HALO_OK, LED_WARN: HALO_WARN, LED_BAD: HALO_BAD, LED_OFF: SURFACE}

    def __init__(self, parent, color=None, bg=None, size=16):
        color = LED_OFF if color is None else color
        bg = SURFACE if bg is None else bg
        super().__init__(parent, width=size, height=size, bg=bg, highlightthickness=0)
        self.size = size
        self._bg = bg
        self.set(color)

    def set(self, color):
        self.delete("all")
        s = self.size
        self.create_oval(1, 1, s - 1, s - 1, fill=self.HALO.get(color, self._bg), outline="")
        self.create_oval(s * .2, s * .2, s * .8, s * .8, fill=color, outline="")


class Tooltip:
    """v3.5.15 (owner: "a mouse-over with a description for every function"): small text box after 450 ms hover.
    Pure tkinter, follows the widget, never covers the cursor, disappears on leave / click."""
    DELAY_MS = 450

    def __init__(self, widget, text):
        self.w, self.text, self.tip, self.job = widget, text, None, None
        widget.bind("<Enter>", self._enter, add="+")
        widget.bind("<Leave>", self._leave, add="+")
        widget.bind("<ButtonPress>", self._leave, add="+")

    def _enter(self, _e=None):
        self._cancel()
        self.job = self.w.after(self.DELAY_MS, self._show)

    def _cancel(self):
        if self.job:
            try:
                self.w.after_cancel(self.job)
            except Exception:
                pass
            self.job = None

    def _show(self):
        text = self.text() if callable(self.text) else self.text
        if not text or self.tip:
            return
        x = self.w.winfo_rootx() + 12
        y = self.w.winfo_rooty() + self.w.winfo_height() + 6
        self.tip = tw = tk.Toplevel(self.w)
        tw.wm_overrideredirect(True)
        tw.attributes("-topmost", True)
        frame = tk.Frame(tw, bg=TIP_BORDER, padx=1, pady=1)
        frame.pack()
        tk.Label(frame, text=text, font=F_SMALL, fg=TIP_FG, bg=TIP_BG, justify="left", wraplength=330,
                 padx=10, pady=7).pack()
        tw.update_idletasks()
        sw, sh = tw.winfo_screenwidth(), tw.winfo_screenheight()
        w, h = tw.winfo_reqwidth(), tw.winfo_reqheight()
        if x + w > sw - 8:
            x = sw - w - 8
        if y + h > sh - 40:
            y = self.w.winfo_rooty() - h - 6
        tw.wm_geometry(f"+{max(0, x)}+{max(0, y)}")

    def _leave(self, _e=None):
        self._cancel()
        if self.tip:
            try:
                self.tip.destroy()
            except Exception:
                pass
            self.tip = None


def tip(widget, text, children=True):
    """Attach a tooltip to a widget (and its child widgets, so a whole row reacts). Returns the widget.
    A widget keeps its first tooltip: a parent's tooltip is not stacked on a child that already has its own
    (e.g. the info card and its "Edit fan curve …" link both showed up at once)."""
    if getattr(widget, "_has_tip", False):
        return widget
    widget._has_tip = True
    Tooltip(widget, text)
    if children:
        for c in widget.winfo_children():
            tip(c, text, children=True)
    return widget


# Mouse-over texts for every function (plain language, what it does + when to use it)
TIPS = {
    "goal_gamer": _("Max FPS: highest speed. Raises the power limit and – only with \"Maximum\" – the max clock "
                  "(+100 / +200 / +300 MHz). Uses more power and gets warmer. Good for benchmarks and competitive games."),
    "goal_balanced": _("Balanced (recommended): measures power limit × clock and picks the best speed per watt "
                     "(energy-delay optimum) while staying at most 3 % slower than possible."),
    "goal_efficiency": _("Quiet & cool: least energy per frame. Lowers power limit and max clock – often a third less power and "
                       "a much quieter fan, at most 10 % slower. The author's daily profile."),
    "preset_rock_solid": _("Safest: the biggest safety margin (+24 mV reserve, boost clock trimmed by 100 MHz, longest "
                         "tests). Best if you play or run AI apps (ComfyUI, Stable Diffusion) every day."),
    "preset_balanced": _("Standard (recommended): error-free with a solid margin (+14 mV reserve). The right choice for most people."),
    "preset_aggressive": _("Maximum: closest to the limit, small reserve, short tests. For benchmarks – rare crashes in long "
                         "games or AI renders are possible."),
    "start": _("Starts the automatic search: measures your card, lowers the voltage step by step, tests the memory, "
             "picks the power limit and runs a final safety test. About 15–30 minutes – don't use the PC meanwhile. "
             "The screen may flicker or go black for a second – that is normal and part of the test."),
    "undo": _("Back to factory: resets voltage, memory clock, power limit and max clock in the driver and removes the "
            "Windows-start task. Your fan curve stays."),
    "log": _("Opens the full technical log of the last run (tuner_debug.log). Send it along when you report a problem."),
    "share": _("Opens a pre-filled GitLab issue with your result (GPU, values, measured gains) – helps calibrate the presets. "
             "Nothing is sent without you pressing submit."),
    "copylog": _("Copies the end of the technical log to the clipboard – paste it into a Reddit comment or a GitLab issue "
               "when you ask for help."),
    "lang": _("Language of the app. The technical log stays English so it can be shared when you ask for help."),
    "theme": _("Switch between Dark mode (default, matching spawnitems-group.gitlab.io) and Light mode."),
    "gpu_pick": _("Switch between detected AMD graphics cards. Integrated GPUs are skipped automatically when a discrete card is present."),
    "copy": _("Copies your result as text (for Reddit, Discord or a forum)."),
    "more": _("Options for special cases: memory tuning, power limit, clock limits, fan curve, older cards. The recommended "
            "settings are already active."),
    "check": _("Is your card stable? Tests factory settings, your tuned values or your own values with every load pattern, "
             "hot – without tuning anything. Good after a driver update, in summer or before an RMA."),
    "ai_setup": _("Downloads AMD's own AI math library (ROCm hipBLASLt, ~90 MB, one time) from AMD's server into the tuner "
                "folder. Then every run tests the exact FP16/FP8/INT8 matrix math that ComfyUI / Stable Diffusion use – the test "
                "that catches undervolts which are stable in games but give black or broken AI images. Nothing is "
                "installed in Windows; \"Remove\" deletes it again."),
    "ai_status": _("Precise AI test: runs AMD's hipBLASLt FP16/FP8/INT8 matrix multiply (the kernel PyTorch uses) hundreds of times "
                 "per second and compares every result bit for bit. On the author's card it was the only test that found "
                 "the real AI limit. Without it the tuner uses its built-in FP16 tests plus an extra safety reserve."),
    "ai_test": _("Runs the AI test for 10 seconds at the current settings to check that the AI test pack works on this PC."),
    "ai_remove": _("Deletes the AI test pack (ai_pack folder). The tuner then uses its built-in tests plus a reserve again."),
    "vram": _("Raises the VRAM clock in small steps while every stored bit is checked and the measured bandwidth keeps "
            "rising. Ends below the first error, then hot-soaked at near-full memory."),
    "fast": _("Fast memory timing: tighter memory timings – a few % more bandwidth. Some cards crash in long games with it; "
            "the tuner tests it, but leave it off if you are unsure."),
    "vramonly": _("Leaves voltage, clock and power at factory and only tunes and tests the graphics memory. Good if you only "
                "want faster VRAM, or to find out whether the memory is the weak point."),
    "vrmin": _("How long the final memory-only test runs (minutes). Longer = more certain."),
    "pl_auto": _("Automatic: the power limit is chosen from your goal (Max FPS / Balanced / Quiet & cool) by measuring "
               "speed and power at several limits."),
    "pl_off": _("Don't change: the power limit stays as it is now (factory or what you set in Adrenalin)."),
    "pl_manual": _("Manual: you set the power limit yourself, within the range your driver allows (RX 7800 XT: −10 % … +15 %). "
                 "The voltage is still tested at full power, so a lower limit never buys a deeper undervolt."),
    "nostock": _("The tuned card never boosts higher than it did at factory settings. For games that already crash at stock "
               "clocks – less power and heat, no extra clock risk."),
    "cap": _("Lowers the highest light-load boost step a little. Only needed if a game crashes in menus, loading screens or "
           "cutscenes (light load = highest clock). Costs < 1 % FPS."),
    "keepfan": _("Keeps your own Adrenalin fan curve during and after tuning. Off = the tuner uses the driver default."),
    "auto": _("Applies the tuned values again after every Windows start (silent task, no window). If Windows crashed, the "
            "next start uses factory values and the tuner heals itself."),
    "fan_edit": _("Edit the fan curve: 5 points temperature → fan speed, live graph, Zero RPM, presets. A cooler card stays "
                "stable with more undervolt."),
    "chk_stock": _("Factory: tests your card without any tuning. If this fails, the card or driver is unstable on its own "
                 "(useful before an RMA)."),
    "chk_tuned": _("Tuned values: tests the values the tuner found – e.g. after a driver update or in summer."),
    "chk_custom": _("Own values: tests voltage / memory / power limit that you enter (e.g. from Adrenalin) without tuning."),
    "chk_min": _("How long the stability check runs (minutes). 10–30 minutes is a good test; longer is more certain."),
    "chk_start": _("Starts the stability check with the chosen values: every load pattern, hot, until the time is up or the "
                 "first wrong result. Afterwards the previous state is restored."),
    "own_uv": _("Voltage offset in mV, e.g. −60 (negative = undervolt)."),
    "own_vram": _("Memory clock in MHz, e.g. 2700. Empty = factory clock."),
    "own_pl": _("Power limit in %, e.g. −10 or +5."),
    "done": _("Closes this window. Your choices are kept."),
    "details": _("Shows / hides the technical log of the current run (every test, value and measurement)."),
    "updates": _("Opens the download page of the newest version on GitLab."),
    "kofi": _("Support the project with a coffee (Ko-fi). The tuner is and stays free."),
    "status": _("Status of your PC: graphics card found, administrator rights, all program files present."),
    "tile_hotspot_c": _("Hottest point of the graphics chip right now. The tuner keeps the card at 70–90 °C during tests and "
                      "stops at 94 °C."),
    "tile_power_w": _("Current board power of the graphics card in watts."),
    "tile_uv_mv": _("Voltage offset that is being tested / applied right now (negative = undervolt)."),
    "tile_vram_mhz": _("Memory clock that is being tested / applied right now."),
    "progress": _("Progress of the current run and the estimated time left."),
}


class SpawnItemsLogo(tk.Canvas):
    """Vector isometric cube logo matching spawnitems-group.gitlab.io."""

    def __init__(self, parent, size=26, bg=None):
        bg = SURFACE if bg is None else bg
        super().__init__(parent, width=size, height=size, bg=bg, highlightthickness=0)
        s = size
        cx, cy = s * 0.5, s * 0.5
        r = s * 0.44
        dx, dy = r * 0.866, r * 0.5
        # Top face (cyan/teal)
        self.create_polygon(cx, cy - r, cx + dx, cy - dy, cx, cy, cx - dx, cy - dy, fill=LOGO_TOP, outline="")
        # Left face (slate/charcoal)
        self.create_polygon(cx - dx, cy - dy, cx, cy, cx, cy + r, cx - dx, cy + dy, fill=LOGO_LEFT, outline="")
        # Right face (deep cyan/teal)
        self.create_polygon(cx + dx, cy - dy, cx + dx, cy + dy, cx, cy + r, cx, cy, fill=LOGO_RIGHT, outline="")
        # Subtle inner accent core
        ir = r * 0.34
        idx, idy = ir * 0.866, ir * 0.5
        self.create_polygon(cx, cy - ir, cx + idx, cy - idy, cx, cy, cx - idx, cy - idy, fill=LOGO_CORE_TOP, outline="")
        self.create_polygon(cx - idx, cy - idy, cx, cy, cx, cy + ir, cx - idx, cy + idy, fill=LOGO_CORE_LEFT, outline="")


def show_startup_banner(root, on_done):
    """Frameless startup banner styled after spawnitems-group.gitlab.io."""
    splash = tk.Toplevel(root)
    splash.overrideredirect(True)
    splash.attributes("-topmost", True)
    splash.configure(bg=LINE_STRONG)
    w, h = 490, 214
    sw, sh = splash.winfo_screenwidth(), splash.winfo_screenheight()
    splash.geometry(f"{w}x{h}+{(sw - w) // 2}+{(sh - h) // 2}")

    inner = tk.Frame(splash, bg=SURFACE)
    inner.pack(fill="both", expand=True, padx=1, pady=1)

    # Top brand row: Logo + SpawnItems left, pill badge right
    top = tk.Frame(inner, bg=SURFACE)
    top.pack(fill="x", padx=22, pady=(16, 10))
    SpawnItemsLogo(top, size=24, bg=SURFACE).pack(side="left")
    tk.Label(top, text="SpawnItems", font=("Bahnschrift SemiBold Condensed", 15, "bold"),
             fg=TEXT, bg=SURFACE).pack(side="left", padx=(7, 0))
    tk.Label(top, text="  " + APP_VERSION + " · " + _("free & open source") + "  ", font=("Segoe UI Semibold", 8),
             fg=ACCENT_INK, bg=ACCENT_SOFT, pady=3).pack(side="right")

    tk.Frame(inner, bg=LINE, height=1).pack(fill="x", padx=22)

    # Hero title & subtitle
    tk.Label(inner, text=APP_NAME, font=("Bahnschrift SemiBold Condensed", 24, "bold"),
             fg=TEXT, bg=SURFACE, anchor="w").pack(fill="x", padx=22, pady=(14, 0))
    tk.Label(inner, text=_("Built for AMD Radeon RX 7000 (RX 7800 XT tested)"),
             font=("Bahnschrift SemiBold Condensed", 11), fg=ACCENT_INK, bg=SURFACE, anchor="w").pack(fill="x", padx=22, pady=(2, 0))

    # Apple-style rounded progress bar
    bar = AppleProgressBar(inner, height=7, bg=SURFACE)
    bar.pack(fill="x", padx=22, pady=(16, 0))
    splash.after(60, lambda: bar.set(1.0))

    # Very subtle bottom line with author & license
    foot = tk.Frame(inner, bg=SURFACE)
    foot.pack(fill="x", padx=22, pady=(12, 12))
    tk.Label(foot, text=APP_COPYRIGHT, font=("Segoe UI", 7), fg=FAINT, bg=SURFACE).pack(side="left")
    tk.Label(foot, text="spawnitems-group.gitlab.io", font=("Segoe UI", 7), fg=FAINT, bg=SURFACE).pack(side="right")

    def finish():
        splash.destroy()
        on_done()

    splash.after(1900, finish)


class SweetSpotApp:
    def __init__(self, root):
        self.root = root
        root.withdraw()
        root.title(f"{APP_NAME} {APP_VERSION}")
        root.geometry("1120x680")
        root.minsize(1000, 640)
        root.configure(bg=CANVAS)
        self.is_running = False
        self.tuner = None
        self.goal = "balanced"
        self.preset = "balanced"
        self.power_mode = "auto"
        self.power_limit = 0
        self.adv_open = False
        self.skipped = set()
        self.gpus = []
        self.selected_gpu = None
        self._igpu_logged = False
        self._last_status_kind = None
        self._last_status_text = None
        self._last_result_args = None
        self.build()
        show_startup_banner(root, self._reveal_main)

    def _reveal_main(self):
        self.root.deiconify()
        apply_titlebar_theme(self.root)
        self.refresh_status()
        self.show_last_result()
        self.root.after(600, self.show_interrupted_run)
        self.root.after(900, self.show_logon_status)

    def toggle_theme(self):
        if self.is_running or getattr(self, "ai_busy", False):
            return
        new_theme = "light" if CURRENT_THEME == "dark" else "dark"
        i18n.save_theme(new_theme)
        # snapshot UI state before rebuilding widgets cleanly with the new palette
        snap = {
            "vram": self.t_vram.get(), "fast": self.t_fast.get(), "vramonly": self.t_vramonly.get(),
            "vram_min": self.vram_min.get(), "nostock": self.t_nostock.get(), "cap": self.t_cap.get(),
            "keepfan": self.t_keepfan.get(), "auto": self.t_auto.get(),
            "check_mode": self.check_mode, "own_uv": self.own_uv.get(), "own_vram": self.own_vram.get(),
            "own_pl": self.own_pl.get(), "check_min": self.check_min.get(),
            "details_open": self.details_open,
            "log": self.log_text.get("1.0", "end-1c"),
            "headline": self.headline.cget("text"), "subline": self.subline.cget("text"),
            "lastline": self.lastline.cget("text"),
            "metrics": {k: v.get() for k, v in self.metric.items()},
            "status_kind": self._last_status_kind, "status_text": self._last_status_text,
            "gpus": list(self.gpus), "selected_gpu": dict(self.selected_gpu) if self.selected_gpu else None,
            "ai_gpu": getattr(self, "_ai_gpu", None), "ai_st": getattr(self, "_ai_st", None),
            "result_args": self._last_result_args,
        }
        for attr in ("opt_win", "chk_win", "ai_win"):
            w = getattr(self, attr, None)
            if w is not None:
                try:
                    w.destroy()
                except Exception:
                    pass
                setattr(self, attr, None)
        for child in list(self.root.winfo_children()):
            try:
                child.destroy()
            except Exception:
                pass
        self.adv_open = False
        self.chk_open = False
        apply_palette(new_theme)
        self.root.configure(bg=CANVAS)
        apply_titlebar_theme(self.root)
        self.build()
        # restore toggles & inputs
        for toggle, val in ((self.t_vram, snap["vram"]), (self.t_fast, snap["fast"]),
                            (self.t_vramonly, snap["vramonly"]), (self.t_nostock, snap["nostock"]),
                            (self.t_cap, snap["cap"]), (self.t_keepfan, snap["keepfan"]),
                            (self.t_auto, snap["auto"])):
            toggle.value = bool(val)
            toggle._draw()
        self.on_vram_toggle(snap["vram"])
        self.on_vramonly_toggle(snap["vramonly"])
        self.vram_min.set(snap["vram_min"])
        self.own_uv.set(snap["own_uv"])
        self.own_vram.set(snap["own_vram"])
        self.own_pl.set(snap["own_pl"])
        self.check_min.set(snap["check_min"])
        self.select_check(snap["check_mode"])
        for k, v in snap["metrics"].items():
            if k in self.metric:
                self.metric[k].set(v)
        self.log_text.config(state="normal")
        self.log_text.delete("1.0", "end")
        for line in snap["log"].splitlines():
            self.write_log(line)
        self.log_text.config(state="disabled")
        if snap["details_open"]:
            self.toggle_details()
        if snap["status_kind"] and snap["status_text"]:
            kmap = {"ok": LED_OK, "warn": LED_WARN, "bad": LED_BAD, "off": LED_OFF}
            self._apply_status((kmap.get(snap["status_kind"], LED_OK), snap["status_text"]))
        self.gpus = snap["gpus"]
        self.selected_gpu = snap["selected_gpu"]
        self._update_gpu_controls()
        if snap["ai_st"] is not None:
            self._apply_ai_status(snap["ai_gpu"], snap["ai_st"])
        if snap["result_args"]:
            r, st, last = snap["result_args"]
            self.show_result(r, st, last=last)
            self.set_phase("completed")
        else:
            self.set_headline(snap["headline"], snap["subline"])
            self.lastline.config(text=snap["lastline"])

    def show_interrupted_run(self):
        """v3.5.22 (Reddit, Big_Soil_1760: black screen for 25+ min at the memory step after 2768 MHz, power button):
        a run that ended inside a test left its marker in card_profile.json. Until the next tuning run the app said
        nothing about it – the user did not know that a new run is safe and avoids that value. The marker itself is
        handled by smart_engine.hang_guard() at the next start (not removed here)."""
        try:
            with open(os.path.join(WORK_DIR, "card_profile.json"), encoding="utf-8") as f:
                pr = (json.load(f) or {}).get("probe")
        except Exception:
            return
        if not pr or getattr(self, "_interrupt_shown", False):
            return
        self._interrupt_shown = True
        uv, vram = int(pr.get("uv") or 0), int(pr.get("vram") or 0)
        values = f"{uv} mV" + (f" · VRAM {vram} MHz" if vram else "")
        try:
            messagebox.showinfo(_("Last run interrupted"), _(
                "The last tuning run did not finish: the PC hung, restarted or went black during a test at {values} ({time}).\n\n"
                "Your card runs at factory values now. Just press Start again – the tuner remembers this and keeps its search away "
                "from a memory clock that hung (25 MHz below it). The log of the next run says what happened.").format(
                    values=values, time=pr.get("t", "?")), parent=self.root)
        except Exception:
            pass

    def show_logon_status(self):
        """Logon apply safety net (v-RX7000): tell the user once per app start when auto-apply switched itself off
        or the last logon apply failed. Reads sweetspot_values.json, written by the logon script."""
        try:
            with open(os.path.join(WORK_DIR, "sweetspot_values.json"), encoding="utf-8-sig") as f:
                v = json.load(f)
            if not isinstance(v, dict) or getattr(self, "_logon_status_shown", False):
                return
            disabled = v.get("disabled") is True
            bad = int(v.get("bad_logons") or 0)
        except Exception:
            return
        # tasks removed by "Reset to factory" / a new run leave stale flags behind: only report while the logon task exists
        try:
            q = subprocess.run(f'schtasks /Query /TN "{AUTOSTART_TASKS[0]}"', shell=True, capture_output=True,
                               creationflags=CREATE_NO_WINDOW)
            if q.returncode != 0:
                return
        except Exception:
            return
        try:
            if disabled:
                self._logon_status_shown = True
                messagebox.showwarning(_("Auto-apply switched off"), _(
                    "Applying your tuned values at Windows logon failed twice, so it was switched off and factory settings are active. "
                    "Details: watchdog.log. Re-run the tuner to get new values."), parent=self.root)
            elif bad > 0:
                self._logon_status_shown = True
                messagebox.showinfo(APP_NAME, _(
                    "The last logon apply failed and safer values will be used next time (see watchdog.log)."), parent=self.root)
        except Exception:
            pass

    def _state_path(self):
        return os.path.join(WORK_DIR, "tuner_state.json")

    def show_last_result(self):
        """v3.5.11: after a restart of the app the result card of the last finished run is shown again (it was gone as
        soon as the window was closed). Only while that result is active – "Undo" removes it."""
        try:
            with open(self._state_path(), encoding="utf-8") as f:
                st = json.load(f)
        except Exception:
            return
        r = st.get("result_plain")
        if st.get("phase") != "completed" or not isinstance(r, dict) or r.get("check"):
            return
        self.show_result(r, st, last=True)
        self.set_phase("completed")

    # ------------------------------------------------------------------ building blocks
    def card(self, parent, title=None, hint=None, **pack):
        outer = tk.Frame(parent, bg=SURFACE, highlightbackground=LINE, highlightthickness=1)
        outer.pack(**pack)
        if title:
            tk.Label(outer, text=title, font=F_HEAD, fg=TEXT, bg=SURFACE, anchor="w").pack(fill="x", padx=16, pady=(10, 0))
        if hint:
            tk.Label(outer, text=hint, font=F_SMALL, fg=MUTED, bg=SURFACE, anchor="w").pack(fill="x", padx=16)
        return outer

    def option(self, parent, title, hint, value, command=None, indent=0, tipkey=None):
        row = tk.Frame(parent, bg=SURFACE)
        row.pack(fill="x", padx=(16 + indent, 16), pady=3)
        t = Toggle(row, value, command)
        t.pack(side="right", padx=(10, 0))
        title_lbl = tk.Label(row, text=title, font=F_BODY_B, fg=TEXT, bg=SURFACE, anchor="w")
        title_lbl.pack(fill="x")
        hint_lbl = tk.Label(row, text=hint, font=F_SMALL, fg=MUTED, bg=SURFACE, anchor="w", justify="left",
                            wraplength=295 - indent)
        hint_lbl.pack(fill="x")
        t.labels = (title_lbl, hint_lbl)
        tip(row, TIPS.get(tipkey) or hint)
        return t

    def button(self, parent, text, cmd, primary=False, fixed_width=None):
        try:
            on_surface = str(parent.cget("bg")).upper() == SURFACE.upper()
        except Exception:
            on_surface = False
        bg = ACCENT if primary else (SUNKEN if on_surface else SURFACE)
        return RoundButton(parent, text=text, command=cmd, font=("Bahnschrift", 13, "bold") if primary else F_BODY,
                           fg=PRIMARY_FG if primary else TEXT, bg=bg,
                           activebackground=ACCENT_HI if primary else (LINE_STRONG if on_surface else RAISED),
                           activeforeground=PRIMARY_FG if primary else TEXT,
                           border=None if primary else (LINE if on_surface else LINE_STRONG),
                           radius=12 if primary else 10, pady=9, fixed_width=fixed_width)

    # ------------------------------------------------------------------ layout
    def build(self):
        # ---------- header: name + RX 7000 pill + theme & language + ONE plain status line
        head = tk.Frame(self.root, bg=CANVAS)
        head.pack(fill="x", padx=22, pady=(16, 10))
        SpawnItemsLogo(head, size=26, bg=CANVAS).pack(side="left", padx=(0, 8))
        tk.Label(head, text=APP_NAME, font=("Bahnschrift SemiBold Condensed", 20, "bold"), fg=TEXT, bg=CANVAS).pack(side="left")
        tk.Label(head, text=f" {APP_VERSION} · RX 7000 ", font=("Cascadia Mono", 8, "bold"),
                 fg=ACCENT_INK, bg=ACCENT_SOFT, pady=2, padx=4).pack(side="left", padx=(8, 0), pady=(3, 0))
        sb = tk.Frame(head, bg=CANVAS)
        sb.pack(side="right")
        self.theme_btn = tip(RoundButton(head, text="☀" if CURRENT_THEME == "dark" else "☾", command=self.toggle_theme,
                                         font=("Segoe UI", 10), fg=ACCENT_INK, bg=SURFACE, activebackground=RAISED,
                                         activeforeground=TEXT, border=LINE_STRONG, radius=8, pady=2, padx=9),
                             TIPS["theme"])
        self.theme_btn.pack(side="right", padx=(0, 8))
        self.lang_btn = tip(RoundButton(head, text="🌐  " + i18n.name_of(i18n.LANG), command=self.open_lang_popup, font=F_SMALL,
                                        fg=MUTED, bg=SURFACE, activebackground=RAISED, activeforeground=TEXT,
                                        border=LINE_STRONG, radius=8, pady=3, padx=10),
                            TIPS["lang"])
        self.lang_btn.pack(side="right", padx=(0, 12))
        led = Led(sb, bg=CANVAS)
        led.pack(side="left")
        lbl = tk.Label(sb, text=_("Checking your PC…"), font=F_BODY, fg=MUTED, bg=CANVAS)
        lbl.pack(side="left", padx=(4, 0))
        self.gpu_btn = tip(RoundButton(sb, text=_("Switch GPU ▾"), command=self.open_gpu_popup, font=F_SMALL,
                                       fg=ACCENT_INK, bg=ACCENT_SOFT, activebackground=ACCENT_SOFT_HI,
                                       activeforeground=ACCENT_INK, border=LINE_STRONG, radius=8, pady=2, padx=8),
                           TIPS["gpu_pick"])
        self.leds = {"gpu": (led, lbl)}
        self.status_ok = False

        body = tk.Frame(self.root, bg=CANVAS)
        body.pack(fill="both", expand=True, padx=22, pady=(0, 8))
        left = tk.Frame(body, bg=CANVAS, width=400)
        left.pack(side="left", fill="y")
        left.pack_propagate(False)
        right = tk.Frame(body, bg=CANVAS)
        right.pack(side="left", fill="both", expand=True, padx=(16, 0))

        # ---------- step 1 + 2: the only two choices most people need
        self.goal_hint = self._segment_card(left, _("1   What matters most to you?"), GOALS, self.select_goal, "goal_btns")
        self.preset_hint = self._segment_card(left, _("2   How careful should it be?"), PRESETS, self.select_preset, "preset_btns", pady=(8, 0))

        # ---------- AI test (v3.5.15): the precise test for everybody, one click, clearly visible
        self.build_ai_card(left)

        # ---------- step 3: start
        self.start_btn = self.button(left, _("Start"), self.start_tuning, primary=True)
        self.start_btn.pack(fill="x", pady=(10, 4), ipady=6)
        tip(self.start_btn, TIPS["start"])
        self.start_hint = tk.Label(left, text="", font=F_SMALL, fg=MUTED, bg=CANVAS, anchor="w", justify="left", wraplength=390)
        self.start_hint.pack(fill="x", pady=(0, 8))
        row = tk.Frame(left, bg=CANVAS)
        row.pack(fill="x")
        for i, (txt, cmd, key) in enumerate(((_("Back to factory"), self.reset_to_factory, "undo"),
                                             (_("Stability check …"), self.toggle_check, "check"),
                                             (_("More options …"), self.toggle_advanced, "more"))):
            tip(self.button(row, txt, cmd, fixed_width=60), TIPS[key]).grid(row=0, column=i, sticky="ew",
                                                                            padx=(0 if i == 0 else 3, 0 if i == 2 else 3))
            row.columnconfigure(i, weight=1, uniform="actions")
        self.share_row = tk.Frame(left, bg=CANVAS)
        self.btn_share_gl = self.button(self.share_row, _("Share result (GitLab)"), self.share_gitlab)
        self.btn_share_gl.pack(side="left", fill="x", expand=True, padx=(0, 4))
        self.btn_copy_rd = self.button(self.share_row, _("Copy result"), self.copy_reddit)
        self.btn_copy_rd.pack(side="left", fill="x", expand=True, padx=(4, 0))
        tip(self.btn_share_gl, TIPS["share"])
        tip(self.btn_copy_rd, TIPS["copy"])

        # ---------- more options: own window (popup), main window stays simple

        self.opt_win = ow = tk.Toplevel(self.root)
        ow.withdraw()
        ow.title(_("More options"))
        ow.configure(bg=SURFACE)
        ow.transient(self.root)
        ow.resizable(False, False)
        ow.protocol("WM_DELETE_WINDOW", self.toggle_advanced)
        tk.Label(ow, text=_("More options"), font=F_HEAD, fg=TEXT, bg=SURFACE, anchor="w").pack(fill="x", padx=18, pady=(14, 0))
        tk.Label(ow, text=_("Not needed for most people – the recommended settings are already active."), font=F_SMALL,
                 fg=MUTED, bg=SURFACE, anchor="w").pack(fill="x", padx=18, pady=(0, 4))
        cols = tk.Frame(ow, bg=SURFACE)
        cols.pack(fill="both", expand=True, padx=2)
        inner = tk.Frame(cols, bg=SURFACE, width=390)
        inner.pack(side="left", fill="y", anchor="n")
        tk.Frame(cols, bg=LINE, width=1).pack(side="left", fill="y", pady=10)
        inner2 = tk.Frame(cols, bg=SURFACE, width=390)
        inner2.pack(side="left", fill="y", anchor="n")
        self.adv_body = ow

        self._group(inner, _("Graphics memory (VRAM)"))
        self.t_vram = self.option(inner, _("Speed up the memory"), _("Raises the VRAM clock while it stays error-free."), True, self.on_vram_toggle, tipkey="vram")
        self.t_fast = self.option(inner, _("Fast memory timing"), _("A little faster – some cards crash in games with it."), False, indent=14, tipkey="fast")
        self.t_vramonly = self.option(inner, _("Only tune the memory"), _("Leaves voltage, clock and power at factory and only tunes + tests the VRAM."), False, self.on_vramonly_toggle, tipkey="vramonly")
        self.vr_row = tk.Frame(inner, bg=SURFACE)
        tk.Label(self.vr_row, text=_("Memory test length (minutes):"), font=F_SMALL, fg=MUTED, bg=SURFACE).pack(side="left")
        self.vram_min = tk.StringVar(value="10")
        tk.Entry(self.vr_row, textvariable=self.vram_min, width=5, justify="center", relief="flat",
                 bg=SUNKEN, fg=TEXT, insertbackground=TEXT, selectbackground=ACCENT_SOFT, selectforeground=TEXT,
                 highlightbackground=LINE_STRONG, highlightthickness=1).pack(side="left", padx=6)
        tip(self.vr_row, TIPS["vrmin"])

        self._group(inner, _("Power limit"))
        pl = tk.Frame(inner, bg=SURFACE)
        pl.pack(fill="x", padx=16, pady=(2, 2))
        seg2 = tk.Frame(pl, bg=SURFACE)
        seg2.pack(fill="x")
        self.pl_btns = {}
        for key, name in (("auto", _("Automatic")), ("off", _("Don't change")), ("manual", _("Manual"))):
            b = RoundButton(seg2, text=name, font=F_SMALL, fg=MUTED, bg=SUNKEN, activebackground=LINE, radius=8, pady=5, padx=8)
            b.pack(side="left", fill="x", expand=True, padx=2, pady=2)
            b.bind("<Button-1>", lambda _e, k=key: self.select_power(k))
            tip(b, TIPS["pl_" + key])
            self.pl_btns[key] = b
        self.pl_detail = tk.Frame(inner, bg=SURFACE)
        self.pl_detail.pack(fill="x", padx=16, pady=(4, 4))

        self._group(inner, _("Clock (special cases)"))
        self.t_nostock = self.option(inner, _("Never boost higher than stock"), _("For games that already crash at stock clocks. Less power and heat, no extra clock."), False, tipkey="nostock")
        self.t_cap = self.option(inner, _("Trim the top boost clock"), _("Only if a game crashes in menus or cutscenes. Costs < 1 % FPS."), False, tipkey="cap")

        self._group(inner2, _("Fan & Windows"))
        self.t_keepfan = self.option(inner2, _("Keep my fan curve"), _("Uses your Adrenalin fan curve during and after tuning."), True, tipkey="keepfan")
        self.t_auto = self.option(inner2, _("Apply when Windows starts"), _("Settings come back after every restart. After a crash it starts at factory."), True, tipkey="auto")
        tip(self.button(inner2, _("Edit fan curve …"), self.open_fan_editor), TIPS["fan_edit"]).pack(fill="x", padx=16, pady=(6, 2))


        self.opt_gpu_frame = tk.Frame(inner2, bg=SURFACE)
        self._group(self.opt_gpu_frame, _("Graphics card"))
        self.opt_gpu_lbl = tk.Label(self.opt_gpu_frame, text="", font=F_SMALL, fg=MUTED, bg=SURFACE, anchor="w", justify="left", wraplength=350)
        self.opt_gpu_lbl.pack(fill="x", padx=16, pady=(0, 4))
        self.opt_gpu_btn = tip(self.button(self.opt_gpu_frame, _("Choose GPU …"), self.open_gpu_popup), TIPS["gpu_pick"])
        tk.Frame(inner2, bg=SURFACE, height=6).pack(fill="x")
        tip(self.button(ow, _("Done"), self.toggle_advanced, primary=True), TIPS["done"]).pack(side="bottom", fill="x", padx=18, pady=(4, 14))

        # ---------- stability check: its own window (v3.5.15 – a main function, no longer hidden under More options)
        self.chk_win = cw = tk.Toplevel(self.root)
        cw.withdraw()
        cw.title(_("Stability check"))
        cw.configure(bg=SURFACE)
        cw.transient(self.root)
        cw.resizable(False, False)
        cw.protocol("WM_DELETE_WINDOW", self.toggle_check)
        self.chk_open = False
        tk.Label(cw, text=_("Stability check"), font=F_HEAD, fg=TEXT, bg=SURFACE, anchor="w").pack(fill="x", padx=18, pady=(14, 0))
        ci = tk.Frame(cw, bg=SURFACE, width=440)
        ci.pack(fill="both", expand=True, padx=2)
        tk.Label(ci, text=_("Checks with every load pattern, hot, without changing anything: is the card stable at "
                 "factory settings, with your tuned values or with your own values?"), font=F_SMALL, fg=MUTED, bg=SURFACE,
                 anchor="w", justify="left", wraplength=400).pack(fill="x", padx=16, pady=(0, 8))
        seg3 = tk.Frame(ci, bg=SURFACE)
        seg3.pack(fill="x", padx=16)
        self.chk_btns, self.check_mode = {}, "stock"
        for key, name in (("stock", _("Factory")), ("tuned", _("Tuned values")), ("custom", _("Own values"))):
            b = RoundButton(seg3, text=name, font=F_SMALL, fg=MUTED, bg=SUNKEN, activebackground=LINE, radius=8, pady=5, padx=8)
            b.pack(side="left", fill="x", expand=True, padx=2, pady=2)
            b.bind("<Button-1>", lambda _e, k=key: self.select_check(k))
            tip(b, TIPS["chk_" + key])
            self.chk_btns[key] = b
        self.own_row = tk.Frame(ci, bg=SURFACE)
        self.own_uv, self.own_vram, self.own_pl = tk.StringVar(value="-50"), tk.StringVar(value=""), tk.StringVar(value="0")
        for i, (lbl, var) in enumerate(((_("Voltage (mV)"), self.own_uv), (_("Memory (MHz)"), self.own_vram), (_("Power limit (%)"), self.own_pl))):
            tk.Label(self.own_row, text=lbl, font=F_SMALL, fg=MUTED, bg=SURFACE).grid(row=0, column=i, sticky="w", padx=(0, 8))
            e = tk.Entry(self.own_row, textvariable=var, width=8, justify="center", relief="flat",
                         bg=SUNKEN, fg=TEXT, insertbackground=TEXT, selectbackground=ACCENT_SOFT, selectforeground=TEXT,
                         highlightbackground=LINE_STRONG, highlightthickness=1)
            e.grid(row=1, column=i, sticky="w", padx=(0, 8))
            tip(e, TIPS[("own_uv", "own_vram", "own_pl")[i]])
        self.own_hint = tk.Label(ci, text=_("Memory empty = factory clock. Fast timing: see More options."),
                                 font=F_SMALL, fg=FAINT, bg=SURFACE, anchor="w")
        crow = tk.Frame(ci, bg=SURFACE)
        crow.pack(fill="x", padx=16, pady=(8, 16))
        self.check_anchor = crow
        tk.Label(crow, text=_("Duration (min):"), font=F_SMALL, fg=MUTED, bg=SURFACE).pack(side="left")
        self.check_min = tk.StringVar(value="10")
        tip(tk.Entry(crow, textvariable=self.check_min, width=5, justify="center", relief="flat",
                     bg=SUNKEN, fg=TEXT, insertbackground=TEXT, selectbackground=ACCENT_SOFT, selectforeground=TEXT,
                     highlightbackground=LINE_STRONG, highlightthickness=1), TIPS["chk_min"]).pack(side="left", padx=6)
        self.check_btn = self.button(crow, _("Start check"), self.start_check)
        self.check_btn.pack(side="right")
        tip(self.check_btn, TIPS["chk_start"])
        self.select_check("stock")

        # ---------- right: what is happening, in plain words
        st = tk.Frame(right, bg=SURFACE, highlightbackground=LINE, highlightthickness=1)
        st.pack(fill="x")
        self.headline = tk.Label(st, text=_("Ready"), font=("Bahnschrift", 17, "bold"), fg=TEXT, bg=SURFACE, anchor="w")
        self.headline.pack(fill="x", padx=18, pady=(14, 0))
        self.subline = tk.Label(st, text="", font=F_BODY, fg=MUTED, bg=SURFACE, anchor="w", justify="left", wraplength=640)
        self.subline.pack(fill="x", padx=18, pady=(2, 8))
        ph = tk.Frame(st, bg=SURFACE)
        ph.pack(fill="x", padx=6)
        self.phase_w = {}
        for i, (key, label) in enumerate(PHASES):
            f = tk.Frame(ph, bg=SURFACE)
            f.grid(row=0, column=i, sticky="ew", padx=4, pady=(4, 4))
            ph.columnconfigure(i, weight=1, uniform="p")
            pled = Led(f, bg=SURFACE, size=14)
            pled.pack(side="left", padx=(8, 4))
            plbl = tk.Label(f, text=label, font=F_SMALL, fg=FAINT, bg=SURFACE)
            plbl.pack(side="left")
            self.phase_w[key] = (pled, plbl, label)
        pb_row = tk.Frame(st, bg=SURFACE)
        pb_row.pack(fill="x", padx=14, pady=(2, 4))
        self.lastline = tk.Label(st, text="", font=F_SMALL, fg=FAINT, bg=SURFACE, anchor="w")
        self.lastline.pack(fill="x", padx=18, pady=(0, 10))
        tip(pb_row, TIPS["progress"], children=False)
        self.progress = AppleProgressBar(pb_row, height=10, bg=SURFACE)
        self.progress.pack(side="left", fill="x", expand=True)
        self.eta_lbl = tk.Label(pb_row, text="", font=F_SMALL, fg=FAINT, bg=SURFACE, anchor="e")
        self.eta_lbl.pack(side="right", padx=(6, 0))
        self.progress_pct = tk.Label(pb_row, text="0 %", font=("Segoe UI Semibold", 9), fg=MUTED, bg=SURFACE, width=5, anchor="e")
        self.progress_pct.pack(side="right", padx=(8, 0))
        self._target_prog = 0.0
        self._disp_prog = 0.0
        self._eta_sec = None
        self._prog_run_start = None
        self._eta_t = None
        self._prog_est_sec = 240.0
        self._prog_timer_id = None

        # four live values everybody understands (the rest stays in the log)
        grid = tk.Frame(right, bg=CANVAS)
        grid.pack(fill="x", pady=(10, 0))
        self.metric_grid = grid
        self.metric = {k: tk.StringVar(value="–") for k, _ in TILES}
        for i, (key, label) in enumerate(TILES_SHOWN):
            cell = tk.Frame(grid, bg=SURFACE, highlightbackground=LINE, highlightthickness=1)
            cell.grid(row=0, column=i, sticky="nsew", padx=(0 if i == 0 else 8, 0))
            grid.columnconfigure(i, weight=1, uniform="t")
            tk.Label(cell, text=label, font=F_SMALL, fg=MUTED, bg=SURFACE, anchor="w").pack(fill="x", padx=12, pady=(9, 0))
            tk.Label(cell, textvariable=self.metric[key], font=F_VALUE, fg=TEXT, bg=SURFACE, anchor="w").pack(fill="x", padx=12, pady=(0, 10))
            tip(cell, TIPS.get("tile_" + key, label))

        # result card (filled after a successful run) / short explanation before the first run
        self.info_card = tk.Frame(right, bg=SURFACE, highlightbackground=LINE, highlightthickness=1)
        self._info_tip = ""
        self.info_card.pack(fill="x", pady=(10, 0))
        self.info_title = tk.Label(self.info_card, text=_("How it works"), font=F_HEAD, fg=TEXT, bg=SURFACE, anchor="w")
        self.info_title.pack(fill="x", padx=18, pady=(12, 2))
        self.info_text = tk.Label(self.info_card, font=F_BODY, fg=MUTED, bg=SURFACE, anchor="w", justify="left", wraplength=640,
                                  text=_("Your card gets more voltage than it needs. The tuner finds the lowest safe value, adds a "
                                       "safety margin and tests everything hot.\n\nResult: the same speed with less power, heat and "
                                       "noise. \"Back to factory\" puts everything back to factory."))
        self.info_text.pack(fill="x", padx=18, pady=(0, 10))
        self.info_fan_link = self.link(self.info_card, _("Edit fan curve … (Quiet / Balanced / Cool)"), self.open_fan_editor)
        tip(self.info_fan_link, TIPS["fan_edit"])
        tip(self.info_card, lambda: self._info_tip)
        for card, lab in ((self.info_card, self.info_text), (st, self.subline)):
            card.bind("<Configure>", lambda e, l=lab: l.config(wraplength=max(200, e.width - 40)))

        # technical log (hidden by default)
        dl = tk.Frame(right, bg=CANVAS)
        dl.pack(fill="x", pady=(10, 4))
        self.details_lbl = self.link(dl, _("▸  Show technical details"), self.toggle_details)
        self.details_lbl.pack(side="left")
        _cp = tip(self.link(dl, _("Copy log"), self.copy_log), TIPS["copylog"])
        _cp.pack(side="right")
        _log = tip(self.link(dl, _("Open log file"), self.open_debug_log), TIPS["log"])
        _log.pack(side="right", padx=(0, 14))
        tip(self.details_lbl, TIPS["details"])
        self.log_frame = tk.Frame(right, bg=LOG_BG, highlightbackground=LINE, highlightthickness=1)
        lsb = tk.Scrollbar(self.log_frame, relief="flat", bd=0, troughcolor=LOG_BG, bg=RAISED, activebackground=LINE_STRONG)
        lsb.pack(side="right", fill="y")
        self.log_text = tk.Text(self.log_frame, bg=LOG_BG, fg=LOG_FG, font=F_MONO, relief="flat", bd=0, wrap="word",
                                padx=14, pady=12, state="disabled", yscrollcommand=lsb.set, insertbackground=TEXT,
                                selectbackground=ACCENT_SOFT, selectforeground=TEXT, spacing1=1, spacing3=1)
        self.log_text.pack(fill="both", expand=True)
        lsb.config(command=self.log_text.yview)
        for tag, color in (("ok", TAG_OK), ("err", TAG_ERR), ("warn", TAG_WARN), ("tele", TAG_TELE), ("hdr", TEXT)):
            self.log_text.tag_config(tag, foreground=color)
        self.details_open = False

        # ---------- footer
        _foot = tk.Frame(self.root, bg=CANVAS)
        _foot.pack(fill="x", padx=18, pady=(0, 8))
        tk.Label(_foot, text="SpawnItems  ·  " + _("Built for AMD Radeon RX 7000") + f"  ·  {APP_COPYRIGHT}",
                 font=("Segoe UI", 8), fg=FAINT, bg=CANVAS).pack(side="left")
        _rel = tk.Label(_foot, text=_("Check for updates ↗"), font=("Segoe UI", 8), fg=ACCENT_INK, bg=CANVAS, cursor="hand2")
        _rel.pack(side="right", padx=(10, 0))
        _rel.bind("<Button-1>", lambda e: webbrowser.open(f"{GITLAB_REPO_URL}/-/releases/permalink/latest"))
        tip(_rel, TIPS["updates"])
        _kofi = tk.Label(_foot, text=_("☕ Buy me a coffee"), font=("Segoe UI", 8, "bold"), fg=MUTED, bg=CANVAS, cursor="hand2")
        _kofi.pack(side="right")
        _kofi.bind("<Button-1>", lambda _e: webbrowser.open(KOFI_URL))
        tip(_kofi, TIPS["kofi"])
        tip(sb, TIPS["status"])
        for _key, (_pled, _plbl, _label) in self.phase_w.items():
            tip(_pled.master, {"baseline": _("Measure: factory speed, power and a self-check of every test."),
                               "undervolt": _("Voltage: lowest voltage without a single wrong result, tested hot."),
                               "vram": _("Memory: highest error-free VRAM clock that still adds bandwidth."),
                               "power": _("Power: power limit × max clock chosen by your goal."),
                               "ai_hardening": _("Safety test: everything again with reserve – hot, cold, game-like and AI loads."),
                               "completed": _("Done: values applied (and at every Windows start if switched on).")}[_key])

        self.write_log("Built for AMD Radeon RX 7000")
        self.select_goal(self.goal)
        self.select_preset(self.preset)
        self.select_power(self.power_mode)
        self.set_phase(None)
        self.set_headline(_("Ready"), _("Choose 1 and 2 on the left (the recommended choices are already set), then press Start."))

    # ------------------------------------------------------------------ AI test (v3.5.15): one compact row + its own popup
    def build_ai_card(self, parent):
        """Main window: one line ("AI test · status · button"). Everything else (explanation, download, test, remove)
        lives in a small popup – owner: "less technical blah, simple"."""
        c = self.card(parent, fill="x", pady=(8, 0))
        row = tk.Frame(c, bg=SURFACE)
        row.pack(fill="x", padx=16, pady=10)
        self.ai_led = Led(row, bg=SURFACE, size=14)
        self.ai_led.pack(side="left", padx=(0, 6))
        tk.Label(row, text=_("AI test"), font=F_BODY_B, fg=TEXT, bg=SURFACE).pack(side="left")
        self.ai_btn = RoundButton(row, text=_("Set up …"), command=self.open_ai_popup, font=F_SMALL, fg=ACCENT_INK, bg=ACCENT_SOFT,
                                  activebackground=ACCENT_SOFT_HI, activeforeground=ACCENT_INK, border=LINE_STRONG, radius=8, pady=4, padx=12)
        self.ai_btn.pack(side="right")
        self.ai_text = tk.Label(row, text="", font=F_SMALL, fg=MUTED, bg=SURFACE, anchor="w")
        self.ai_text.pack(side="left", padx=(8, 6), fill="x", expand=True)
        tip(row, TIPS["ai_status"])
        self.ai_busy, self.ai_win = False, None
        self.ai_state = "unknown"
        self.root.after(300, self.refresh_ai_status)

    def _torch_python(self):
        """A ROCm PyTorch found by an earlier run (cache written by ai_python_finder) – checked without searching."""
        try:
            p = open(os.path.join(WORK_DIR, "ai_python.txt"), encoding="utf-8").read().strip()
            return p if p and os.path.exists(p) else None
        except Exception:
            return None

    def _gpu_id(self):
        return self.selected_gpu.get("unique_id") if isinstance(self.selected_gpu, dict) else None

    def _pci_bus(self):
        b = self.selected_gpu.get("pci_bus") if isinstance(self.selected_gpu, dict) else None
        return int(b) if b is not None and int(b) >= 0 else None

    def _gpu_name(self):
        if isinstance(self.selected_gpu, dict) and self.selected_gpu.get("name"):
            return self.selected_gpu["name"]
        return detect_radeon_gpu_name(self._gpu_id())

    def _gpu_display_name(self, g=None):
        g = g or self.selected_gpu
        if not isinstance(g, dict):
            return self._gpu_name()
        name = g.get("name") or "AMD Radeon GPU"
        disc = [x for x in self.gpus if x.get("type") == "discrete"]
        same_name = sum(1 for x in disc if x.get("name") == name) > 1
        if same_name and g.get("pci_bus") is not None:
            return f"{name} (Bus {g['pci_bus']})"
        return name

    def _update_gpu_controls(self):
        disc = [g for g in self.gpus if g.get("type") == "discrete"]
        igpus = [g for g in self.gpus if g.get("type") == "integrated"]
        if hasattr(self, "gpu_btn"):
            if len(disc) >= 2:
                self.gpu_btn.pack(side="left", padx=(8, 0))
            else:
                self.gpu_btn.pack_forget()
        if hasattr(self, "opt_gpu_frame"):
            if len(self.gpus) >= 2:
                self.opt_gpu_frame.pack(fill="x")
                if len(disc) >= 2:
                    self.opt_gpu_lbl.config(text=_("Choose which AMD graphics card to tune, check or reset."))
                    self.opt_gpu_btn.pack(fill="x", padx=16, pady=(2, 2))
                else:
                    self.opt_gpu_lbl.config(text=_("Detected: {name} (integrated GPU ignored automatically)").format(name=self._gpu_display_name()))
                    self.opt_gpu_btn.pack_forget()
            else:
                self.opt_gpu_frame.pack_forget()
        if igpus and disc and not self._igpu_logged:
            self._igpu_logged = True
            names = ", ".join(g.get("name") or "iGPU" for g in igpus)
            self.write_log(f"[i] Integrated GPU ignored automatically ({names}) – using discrete GPU: {self._gpu_display_name()}.")

    def open_gpu_popup(self):
        if self.is_running:
            return
        disc = [g for g in self.gpus if g.get("type") == "discrete"]
        choices = disc if disc else list(self.gpus)
        if not choices:
            return
        w = tk.Toplevel(self.root)
        w.title(_("Graphics card"))
        w.configure(bg=SURFACE)
        w.transient(self.root)
        w.resizable(False, False)
        tk.Label(w, text=_("Graphics card"), font=F_HEAD, fg=TEXT, bg=SURFACE, anchor="w").pack(fill="x", padx=18, pady=(14, 2))
        tk.Label(w, text=_("Choose which AMD graphics card to tune, check or reset."), font=F_SMALL, fg=MUTED, bg=SURFACE,
                 anchor="w", justify="left", wraplength=360).pack(fill="x", padx=18, pady=(0, 8))
        cur_uid = self._gpu_id()
        cur_bus = self._pci_bus()
        for g in choices:
            on = (cur_uid is not None and g.get("unique_id") == cur_uid) or (cur_uid is None and cur_bus is not None and g.get("pci_bus") == cur_bus) or (g is self.selected_gpu)
            vram_gb = f" · {g['vram_mb'] / 1024:.0f} GB" if g.get("vram_mb") else ""
            bus_s = f" · Bus {g['pci_bus']}" if g.get("pci_bus") is not None else ""
            label = f"{g.get('name', 'AMD Radeon GPU')}{vram_gb}{bus_s}"
            b = RoundButton(w, text=label, command=lambda x=g: self.select_gpu(x, w), font=F_BODY_B if on else F_BODY,
                            fg=ACCENT_INK if on else TEXT, bg=ACCENT_SOFT if on else SUNKEN,
                            activebackground=ACCENT_SOFT_HI if on else LINE_STRONG, activeforeground=ACCENT_INK if on else TEXT,
                            border=ACCENT if on else LINE, radius=9, pady=8, padx=14)
            b.pack(fill="x", padx=16, pady=3)
        igpus = [g for g in self.gpus if g.get("type") == "integrated"]
        if igpus and disc:
            names = ", ".join(g.get("name") or "iGPU" for g in igpus)
            tk.Label(w, text=_("Ignored integrated GPU: {names}").format(names=names), font=F_SMALL, fg=FAINT, bg=SURFACE,
                     anchor="w", justify="left", wraplength=360).pack(fill="x", padx=18, pady=(6, 12))
        else:
            tk.Frame(w, bg=SURFACE, height=10).pack(fill="x")
        w.update_idletasks()
        x = self.root.winfo_rootx() + max(0, (self.root.winfo_width() - w.winfo_reqwidth()) // 2)
        y = self.root.winfo_rooty() + 60
        w.geometry(f"+{x}+{y}")
        apply_titlebar_theme(w)
        w.focus_set()

    def select_gpu(self, gpu_entry, win=None):
        if win is not None:
            try:
                win.destroy()
            except Exception:
                pass
        if not isinstance(gpu_entry, dict):
            return
        self.selected_gpu = dict(gpu_entry)
        self._pl_range = None              # the next power-limit step asks this card's driver range
        i18n.save_gpu(self.selected_gpu.get("unique_id"))
        disp = self._gpu_display_name()
        self.write_log(f"[i] Selected GPU: {disp}" + (f" (PCI bus {self._pci_bus()})" if self._pci_bus() is not None else ""))
        self._apply_status(self._build_status_for_gpu(disp))
        self._update_gpu_controls()
        self.refresh_ai_status()

    def refresh_ai_status(self):
        gpu_hint = self.selected_gpu.get("name") if isinstance(self.selected_gpu, dict) else None
        gid = self._gpu_id()
        def work():
            gpu = gpu_hint or detect_radeon_gpu_name(gid)
            st = ai_pack.status(WORK_DIR)
            self.root.after(0, lambda: self._apply_ai_status(gpu, st))
        threading.Thread(target=work, daemon=True).start()

    def _apply_ai_status(self, gpu, st):
        self._ai_gpu, self._ai_st = gpu, st
        arch = ai_pack.arch_for_gpu(gpu)
        if st["installed"] and st["probe"] and (arch is None or arch == st["arch"]):
            self.ai_state = "ready"
            self.ai_led.set(LED_OK)
            self.ai_text.config(text=_("Ready"), fg=TEXT)
            self.ai_btn.config(text=_("Options …"))
        elif self._torch_python():
            self.ai_state = "torch"
            self.ai_led.set(LED_OK)
            self.ai_text.config(text=_("Ready (your PyTorch)"), fg=TEXT)
            self.ai_btn.config(text=_("Options …"))
        elif not arch:
            self.ai_state = "unsupported"
            self.ai_led.set(LED_OFF)
            self.ai_text.config(text=_("Not available for this card"), fg=FAINT)
            self.ai_btn.config(text=_("Info …"))
        else:
            self.ai_state = "missing"
            self.ai_led.set(LED_WARN)
            self.ai_text.config(text=_("Recommended for AI apps"), fg=MUTED)
            self.ai_btn.config(text=_("Set up …"))
        if self.ai_win is not None:
            self._fill_ai_popup()

    def open_ai_popup(self):
        if self.is_running:
            return
        if self.ai_win is not None:
            self.ai_win.lift()
            return
        self.ai_win = w = tk.Toplevel(self.root)
        w.title(_("AI test"))
        w.configure(bg=SURFACE)
        w.transient(self.root)
        w.resizable(False, False)
        w.protocol("WM_DELETE_WINDOW", self._close_ai_popup)
        self.ai_body = tk.Frame(w, bg=SURFACE, width=420)
        self.ai_body.pack(fill="both", expand=True, padx=20, pady=16)
        self._fill_ai_popup()
        w.update_idletasks()
        x = self.root.winfo_rootx() + max(0, (self.root.winfo_width() - w.winfo_reqwidth()) // 2)
        y = self.root.winfo_rooty() + max(0, (self.root.winfo_height() - w.winfo_reqheight()) // 3)
        w.geometry(f"+{x}+{y}")
        apply_titlebar_theme(w)
        w.focus_set()

    def _close_ai_popup(self):
        if self.ai_busy:
            return
        if self.ai_win is not None:
            self.ai_win.destroy()
        self.ai_win = None

    def _fill_ai_popup(self, msg=None, msg_color=None):
        b = self.ai_body
        for c in b.winfo_children():
            c.destroy()
        tk.Label(b, text=_("AI test"), font=F_HEAD, fg=TEXT, bg=SURFACE, anchor="w").pack(fill="x")
        texts = {
            "missing": _("Checks that your settings are also safe for AI apps like ComfyUI and Stable Diffusion – games alone "
                       "don't show these errors. It does not add extra FPS or power savings; it specifically protects AI/ML stability.\n\n"
                       "Needs a one-time download of AMD's AI library (90 MB) into the tuner folder. Nothing is installed in Windows."),
            "ready": _("Ready. Every tuning run and stability check also tests the AI math."),
            "torch": _("Your ROCm PyTorch is used for the AI test. If you also set up the built-in AI test (90 MB), every run "
                     "additionally checks FP8 and INT8."),
            "unsupported": _("The AI test is available for RX 7000 cards. Your card is tested with the built-in "
                           "tests plus a safety margin."),
        }
        tk.Label(b, text=texts.get(self.ai_state, ""), font=F_BODY, fg=MUTED, bg=SURFACE, anchor="w", justify="left",
                 wraplength=400).pack(fill="x", pady=(4, 10))
        self.ai_msg = tk.Label(b, text=msg or "", font=F_SMALL, fg=msg_color or MUTED, bg=SURFACE, anchor="w", justify="left",
                               wraplength=400)
        if msg:
            self.ai_msg.pack(fill="x", pady=(0, 8))
        self.ai_bar = AppleProgressBar(b, height=8, bg=SURFACE)
        row = tk.Frame(b, bg=SURFACE)
        row.pack(fill="x", pady=(4, 0))
        self.ai_pop_btns = []
        if self.ai_state in ("missing", "torch"):
            btn = tip(self.button(row, _("Download & set up") if self.ai_state == "missing" else _("Set up built-in test"),
                                  self.ai_setup, primary=self.ai_state == "missing"), TIPS["ai_setup"])
            btn.pack(side="left", fill="x", expand=True, padx=(0, 4))
            self.ai_pop_btns.append(btn)
        if self.ai_state == "ready":
            for text, cmd, key in ((_("Test now (10 s)"), self.ai_selftest, "ai_test"), (_("Remove"), self.ai_remove, "ai_remove")):
                btn = tip(self.button(row, text, cmd), TIPS[key])
                btn.pack(side="left", fill="x", expand=True, padx=(0, 4))
                self.ai_pop_btns.append(btn)
        close = self.button(row, _("Close") if self.ai_state != "missing" else _("Not now"), self._close_ai_popup)
        close.pack(side="left", fill="x", expand=True, padx=(4, 0))
        self.ai_pop_btns.append(close)

    def _ai_progress(self, frac, text):
        if self.ai_win is None:
            return
        self.ai_bar.set(frac)
        self.ai_msg.config(text=text, fg=MUTED)

    def ai_setup(self):
        if self.is_running or self.ai_busy:
            return
        gpu = self._gpu_name() or getattr(self, "_ai_gpu", "")
        self.ai_busy = True
        for btn in self.ai_pop_btns:
            btn.config(state="disabled")
        self.ai_msg.config(text=_("Downloading from AMD …"), fg=MUTED)
        self.ai_msg.pack(fill="x", pady=(0, 6), before=self.ai_pop_btns[0].master)
        self.ai_bar.pack(fill="x", pady=(0, 10), before=self.ai_pop_btns[0].master)
        self.ai_bar.set(0.02)
        self.ai_btn.config(text=_("Setting up …"), state="disabled")

        def prog(frac, text):
            self.root.after(0, lambda: self._ai_progress(frac, _("Downloading from AMD …") if frac < 0.99 else text))

        def work():
            ok, msg = ai_pack.install(WORK_DIR, gpu, progress=prog, log=lambda m: self.root.after(0, lambda: self.write_log(m)))
            test = self._run_probe(["--info"], 90) if ok else None
            self.root.after(0, lambda: self._ai_setup_done(ok, msg, test))
        threading.Thread(target=work, daemon=True).start()

    def _run_probe(self, extra, timeout):
        exe = ai_pack.probe_exe(WORK_DIR)
        if not os.path.exists(exe):
            return {"ok": False, "reason": _("rdna3_aiprobe.exe is missing next to the program – please download the tuner again")}
        try:
            gpu_args = []
            bus = self._pci_bus()
            if bus is not None:
                gpu_args += ["--pci-bus", str(bus)]
            gname = self._gpu_name()
            if gname and gname != PLACEHOLDER_GPU:
                gpu_args += ["--gpu", gname]
            r = subprocess.run([exe, "--pack", ai_pack.pack_dir(WORK_DIR)] + list(extra) + gpu_args, capture_output=True, text=True,
                               timeout=timeout, creationflags=CREATE_NO_WINDOW)
            line = [l for l in (r.stdout or "").splitlines() if l.startswith("{")]
            return json.loads(line[-1]) if line else {"ok": False, "reason": f"no answer (exit {r.returncode})"}
        except Exception as e:
            return {"ok": False, "reason": str(e)}

    def _ai_setup_done(self, ok, msg, test):
        self.ai_busy = False
        self.ai_btn.config(state="normal")
        self.write_log(("AI test pack: " + msg) if ok else ("[!] AI test pack: " + msg))
        if ok and test and test.get("ok"):
            self.write_log(f"[OK] AI test works on this PC ({test.get('device', '')}).")
            note, color = _("Done – the AI test is ready."), LED_OK
        elif ok:
            why = (test or {}).get("reason", "unknown")
            self.write_log(f"[!] AI test pack downloaded, but the test does not run on this PC: {why}")
            ai_pack.remove(WORK_DIR)
            note, color = _("The AI test does not run on this PC: {why}").format(why=why), LED_BAD
        else:
            note, color = _("That did not work: {msg}. Check the internet connection and try again.").format(msg=msg), LED_BAD
        self.refresh_ai_status()
        self.root.after(400, lambda: self._fill_ai_popup(note, TAG_OK if color == LED_OK else TAG_ERR) if self.ai_win else None)

    def ai_selftest(self):
        if self.is_running or self.ai_busy:
            return
        self.ai_busy = True
        for btn in self.ai_pop_btns:
            btn.config(state="disabled")
        self.ai_msg.config(text=_("Testing for 10 seconds …"), fg=MUTED)
        self.ai_msg.pack(fill="x", pady=(0, 8), before=self.ai_pop_btns[0].master)

        def work():
            r = self._run_probe(["--seconds", "10"], 120)
            self.root.after(0, lambda: self._ai_selftest_done(r))
        threading.Thread(target=work, daemon=True).start()

    def _ai_selftest_done(self, r):
        self.ai_busy = False
        if r.get("ok"):
            self.write_log(f"[OK] AI test: {r.get('cycles', 0)} runs, every result identical ({r.get('device', '')}).")
            note, color = _("OK – {n} runs, every result correct.").format(n=r.get('cycles', 0)), TAG_OK
        else:
            self.write_log(f"[!] AI test: {r.get('reason', '')}")
            note, color = _("Problem at the current settings: {why}").format(why=r.get('reason', '')), TAG_ERR
        if self.ai_win is not None:
            self._fill_ai_popup(note, color)

    def ai_remove(self):
        if self.is_running or self.ai_busy:
            return
        ai_pack.remove(WORK_DIR)
        self.write_log("AI test pack removed.")
        self.refresh_ai_status()
        if self.ai_win is not None:
            self.root.after(300, lambda: self._fill_ai_popup(_("Removed.")) if self.ai_win else None)

    # ------------------------------------------------------------------ small building blocks of the new layout
    def _segment_card(self, parent, title, items, on_select, attr, pady=0):
        c = self.card(parent, title, fill="x", pady=pady)
        seg = tk.Frame(c, bg=SURFACE)
        seg.pack(fill="x", padx=16, pady=(10, 4))
        btns = {}
        for key, name, _hint in items:
            b = RoundButton(seg, text=name, font=F_BODY, fg=MUTED, bg=SUNKEN, activebackground=LINE, radius=9, pady=8, padx=8)
            b.pack(side="left", fill="x", expand=True, padx=2, pady=2)
            b.bind("<Button-1>", lambda _e, k=key: on_select(k))
            tip(b, TIPS.get(("goal_" if attr == "goal_btns" else "preset_") + key) or _hint)
            btns[key] = b
        setattr(self, attr, btns)
        hint = tk.Label(c, font=F_SMALL, fg=MUTED, bg=SURFACE, anchor="w", justify="left", wraplength=360)
        hint.pack(fill="x", padx=16, pady=(0, 12))
        return hint

    def _group(self, parent, title):
        tk.Label(parent, text=title, font=("Segoe UI Semibold", 9), fg=ACCENT_INK, bg=SURFACE, anchor="w").pack(fill="x", padx=16, pady=(10, 2))

    def link(self, parent, text, cmd):
        l = tk.Label(parent, text=text, font=F_SMALL, fg=ACCENT_INK, bg=parent["bg"], cursor="hand2")
        l.bind("<Button-1>", lambda _e: cmd())
        return l

    def set_headline(self, title, sub=""):
        self.headline.config(text=title)
        self.subline.config(text=sub)

    # ------------------------------------------------------------------ stability check (stock / tuned / own values)
    def select_check(self, key):
        if self.is_running:
            return
        self.check_mode = key
        for k, b in self.chk_btns.items():
            on = k == key
            b._border = ACCENT if on else LINE
            b.config(bg=ACCENT_SOFT if on else SUNKEN, activebackground=ACCENT_SOFT_HI if on else LINE_STRONG,
                     fg=ACCENT_INK if on else MUTED, activeforeground=ACCENT_INK if on else TEXT,
                     font=("Segoe UI Semibold", 9) if on else F_SMALL)
        if key == "custom":
            self.own_row.pack(fill="x", padx=16, pady=(6, 0), before=self.check_anchor)
            self.own_hint.pack(fill="x", padx=16, before=self.check_anchor)
        else:
            self.own_row.pack_forget()
            self.own_hint.pack_forget()

    def start_check(self):
        if self.is_running:
            return
        mode = self.check_mode
        try:
            minutes = max(2, min(240, int(self.check_min.get())))
            uv = int(self.own_uv.get() or 0) if mode == "custom" else 0
            vram = int(self.own_vram.get()) if (mode == "custom" and self.own_vram.get().strip()) else None
            pl = int(self.own_pl.get() or 0) if mode == "custom" else 0
        except ValueError:
            messagebox.showwarning(_("Stability check"), _("Please enter whole numbers (e.g. -60, 2700, 0)."))
            return
        if not self.preflight_dialog():
            return
        label = {"stock": _("factory settings"), "tuned": _("your tuned values"), "custom": _("your own values")}[mode]
        if self.adv_open:
            self.toggle_advanced()                      # back to the main window: progress and result are shown there
        if self.chk_open:
            self.toggle_check()
        self.lock(True)
        self.skipped = set()
        self.set_phase("baseline")
        self.set_headline(_("Checking {what}").format(what=label),
                          _("About {n} minutes. Every load pattern runs hot; nothing is tuned. Afterwards everything is as before.").format(n=minutes + 2))
        self.share_row.pack_forget()
        self.info_card.pack_forget()
        self.start_btn.config(state="normal", text=_("Stop"), command=self.stop_tuning, bg=LED_BAD, activebackground="#C22B30", fg="#FFFFFF")
        self.log_text.config(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.config(state="disabled")

        def worker():
            try:     # v3.5.19: an exception in the check must never leave the UI locked with a "Stop" button
                self.tuner = RDNA3AutoTuner(log_callback=self.append_log, telemetry_callback=self.on_telemetry,
                                            safety_mode=self.preset,
                                            fast_timing=self.t_fast.get(), keep_fan=self.t_keepfan.get(), autostart=self.t_auto.get(),
                                            gpu_id=self._gpu_id(), pci_bus=self._pci_bus())
                self.tuner.run_check(mode, uv, vram, pl, minutes)
            except Exception as e:
                self.append_log(f"[ERROR] Stability check aborted: {e}")

            def finish():
                if self._prog_timer_id is not None:
                    try:
                        self.root.after_cancel(self._prog_timer_id)
                    except Exception:
                        pass
                    self._prog_timer_id = None
                self.lock(False)
                self.start_btn.config(state="normal", text=_("Start"), command=self.start_tuning, bg=ACCENT, activebackground=ACCENT_HI, fg=PRIMARY_FG, activeforeground=PRIMARY_FG)
                self.show_check_result()
            self.root.after(0, finish)

        self._disp_prog = 0.0
        self._target_prog = 0.0
        self._eta_sec = None
        self._eta_t = None
        self._start_progress_ticker()
        threading.Thread(target=worker, daemon=True).start()

    def show_check_result(self):
        r = getattr(self.tuner, "result_plain", None) or {}
        self._info_tip = ""
        label = {"stock": _("Factory settings"), "tuned": _("Your tuned values"), "custom": _("Your own values")}.get(r.get("mode"), _("Check"))
        if r.get("ok"):
            self.set_phase("completed")
            self.set_headline(_("{what}: stable").format(what=label), _("No wrong result in {n} minutes under every load pattern").format(n=r.get('minutes'))
                              + (_(", hotspot up to {t} °C.").format(t=r['hot_max']) if r.get("hot_max") else "."))
        elif r.get("ok") is False:
            self.set_phase(None)
            self.set_headline(_("{what}: NOT stable").format(what=label), r.get("why", ""))
        else:
            self.set_phase(None)
            self.set_headline(_("Check not finished"), r.get("why", "") or _("Open \"Show technical details\" to see why."))
        tips = {"stock": _("Your card makes errors even at factory settings. That is not caused by tuning: close other tuning "
                         "tools, reset Adrenalin to default and check the driver. If it stays, it is a case for warranty."),
                "tuned": _("Your tuned values are no longer stable (driver update, warmer room?). Run the tuner again – "
                         "\"Safest\" gives the biggest safety margin."),
                "custom": _("Try less undervolt (10–20 mV closer to 0) or a lower memory clock and check again.")}
        self.info_title.config(text=_("Stability check"))
        if r.get("ok") is False:
            self.info_text.config(text=tips.get(r.get("mode"), ""))
        elif r.get("ok"):
            self.info_text.config(text=_("Afterwards the previous state is active again (your tuned values if they are applied at "
                                       "Windows start, otherwise factory)."))
        else:
            self.info_text.config(text=_("Nothing was changed."))
        self.info_fan_link.pack_forget()
        self.info_card.pack(fill="x", pady=(10, 0), after=self.metric_grid)
        self.lastline.config(text="")
        if r.get("ok") and r.get("mode") == "custom" and messagebox.askyesno(
                _("Keep these values?"), _("{uv} mV | memory {vram} | power limit {pl} % were stable.\n\nApply them now and at every Windows start?").format(
                    uv=r.get('uv'), vram=r.get('vram') or _("factory"), pl=f"{r.get('power', 0):+d}")):
            threading.Thread(target=lambda: self.tuner.keep_checked_values(), daemon=True).start()
            self.set_headline(_("Own values applied"), _("They are active now and come back at every Windows start."))

    # ------------------------------------------------------------------ fan curve editor
    FAN_PRESETS = {"Quiet": [(40, 20), (55, 30), (68, 45), (80, 65), (90, 100)],
                   "Balanced": [(35, 20), (50, 32), (63, 49), (76, 66), (85, 100)],
                   "Cool": [(30, 25), (45, 40), (55, 55), (65, 75), (75, 100)]}

    def _bridge(self, args, timeout=10):
        try:
            cmd = [BRIDGE_EXE]
            uid = self._gpu_id()
            args_s = [str(a) for a in args]
            if uid is not None and args_s and args_s[0] not in ("--gpu", "--list-gpus"):
                cmd += ["--gpu", str(uid)]
            p = subprocess.run(cmd + args_s, capture_output=True, text=True, timeout=timeout,
                               creationflags=CREATE_NO_WINDOW)
            out = (p.stdout or "").strip().splitlines()
            return json.loads(out[-1]) if out else {"error": (p.stderr or _("no answer")).strip()[:200]}
        except Exception as e:
            return {"error": str(e)}

    def open_fan_editor(self):
        if self.is_running:
            return
        cur = self._bridge(["--get-fan"])
        if "error" in cur or not cur.get("curve"):
            messagebox.showwarning(_("Fan curve"), _("The fan curve could not be read from the driver.\n\n")
                                   + str(cur.get("error", ""))[:200])
            return
        pts = [list(map(int, p)) for p in cur["curve"]]
        win = tk.Toplevel(self.root)
        win.title(_("Fan curve"))
        win.configure(bg=SURFACE)
        win.transient(self.root)
        win.grab_set()
        apply_titlebar_theme(win)
        tk.Label(win, text=_("Fan curve"), font=F_HEAD, fg=TEXT, bg=SURFACE, anchor="w").pack(fill="x", padx=18, pady=(14, 0))
        tk.Label(win, text=_("Temperature → fan speed. Cooler cards stay stable with more undervolt and run longer clean."),
                 font=F_SMALL, fg=MUTED, bg=SURFACE, anchor="w").pack(fill="x", padx=18, pady=(0, 8))
        cv = tk.Canvas(win, width=440, height=200, bg=SUNKEN, highlightthickness=0)
        cv.pack(padx=18)
        grid = tk.Frame(win, bg=SURFACE)
        grid.pack(fill="x", padx=18, pady=(8, 0))
        tvars, svars = [], []
        tk.Label(grid, text="°C", font=F_SMALL, fg=MUTED, bg=SURFACE).grid(row=0, column=0, sticky="w")
        tk.Label(grid, text="%", font=F_SMALL, fg=MUTED, bg=SURFACE).grid(row=1, column=0, sticky="w")

        def draw(*_a):
            cv.delete("all")
            for t in range(20, 101, 20):
                x = 30 + (t - 20) * 400 / 80
                cv.create_line(x, 10, x, 180, fill=LINE)
                cv.create_text(x, 192, text=f"{t}°", fill=FAINT, font=("Segoe UI", 7))
            for sp in (0, 50, 100):
                y = 180 - sp * 1.7
                cv.create_line(30, y, 430, y, fill=LINE)
                cv.create_text(16, y, text=f"{sp}%", fill=FAINT, font=("Segoe UI", 7))
            xy = []
            for tv, sv in zip(tvars, svars):
                try:
                    t, sp = int(tv.get()), int(sv.get())
                except ValueError:
                    continue
                xy.append((30 + (max(20, min(100, t)) - 20) * 400 / 80, 180 - max(0, min(100, sp)) * 1.7))
            if len(xy) > 1:
                cv.create_line(*[c for p in xy for c in p], fill=ACCENT, width=2)
            for x, y in xy:
                cv.create_oval(x - 4, y - 4, x + 4, y + 4, fill=ACCENT, outline="")

        for i, (t, sp) in enumerate(pts):
            tv, sv = tk.StringVar(value=str(t)), tk.StringVar(value=str(sp))
            tv.trace_add("write", draw)
            sv.trace_add("write", draw)
            tvars.append(tv)
            svars.append(sv)
            tk.Spinbox(grid, from_=20, to=100, textvariable=tv, width=5, justify="center", relief="flat",
                       bg=SUNKEN, fg=TEXT, insertbackground=TEXT, buttonbackground=RAISED,
                       selectbackground=ACCENT_SOFT, selectforeground=TEXT, highlightbackground=LINE_STRONG, highlightthickness=1).grid(row=0, column=i + 1, padx=4)
            tk.Spinbox(grid, from_=0, to=100, textvariable=sv, width=5, justify="center", relief="flat",
                       bg=SUNKEN, fg=TEXT, insertbackground=TEXT, buttonbackground=RAISED,
                       selectbackground=ACCENT_SOFT, selectforeground=TEXT, highlightbackground=LINE_STRONG, highlightthickness=1).grid(row=1, column=i + 1, padx=4)
        zero = tk.BooleanVar(value=bool(cur.get("zero_rpm")))
        tk.Checkbutton(win, text=_("Zero RPM (fans stop when the card is idle and cool)"), variable=zero, font=F_SMALL, fg=TEXT,
                       bg=SURFACE, activebackground=SURFACE, activeforeground=TEXT, selectcolor=SUNKEN, anchor="w").pack(fill="x", padx=14, pady=(8, 0))
        pr = tk.Frame(win, bg=SURFACE)
        pr.pack(fill="x", padx=18, pady=(6, 0))
        tk.Label(pr, text=_("Presets:"), font=F_SMALL, fg=MUTED, bg=SURFACE).pack(side="left")

        def preset(name):
            vals = self.FAN_PRESETS[name]
            if len(vals) != len(tvars):
                return
            for (t, sp), tv, sv in zip(vals, tvars, svars):
                tv.set(str(t))
                sv.set(str(sp))
        if len(pts) == 5:
            for name in self.FAN_PRESETS:
                self.link(pr, _(name), lambda n=name: preset(n)).pack(side="left", padx=6)
        draw()

        def apply():
            try:
                new = [(int(tv.get()), int(sv.get())) for tv, sv in zip(tvars, svars)]
            except ValueError:
                messagebox.showwarning(_("Fan curve"), _("Please enter whole numbers."), parent=win)
                return
            bad = ""
            if any(not (20 <= t <= 100) or not (0 <= sp <= 100) for t, sp in new):
                bad = _("Temperatures 20–100 °C, speeds 0–100 %.")
            elif any(new[i][0] >= new[i + 1][0] for i in range(len(new) - 1)):
                bad = _("Each temperature must be higher than the one before.")
            elif any(new[i][1] > new[i + 1][1] for i in range(len(new) - 1)):
                bad = _("The fan speed must not drop when it gets hotter.")
            if bad:
                messagebox.showwarning(_("Fan curve"), bad, parent=win)
                return
            spec = ",".join(f"{t}:{sp}" for t, sp in new)
            r = self._bridge(["--set-fan", 1 if zero.get() else 0, spec])
            if "error" in r:
                messagebox.showerror(_("Fan curve"), _("The driver did not accept the curve:\n") + str(r["error"])[:200], parent=win)
                return
            vp = os.path.join(WORK_DIR, "sweetspot_values.json")       # keep the logon task in sync
            try:
                if os.path.isfile(vp):
                    with open(vp, "r", encoding="utf-8-sig") as f:
                        v = json.load(f)
                    v["fan"] = [1 if zero.get() else 0, spec]
                    with open(vp, "w", encoding="utf-8") as f:
                        json.dump(v, f, indent=2)
            except Exception:
                pass
            self.write_log(f"[OK] Fan curve applied: {' | '.join(f'{t}°C:{sp}%' for t, sp in new)} | Zero RPM {'on' if zero.get() else 'off'}.")
            self.set_headline(_("Fan curve applied"), _("Active now; with \"Keep my fan curve\" it is also used during tuning and at Windows start."))
            win.destroy()

        row = tk.Frame(win, bg=SURFACE)
        row.pack(fill="x", padx=18, pady=14)
        self.button(row, _("Apply"), apply, primary=True).pack(side="left", fill="x", expand=True, padx=(0, 4))
        self.button(row, _("Cancel"), win.destroy).pack(side="left", fill="x", expand=True, padx=(4, 0))

    def toggle_details(self):
        self.details_open = not self.details_open
        if self.details_open:
            self.details_lbl.config(text=_("▾  Hide technical details"))
            self.log_frame.pack(fill="both", expand=True)
            self.log_text.see("end")
        else:
            self.details_lbl.config(text=_("▸  Show technical details"))
            self.log_frame.pack_forget()

    def on_vramonly_toggle(self, on):
        if on:
            self.vr_row.pack(fill="x", padx=30, pady=(0, 6), after=self.t_vramonly.master)
        else:
            self.vr_row.pack_forget()
        self.update_start_hint()

    def update_start_hint(self):
        try:
            vo = self._vram_only_minutes()
            sec = (vo * 62 + 240) if vo else smart_engine.estimate_seconds(self.preset, self.t_vram.get(), self.power_mode)
            mins = max(5, int(round(sec / 60.0 / 5.0)) * 5)
        except Exception:
            mins = 20
        self.start_hint.config(text=_("About {n} minutes – please don't use the PC meanwhile.").format(n=mins) + "\n" +
                               _("Tuned values run outside AMD's factory settings – AMD's warranty does not cover damage caused by that."))

    # ------------------------------------------------------------------ status (one plain line)
    def _build_status_for_gpu(self, gpu_label):
        if "Radeon" not in (gpu_label or ""):
            return (LED_BAD, _("No AMD Radeon graphics card found"))
        if not is_admin():
            return (LED_BAD, _("Please start the tuner as administrator (right-click → Run as administrator)"))
        if not os.path.exists(BRIDGE_EXE):
            return (LED_BAD, _("Files are missing – please download the tuner again"))
        if not smart_engine.tool_path(WORK_DIR):
            return (LED_WARN, _("Test engine missing – run Build_Windows.bat"))
        return (LED_OK, _("Ready · {gpu}").format(gpu=gpu_label))

    def refresh_status(self):
        def check():
            gpus = list_radeon_gpus()
            sel = pick_default_gpu(gpus, preferred_uid=i18n.saved_gpu())
            def done():
                self.gpus = gpus
                self.selected_gpu = dict(sel) if isinstance(sel, dict) else None
                disp = self._gpu_display_name() if self.selected_gpu else ""
                self._apply_status(self._build_status_for_gpu(disp))
                self._update_gpu_controls()
                if self.selected_gpu:
                    self.refresh_ai_status()
            self.root.after(0, done)
        threading.Thread(target=check, daemon=True).start()

    def _apply_status(self, st):
        color, text = st
        kind = "ok" if color == LED_OK else ("warn" if color == LED_WARN else ("bad" if color == LED_BAD else "off"))
        self._last_status_kind, self._last_status_text = kind, text
        led, lbl = self.leds["gpu"]
        led.set(color)
        lbl.config(text=text, fg=TEXT if color == LED_BAD else MUTED)
        self.status_ok = color != LED_BAD
        if color == LED_BAD:
            self.set_headline(_("Can't start yet"), text)

    # ------------------------------------------------------------------ interaction
    def toggle_check(self):
        """Stability check window: open (centred over the main window) / close."""
        self.chk_open = not self.chk_open
        cw = self.chk_win
        if self.chk_open:
            if self.adv_open:
                self.toggle_advanced()
            cw.update_idletasks()
            x = self.root.winfo_rootx() + max(0, (self.root.winfo_width() - cw.winfo_reqwidth()) // 2)
            y = self.root.winfo_rooty() + max(0, (self.root.winfo_height() - cw.winfo_reqheight()) // 3)
            cw.geometry(f"+{x}+{y}")
            cw.deiconify()
            apply_titlebar_theme(cw)
            cw.lift()
            cw.focus_set()
        else:
            cw.withdraw()

    def toggle_advanced(self):
        """More options is its own window: open (centred over the main window) / close."""
        self.adv_open = not self.adv_open
        ow = self.opt_win
        if self.adv_open:
            ow.update_idletasks()
            x = self.root.winfo_rootx() + max(0, (self.root.winfo_width() - ow.winfo_reqwidth()) // 2)
            y = self.root.winfo_rooty() + max(0, (self.root.winfo_height() - ow.winfo_reqheight()) // 3)
            ow.geometry(f"+{x}+{y}")
            ow.deiconify()
            apply_titlebar_theme(ow)
            ow.lift()
            ow.focus_set()
        else:
            ow.withdraw()

    def select_goal(self, key):
        if self.is_running:
            return
        self.goal = key
        for k, b in self.goal_btns.items():
            on = k == key
            b._border = ACCENT if on else LINE
            b.config(bg=ACCENT_SOFT if on else SUNKEN, activebackground=ACCENT_SOFT_HI if on else LINE_STRONG,
                     fg=ACCENT_INK if on else MUTED, activeforeground=ACCENT_INK if on else TEXT,
                     font=F_BODY_B if on else F_BODY)
        self.goal_hint.config(text=next(h for k, _n, h in GOALS if k == key))
        if hasattr(self, "start_hint"):
            self.update_start_hint()

    def select_preset(self, key):
        if self.is_running:
            return
        self.preset = key
        for k, b in self.preset_btns.items():
            on = k == key
            b._border = ACCENT if on else LINE
            b.config(bg=ACCENT_SOFT if on else SUNKEN, activebackground=ACCENT_SOFT_HI if on else LINE_STRONG,
                     fg=ACCENT_INK if on else MUTED, activeforeground=ACCENT_INK if on else TEXT,
                     font=F_BODY_B if on else F_BODY)
        self.preset_hint.config(text=next(h for k, _n, h in PRESETS if k == key))
        if hasattr(self, "start_hint"):
            self.update_start_hint()

    def on_vram_toggle(self, on):
        self.t_fast.set_enabled(on)
        for w in self.t_fast.labels:
            w.config(fg=(TEXT if w is self.t_fast.labels[0] else MUTED) if on else FAINT)
        if hasattr(self, "start_hint"):
            self.update_start_hint()

    def select_power(self, mode):
        if self.is_running:
            return
        self.power_mode = mode
        for k, b in self.pl_btns.items():
            on = k == mode
            b._border = ACCENT if on else LINE
            b.config(bg=ACCENT_SOFT if on else SUNKEN, activebackground=ACCENT_SOFT_HI if on else LINE_STRONG,
                     fg=ACCENT_INK if on else MUTED, activeforeground=ACCENT_INK if on else TEXT,
                     font=("Segoe UI Semibold", 9) if on else F_SMALL)
        for w in self.pl_detail.winfo_children():
            w.destroy()
        if mode == "off":
            tk.Label(self.pl_detail, text=_("The power limit stays as it is."), font=F_SMALL, fg=MUTED, bg=SURFACE,
                     anchor="w").pack(fill="x")
        elif mode == "auto":
            tk.Label(self.pl_detail, text=_("Chosen automatically from your answer to question 1."),
                     font=F_SMALL, fg=MUTED, bg=SURFACE, anchor="w").pack(fill="x")
        else:
            row = tk.Frame(self.pl_detail, bg=SURFACE)
            row.pack(fill="x")
            for txt, step in (("–", -1), ("+", 1)):
                RoundButton(row, text=txt, font=("Segoe UI", 11, "bold"), fg=TEXT, bg=SUNKEN, activebackground=LINE,
                            radius=9, pady=3, padx=16, command=lambda s=step: self.bump_power(s)).pack(side="left" if step < 0 else "right")
                if step < 0:
                    self.pl_label = tk.Label(row, font=("Bahnschrift", 13, "bold"), fg=TEXT, bg=SURFACE)
                    self.pl_label.pack(side="left", expand=True)
            self.bump_power(0)

    def bump_power(self, step):
        if self.is_running:
            return
        if getattr(self, "_pl_range", None) is None:
            self._pl_range = power_limit_range(self._gpu_id())
        lo, hi = self._pl_range
        self.power_limit = max(lo, min(hi, self.power_limit + step))
        self.pl_label.config(text=f"{self.power_limit:+d} %" if self.power_limit else "0 %")

    def set_phase(self, active):
        keys = [k for k, _ in PHASES]
        if active == "vram_skipped":
            self.skipped.add("vram")
            active = "ai_hardening" if self.power_mode != "auto" else "power"
        idx = keys.index(active) if active in keys else -1
        if active in PHASE_TEXT and active != "completed" and self.is_running:
            self.set_headline(*PHASE_TEXT[active])
        for i, k in enumerate(keys):
            led, lbl, name = self.phase_w[k]
            if k in self.skipped:
                led.set(LED_OFF)
                lbl.config(text=name + _(" – skipped"), fg=FAINT, font=F_SMALL)
            elif active == "completed" or i < idx:
                led.set(LED_OK)
                lbl.config(text=name, fg=TEXT, font=F_SMALL)
            elif i == idx:
                led.set(LED_WARN)
                lbl.config(text=name, fg=ACCENT_INK, font=("Segoe UI Semibold", 9))
            else:
                led.set(LED_OFF)
                lbl.config(text=name, fg=FAINT, font=F_SMALL)
        if active == "completed":
            self._target_prog = 1.0
            self._eta_sec = 0
            if self._disp_prog < 0.999:
                self._finish_progress()
            else:   # v3.5.9: the 50 ms ticker caps the label at 99 % – a finished run showed "99 %" next to "Done"
                self.progress.set(1.0)
                self.progress_pct.config(text="100 %")
            if hasattr(self, "eta_lbl"):
                self.eta_lbl.config(text="")
        elif active is None:
            self._target_prog = 0.0
            self._disp_prog = 0.0
            self._eta_sec = None
            self.progress.set(0.0)
            self.progress_pct.config(text="0 %")
            if hasattr(self, "eta_lbl"):
                self.eta_lbl.config(text="")
        else:
            p_floor = PHASE_PROGRESS.get(active, 0.0)
            if p_floor > self._target_prog:
                self._target_prog = min(0.92, p_floor)

    def _fmt_eta(self, sec):
        if sec is None:
            return ""
        if sec <= 0:   # v3.5.9: was "wrapping up…" – misleading when retries take longer (Reddit: "stuck at 99 %")
            return _("still testing – extra checks take longer")
        mins, rem = divmod(int(sec), 60)
        return f"~{mins}m {rem:02d}s" if mins else f"~{rem}s"

    def _start_progress_ticker(self):
        """Smooth progress bar. The tuner sends the remaining time (eta_sec); the bar shows
        elapsed / (elapsed + remaining) and is interpolated every 50 ms, so it never jumps and never runs backwards.
        At the end it glides to 100 % instead of snapping."""
        if self._prog_timer_id is not None:
            return
        self._prog_run_start = time.time()
        self._eta_t = None

        def _tick():
            self._prog_timer_id = None
            if not self.is_running:
                return
            now = time.time()
            elapsed = max(0.0, now - (self._prog_run_start or now))
            if self._eta_sec is not None and self._eta_t is not None:
                left = max(0.0, self._eta_sec - (now - self._eta_t))
                model = elapsed / max(1.0, elapsed + left)
            else:
                model = self._target_prog
            desired = min(0.99, max(self._target_prog if self._eta_sec is None else 0.0, model))
            if desired > self._disp_prog:
                # glide: at most ~2.5 % per second, so a better estimate never looks like a jump
                self._disp_prog = min(desired, self._disp_prog + max(0.0004, (desired - self._disp_prog) * 0.06))
            self.progress.set(self._disp_prog)
            self.progress_pct.config(text=f"{min(99, int(self._disp_prog * 100))} %")
            if hasattr(self, "eta_lbl"):
                left = None if self._eta_sec is None or self._eta_t is None else max(0, int(self._eta_sec - (now - self._eta_t)))
                self.eta_lbl.config(text=self._fmt_eta(left))
            self._prog_timer_id = self.root.after(50, _tick)

        self._prog_timer_id = self.root.after(50, _tick)

    def _finish_progress(self):
        """Glide from the current value to 100 % in ~0.6 s."""
        steps = 12
        start = self._disp_prog

        def step(i=1):
            v = start + (1.0 - start) * (i / steps)
            self._disp_prog = v
            self.progress.set(v)
            self.progress_pct.config(text=f"{int(round(v * 100))} %")
            if i < steps:
                self.root.after(50, lambda: step(i + 1))
        step()

    def on_telemetry(self, data):
        def _update():
            m = self.metric
            if data.get("gpu_name") and self.status_ok:
                disp = self._gpu_display_name() if (isinstance(self.selected_gpu, dict) and self.selected_gpu.get("name") == data["gpu_name"]) else data["gpu_name"]
                self.leds["gpu"][1].config(text=disp)
            if "progress" in data and data["progress"] is not None:
                p_val = float(data["progress"])
                if p_val < 0.999:
                    p_val = min(0.94, p_val)
                self._target_prog = max(self._target_prog, p_val)
            if "eta_sec" in data and data["eta_sec"] is not None:
                self._eta_sec = int(data["eta_sec"])
                self._eta_t = time.time()
            if "phase" in data:
                self.set_phase(data["phase"])
            if data.get("uv_mv") is not None and "uv_mv" in data:
                m["uv_mv"].set(f"{int(data['uv_mv'])} mV")
            if data.get("gfx_mhz"):
                m["gfx_mhz"].set(f"{data['gfx_mhz']} MHz")
            if data.get("vram_mhz"):
                m["vram_mhz"].set(f"{data['vram_mhz']} MHz")
            if data.get("hotspot_c") is not None and "hotspot_c" in data:
                m["hotspot_c"].set(f"{int(data['hotspot_c'])} °C")
            if data.get("power_w") is not None and "power_w" in data:
                m["power_w"].set(f"{int(data['power_w'])} W")
            if data.get("gflops"):
                m["gflops"].set(f"{data['gflops']}")
            if data.get("eff"):
                m["eff"].set(f"{data['eff']} GF/W")
            fan = getattr(self.tuner, "last_fan", 0) if self.tuner else 0
            if fan:
                m["fan_rpm"].set(f"{fan} RPM")
        self.root.after(0, _update)

    def write_log(self, line):
        self.log_text.config(state="normal")
        tag = None
        if "[OK]" in line or "SUCCESS" in line:
            tag = "ok"
        elif "[ERROR]" in line or "[FATAL" in line or "FAILED" in line:
            tag = "err"
        elif "[!]" in line or "[ECC" in line:
            tag = "warn"
        elif "->" in line or "[OpenGL" in line:
            tag = "tele"
        elif "===" in line:
            tag = "hdr"
        self.log_text.insert("end", line + "\n", tag or ())
        if self.is_running and line.strip() and "===" not in line:
            txt = line.split("] ", 1)[-1].strip()
            self.lastline.config(text=(txt[:110] + "…") if len(txt) > 110 else txt)
        self.log_text.see("end")
        self.log_text.config(state="disabled")

    def append_log(self, line):
        self.root.after(0, lambda: self.write_log(line))

    def lock(self, running):
        self.is_running = running
        if hasattr(self, "check_btn"):
            self.check_btn.config(state="disabled" if running else "normal")
        if hasattr(self, "theme_btn"):
            self.theme_btn.config(state="disabled" if running else "normal")
        if hasattr(self, "lang_btn"):
            self.lang_btn.config(state="disabled" if running else "normal")
        if hasattr(self, "gpu_btn"):
            self.gpu_btn.config(state="disabled" if running else "normal")
        if hasattr(self, "opt_gpu_btn"):
            self.opt_gpu_btn.config(state="disabled" if running else "normal")
        if hasattr(self, "ai_btn"):
            self.ai_btn.config(state="disabled" if running else "normal")
            if running and getattr(self, "ai_win", None) is not None and not self.ai_busy:
                self._close_ai_popup()
        if running and getattr(self, "chk_open", False):
            self.toggle_check()
        for t in (self.t_vram, self.t_keepfan, self.t_auto, self.t_cap, self.t_nostock, self.t_vramonly):
            t.set_enabled(not running)
        self.t_fast.set_enabled(not running and self.t_vram.get())

    def start_tuning(self):
        if self.is_running:
            return
        if self.adv_open:
            self.toggle_advanced()
        if not self.preflight_dialog():
            return
        self.lock(True)
        self.skipped = set() if self.power_mode == "auto" else {"power"}
        self.set_phase("baseline")
        self.share_row.pack_forget()
        self.start_btn.config(state="normal", text=_("Stop"), command=self.stop_tuning, bg=LED_BAD, activebackground="#C22B30", fg="#FFFFFF")
        self.info_card.pack_forget()
        self.log_text.config(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.config(state="disabled")
        opts = dict(goal_mode=self.goal, safety_mode=self.preset, fast_timing=self.t_fast.get(),
                    vram_oc=self.t_vram.get(), power_mode=self.power_mode,
                    power_limit=self.power_limit if self.power_mode == "manual" else 0, autostart=self.t_auto.get(), keep_fan=self.t_keepfan.get(),
                    use_clock_cap=self.t_cap.get(), boost_limit_stock=self.t_nostock.get(), vram_only_min=self._vram_only_minutes())

        def worker():
            ok = False
            try:     # v3.5.19: an exception in the tuner must never leave the UI locked with a "Stop" button
                self.tuner = RDNA3AutoTuner(log_callback=self.append_log, telemetry_callback=self.on_telemetry,
                                            gpu_id=self._gpu_id(), pci_bus=self._pci_bus(), **opts)
                ok = self.tuner.run()
            except Exception as e:
                self.append_log(f"[ERROR] Tuning aborted: {e}")

            def finish():
                if self._prog_timer_id is not None:
                    try:
                        self.root.after_cancel(self._prog_timer_id)
                    except Exception:
                        pass
                    self._prog_timer_id = None
                self.lock(False)
                if ok:
                    self._target_prog = 1.0
                    self._eta_sec = 0
                    if hasattr(self, "eta_lbl"):
                        self.eta_lbl.config(text="")
                    self.set_phase("completed")
                    self.start_btn.config(state="normal", text=_("Run again"), command=self.start_tuning, bg=ACCENT, activebackground=ACCENT_HI, fg=PRIMARY_FG, activeforeground=PRIMARY_FG)
                    self.share_row.pack(fill="x", pady=(0, 8), after=self.start_hint)
                    self.show_result()
                else:
                    self.set_phase(None)
                    self.start_btn.config(state="normal", text=_("Start"), command=self.start_tuning, bg=ACCENT, activebackground=ACCENT_HI, fg=PRIMARY_FG, activeforeground=PRIMARY_FG)
                    stopped = getattr(self, "tuner", None) is not None and self.tuner.stop_event.is_set()
                    self.set_headline(_("Stopped – factory settings") if stopped else _("No safe setting found – factory settings"),
                                      _("Nothing was changed on your card.") if stopped else
                                      _("Your card is back at factory values. Open \"Show technical details\" to see why."))
            self.root.after(0, finish)

        self._disp_prog = 0.0
        self._target_prog = 0.0
        self._eta_sec = None
        self._eta_t = None
        self._start_progress_ticker()
        threading.Thread(target=worker, daemon=True).start()

    def preflight_dialog(self):
        """Lists programs that falsify the measurements and closes them after confirmation. False = cancelled."""
        self.root.config(cursor="watch")
        self.root.update()
        try:
            items = preflight.scan()
        except Exception:
            items = []
        self.root.config(cursor="")
        if not items:
            return True
        win = tk.Toplevel(self.root)
        win.title(_("Before tuning"))
        win.configure(bg=SURFACE)
        win.transient(self.root)
        win.grab_set()
        apply_titlebar_theme(win)
        tk.Label(win, text=_("Close these programs for precise results?"), font=F_HEAD, fg=TEXT, bg=SURFACE, anchor="w").pack(fill="x", padx=18, pady=(16, 4))
        tk.Label(win, text=_("They use the GPU or fight over its settings. Save your work in them first."), font=F_SMALL, fg=MUTED,
                 bg=SURFACE, anchor="w", justify="left").pack(fill="x", padx=18, pady=(0, 8))
        vars_ = []
        for e in items:
            v = tk.BooleanVar(value=True)
            txt = f"{e['name']}  –  {e['reason']}" + (f"  ({e['vram_mb']} MB VRAM)" if e["vram_mb"] else "")
            tk.Checkbutton(win, text=txt, variable=v, font=F_SMALL, fg=TEXT, bg=SURFACE, activebackground=SURFACE,
                           activeforeground=TEXT, selectcolor=SUNKEN, anchor="w", justify="left", wraplength=520).pack(fill="x", padx=18)
            vars_.append((v, e))
        result = {"go": False}

        def do(close_them):
            if close_them:
                sel = [e for v, e in vars_ if v.get()]
                left = preflight.close(sel) if sel else []
                if left and messagebox.askyesno(_("Still running"), _("Still running: ") + ", ".join(left) +
                                                _("\n\nForce-close them? Unsaved work will be lost."), parent=win):
                    left = preflight.close([e for e in sel if e["name"] in left], force=True)
                if left:
                    self.write_log("[Pre-flight] Still running: " + ", ".join(left))
                else:
                    self.write_log("[Pre-flight] Interfering programs closed.")
            result["go"] = True
            win.destroy()

        row = tk.Frame(win, bg=SURFACE)
        row.pack(fill="x", padx=18, pady=14)
        self.button(row, _("Close selected & start"), lambda: do(True), primary=True).pack(side="left", fill="x", expand=True, padx=(0, 4))
        self.button(row, _("Start anyway"), lambda: do(False)).pack(side="left", fill="x", expand=True, padx=4)
        self.button(row, _("Cancel"), win.destroy).pack(side="left", fill="x", expand=True, padx=(4, 0))
        self.root.wait_window(win)
        return result["go"]

    def show_result(self, r=None, st=None, last=False):
        if r is None:
            r = getattr(self.tuner, "result_plain", None) or {}
        if st is None:
            st = getattr(self.tuner, "state", {}) or {}
        self._last_result_args = (dict(r), dict(st), bool(last))
        p0, p1 = r.get("pwr0") or 0, r.get("pwr1") or 0
        saved = int(round(p0 - p1)) if p0 and p1 else 0
        if saved > 2:
            body = _("your card now uses {w} W less").format(w=saved)
            pct = _(" ({p} % less)").format(p=f"{saved / p0 * 100:.0f}") if p0 else ""
            sub = _("Power under full load {a} W → {b} W{pct}, with the same or higher speed.").format(a=int(p0), b=int(p1), pct=pct)
        else:
            body = _("your card is tuned")
            sub = _("The tested settings are active.")
        title = (_("Your result") if last else _("Done")) + " – " + body
        if last:
            sub = _("Last run {date}.").format(date=r.get('date', '')) + " " + sub
        self.set_headline(title, sub)
        lines = [_("Voltage: {uv} mV below factory").format(uv=r.get('uv', '?'))]
        base_v = int(st.get("base_vram_mhz") or 0)
        if r.get("vram") and int(r["vram"]) != base_v:
            lines.append(_("Graphics memory: {a} MHz (factory {b} MHz)").format(a=r['vram'], b=base_v))
        elif r.get("vram"):
            lines.append(_("Graphics memory: factory clock (a higher clock was not error-free when hot)"))
        if st.get("fast_timing_disabled"):
            lines.append(_("Fast memory timing was switched off – it was not stable when the memory got hot."))
        if r.get("eff_gain"):
            lines.append(_("Work per watt: {g} %").format(g=f"{r['eff_gain']:+.1f}"))
        lines.append(_("Tested error-free in game-like, AI-like and memory tests plus a real AI test.") if r.get("ai")
                     else _("Tested error-free in game-like, AI-like and memory tests."))
        lines.append(_("Applied automatically at every Windows start.") if (r.get("autostart", True) if last else self.t_auto.get()) else
                     _("Not applied after a restart (\"Apply when Windows starts\" is off)."))
        lines.append(_("If anything ever crashes: press \"Back to factory\" or simply run the tuner again."))
        self.info_title.config(text=_("Your result"))
        self._info_tip = "\n".join(lines)
        short = [lines[0]]
        if r.get("eff_gain"):
            short[0] += " · " + _("{g} % work per watt").format(g=f"{r['eff_gain']:+.1f}")
        short.append(_("Tested error-free, incl. the AI test. Details: point at this box.") if r.get("ai")
                     else _("Tested error-free. Details: point at this box."))
        self.info_text.config(text="\n".join(short))
        self.info_fan_link.pack(anchor="w", padx=18, pady=(0, 12))
        self.info_card.pack(fill="x", pady=(10, 0), after=self.metric_grid)
        self.lastline.config(text="")

    def stop_tuning(self):
        if not self.is_running or not self.tuner:
            return
        if not messagebox.askyesno(_("Stop"), _("Really stop? The test so far is lost and the card goes back to factory values.")):
            return
        self.start_btn.config(state="disabled", text=_("Stopping…"), bg=SUNKEN, fg=MUTED)
        self.set_headline(_("Stopping…"), _("Finishing the current step and putting the card back to factory values."))
        self.write_log("[!] Stop requested – finishing current step and resetting GPU …")
        self.tuner.request_stop()

    def share_gitlab(self):
        if not self.tuner or not self.tuner.last_report_md:
            return
        q = urllib.parse.urlencode({
            "issue[title]": self.tuner.last_report_title,
            "issue[description]": self.tuner.last_report_md,
        })
        webbrowser.open(f"{GITLAB_REPO_URL}/-/issues/new?{q}")

    def copy_reddit(self):
        if not self.tuner or not self.tuner.last_report_md:
            return
        self.root.clipboard_clear()
        self.root.clipboard_append(self.tuner.last_report_md)
        self.write_log("[OK] Result copied to clipboard (ready to paste on Reddit).")
        self.set_headline(self.headline.cget("text"), _("Result copied – paste it anywhere (Reddit, Discord, forum)."))

    def _vram_only_minutes(self):
        if not self.t_vramonly.get():
            return 0
        try:
            return max(1, min(240, int(self.vram_min.get())))
        except ValueError:
            return 10

    def vram_test(self):
        """VRAM pattern test + bandwidth per minute at the CURRENT settings (no tuning) – for manual VRAM/ECC testing."""
        if self.is_running:
            return
        try:
            minutes = max(1, min(240, int(self.vram_min.get())))
        except ValueError:
            minutes = 10
        self.lock(True)
        self.log_text.config(state="normal"); self.log_text.delete("1.0", "end"); self.log_text.config(state="disabled")
        self.vram_stop = threading.Event()
        self.start_btn.config(state="normal", text=_("Stop VRAM test"), command=self.vram_stop.set, bg=LED_BAD, activebackground="#C22B30", fg="#FFFFFF")

        def worker():
            try:
                t = RDNA3AutoTuner(log_callback=self.append_log, telemetry_callback=self.on_telemetry,
                                   gpu_id=self._gpu_id(), pci_bus=self._pci_bus())
                extra = ["--pci-bus", str(self._pci_bus())] if self._pci_bus() is not None else []
                smart_engine.manual_vram_test(WORK_DIR, minutes, self.append_log, t.smart_driver_reset_since, self.vram_stop, extra_args=extra)
            except Exception as e:
                self.append_log(f"[ERROR] VRAM test aborted: {e}")

            def finish():
                self.lock(False)
                self.start_btn.config(state="normal", text=_("Start"), command=self.start_tuning, bg=ACCENT, activebackground=ACCENT_HI, fg=PRIMARY_FG, activeforeground=PRIMARY_FG)
            self.root.after(0, finish)
        threading.Thread(target=worker, daemon=True).start()

    def reset_to_factory(self):
        if self.is_running:
            return
        try:
            cmd = [BRIDGE_EXE]
            uid = self._gpu_id()
            if uid is not None:
                cmd += ["--gpu", str(uid)]
            subprocess.run(cmd + ["--reset"], capture_output=True, timeout=8, creationflags=CREATE_NO_WINDOW)
            for task in AUTOSTART_TASKS:
                subprocess.run(f'schtasks /Delete /TN "{task}" /F', shell=True, capture_output=True, creationflags=CREATE_NO_WINDOW)
            self.set_phase(None)
            try:                                   # v3.5.11: the stored result card is no longer active
                with open(self._state_path(), encoding="utf-8") as f:
                    st = json.load(f)
                st.pop("result_plain", None)
                st["phase"] = "reset"
                with open(self._state_path(), "w", encoding="utf-8") as f:
                    json.dump(st, f, indent=2)
            except Exception:
                pass
            if hasattr(self, "info_card"):
                self.info_card.pack_forget()
            self._last_result_args = None
            self.write_log("[OK] GPU reset to factory values. Logon tasks removed.")
            self.set_headline(_("Back to factory settings"), _("Your card runs exactly as it came from the factory. Nothing is applied at Windows start."))
        except Exception as e:
            self.write_log(f"[ERROR] Reset failed: {e}")

    def open_lang_popup(self):
        if self.is_running:
            return
        w = tk.Toplevel(self.root)
        w.title(_("Language"))
        w.configure(bg=SURFACE)
        w.transient(self.root)
        w.resizable(False, False)
        tk.Label(w, text=_("Language"), font=F_HEAD, fg=TEXT, bg=SURFACE, anchor="w").pack(fill="x", padx=18, pady=(14, 6))
        grid = tk.Frame(w, bg=SURFACE)
        grid.pack(padx=14, pady=(0, 16))
        for i, (code, name) in enumerate(i18n.LANGS):
            on = code == i18n.LANG
            b = RoundButton(grid, text=name, command=lambda c=code: self.set_language(c, w), font=F_BODY_B if on else F_BODY,
                            fg=ACCENT_INK if on else TEXT, bg=ACCENT_SOFT if on else SUNKEN,
                            activebackground=ACCENT_SOFT_HI if on else LINE_STRONG, activeforeground=ACCENT_INK if on else TEXT,
                            border=ACCENT if on else LINE, radius=9, pady=7, padx=14)
            b.grid(row=i // 2, column=i % 2, sticky="ew", padx=4, pady=4)
        grid.columnconfigure(0, weight=1, minsize=170)
        grid.columnconfigure(1, weight=1, minsize=170)
        w.update_idletasks()
        x = self.root.winfo_rootx() + self.root.winfo_width() - w.winfo_reqwidth() - 30
        y = self.root.winfo_rooty() + 50
        w.geometry(f"+{max(0, x)}+{y}")
        apply_titlebar_theme(w)
        w.focus_set()

    def set_language(self, code, win):
        win.destroy()
        if code == i18n.LANG:
            return
        i18n.save_lang(code)
        # the whole window is built from the texts once – restart the app in the new language (keeps admin rights)
        args = [sys.executable] + ([] if getattr(sys, "frozen", False) else [os.path.abspath(sys.argv[0])])
        try:
            subprocess.Popen(args, cwd=WORK_DIR)
        except Exception:
            messagebox.showinfo(_("Language"), _("Please start the tuner again to switch the language."))
            return
        self.root.destroy()

    def copy_log(self):
        try:
            with open(LOG_FILE, encoding="utf-8", errors="replace") as f:
                lines = f.readlines()[-300:]
        except OSError:
            messagebox.showinfo(_("Log file"), _("No tuner_debug.log yet. Start a tuning run first."))
            return
        self.root.clipboard_clear()
        self.root.clipboard_append(f"{APP_NAME} {APP_VERSION} – log ({len(lines)} lines)\n```\n" + "".join(lines) + "```\n")
        messagebox.showinfo(_("Log copied"), _("The log is in the clipboard – paste it into your Reddit comment or GitLab issue."))

    def open_debug_log(self):
        if os.path.exists(LOG_FILE):
            subprocess.Popen(["notepad.exe", LOG_FILE])
        else:
            messagebox.showinfo(_("Log file"), _("No tuner_debug.log yet. Start a tuning run first."))


if __name__ == "__main__":
    root = tk.Tk()
    SweetSpotApp(root)
    root.mainloop()
