import time
"""RDNA 4 Sweet-Spot Tuner v3.4.1 – desktop UI (tkinter only, no extra dependencies)."""
import ctypes
import os
import subprocess
import threading
import tkinter as tk
import urllib.parse
import webbrowser
from tkinter import messagebox

from autotuner import (AI_PYTHON_CANDIDATES, BRIDGE_EXE, LOG_FILE, RDNA4AutoTuner,
                       detect_radeon_gpu_name, is_admin)

CREATE_NO_WINDOW = 0x08000000

APP_NAME = "RDNA 4 Sweet-Spot Tuner"
APP_VERSION = "v3.4.1"
APP_AUTHOR = "Patrik Mozejko (SpawnItems)"
APP_COPYRIGHT = "© 2026 Patrik Mozejko · MIT License"
GITLAB_REPO_URL = "https://gitlab.com/spawnitems-group/rdna4-sweetspot-tuner"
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
    ("gamer", "Gamer", "Max FPS & benchmarks. Auto-PL tests 0 % to +10 %."),
    ("balanced", "Balanced", "Full performance, less waste. Auto-PL down to -10 % (max 1 % loss)."),
    ("efficiency", "Efficiency", "Cool & quiet. Auto-PL down to -20 % (max 2 % loss)."),
]
PRESETS = [
    ("rock_solid", "Safe", "Rock-solid for games + AI. Largest voltage reserve, 5 min soak."),
    ("balanced", "Standard", "Recommended daily sweet spot, 3 min soak."),
    ("aggressive", "Push", "Near silicon limit for benchmarks. Minimal reserve, 90 s soak."),
]
PHASES = [("baseline", "Baseline"), ("undervolt", "Undervolt"), ("vram", "VRAM"), ("power", "Power limit"),
          ("ai_hardening", "Hardening"), ("completed", "Applied")]
