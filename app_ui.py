"""RDNA 4 Sweet-Spot Tuner – desktop UI (tkinter only, no extra dependencies). Light design, status LEDs."""
import ctypes
import os
import subprocess
import threading
import tkinter as tk
from tkinter import messagebox

from autotuner import (AI_PYTHON_CANDIDATES, AUTO_PL_MAX_LOSS, BRIDGE_EXE, LOG_FILE, RDNA4AutoTuner,
                       detect_radeon_gpu_name, is_admin)

# ---------------------------------------------------------------- design tokens (same family as AI Studio)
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

PRESETS = [
    ("rock_solid", "Rock-Solid", "Games + AI. Largest reserve, 5 min AI soak."),
    ("balanced", "Balanced", "AI-verified sweet spot, 3 min AI soak."),
    ("aggressive", "Max Silicon Limit", "Benchmarks. Minimal reserve, 90 s soak."),
]
PHASES = [("baseline", "Baseline"), ("undervolt", "Undervolt"), ("vram", "VRAM"), ("power", "Power limit"),
          ("ai_hardening", "Hardening"), ("completed", "Applied")]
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


class Toggle(tk.Canvas):
    """Pill switch. .get() -> bool, .set_enabled(bool)"""

    def __init__(self, parent, value=False, command=None, bg=SURFACE):
        super().__init__(parent, width=40, height=22, bg=bg, highlightthickness=0, cursor="hand2")
        self.value, self.command, self.enabled = bool(value), command, True
        self.bind("<Button-1>", self._click)
        self._draw()

    def _draw(self):
        self.delete("all")
        track = (ACCENT if self.value else LINE) if self.enabled else SUNKEN
        self.create_oval(1, 1, 21, 21, fill=track, outline=track)
        self.create_oval(19, 1, 39, 21, fill=track, outline=track)
        self.create_rectangle(11, 1, 29, 21, fill=track, outline=track)
        x = 20 if self.value else 3
        self.create_oval(x, 4, x + 15, 19, fill="#FFFFFF", outline="")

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


