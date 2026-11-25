"""RDNA 4 Sweet-Spot Tuner – desktop UI (tkinter only, no extra dependencies)."""
import ctypes
import json
import time
import os
import subprocess
import threading
import tkinter as tk
import urllib.parse
import webbrowser
from tkinter import messagebox

from autotuner import (AI_PYTHON_CANDIDATES, BRIDGE_EXE, LOG_FILE, WORK_DIR, RDNA4AutoTuner,
                       detect_radeon_gpu_name, is_admin)
import preflight
import smart_engine

CREATE_NO_WINDOW = 0x08000000

APP_NAME = "RDNA 4 Sweet-Spot Tuner"
APP_VERSION = "v3.5.14"
APP_AUTHOR = "Patrik Mozejko (SpawnItems)"
APP_COPYRIGHT = "© 2026 Patrik Mozejko · MIT License"
GITLAB_REPO_URL = "https://gitlab.com/spawnitems-group/sweetspot-tuner"
KOFI_URL = "https://ko-fi.com/spawnitems"

# ---------------------------------------------------------------- design tokens
CANVAS = "#EEF0F3"
SURFACE = "#FFFFFF"
RAISED = "#F5F6F8"
SUNKEN = "#E9ECF0"
LINE = "#DCE0E6"
TEXT = "#15181C"
MUTED = "#5B6470"
FAINT = "#8A929C"
ACCENT = "#0A7570"
ACCENT_HI = "#08625E"
ACCENT_SOFT = "#E2F2F0"
LED_OK = "#17A957"
LED_WARN = "#E8A00C"
LED_BAD = "#E1393E"
LED_OFF = "#B5BCC5"
LOG_BG = "#F7F8FA"

F_TITLE = ("Bahnschrift", 19, "bold")
F_HEAD = ("Bahnschrift", 11, "bold")
F_BODY = ("Segoe UI", 10)
F_BODY_B = ("Segoe UI Semibold", 10)
F_SMALL = ("Segoe UI", 9)
F_VALUE = ("Bahnschrift", 16, "bold")
F_MONO = ("Cascadia Mono", 9)

GOALS = [
    ("gamer", "Max FPS", "Fastest result: higher power limit and – with Maximum – a higher max clock. Uses more power."),
    ("balanced", "Balanced", "Recommended. Best speed per watt with at most 3 % less speed (energy-delay optimum)."),
    ("efficiency", "Quiet & cool", "Least energy per frame: much less power, heat and fan noise – up to 10 % slower."),
]
PRESETS = [
    ("rock_solid", "Safest", "Biggest safety margin. Best if you game or run AI apps every day."),
    ("balanced", "Standard", "Recommended. Tested error-free with a solid safety margin."),
    ("aggressive", "Maximum", "Closest to the limit – for benchmarks. Rare crashes are possible."),
]
PHASES = [("baseline", "Measure"), ("undervolt", "Voltage"), ("vram", "Memory"), ("power", "Power"),
          ("ai_hardening", "Safety test"), ("completed", "Done")]
PHASE_PROGRESS = {"baseline": 0.08, "undervolt": 0.28, "vram": 0.50, "power": 0.68, "ai_hardening": 0.85, "completed": 1.0}
TILES = [("uv_mv", "Voltage offset"), ("vram_mhz", "VRAM clock"), ("gfx_mhz", "Core clock"), ("hotspot_c", "Hotspot"),
         ("power_w", "Board power"), ("fan_rpm", "Fan"), ("gflops", "Compute"), ("eff", "Efficiency")]
TILES_SHOWN = [("hotspot_c", "Temperature"), ("power_w", "Power draw"), ("uv_mv", "Voltage offset"), ("vram_mhz", "Memory clock")]
PHASE_TEXT = {"baseline": ("Measuring your card", "First the factory values: speed, power and a self-check of all tests."),
              "undervolt": ("Finding the lowest safe voltage", "Lowering the voltage step by step and checking every result – the card is kept hot."),
              "vram": ("Testing the graphics memory", "Raising the memory clock while every stored bit stays correct and the speed keeps rising."),
              "power": ("Choosing the power limit", "Looking for the limit that saves power without costing speed."),
              "ai_hardening": ("Final safety test", "Everything again with a safety margin, hot and cold, game-like and AI-like loads."),
              "completed": ("Done", "")}
PL_MIN, PL_MAX = -30, 10


def light_titlebar(root):
    try:
        root.update()
        hwnd = ctypes.windll.user32.GetParent(root.winfo_id())
        val = ctypes.c_int(0)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(val), ctypes.sizeof(val))
    except Exception:
        pass


class AppleProgressBar(tk.Canvas):
    """Smooth, rounded Apple-style pill progress bar."""

    def __init__(self, parent, height=12, bg=SURFACE, track=SUNKEN, fill=ACCENT):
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

    def __init__(self, parent, value=False, command=None, bg=SURFACE):
        super().__init__(parent, width=34, height=18, bg=bg, highlightthickness=0, cursor="hand2")
        self.value, self.command, self.enabled, self._bg = bool(value), command, True, bg
        self.bind("<Button-1>", self._click)
        self._draw()

    def _draw(self):
        """Pure tkinter (no Pillow – keeps the exe small and dependency-free)."""
        self.delete("all")
        track = (ACCENT if self.value else LINE) if self.enabled else SUNKEN
        self.create_oval(1, 1, 17, 17, fill=track, outline=track)
        self.create_oval(16, 1, 33, 17, fill=track, outline=track)
        self.create_rectangle(9, 1, 25, 17, fill=track, outline=track)
        x = 18 if self.value else 3
        self.create_oval(x, 3, x + 12, 15, fill="#FFFFFF", outline="")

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