PHASE_PROGRESS = {"baseline": 0.08, "undervolt": 0.28, "vram": 0.50, "power": 0.68, "ai_hardening": 0.85, "completed": 1.0}
TILES = [("uv_mv", "Voltage offset"), ("vram_mhz", "VRAM clock"), ("gfx_mhz", "Core clock"), ("hotspot_c", "Hotspot"),
         ("power_w", "Board power"), ("fan_rpm", "Fan"), ("gflops", "Compute"), ("eff", "Efficiency")]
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

    _IMG_CACHE = {}

    def __init__(self, parent, value=False, command=None, bg=SURFACE):
        super().__init__(parent, width=34, height=18, bg=bg, highlightthickness=0, cursor="hand2")
        self.value, self.command, self.enabled, self._bg = bool(value), command, True, bg
        self._photo = None
        self.bind("<Button-1>", self._click)
        self._draw()

    @classmethod
    def _render_aa(cls, value, enabled, bg):
        key = (value, enabled, bg)
        if key in cls._IMG_CACHE:
            return cls._IMG_CACHE[key]
        from PIL import Image, ImageDraw, ImageTk
        scale = 4
        w, h = 34 * scale, 18 * scale
        img = Image.new("RGBA", (w, h), bg)
        draw = ImageDraw.Draw(img)
        track = (ACCENT if value else LINE) if enabled else SUNKEN
        r = (h - 4) // 2
        draw.rounded_rectangle([2, 2, w - 3, h - 3], radius=r, fill=track)
        pad = 3 * scale
        d = h - 2 * pad
        x0 = (w - pad - d) if value else pad
        draw.ellipse([x0, pad, x0 + d, pad + d], fill="#FFFFFF")
        img = img.resize((34, 18), Image.Resampling.LANCZOS)
        photo = ImageTk.PhotoImage(img)
        cls._IMG_CACHE[key] = photo
        return photo

    def _draw(self):
        self.delete("all")
        try:
            self._photo = self._render_aa(self.value, self.enabled, self._bg)
            self.create_image(0, 0, anchor="nw", image=self._photo)
        except Exception:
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
        root.geometry("1200x870")
        root.minsize(1080, 790)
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
        return tk.Button(parent, text=text, command=cmd, relief="flat", bd=0, cursor="hand2",
                         font=("Bahnschrift", 13, "bold") if primary else F_BODY,
                         fg="#FFFFFF" if primary else TEXT, bg=ACCENT if primary else SURFACE,
                         activebackground=ACCENT_HI if primary else RAISED, activeforeground="#FFFFFF" if primary else TEXT,
                         highlightthickness=0 if primary else 1, highlightbackground=LINE, pady=9)

    # ------------------------------------------------------------------ layout
    def build(self):
        head = tk.Frame(self.root, bg=CANVAS)
        head.pack(fill="x", padx=22, pady=(16, 10))
        SpawnItemsLogo(head, size=26, bg=CANVAS).pack(side="left", padx=(0, 8))
        tk.Label(head, text=f"{APP_NAME} {APP_VERSION}", font=("Bahnschrift SemiBold Condensed", 20, "bold"), fg=TEXT, bg=CANVAS).pack(side="left")
        self.status_box = tk.Frame(head, bg=CANVAS)
        self.status_box.pack(side="right")
        self.leds = {}
        for key, label in (("gpu", "Detecting GPU…"), ("admin", "Administrator"), ("bridge", "ADLX bridge"),
                           ("soak", "AI soak")):
            f = tk.Frame(self.status_box, bg=CANVAS)
            f.pack(side="left", padx=(14, 0))
            led = Led(f, bg=CANVAS)
            led.pack(side="left")
            lbl = tk.Label(f, text=label, font=F_SMALL, fg=MUTED, bg=CANVAS)
            lbl.pack(side="left", padx=(3, 0))
            self.leds[key] = (led, lbl)

        body = tk.Frame(self.root, bg=CANVAS)
        body.pack(fill="both", expand=True, padx=22, pady=(0, 8))
        left = tk.Frame(body, bg=CANVAS, width=390)
        left.pack(side="left", fill="y")
        left.pack_propagate(False)
        right = tk.Frame(body, bg=CANVAS)
        right.pack(side="left", fill="both", expand=True, padx=(16, 0))

        # --- 1. Goal (Gamer / Balanced / Efficiency)
        gc = self.card(left, "Goal", fill="x")
        seg_g = tk.Frame(gc, bg=SUNKEN)
        seg_g.pack(fill="x", padx=16, pady=(10, 4))
        self.goal_btns = {}
        for key, name, _hint in GOALS:
            b = tk.Label(seg_g, text=name, font=F_BODY, fg=MUTED, bg=SUNKEN, pady=7, cursor="hand2")
            b.pack(side="left", fill="x", expand=True, padx=2, pady=2)
            b.bind("<Button-1>", lambda _e, k=key: self.select_goal(k))
            self.goal_btns[key] = b
        self.goal_hint = tk.Label(gc, font=F_SMALL, fg=MUTED, bg=SURFACE, anchor="w", justify="left", wraplength=350)
        self.goal_hint.pack(fill="x", padx=16, pady=(0, 10))

        # --- 2. Stability (Safe / Standard / Push)
        pc = self.card(left, "Stability", fill="x", pady=(8, 0))
        seg_p = tk.Frame(pc, bg=SUNKEN)
        seg_p.pack(fill="x", padx=16, pady=(10, 4))
        self.preset_btns = {}
        for key, name, _hint in PRESETS:
            b = tk.Label(seg_p, text=name, font=F_BODY, fg=MUTED, bg=SUNKEN, pady=7, cursor="hand2")
            b.pack(side="left", fill="x", expand=True, padx=2, pady=2)
            b.bind("<Button-1>", lambda _e, k=key: self.select_preset(k))
            self.preset_btns[key] = b
        self.preset_hint = tk.Label(pc, font=F_SMALL, fg=MUTED, bg=SURFACE, anchor="w", justify="left", wraplength=350)
        self.preset_hint.pack(fill="x", padx=16, pady=(0, 10))

        # --- 3. Collapsible Advanced settings
        self.adv_card = self.card(left, fill="x", pady=(8, 0))
        self.adv_hdr = tk.Frame(self.adv_card, bg=SURFACE, cursor="hand2")
        self.adv_hdr.pack(fill="x", padx=16, pady=10)
        self.adv_lbl = tk.Label(self.adv_hdr, text="▸  Advanced settings", font=F_HEAD, fg=MUTED, bg=SURFACE, anchor="w")
        self.adv_lbl.pack(side="left")
        self.adv_summary = tk.Label(self.adv_hdr, text="VRAM OC · Auto-PL · Autostart", font=F_SMALL, fg=FAINT, bg=SURFACE)
        self.adv_summary.pack(side="right")
        for w in (self.adv_hdr, self.adv_lbl, self.adv_summary):
            w.bind("<Button-1>", lambda _e: self.toggle_advanced())

        self.adv_body = tk.Frame(self.adv_card, bg=SURFACE)
        self.t_vram = self.option(self.adv_body, "VRAM overclock", "Higher GDDR6 clock while bandwidth scales.", True, self.on_vram_toggle)
        self.t_fast = self.option(self.adv_body, "Fast VRAM timing", "Some cards crash in games with it.", False, indent=14)

        pl = tk.Frame(self.adv_body, bg=SURFACE)
        pl.pack(fill="x", padx=16, pady=(6, 2))
        tk.Label(pl, text="Power limit override", font=F_BODY_B, fg=TEXT, bg=SURFACE, anchor="w").pack(fill="x")
        seg2 = tk.Frame(pl, bg=SUNKEN)
        seg2.pack(fill="x", pady=(4, 0))
        self.pl_btns = {}
        for key, name in (("auto", "Auto (Goal)"), ("off", "Off (0 %)"), ("manual", "Manual")):
            b = tk.Label(seg2, text=name, font=F_SMALL, fg=MUTED, bg=SUNKEN, pady=5, cursor="hand2")
            b.pack(side="left", fill="x", expand=True, padx=2, pady=2)
            b.bind("<Button-1>", lambda _e, k=key: self.select_power(k))
            self.pl_btns[key] = b
        self.pl_detail = tk.Frame(self.adv_body, bg=SURFACE)
        self.pl_detail.pack(fill="x", padx=16, pady=(4, 6))

        self.t_keepfan = self.option(self.adv_body, "Keep my fan curve", "Restore your Adrenalin fan curve afterwards.", True)
        self.t_auto = self.option(self.adv_body, "Apply at Windows logon", "With crash-reboot Canary protection.", True)
        self.t_fan = self.option(self.adv_body, "Log fan speed", "Writes telemetry_log.csv.", False)
        self.t_exp = self.option(self.adv_body, "Experimental: RX 6000 / 7000", "RDNA 2/3 absolute mV & % ECC guards.", False)
        tk.Frame(self.adv_body, bg=SURFACE, height=6).pack()

        # --- actions
        self.start_btn = self.button(left, "Start tuning", self.start_tuning, primary=True)
        self.start_btn.pack(fill="x", pady=(12, 8), ipady=4)
        row = tk.Frame(left, bg=CANVAS)
        row.pack(fill="x")
        self.button(row, "Reset to factory", self.reset_to_factory).pack(side="left", fill="x", expand=True, padx=(0, 4))
        self.button(row, "Open log file", self.open_debug_log).pack(side="left", fill="x", expand=True, padx=(4, 0))
        self.share_row = tk.Frame(left, bg=CANVAS)
        self.btn_share_gl = self.button(self.share_row, "Share on GitLab", self.share_gitlab)
        self.btn_share_gl.pack(side="left", fill="x", expand=True, padx=(0, 4))
        self.btn_copy_rd = self.button(self.share_row, "Copy for Reddit", self.copy_reddit)
        self.btn_copy_rd.pack(side="left", fill="x", expand=True, padx=(4, 0))

        # --- live values
        grid = tk.Frame(right, bg=CANVAS)
        grid.pack(fill="x")
        self.metric = {}
        for i, (key, label) in enumerate(TILES):
            cell = tk.Frame(grid, bg=SURFACE, highlightbackground=LINE, highlightthickness=1)
            cell.grid(row=i // 4, column=i % 4, sticky="nsew", padx=(0 if i % 4 == 0 else 8, 0), pady=(0, 8))
            grid.columnconfigure(i % 4, weight=1, uniform="t")
            tk.Label(cell, text=label, font=F_SMALL, fg=MUTED, bg=SURFACE, anchor="w").pack(fill="x", padx=12, pady=(9, 0))
            var = tk.StringVar(value="–")
            tk.Label(cell, textvariable=var, font=F_VALUE, fg=TEXT, bg=SURFACE, anchor="w").pack(fill="x", padx=12, pady=(0, 10))
            self.metric[key] = var

        # --- phase stepper + Apple-style rounded progress bar
        ph_card = tk.Frame(right, bg=SURFACE, highlightbackground=LINE, highlightthickness=1)
        ph_card.pack(fill="x", pady=(2, 10))
        ph = tk.Frame(ph_card, bg=SURFACE)
        ph.pack(fill="x")
        self.phase_w = {}
        for i, (key, label) in enumerate(PHASES):
            f = tk.Frame(ph, bg=SURFACE)
            f.grid(row=0, column=i, sticky="ew", padx=4, pady=(9, 4))
            ph.columnconfigure(i, weight=1, uniform="p")
            led = Led(f, bg=SURFACE, size=14)
            led.pack(side="left", padx=(8, 4))
            lbl = tk.Label(f, text=label, font=F_SMALL, fg=FAINT, bg=SURFACE)
            lbl.pack(side="left")
            self.phase_w[key] = (led, lbl, label)

        pb_row = tk.Frame(ph_card, bg=SURFACE)
        pb_row.pack(fill="x", padx=12, pady=(2, 10))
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
        self._prog_est_sec = 240.0
        self._prog_timer_id = None

        # --- log
        lc = tk.Frame(right, bg=LOG_BG, highlightbackground=LINE, highlightthickness=1)
        lc.pack(fill="both", expand=True)
        sb = tk.Scrollbar(lc, relief="flat", bd=0, troughcolor=LOG_BG)
        sb.pack(side="right", fill="y")
        self.log_text = tk.Text(lc, bg=LOG_BG, fg="#2B3138", font=F_MONO, relief="flat", bd=0, wrap="word",
                                padx=14, pady=12, state="disabled", yscrollcommand=sb.set, insertbackground=TEXT,
                                selectbackground=ACCENT_SOFT, selectforeground=TEXT, spacing1=1, spacing3=1)
        self.log_text.pack(fill="both", expand=True)
        sb.config(command=self.log_text.yview)
        for tag, color in (("ok", "#11804A"), ("err", "#B42318"), ("warn", "#8A5A00"), ("tele", "#2F5FA8"), ("hdr", TEXT)):
            self.log_text.tag_config(tag, foreground=color)

        # --- footer
        _foot = tk.Frame(self.root, bg=CANVAS)
        _foot.pack(fill="x", padx=18, pady=(0, 8))
        tk.Label(_foot, text=f"SpawnItems  ·  {APP_NAME} {APP_VERSION}  ·  {APP_COPYRIGHT}",
                 font=("Segoe UI", 8), fg=FAINT, bg=CANVAS).pack(side="left")
        _kofi = tk.Label(_foot, text="☕ Buy me a coffee",
                         font=("Segoe UI", 8, "bold"), fg=MUTED, bg=CANVAS, cursor="hand2")
        _kofi.pack(side="right")
        _kofi.bind("<Button-1>", lambda _e: webbrowser.open(KOFI_URL))
        _kofi.bind("<Enter>", lambda _e: _kofi.configure(fg=ACCENT))
        _kofi.bind("<Leave>", lambda _e: _kofi.configure(fg=MUTED))

        self.write_log("Pick your Goal (Gamer / Balanced / Efficiency) and Stability, then press Start tuning.")
        self.write_log("The screen may go black for a moment while the tuner looks for the limit - that is expected.")
        self.write_log("Supported: RDNA 4 (RX 9000) · Experimental: RDNA 2/3 (RX 6000 / 7000 via Advanced settings).")
        self.select_goal(self.goal)
        self.select_preset(self.preset)
        self.select_power(self.power_mode)
        self.set_phase(None)

    # ------------------------------------------------------------------ status LEDs
    def refresh_status(self):
        def check():
            gpu = detect_radeon_gpu_name()
            st = {
                "gpu": (LED_OK if "Radeon" in gpu else LED_BAD, gpu if "Radeon" in gpu else "No RDNA 4 GPU found"),
                "admin": (LED_OK, "Administrator") if is_admin() else (LED_BAD, "Not administrator"),
                "bridge": (LED_OK, "ADLX bridge") if os.path.exists(BRIDGE_EXE) else (LED_BAD, "ADLX bridge missing"),
                "soak": (LED_OK, "AI soak ready") if any(p and os.path.exists(p) for p in AI_PYTHON_CANDIDATES)
                else (LED_OFF, "Built-in soak"),
            }
            self.root.after(0, lambda: self._apply_status(st))
        threading.Thread(target=check, daemon=True).start()

    def _apply_status(self, st):
        for key, (color, text) in st.items():
            led, lbl = self.leds[key]
            led.set(color)
            lbl.config(text=text, fg=TEXT if color == LED_BAD else MUTED)

    # ------------------------------------------------------------------ interaction
    def toggle_advanced(self):
        self.adv_open = not self.adv_open
        if self.adv_open:
            self.adv_lbl.config(text="▾  Advanced settings", fg=TEXT)
            self.adv_body.pack(fill="x")
        else:
            self.adv_lbl.config(text="▸  Advanced settings", fg=MUTED)
            self.adv_body.pack_forget()

    def select_goal(self, key):
        if self.is_running:
            return
        self.goal = key
        for k, b in self.goal_btns.items():
            on = k == key
            b.config(bg=SURFACE if on else SUNKEN, fg=ACCENT if on else MUTED, font=F_BODY_B if on else F_BODY)
        self.goal_hint.config(text=next(h for k, _n, h in GOALS if k == key))

    def select_preset(self, key):
        if self.is_running:
            return
        self.preset = key
        for k, b in self.preset_btns.items():
            on = k == key
            b.config(bg=SURFACE if on else SUNKEN, fg=ACCENT if on else MUTED, font=F_BODY_B if on else F_BODY)
        self.preset_hint.config(text=next(h for k, _n, h in PRESETS if k == key))

    def on_vram_toggle(self, on):
        self.t_fast.set_enabled(on)
        for w in self.t_fast.labels:
            w.config(fg=(TEXT if w is self.t_fast.labels[0] else MUTED) if on else FAINT)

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
            tk.Label(self.pl_detail, text="Driver default (0 %) - not changed.", font=F_SMALL, fg=MUTED, bg=SURFACE,
                     anchor="w").pack(fill="x")
        elif mode == "auto":
            tk.Label(self.pl_detail, text="Controlled automatically by your selected Goal above.",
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
            self._disp_prog = 1.0
            self._eta_sec = 0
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
        if sec <= 0:
            return "wrapping up…"
        mins, rem = divmod(int(sec), 60)
        return f"~{mins}m {rem:02d}s" if mins else f"~{rem}s"

    def _start_progress_ticker(self):
        if self._prog_timer_id is not None:
            return
        self._prog_run_start = time.time()

        def _tick():
            self._prog_timer_id = None
            if not self.is_running:
                return
            now = time.time()
            elapsed = max(0.0, now - (self._prog_run_start or now))
            # Sanfter zeitbasierter Vorschub, gedeckelt bei 0.94 (94 %) für variable End-Soaks
            time_cap = min(0.94, 0.03 + 0.91 * (1.0 - pow(2.71828, -elapsed / max(45.0, self._prog_est_sec * 0.65))))
            desired = max(self._target_prog, min(0.94, time_cap))
            step = 0.22 if desired > self._disp_prog else 0.12
            self._disp_prog += (desired - self._disp_prog) * step
            if abs(desired - self._disp_prog) < 0.0008:
                self._disp_prog = desired
            self.progress.set(self._disp_prog)
            pct_int = min(99, max(0, int(round(self._disp_prog * 100))))
            self.progress_pct.config(text=f"{pct_int} %")
            if hasattr(self, "eta_lbl"):
                self.eta_lbl.config(text=self._fmt_eta(self._eta_sec))
            self._prog_timer_id = self.root.after(120, _tick)

        self._prog_timer_id = self.root.after(120, _tick)

    def on_telemetry(self, data):
        def _update():
            m = self.metric
            if data.get("gpu_name"):
                self.leds["gpu"][1].config(text=data["gpu_name"])
            if "progress" in data and data["progress"] is not None:
                p_val = float(data["progress"])
                if p_val < 0.999:
                    p_val = min(0.94, p_val)
                self._target_prog = max(self._target_prog, p_val)
            if "eta_sec" in data and data["eta_sec"] is not None:
                self._eta_sec = int(data["eta_sec"])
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
        self.log_text.see("end")
        self.log_text.config(state="disabled")

    def append_log(self, line):
        self.root.after(0, lambda: self.write_log(line))

    def lock(self, running):
        self.is_running = running
        for t in (self.t_vram, self.t_fan, self.t_keepfan, self.t_auto):
            t.set_enabled(not running)
        self.t_fast.set_enabled(not running and self.t_vram.get())

    def start_tuning(self):
        if self.is_running:
            return
        self.lock(True)
        self.skipped = set() if self.power_mode == "auto" else {"power"}
        self.set_phase("baseline")
        self.share_row.pack_forget()
        self.start_btn.config(state="normal", text="Stop tuning", command=self.stop_tuning, bg=LED_BAD, activebackground="#C22B30", fg="#FFFFFF")
        self.log_text.config(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.config(state="disabled")
        opts = dict(goal_mode=self.goal, safety_mode=self.preset, fast_timing=self.t_fast.get(),
                    vram_oc=self.t_vram.get(), power_mode=self.power_mode,
                    power_limit=self.power_limit if self.power_mode == "manual" else 0,
                    log_fan=self.t_fan.get(), autostart=self.t_auto.get(), keep_fan=self.t_keepfan.get())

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
                    self._disp_prog = 1.0
                    self._eta_sec = 0
                    self.progress.set(1.0)
                    self.progress_pct.config(text="100 %")
                    if hasattr(self, "eta_lbl"):
                        self.eta_lbl.config(text="")
                    self.set_phase("completed")
                    self.start_btn.config(state="normal", text="Sweet spot applied – run again", command=self.start_tuning, bg=ACCENT, activebackground=ACCENT_HI, fg="#FFFFFF")
                    self.share_row.pack(fill="x", pady=(6, 0))
                else:
                    self.set_phase(None)
                    self.start_btn.config(state="normal", text="Start tuning", command=self.start_tuning, bg=ACCENT, activebackground=ACCENT_HI, fg="#FFFFFF")
            self.root.after(0, finish)

        self._disp_prog = 0.0
        self._target_prog = 0.02
        self._eta_sec = None
        self._start_progress_ticker()
        threading.Thread(target=worker, daemon=True).start()

    def stop_tuning(self):
        if not self.is_running or not self.tuner:
            return
        self.start_btn.config(state="disabled", text="Stopping …", bg=SUNKEN, fg=MUTED)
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

    def reset_to_factory(self):
        if self.is_running:
            return
        try:
            subprocess.run([BRIDGE_EXE, "--reset"], capture_output=True, timeout=8, creationflags=CREATE_NO_WINDOW)
            for task in ("RDNA4_SweetSpot_AutoApply", "RX9070XT_SweetSpot_AutoApply"):
                subprocess.run(f'schtasks /Delete /TN "{task}" /F', shell=True, capture_output=True, creationflags=CREATE_NO_WINDOW)
            self.set_phase(None)
            self.write_log("[OK] GPU reset to factory values. Logon tasks removed.")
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