class SweetSpotApp:
    def __init__(self, root):
        self.root = root
        root.title("RDNA 4 Sweet-Spot Tuner")
        root.geometry("1200x880")
        root.minsize(1080, 840)
        root.configure(bg=CANVAS)
        light_titlebar(root)
        self.is_running = False
        self.tuner = None
        self.preset = "rock_solid"
        self.power_mode = "auto"
        self.power_limit = -10
        self.skipped = set()
        self.build()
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
                            wraplength=300 - indent)
        hint_lbl.pack(fill="x")
        t.labels = (title_lbl, hint_lbl)
        return t

    def button(self, parent, text, cmd, primary=False):
        b = tk.Button(parent, text=text, command=cmd, relief="flat", bd=0, cursor="hand2",
                      font=("Bahnschrift", 13, "bold") if primary else F_BODY,
                      fg="#FFFFFF" if primary else TEXT, bg=ACCENT if primary else SURFACE,
                      activebackground=ACCENT_HI if primary else RAISED, activeforeground="#FFFFFF" if primary else TEXT,
                      highlightthickness=0 if primary else 1, highlightbackground=LINE, pady=9)
        return b

    # ------------------------------------------------------------------ layout
    def build(self):
        head = tk.Frame(self.root, bg=CANVAS)
        head.pack(fill="x", padx=22, pady=(16, 10))
        tk.Label(head, text="RDNA 4 Sweet-Spot Tuner", font=F_TITLE, fg=TEXT, bg=CANVAS).pack(side="left")
        self.status_box = tk.Frame(head, bg=CANVAS)
        self.status_box.pack(side="right")
        self.leds = {}
        for key, label in (("gpu", detect_radeon_gpu_name()), ("admin", "Administrator"), ("bridge", "ADLX bridge"),
                           ("soak", "AI soak")):
            f = tk.Frame(self.status_box, bg=CANVAS)
            f.pack(side="left", padx=(14, 0))
            led = Led(f, bg=CANVAS)
            led.pack(side="left")
            lbl = tk.Label(f, text=label, font=F_SMALL, fg=MUTED, bg=CANVAS)
            lbl.pack(side="left", padx=(3, 0))
            self.leds[key] = (led, lbl)

        body = tk.Frame(self.root, bg=CANVAS)
        body.pack(fill="both", expand=True, padx=22, pady=(0, 18))
        left = tk.Frame(body, bg=CANVAS, width=390)
        left.pack(side="left", fill="y")
        left.pack_propagate(False)
        right = tk.Frame(body, bg=CANVAS)
        right.pack(side="left", fill="both", expand=True, padx=(16, 0))

        # --- 1. preset
        pc = self.card(left, "Stability", fill="x")
        seg = tk.Frame(pc, bg=SUNKEN)
        seg.pack(fill="x", padx=16, pady=(10, 4))
        self.preset_btns = {}
        for key, name, _hint in PRESETS:
            b = tk.Label(seg, text=name, font=F_BODY, fg=MUTED, bg=SUNKEN, pady=6, cursor="hand2")
            b.pack(side="left", fill="x", expand=True, padx=2, pady=2)
            b.bind("<Button-1>", lambda _e, k=key: self.select_preset(k))
            self.preset_btns[key] = b
        self.preset_hint = tk.Label(pc, font=F_SMALL, fg=MUTED, bg=SURFACE, anchor="w")
        self.preset_hint.pack(fill="x", padx=16, pady=(0, 10))

        # --- 2. what to tune
        tc = self.card(left, "What to tune", fill="x", pady=(8, 0))
        uv = tk.Frame(tc, bg=SURFACE)
        uv.pack(fill="x", padx=16, pady=(8, 5))
        tk.Label(uv, text="always", font=F_SMALL, fg=ACCENT, bg=ACCENT_SOFT, padx=6).pack(side="right")
        tk.Label(uv, text="Core voltage (undervolt)", font=F_BODY_B, fg=TEXT, bg=SURFACE, anchor="w").pack(fill="x")
        tk.Label(uv, text="Lowest stable voltage offset, 1 mV precision.", font=F_SMALL, fg=MUTED, bg=SURFACE,
                 anchor="w").pack(fill="x")
        self.t_vram = self.option(tc, "VRAM overclock", "Higher GDDR6 clock while bandwidth still scales. "
                                  "Off = voltage only.", True, self.on_vram_toggle)
        self.t_fast = self.option(tc, "Fast VRAM timing", "Some cards crash in games with it.", False, indent=14)

        # power limit
        pl = tk.Frame(tc, bg=SURFACE)
        pl.pack(fill="x", padx=16, pady=(8, 2))
        tk.Label(pl, text="Power limit", font=F_BODY_B, fg=TEXT, bg=SURFACE, anchor="w").pack(fill="x")
        seg2 = tk.Frame(pl, bg=SUNKEN)
        seg2.pack(fill="x", pady=(5, 0))
        self.pl_btns = {}
        for key, name in (("off", "Off"), ("manual", "Manual"), ("auto", "Auto")):
            b = tk.Label(seg2, text=name, font=F_BODY, fg=MUTED, bg=SUNKEN, pady=5, cursor="hand2")
            b.pack(side="left", fill="x", expand=True, padx=2, pady=2)
            b.bind("<Button-1>", lambda _e, k=key: self.select_power(k))
            self.pl_btns[key] = b
        self.pl_detail = tk.Frame(tc, bg=SURFACE)
        self.pl_detail.pack(fill="x", padx=16, pady=(5, 10))
        self.select_power(self.power_mode)

        # --- 3. after tuning
        ac = self.card(left, "After tuning", fill="x", pady=(8, 0))
        self.t_keepfan = self.option(ac, "Keep my fan curve", "Your Adrenalin fan curve is restored afterwards.", True)
        self.t_auto = self.option(ac, "Apply at Windows logon", "With crash-reboot protection.", True)
        self.t_fan = self.option(ac, "Log fan speed", "Writes telemetry_log.csv.", False)
        tk.Frame(ac, bg=SURFACE, height=4).pack()

        # --- actions
        self.start_btn = self.button(left, "Start tuning", self.start_tuning, primary=True)
        self.start_btn.pack(fill="x", pady=(12, 8), ipady=4)
        row = tk.Frame(left, bg=CANVAS)
        row.pack(fill="x")
        self.button(row, "Reset to factory", self.reset_to_factory).pack(side="left", fill="x", expand=True, padx=(0, 4))
        self.button(row, "Open log file", self.open_debug_log).pack(side="left", fill="x", expand=True, padx=(4, 0))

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

        # --- phase stepper
        ph = tk.Frame(right, bg=SURFACE, highlightbackground=LINE, highlightthickness=1)
        ph.pack(fill="x", pady=(2, 10))
        self.phase_w = {}
        for i, (key, label) in enumerate(PHASES):
            f = tk.Frame(ph, bg=SURFACE)
            f.grid(row=0, column=i, sticky="ew", padx=4, pady=9)
            ph.columnconfigure(i, weight=1, uniform="p")
            led = Led(f, bg=SURFACE, size=14)
            led.pack(side="left", padx=(8, 4))
            lbl = tk.Label(f, text=label, font=F_SMALL, fg=FAINT, bg=SURFACE)
            lbl.pack(side="left")
            self.phase_w[key] = (led, lbl, label)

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
        self.write_log("Close games and other AI programs (including AI Studio), choose what to tune and press Start tuning.")
        self.write_log("The screen may go black for a moment while the tuner looks for the limit - that is expected.")
        self.select_preset(self.preset)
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
            b.config(bg=SURFACE if on else SUNKEN, fg=ACCENT if on else MUTED, font=F_BODY_B if on else F_BODY)
        for w in self.pl_detail.winfo_children():
            w.destroy()
        if mode == "off":
            tk.Label(self.pl_detail, text="Driver default (0 %) - not changed.", font=F_SMALL, fg=MUTED, bg=SURFACE,
                     anchor="w").pack(fill="x")
        elif mode == "auto":
            tk.Label(self.pl_detail, text=f"Finds the lowest limit that keeps at least {100 - AUTO_PL_MAX_LOSS * 100:.0f} % "
                     "of the compute speed - cooler, quieter, less power. Adds about 1-2 min.",
                     font=F_SMALL, fg=MUTED, bg=SURFACE, anchor="w", justify="left", wraplength=340).pack(fill="x")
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
            tk.Label(self.pl_detail, text=f"Range {PL_MIN} % to +{PL_MAX} % (the driver may allow less).",
                     font=F_SMALL, fg=MUTED, bg=SURFACE, anchor="w").pack(fill="x", pady=(4, 0))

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

    def on_telemetry(self, data):
        def _update():
            m = self.metric
            if data.get("gpu_name"):
                self.leds["gpu"][1].config(text=data["gpu_name"])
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
        self.start_btn.config(state="disabled", text="Tuning in progress …", bg=SUNKEN, fg=MUTED)
        self.log_text.config(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.config(state="disabled")
        opts = dict(safety_mode=self.preset, fast_timing=self.t_fast.get(), vram_oc=self.t_vram.get(),
                    power_mode=self.power_mode, power_limit=self.power_limit if self.power_mode == "manual" else 0,
                    log_fan=self.t_fan.get(), autostart=self.t_auto.get(), keep_fan=self.t_keepfan.get())

        def worker():
            self.tuner = RDNA4AutoTuner(log_callback=self.append_log, telemetry_callback=self.on_telemetry, **opts)
            ok = self.tuner.run()

            def finish():
                self.lock(False)
                if ok:
                    self.set_phase("completed")
                    self.start_btn.config(state="normal", text="Sweet spot applied – run again", bg=ACCENT, fg="#FFFFFF")
                else:
                    self.start_btn.config(state="normal", text="Try again", bg=ACCENT, fg="#FFFFFF")
            self.root.after(0, finish)

        threading.Thread(target=worker, daemon=True).start()

    def reset_to_factory(self):
        if self.is_running:
            return
        try:
            subprocess.run([BRIDGE_EXE, "--reset"], capture_output=True, timeout=8)
            for task in ("RDNA4_SweetSpot_AutoApply", "RX9070XT_SweetSpot_AutoApply"):
                subprocess.run(f'schtasks /Delete /TN "{task}" /F', shell=True, capture_output=True)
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