class Led(tk.Canvas):
    """Small status lamp with a soft halo."""
    HALO = {LED_OK: "#CDEFD9", LED_WARN: "#F8E6BE", LED_BAD: "#F7D0D1", LED_OFF: SURFACE}

    def __init__(self, parent, color=LED_OFF, bg=SURFACE, size=16):
        super().__init__(parent, width=size, height=size, bg=bg, highlightthickness=0)
        self.size = size
        self.set(color)

    def set(self, color):
        self.delete("all")
        s = self.size
        self.create_oval(1, 1, s - 1, s - 1, fill=self.HALO.get(color, SURFACE), outline="")
        self.create_oval(s * .2, s * .2, s * .8, s * .8, fill=color, outline="")


class SpawnItemsLogo(tk.Canvas):
    """Vector isometric cube logo matching spawnitems-group.gitlab.io."""

    def __init__(self, parent, size=26, bg=SURFACE):
        super().__init__(parent, width=size, height=size, bg=bg, highlightthickness=0)
        s = size
        cx, cy = s * 0.5, s * 0.5
        r = s * 0.44
        dx, dy = r * 0.866, r * 0.5
        # Top face (teal)
        self.create_polygon(cx, cy - r, cx + dx, cy - dy, cx, cy, cx - dx, cy - dy, fill="#0D8A83", outline="")
        # Left face (dark charcoal)
        self.create_polygon(cx - dx, cy - dy, cx, cy, cx, cy + r, cx - dx, cy + dy, fill="#15181C", outline="")
        # Right face (deep teal)
        self.create_polygon(cx + dx, cy - dy, cx + dx, cy + dy, cx, cy + r, cx, cy, fill="#074F4B", outline="")
        # Subtle inner accent core
        ir = r * 0.34
        idx, idy = ir * 0.866, ir * 0.5
        self.create_polygon(cx, cy - ir, cx + idx, cy - idy, cx, cy, cx - idx, cy - idy, fill="#E2F2F0", outline="")
        self.create_polygon(cx - idx, cy - idy, cx, cy, cx, cy + ir, cx - idx, cy + idy, fill="#D94A38", outline="")


def show_startup_banner(root, on_done):
    """Frameless startup banner styled after spawnitems-group.gitlab.io."""
    splash = tk.Toplevel(root)
    splash.overrideredirect(True)
    splash.attributes("-topmost", True)
    splash.configure(bg=LINE)
    w, h = 480, 210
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
    tk.Label(top, text=f"  {APP_VERSION} · free & open source  ", font=("Segoe UI Semibold", 8),
             fg=ACCENT, bg=ACCENT_SOFT, pady=3).pack(side="right")

    tk.Frame(inner, bg=LINE, height=1).pack(fill="x", padx=22)

    # Hero title & subtitle
    tk.Label(inner, text=APP_NAME, font=("Bahnschrift SemiBold Condensed", 24, "bold"),
             fg=TEXT, bg=SURFACE, anchor="w").pack(fill="x", padx=22, pady=(14, 0))
    tk.Label(inner, text="for AMD Radeon RX 9070 XT · RX 9070 · RX 9060 XT",
             font=("Bahnschrift SemiBold Condensed", 11), fg=MUTED, bg=SURFACE, anchor="w").pack(fill="x", padx=22, pady=(2, 0))

    # Apple-style rounded progress bar
    tk.Label(inner, text="RDNA 4  ·  Experimental: RDNA 2/3 (RX 6000 / 7000 via Advanced settings)",
             font=("Segoe UI", 8), fg=MUTED, bg=SURFACE).pack(anchor="w", padx=22, pady=(6, 0))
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
        root.geometry("1120x800")
        root.minsize(1000, 720)
        root.configure(bg=CANVAS)
        self.is_running = False
        self.tuner = None
        self.goal = "balanced"
        self.preset = "balanced"
        self.power_mode = "auto"
        self.power_limit = 0
        self.adv_open = False
        self.skipped = set()
        self.build()
        show_startup_banner(root, self._reveal_main)

    def _reveal_main(self):
        self.root.deiconify()
        light_titlebar(self.root)
        self.refresh_status()
        self.show_last_result()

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

    def option(self, parent, title, hint, value, command=None, indent=0):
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
        return t

    def button(self, parent, text, cmd, primary=False):
        # Windows draws no highlight border on flat buttons: a white button on a white card looked like plain text.
        # Secondary buttons on white therefore get a grey fill (on the grey window background they stay white).
        try:
            on_white = str(parent.cget("bg")).upper() == SURFACE
        except Exception:
            on_white = False
        bg = ACCENT if primary else (SUNKEN if on_white else SURFACE)
        return tk.Button(parent, text=text, command=cmd, relief="flat", bd=0, cursor="hand2",
                         font=("Bahnschrift", 13, "bold") if primary else F_BODY,
                         fg="#FFFFFF" if primary else TEXT, bg=bg,
                         activebackground=ACCENT_HI if primary else (LINE if on_white else RAISED),
                         activeforeground="#FFFFFF" if primary else TEXT,
                         highlightthickness=0 if primary else 1, highlightbackground=LINE, pady=9)

    # ------------------------------------------------------------------ layout
    def build(self):
        # ---------- header: name + ONE plain status line (details only when something is wrong)
        head = tk.Frame(self.root, bg=CANVAS)
        head.pack(fill="x", padx=22, pady=(16, 10))
        SpawnItemsLogo(head, size=26, bg=CANVAS).pack(side="left", padx=(0, 8))
        tk.Label(head, text=APP_NAME, font=("Bahnschrift SemiBold Condensed", 20, "bold"), fg=TEXT, bg=CANVAS).pack(side="left")
        tk.Label(head, text=APP_VERSION, font=F_SMALL, fg=FAINT, bg=CANVAS).pack(side="left", padx=(6, 0), pady=(8, 0))
        sb = tk.Frame(head, bg=CANVAS)
        sb.pack(side="right")
        led = Led(sb, bg=CANVAS)
        led.pack(side="left")
        lbl = tk.Label(sb, text="Checking your PC…", font=F_BODY, fg=MUTED, bg=CANVAS)
        lbl.pack(side="left", padx=(4, 0))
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
        self.goal_hint = self._segment_card(left, "1   What matters most to you?", GOALS, self.select_goal, "goal_btns")
        self.preset_hint = self._segment_card(left, "2   How careful should it be?", PRESETS, self.select_preset, "preset_btns", pady=(8, 0))

        # ---------- step 3: start
        self.start_btn = self.button(left, "Start", self.start_tuning, primary=True)
        self.start_btn.pack(fill="x", pady=(12, 4), ipady=6)
        self.start_hint = tk.Label(left, text="", font=F_SMALL, fg=MUTED, bg=CANVAS, anchor="w", justify="left", wraplength=390)
        self.start_hint.pack(fill="x", pady=(0, 8))
        row = tk.Frame(left, bg=CANVAS)
        row.pack(fill="x")
        self.button(row, "Undo – back to factory", self.reset_to_factory).pack(side="left", fill="x", expand=True, padx=(0, 4))
        self.button(row, "Open log", self.open_debug_log).pack(side="left", fill="x", expand=True, padx=(4, 0))
        self.share_row = tk.Frame(left, bg=CANVAS)
        self.btn_share_gl = self.button(self.share_row, "Share result (GitLab)", self.share_gitlab)
        self.btn_share_gl.pack(side="left", fill="x", expand=True, padx=(0, 4))
        self.btn_copy_rd = self.button(self.share_row, "Copy result", self.copy_reddit)
        self.btn_copy_rd.pack(side="left", fill="x", expand=True, padx=(4, 0))

        # ---------- more options: own window (popup), main window stays simple
        self.button(left, "More options …", self.toggle_advanced).pack(fill="x", pady=(8, 0))
        self.opt_win = ow = tk.Toplevel(self.root)
        ow.withdraw()
        ow.title("More options")
        ow.configure(bg=SURFACE)
        ow.transient(self.root)
        ow.resizable(False, False)
        ow.protocol("WM_DELETE_WINDOW", self.toggle_advanced)
        tk.Label(ow, text="More options", font=F_HEAD, fg=TEXT, bg=SURFACE, anchor="w").pack(fill="x", padx=18, pady=(14, 0))
        tk.Label(ow, text="Not needed for most people – the recommended settings are already active.", font=F_SMALL,
                 fg=MUTED, bg=SURFACE, anchor="w").pack(fill="x", padx=18, pady=(0, 4))
        cols = tk.Frame(ow, bg=SURFACE)
        cols.pack(fill="both", expand=True, padx=2)
        inner = tk.Frame(cols, bg=SURFACE, width=390)
        inner.pack(side="left", fill="y", anchor="n")
        tk.Frame(cols, bg=LINE, width=1).pack(side="left", fill="y", pady=10)
        inner2 = tk.Frame(cols, bg=SURFACE, width=390)
        inner2.pack(side="left", fill="y", anchor="n")
        self.adv_body = ow

        self._group(inner, "Graphics memory (VRAM)")
        self.t_vram = self.option(inner, "Speed up the memory", "Raises the VRAM clock while it stays error-free.", True, self.on_vram_toggle)
        self.t_fast = self.option(inner, "Fast memory timing", "A little faster – some cards crash in games with it.", False, indent=14)
        self.t_vramonly = self.option(inner, "Only tune the memory", "Leaves voltage, clock and power at factory and only tunes + tests the VRAM.", False, self.on_vramonly_toggle)
        self.vr_row = tk.Frame(inner, bg=SURFACE)
        tk.Label(self.vr_row, text="Memory test length (minutes):", font=F_SMALL, fg=MUTED, bg=SURFACE).pack(side="left")
        self.vram_min = tk.StringVar(value="10")
        tk.Entry(self.vr_row, textvariable=self.vram_min, width=5, justify="center", relief="flat", bg=SUNKEN).pack(side="left", padx=6)

        self._group(inner, "Power limit")
        pl = tk.Frame(inner, bg=SURFACE)
        pl.pack(fill="x", padx=16, pady=(2, 2))
        seg2 = tk.Frame(pl, bg=SUNKEN)
        seg2.pack(fill="x")
        self.pl_btns = {}
        for key, name in (("auto", "Automatic"), ("off", "Don't change"), ("manual", "Manual")):
            b = tk.Label(seg2, text=name, font=F_SMALL, fg=MUTED, bg=SUNKEN, pady=5, cursor="hand2")
            b.pack(side="left", fill="x", expand=True, padx=2, pady=2)
            b.bind("<Button-1>", lambda _e, k=key: self.select_power(k))
            self.pl_btns[key] = b
        self.pl_detail = tk.Frame(inner, bg=SURFACE)
        self.pl_detail.pack(fill="x", padx=16, pady=(4, 4))

        self._group(inner, "Clock (special cases)")
        self.t_nostock = self.option(inner, "Never boost higher than stock", "For games that already crash at stock clocks. Less power and heat, no extra clock.", False)
        self.t_cap = self.option(inner, "Trim the top boost clock", "Only if a game crashes in menus or cutscenes. Costs < 1 % FPS.", False)

        self._group(inner2, "Fan & Windows")
        self.t_keepfan = self.option(inner2, "Keep my fan curve", "Uses your Adrenalin fan curve during and after tuning.", True)
        self.t_auto = self.option(inner2, "Apply when Windows starts", "Settings come back after every restart. After a crash it starts at factory.", True)
        self.button(inner2, "Edit fan curve …", self.open_fan_editor).pack(fill="x", padx=16, pady=(6, 2))

        self._group(inner2, "Stability check (no tuning)")
        tk.Label(inner2, text="Checks with every load pattern, hot, without changing anything: is the card stable at "
                 "factory settings, with your tuned values or with your own values?", font=F_SMALL, fg=MUTED, bg=SURFACE,
                 anchor="w", justify="left", wraplength=340).pack(fill="x", padx=16, pady=(0, 4))
        seg3 = tk.Frame(inner2, bg=SUNKEN)
        seg3.pack(fill="x", padx=16)
        self.chk_btns, self.check_mode = {}, "stock"
        for key, name in (("stock", "Factory"), ("tuned", "Tuned values"), ("custom", "Own values")):
            b = tk.Label(seg3, text=name, font=F_SMALL, fg=MUTED, bg=SUNKEN, pady=5, cursor="hand2")
            b.pack(side="left", fill="x", expand=True, padx=2, pady=2)
            b.bind("<Button-1>", lambda _e, k=key: self.select_check(k))
            self.chk_btns[key] = b
        self.own_row = tk.Frame(inner2, bg=SURFACE)
        self.own_uv, self.own_vram, self.own_pl = tk.StringVar(value="-50"), tk.StringVar(value=""), tk.StringVar(value="0")
        for i, (lbl, var) in enumerate((("Voltage (mV)", self.own_uv), ("Memory (MHz)", self.own_vram), ("Power limit (%)", self.own_pl))):
            tk.Label(self.own_row, text=lbl, font=F_SMALL, fg=MUTED, bg=SURFACE).grid(row=0, column=i, sticky="w", padx=(0, 8))
            tk.Entry(self.own_row, textvariable=var, width=8, justify="center", relief="flat", bg=SUNKEN).grid(row=1, column=i, sticky="w", padx=(0, 8))
        self.own_hint = tk.Label(inner2, text="Memory empty = factory clock. Fast timing: switch on the left.",
                                 font=F_SMALL, fg=FAINT, bg=SURFACE, anchor="w")
        crow = tk.Frame(inner2, bg=SURFACE)
        crow.pack(fill="x", padx=16, pady=(6, 2))
        self.check_anchor = crow
        tk.Label(crow, text="Duration (min):", font=F_SMALL, fg=MUTED, bg=SURFACE).pack(side="left")
        self.check_min = tk.StringVar(value="10")
        tk.Entry(crow, textvariable=self.check_min, width=5, justify="center", relief="flat", bg=SUNKEN).pack(side="left", padx=6)
        self.check_btn = self.button(crow, "Start check", self.start_check)
        self.check_btn.pack(side="right")
        self.select_check("stock")

        self._group(inner2, "Experimental")
        self.t_exp = self.option(inner2, "Older cards: RX 6000 / 7000", "Not fully tested on these cards.", False)
        tk.Frame(inner2, bg=SURFACE, height=6).pack(fill="x")
        self.button(ow, "Done", self.toggle_advanced, primary=True).pack(side="bottom", fill="x", padx=18, pady=(4, 14))

        # ---------- right: what is happening, in plain words
        st = tk.Frame(right, bg=SURFACE, highlightbackground=LINE, highlightthickness=1)
        st.pack(fill="x")
        self.headline = tk.Label(st, text="Ready", font=("Bahnschrift", 17, "bold"), fg=TEXT, bg=SURFACE, anchor="w")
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

        # result card (filled after a successful run) / short explanation before the first run
        self.info_card = tk.Frame(right, bg=SURFACE, highlightbackground=LINE, highlightthickness=1)
        self.info_card.pack(fill="x", pady=(10, 0))
        self.info_title = tk.Label(self.info_card, text="How it works", font=F_HEAD, fg=TEXT, bg=SURFACE, anchor="w")
        self.info_title.pack(fill="x", padx=18, pady=(12, 2))
        self.info_text = tk.Label(self.info_card, font=F_BODY, fg=MUTED, bg=SURFACE, anchor="w", justify="left", wraplength=640,
                                  text="Your graphics card gets more voltage from the factory than it needs. The tuner lowers it step by step "
                                       "and checks millions of results for mistakes – the first wrong result marks the limit. Then it adds a "
                                       "safety margin and tests everything again while the card is hot.\n\n"
                                       "Result: the same speed with less power, heat and fan noise. Nothing is installed, and "
                                       "\"Undo\" puts everything back to factory.")
        self.info_text.pack(fill="x", padx=18, pady=(0, 14))
        for card, lab in ((self.info_card, self.info_text), (st, self.subline)):
            card.bind("<Configure>", lambda e, l=lab: l.config(wraplength=max(200, e.width - 40)))

        # technical log (hidden by default)
        dl = tk.Frame(right, bg=CANVAS)
        dl.pack(fill="x", pady=(10, 4))
        self.details_lbl = self.link(dl, "▸  Show technical details", self.toggle_details)
        self.details_lbl.pack(side="left")
        self.log_frame = tk.Frame(right, bg=LOG_BG, highlightbackground=LINE, highlightthickness=1)
        lsb = tk.Scrollbar(self.log_frame, relief="flat", bd=0, troughcolor=LOG_BG)
        lsb.pack(side="right", fill="y")
        self.log_text = tk.Text(self.log_frame, bg=LOG_BG, fg="#2B3138", font=F_MONO, relief="flat", bd=0, wrap="word",
                                padx=14, pady=12, state="disabled", yscrollcommand=lsb.set, insertbackground=TEXT,
                                selectbackground=ACCENT_SOFT, selectforeground=TEXT, spacing1=1, spacing3=1)
        self.log_text.pack(fill="both", expand=True)
        lsb.config(command=self.log_text.yview)
        for tag, color in (("ok", "#11804A"), ("err", "#B42318"), ("warn", "#8A5A00"), ("tele", "#2F5FA8"), ("hdr", TEXT)):
            self.log_text.tag_config(tag, foreground=color)
        self.details_open = False

        # ---------- footer
        _foot = tk.Frame(self.root, bg=CANVAS)
        _foot.pack(fill="x", padx=18, pady=(0, 8))
        tk.Label(_foot, text=f"SpawnItems  ·  free & open source  ·  {APP_COPYRIGHT}",
                 font=("Segoe UI", 8), fg=FAINT, bg=CANVAS).pack(side="left")
        _rel = tk.Label(_foot, text="Check for updates ↗", font=("Segoe UI", 8), fg=ACCENT, bg=CANVAS, cursor="hand2")
        _rel.pack(side="right", padx=(10, 0))
        _rel.bind("<Button-1>", lambda e: webbrowser.open(f"{GITLAB_REPO_URL}/-/releases/permalink/latest"))
        _kofi = tk.Label(_foot, text="☕ Buy me a coffee", font=("Segoe UI", 8, "bold"), fg=MUTED, bg=CANVAS, cursor="hand2")
        _kofi.pack(side="right")
        _kofi.bind("<Button-1>", lambda _e: webbrowser.open(KOFI_URL))

        self.write_log("Supported: RDNA 4 (RX 9000) · Experimental: RDNA 2/3 (RX 6000 / 7000 via More options).")
        self.select_goal(self.goal)
        self.select_preset(self.preset)
        self.select_power(self.power_mode)
        self.set_phase(None)
        self.set_headline("Ready", "Choose 1 and 2 on the left (the recommended choices are already set), then press Start.")

    # ------------------------------------------------------------------ small building blocks of the new layout
    def _segment_card(self, parent, title, items, on_select, attr, pady=0):
        c = self.card(parent, title, fill="x", pady=pady)
        seg = tk.Frame(c, bg=SUNKEN)
        seg.pack(fill="x", padx=16, pady=(10, 4))
        btns = {}
        for key, name, _hint in items:
            b = tk.Label(seg, text=name, font=F_BODY, fg=MUTED, bg=SUNKEN, pady=8, cursor="hand2")
            b.pack(side="left", fill="x", expand=True, padx=2, pady=2)
            b.bind("<Button-1>", lambda _e, k=key: on_select(k))
            btns[key] = b
        setattr(self, attr, btns)
        hint = tk.Label(c, font=F_SMALL, fg=MUTED, bg=SURFACE, anchor="w", justify="left", wraplength=360)
        hint.pack(fill="x", padx=16, pady=(0, 12))
        return hint

    def _group(self, parent, title):
        tk.Label(parent, text=title, font=("Segoe UI Semibold", 9), fg=ACCENT, bg=SURFACE, anchor="w").pack(fill="x", padx=16, pady=(10, 2))

    def link(self, parent, text, cmd):
        l = tk.Label(parent, text=text, font=F_SMALL, fg=ACCENT, bg=parent["bg"], cursor="hand2")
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
            b.config(bg=SURFACE if on else SUNKEN, fg=ACCENT if on else MUTED, font=("Segoe UI Semibold", 9) if on else F_SMALL)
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
            messagebox.showwarning("Stability check", "Please enter whole numbers (e.g. -60, 2700, 0).")
            return
        if not self.preflight_dialog():
            return
        label = {"stock": "factory settings", "tuned": "your tuned values", "custom": "your own values"}[mode]
        if self.adv_open:
            self.toggle_advanced()                      # back to the main window: progress and result are shown there
        self.lock(True)
        self.skipped = set()
        self.set_phase("baseline")
        self.set_headline(f"Checking {label}", f"About {minutes + 2} minutes. Every load pattern runs hot; nothing is tuned. "
                                               "Afterwards everything is as before.")
        self.share_row.pack_forget()
        self.info_card.pack_forget()
        self.start_btn.config(state="normal", text="Stop", command=self.stop_tuning, bg=LED_BAD, activebackground="#C22B30", fg="#FFFFFF")
        self.log_text.config(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.config(state="disabled")

        def worker():
            self.tuner = RDNA4AutoTuner(log_callback=self.append_log, telemetry_callback=self.on_telemetry,
                                        experimental_rdna23=self.t_exp.get(), safety_mode=self.preset,
                                        fast_timing=self.t_fast.get(), keep_fan=self.t_keepfan.get(), autostart=self.t_auto.get())
            ok = self.tuner.run_check(mode, uv, vram, pl, minutes)

            def finish():
                if self._prog_timer_id is not None:
                    try:
                        self.root.after_cancel(self._prog_timer_id)
                    except Exception:
                        pass
                    self._prog_timer_id = None
                self.lock(False)
                self.start_btn.config(state="normal", text="Start", command=self.start_tuning, bg=ACCENT, activebackground=ACCENT_HI, fg="#FFFFFF")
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
        label = {"stock": "Factory settings", "tuned": "Your tuned values", "custom": "Your own values"}.get(r.get("mode"), "Check")
        if r.get("ok"):
            self.set_phase("completed")
            self.set_headline(f"{label}: stable", f"No wrong result in {r.get('minutes')} minutes under every load pattern"
                              + (f", hotspot up to {r['hot_max']} °C." if r.get("hot_max") else "."))
        elif r.get("ok") is False:
            self.set_phase(None)
            self.set_headline(f"{label}: NOT stable", r.get("why", ""))
        else:
            self.set_phase(None)
            self.set_headline("Check not finished", r.get("why", "") or "Open \"Show technical details\" to see why.")
        tips = {"stock": "Your card makes errors even at factory settings. That is not caused by tuning: close other tuning "
                         "tools, reset Adrenalin to default and check the driver. If it stays, it is a case for warranty.",
                "tuned": "Your tuned values are no longer stable (driver update, warmer room?). Run the tuner again – "
                         "\"Safest\" gives the biggest safety margin.",
                "custom": "Try less undervolt (10–20 mV closer to 0) or a lower memory clock and check again."}
        self.info_title.config(text="Stability check")
        if r.get("ok") is False:
            self.info_text.config(text=tips.get(r.get("mode"), ""))
        elif r.get("ok"):
            self.info_text.config(text="Afterwards the previous state is active again (your tuned values if they are applied at "
                                       "Windows start, otherwise factory).")
        else:
            self.info_text.config(text="Nothing was changed.")
        self.info_card.pack(fill="x", pady=(10, 0), after=self.metric_grid)
        self.lastline.config(text="")
        if r.get("ok") and r.get("mode") == "custom" and messagebox.askyesno(
                "Keep these values?", f"{r.get('uv')} mV | memory {r.get('vram') or 'factory'} | power limit {r.get('power', 0):+d} % "
                "were stable.\n\nApply them now and at every Windows start?"):
            threading.Thread(target=lambda: self.tuner.keep_checked_values(), daemon=True).start()
            self.set_headline("Own values applied", "They are active now and come back at every Windows start.")

    # ------------------------------------------------------------------ fan curve editor
    FAN_PRESETS = {"Quiet": [(40, 20), (55, 30), (68, 45), (80, 65), (90, 100)],
                   "Balanced": [(35, 20), (50, 32), (63, 49), (76, 66), (85, 100)],
                   "Cool": [(30, 25), (45, 40), (55, 55), (65, 75), (75, 100)]}

    def _bridge(self, args, timeout=10):
        try:
            p = subprocess.run([BRIDGE_EXE] + [str(a) for a in args], capture_output=True, text=True, timeout=timeout,
                               creationflags=CREATE_NO_WINDOW)
            out = (p.stdout or "").strip().splitlines()
            return json.loads(out[-1]) if out else {"error": (p.stderr or "no answer").strip()[:200]}
        except Exception as e:
            return {"error": str(e)}

    def open_fan_editor(self):
        if self.is_running:
            return
        cur = self._bridge(["--get-fan"])
        if "error" in cur or not cur.get("curve"):
            messagebox.showwarning("Fan curve", "The fan curve could not be read from the driver.\n\n"
                                   + str(cur.get("error", ""))[:200])
            return
        pts = [list(map(int, p)) for p in cur["curve"]]
        win = tk.Toplevel(self.root)
        win.title("Fan curve")
        win.configure(bg=SURFACE)
        win.transient(self.root)
        win.grab_set()
        tk.Label(win, text="Fan curve", font=F_HEAD, fg=TEXT, bg=SURFACE, anchor="w").pack(fill="x", padx=18, pady=(14, 0))
        tk.Label(win, text="Temperature → fan speed. Cooler cards stay stable with more undervolt and run longer clean.",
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
            tk.Spinbox(grid, from_=20, to=100, textvariable=tv, width=5, justify="center", relief="flat").grid(row=0, column=i + 1, padx=4)
            tk.Spinbox(grid, from_=0, to=100, textvariable=sv, width=5, justify="center", relief="flat").grid(row=1, column=i + 1, padx=4)
        zero = tk.BooleanVar(value=bool(cur.get("zero_rpm")))
        tk.Checkbutton(win, text="Zero RPM (fans stop when the card is idle and cool)", variable=zero, font=F_SMALL, fg=TEXT,
                       bg=SURFACE, activebackground=SURFACE, anchor="w").pack(fill="x", padx=14, pady=(8, 0))
        pr = tk.Frame(win, bg=SURFACE)
        pr.pack(fill="x", padx=18, pady=(6, 0))
        tk.Label(pr, text="Presets:", font=F_SMALL, fg=MUTED, bg=SURFACE).pack(side="left")

        def preset(name):
            vals = self.FAN_PRESETS[name]
            if len(vals) != len(tvars):
                return
            for (t, sp), tv, sv in zip(vals, tvars, svars):
                tv.set(str(t))
                sv.set(str(sp))
        if len(pts) == 5:
            for name in self.FAN_PRESETS:
                self.link(pr, name, lambda n=name: preset(n)).pack(side="left", padx=6)
        draw()

        def apply():
            try:
                new = [(int(tv.get()), int(sv.get())) for tv, sv in zip(tvars, svars)]
            except ValueError:
                messagebox.showwarning("Fan curve", "Please enter whole numbers.", parent=win)
                return
            bad = ""
            if any(not (20 <= t <= 100) or not (0 <= sp <= 100) for t, sp in new):
                bad = "Temperatures 20–100 °C, speeds 0–100 %."
            elif any(new[i][0] >= new[i + 1][0] for i in range(len(new) - 1)):
                bad = "Each temperature must be higher than the one before."
            elif any(new[i][1] > new[i + 1][1] for i in range(len(new) - 1)):
                bad = "The fan speed must not drop when it gets hotter."
            if bad:
                messagebox.showwarning("Fan curve", bad, parent=win)
                return
            spec = ",".join(f"{t}:{sp}" for t, sp in new)
            r = self._bridge(["--set-fan", 1 if zero.get() else 0, spec])
            if "error" in r:
                messagebox.showerror("Fan curve", "The driver did not accept the curve:\n" + str(r["error"])[:200], parent=win)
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
            self.set_headline("Fan curve applied", "Active now; with \"Keep my fan curve\" it is also used during tuning and at Windows start.")
            win.destroy()

        row = tk.Frame(win, bg=SURFACE)
        row.pack(fill="x", padx=18, pady=14)
        self.button(row, "Apply", apply, primary=True).pack(side="left", fill="x", expand=True, padx=(0, 4))
        self.button(row, "Cancel", win.destroy).pack(side="left", fill="x", expand=True, padx=(4, 0))

    def toggle_details(self):
        self.details_open = not self.details_open
        if self.details_open:
            self.details_lbl.config(text="▾  Hide technical details")
            self.log_frame.pack(fill="both", expand=True)
            self.log_text.see("end")
        else:
            self.details_lbl.config(text="▸  Show technical details")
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
        self.start_hint.config(text=f"Takes about {mins} minutes. Please don't use the PC meanwhile. The screen may flicker or "
                                    "go black for a second – that is normal and part of the test.")

    # ------------------------------------------------------------------ status (one plain line)
    def refresh_status(self):
        def check():
            gpu = detect_radeon_gpu_name()
            if "Radeon" not in gpu:
                st = (LED_BAD, "No AMD Radeon graphics card found")
            elif not is_admin():
                st = (LED_BAD, "Please start the tuner as administrator (right-click → Run as administrator)")
            elif not os.path.exists(BRIDGE_EXE):
                st = (LED_BAD, "Files are missing – please download the tuner again")
            elif not smart_engine.tool_path(WORK_DIR):
                st = (LED_WARN, f"Ready · {gpu} (test engine missing – slower classic test)")
            else:
                st = (LED_OK, f"Ready · {gpu}")
            self.root.after(0, lambda: self._apply_status(st))
        threading.Thread(target=check, daemon=True).start()

    def _apply_status(self, st):
        color, text = st
        led, lbl = self.leds["gpu"]
        led.set(color)
        lbl.config(text=text, fg=TEXT if color == LED_BAD else MUTED)
        self.status_ok = color != LED_BAD
        if color == LED_BAD:
            self.set_headline("Can't start yet", text)

    # ------------------------------------------------------------------ interaction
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
            b.config(bg=SURFACE if on else SUNKEN, fg=ACCENT if on else MUTED, font=F_BODY_B if on else F_BODY)
        self.goal_hint.config(text=next(h for k, _n, h in GOALS if k == key))
        if hasattr(self, "start_hint"):
            self.update_start_hint()

    def select_preset(self, key):
        if self.is_running:
            return
        self.preset = key
        for k, b in self.preset_btns.items():
            on = k == key
            b.config(bg=SURFACE if on else SUNKEN, fg=ACCENT if on else MUTED, font=F_BODY_B if on else F_BODY)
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
            b.config(bg=SURFACE if on else SUNKEN, fg=ACCENT if on else MUTED, font=("Segoe UI Semibold", 9) if on else F_SMALL)
        for w in self.pl_detail.winfo_children():
            w.destroy()
        if mode == "off":
            tk.Label(self.pl_detail, text="The power limit stays as it is.", font=F_SMALL, fg=MUTED, bg=SURFACE,
                     anchor="w").pack(fill="x")
        elif mode == "auto":
            tk.Label(self.pl_detail, text="Chosen automatically from your answer to question 1.",
                     font=F_SMALL, fg=MUTED, bg=SURFACE, anchor="w").pack(fill="x")
        else:
            row = tk.Frame(self.pl_detail, bg=SURFACE)
            row.pack(fill="x")
            for txt, step in (("–", -1), ("+", 1)):
                tk.Button(row, text=txt, font=("Segoe UI", 11, "bold"), fg=TEXT, bg=RAISED, activebackground=SUNKEN,
                          relief="flat", bd=0, width=3, cursor="hand2", highlightthickness=1, highlightbackground=LINE,
                          command=lambda s=step: self.bump_power(s)).pack(side="left" if step < 0 else "right")
                if step < 0:
                    self.pl_label = tk.Label(row, font=("Bahnschrift", 13, "bold"), fg=TEXT, bg=SURFACE)
                    self.pl_label.pack(side="left", expand=True)
            self.bump_power(0)

    def bump_power(self, step):
        if self.is_running:
            return
        self.power_limit = max(PL_MIN, min(PL_MAX, self.power_limit + step))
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
                lbl.config(text=name + " – skipped", fg=FAINT, font=F_SMALL)
            elif active == "completed" or i < idx:
                led.set(LED_OK)
                lbl.config(text=name, fg=TEXT, font=F_SMALL)
            elif i == idx:
                led.set(LED_WARN)
                lbl.config(text=name, fg=ACCENT, font=("Segoe UI Semibold", 9))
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
            return "still testing – extra checks take longer"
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
                self.leds["gpu"][1].config(text=data["gpu_name"])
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
        for t in (self.t_vram, self.t_keepfan, self.t_auto, self.t_cap, self.t_nostock, self.t_vramonly, self.t_exp):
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
        self.start_btn.config(state="normal", text="Stop", command=self.stop_tuning, bg=LED_BAD, activebackground="#C22B30", fg="#FFFFFF")
        self.info_card.pack_forget()
        self.log_text.config(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.config(state="disabled")
        opts = dict(goal_mode=self.goal, safety_mode=self.preset, fast_timing=self.t_fast.get(),
                    vram_oc=self.t_vram.get(), power_mode=self.power_mode,
                    power_limit=self.power_limit if self.power_mode == "manual" else 0, autostart=self.t_auto.get(), keep_fan=self.t_keepfan.get(),
                    use_clock_cap=self.t_cap.get(), boost_limit_stock=self.t_nostock.get(), vram_only_min=self._vram_only_minutes())

        def worker():
            self.tuner = RDNA4AutoTuner(log_callback=self.append_log, telemetry_callback=self.on_telemetry, experimental_rdna23=self.t_exp.get(), **opts)
            ok = self.tuner.run()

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
                    self.start_btn.config(state="normal", text="Run again", command=self.start_tuning, bg=ACCENT, activebackground=ACCENT_HI, fg="#FFFFFF")
                    self.share_row.pack(fill="x", pady=(0, 8), after=self.start_hint)
                    self.show_result()
                else:
                    self.set_phase(None)
                    self.start_btn.config(state="normal", text="Start", command=self.start_tuning, bg=ACCENT, activebackground=ACCENT_HI, fg="#FFFFFF")
                    stopped = self.tuner is not None and self.tuner.stop_event.is_set()
                    self.set_headline("Stopped – factory settings" if stopped else "No safe setting found – factory settings",
                                      "Nothing was changed on your card." if stopped else
                                      "Your card is back at factory values. Open \"Show technical details\" to see why.")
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
        win.title("Before tuning")
        win.configure(bg=SURFACE)
        win.transient(self.root)
        win.grab_set()
        tk.Label(win, text="Close these programs for precise results?", font=F_HEAD, fg=TEXT, bg=SURFACE, anchor="w").pack(fill="x", padx=18, pady=(16, 4))
        tk.Label(win, text="They use the GPU or fight over its settings. Save your work in them first.", font=F_SMALL, fg=MUTED,
                 bg=SURFACE, anchor="w", justify="left").pack(fill="x", padx=18, pady=(0, 8))
        vars_ = []
        for e in items:
            v = tk.BooleanVar(value=True)
            txt = f"{e['name']}  –  {e['reason']}" + (f"  ({e['vram_mb']} MB VRAM)" if e["vram_mb"] else "")
            tk.Checkbutton(win, text=txt, variable=v, font=F_SMALL, fg=TEXT, bg=SURFACE, activebackground=SURFACE,
                           anchor="w", justify="left", wraplength=520).pack(fill="x", padx=18)
            vars_.append((v, e))
        result = {"go": False}

        def do(close_them):
            if close_them:
                sel = [e for v, e in vars_ if v.get()]
                left = preflight.close(sel) if sel else []
                if left and messagebox.askyesno("Still running", "Still running: " + ", ".join(left) +
                                                "\n\nForce-close them? Unsaved work will be lost.", parent=win):
                    left = preflight.close([e for e in sel if e["name"] in left], force=True)
                if left:
                    self.write_log("[Pre-flight] Still running: " + ", ".join(left))
                else:
                    self.write_log("[Pre-flight] Interfering programs closed.")
            result["go"] = True
            win.destroy()

        row = tk.Frame(win, bg=SURFACE)
        row.pack(fill="x", padx=18, pady=14)
        self.button(row, "Close selected & start", lambda: do(True), primary=True).pack(side="left", fill="x", expand=True, padx=(0, 4))
        self.button(row, "Start anyway", lambda: do(False)).pack(side="left", fill="x", expand=True, padx=4)
        self.button(row, "Cancel", win.destroy).pack(side="left", fill="x", expand=True, padx=(4, 0))
        self.root.wait_window(win)
        return result["go"]

    def show_result(self, r=None, st=None, last=False):
        if r is None:
            r = getattr(self.tuner, "result_plain", None) or {}
        if st is None:
            st = getattr(self.tuner, "state", {}) or {}
        p0, p1 = r.get("pwr0") or 0, r.get("pwr1") or 0
        saved = int(round(p0 - p1)) if p0 and p1 else 0
        if saved > 2:
            title = f"Done – your card now uses {saved} W less"
            pct = f" ({saved / p0 * 100:.0f} % less)" if p0 else ""
            sub = f"Power under full load {int(p0)} W → {int(p1)} W{pct}, with the same or higher speed."
        else:
            title = "Done – your card is tuned"
            sub = "The tested settings are active."
        if last:
            title = title.replace("Done – ", "Your result – ")
            sub = f"Last run {r.get('date', '')}. " + sub
        self.set_headline(title, sub)
        lines = [f"Voltage: {r.get('uv', '?')} mV below factory"]
        base_v = int(st.get("base_vram_mhz") or 0)
        if r.get("vram") and int(r["vram"]) != base_v:
            lines.append(f"Graphics memory: {r['vram']} MHz (factory {base_v} MHz)")
        elif r.get("vram"):
            lines.append("Graphics memory: factory clock (a higher clock was not error-free when hot)")
        if st.get("fast_timing_disabled"):
            lines.append("Fast memory timing was switched off – it was not stable when the memory got hot.")
        if r.get("eff_gain"):
            lines.append(f"Work per watt: {r['eff_gain']:+.1f} %")
        lines.append("Tested error-free in game-like, AI-like and memory tests" + (" plus a real AI test." if r.get("ai") else "."))
        lines.append("Applied automatically at every Windows start." if (r.get("autostart", True) if last else self.t_auto.get()) else
                     "Not applied after a restart (\"Apply when Windows starts\" is off).")
        lines.append("If anything ever crashes: press \"Undo\" or simply run the tuner again.")
        self.info_title.config(text="Your result")
        self.info_text.config(text="\n".join(lines))
        self.info_card.pack(fill="x", pady=(10, 0), after=self.metric_grid)
        self.lastline.config(text="")

    def stop_tuning(self):
        if not self.is_running or not self.tuner:
            return
        self.start_btn.config(state="disabled", text="Stopping…", bg=SUNKEN, fg=MUTED)
        self.set_headline("Stopping…", "Finishing the current step and putting the card back to factory values.")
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
        self.set_headline(self.headline.cget("text"), "Result copied – paste it anywhere (Reddit, Discord, forum).")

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
        self.start_btn.config(state="normal", text="Stop VRAM test", command=self.vram_stop.set, bg=LED_BAD, activebackground="#C22B30", fg="#FFFFFF")

        def worker():
            t = RDNA4AutoTuner(log_callback=self.append_log, telemetry_callback=self.on_telemetry)
            smart_engine.manual_vram_test(WORK_DIR, minutes, self.append_log, t.smart_driver_reset_since, self.vram_stop)

            def finish():
                self.lock(False)
                self.start_btn.config(state="normal", text="Start tuning", command=self.start_tuning, bg=ACCENT, activebackground=ACCENT_HI, fg="#FFFFFF")
            self.root.after(0, finish)
        threading.Thread(target=worker, daemon=True).start()

    def reset_to_factory(self):
        if self.is_running:
            return
        try:
            subprocess.run([BRIDGE_EXE, "--reset"], capture_output=True, timeout=8, creationflags=CREATE_NO_WINDOW)
            for task in ("RDNA4_SweetSpot_AutoApply", "RX9070XT_SweetSpot_AutoApply"):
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
            self.write_log("[OK] GPU reset to factory values. Logon tasks removed.")
            self.set_headline("Back to factory settings", "Your card runs exactly as it came from the factory. Nothing is applied at Windows start.")
        except Exception as e:
            self.write_log(f"[ERROR] Reset failed: {e}")

    def open_debug_log(self):
        if os.path.exists(LOG_FILE):
            subprocess.Popen(["notepad.exe", LOG_FILE])
        else:
            messagebox.showinfo("Log file", "No tuner_debug.log yet. Start a tuning run first.")


if __name__ == "__main__":
    root = tk.Tk()
    SweetSpotApp(root)
    root.mainloop()
