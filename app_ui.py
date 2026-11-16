"""RDNA 4 Sweet-Spot Tuner – desktop UI (tkinter only, no extra dependencies)."""
import ctypes
import os
import subprocess
import threading
import tkinter as tk
from tkinter import messagebox

from autotuner import BRIDGE_EXE, LOG_FILE, RDNA4AutoTuner, detect_radeon_gpu_name

BG = "#101216"
PANEL = "#171A21"
RAISED = "#1F232D"
LINE = "#2A2F3B"
TEXT = "#ECEEF2"
MUTED = "#8A91A0"
RED = "#E5322D"
RED_HI = "#F0514C"
AMBER = "#F2B258"
MINT = "#5AD1A8"
TERM = "#0B0D11"

F_TITLE = ("Bahnschrift", 20, "bold")
F_HEAD = ("Bahnschrift", 11, "bold")
F_BODY = ("Segoe UI", 10)
F_SMALL = ("Segoe UI", 9)
F_VALUE = ("Bahnschrift", 17, "bold")
F_MONO = ("Consolas", 9)

PRESETS = [
    ("rock_solid", "Rock-Solid", "Games + AI. Largest reserve, 5 min AI soak."),
    ("balanced", "Balanced", "AI-verified sweet spot, 3 min AI soak."),
    ("aggressive", "Max Silicon Limit", "Benchmark runs. Minimal reserve, 90 s soak."),
]
PHASES = [("baseline", "Baseline"), ("undervolt", "Undervolt"), ("vram", "VRAM"),
          ("ai_hardening", "AI hardening"), ("completed", "Applied")]
TILES = [("uv_mv", "Voltage offset"), ("vram_mhz", "VRAM clock"), ("gfx_mhz", "Core clock"), ("hotspot_c", "Hotspot"),
         ("power_w", "Board power"), ("fan_rpm", "Fan"), ("gflops", "Compute"), ("eff", "Efficiency")]


def dark_titlebar(root):
    try:
        root.update()
        hwnd = ctypes.windll.user32.GetParent(root.winfo_id())
        val = ctypes.c_int(1)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(val), ctypes.sizeof(val))
    except Exception:
        pass


class Toggle(tk.Canvas):
    """Pill switch. .get() -> bool"""

    def __init__(self, parent, value=False, command=None, bg=PANEL):
        super().__init__(parent, width=44, height=24, bg=bg, highlightthickness=0, cursor="hand2")
        self.value, self.command, self.enabled = bool(value), command, True
        self.bind("<Button-1>", self._click)
        self._draw()

    def _draw(self):
        self.delete("all")
        track = RED if self.value else LINE
        self.create_oval(1, 2, 21, 22, fill=track, outline=track)
        self.create_oval(23, 2, 43, 22, fill=track, outline=track)
        self.create_rectangle(11, 2, 33, 22, fill=track, outline=track)
        x = 24 if self.value else 4
        self.create_oval(x, 5, x + 14, 19, fill=TEXT if self.value else MUTED, outline="")

    def _click(self, _event=None):
        if not self.enabled:
            return
        self.value = not self.value
        self._draw()
        if self.command:
            self.command(self.value)

    def get(self):
        return self.value


class SweetSpotApp:
    def __init__(self, root):
        self.root = root
        root.title("RDNA 4 Sweet-Spot Tuner")
        root.geometry("1120x840")
        root.minsize(1000, 800)
        root.configure(bg=BG)
        dark_titlebar(root)
        self.is_running = False
        self.tuner = None
        self.preset = "rock_solid"
        self.power_limit = 0
        self.build()

    # ------------------------------------------------------------------ layout
    def card(self, parent, title=None, **pack):
        outer = tk.Frame(parent, bg=PANEL, highlightbackground=LINE, highlightthickness=1)
        outer.pack(**pack)
        if title:
            tk.Label(outer, text=title, font=F_HEAD, fg=MUTED, bg=PANEL, anchor="w").pack(fill="x", padx=16, pady=(12, 4))
        return outer

    def build(self):
        head = tk.Frame(self.root, bg=BG)
        head.pack(fill="x", padx=22, pady=(18, 10))
        tk.Label(head, text="RDNA 4 Sweet-Spot Tuner", font=F_TITLE, fg=TEXT, bg=BG).pack(side="left")
        self.gpu_badge = tk.Label(head, text=detect_radeon_gpu_name(), font=F_BODY, fg=MUTED, bg=BG)
        self.gpu_badge.pack(side="right", pady=(8, 0))

        body = tk.Frame(self.root, bg=BG)
        body.pack(fill="both", expand=True, padx=22, pady=(0, 20))
        left = tk.Frame(body, bg=BG, width=350)
        left.pack(side="left", fill="y")
        left.pack_propagate(False)
        right = tk.Frame(body, bg=BG)
        right.pack(side="left", fill="both", expand=True, padx=(16, 0))

        # --- presets
        pc = self.card(left, "Stability preset", fill="x")
        self.preset_rows = {}
        for key, name, hint in PRESETS:
            row = tk.Frame(pc, bg=PANEL, cursor="hand2", highlightthickness=1, highlightbackground=PANEL)
            row.pack(fill="x", padx=10, pady=3)
            n = tk.Label(row, text=name, font=("Segoe UI", 11, "bold"), fg=TEXT, bg=PANEL, anchor="w")
            n.pack(fill="x", padx=10, pady=(7, 0))
            h = tk.Label(row, text=hint, font=F_SMALL, fg=MUTED, bg=PANEL, anchor="w", justify="left", wraplength=300)
            h.pack(fill="x", padx=10, pady=(0, 7))
            for w in (row, n, h):
                w.bind("<Button-1>", lambda _e, k=key: self.select_preset(k))
            self.preset_rows[key] = (row, n, h)
        tk.Frame(pc, bg=PANEL, height=8).pack()
        self.select_preset(self.preset)

        # --- options
        oc = self.card(left, "Options", fill="x", pady=(12, 0))
        self.t_fast = self.option(oc, "Fast VRAM timing", "Off = driver default timing. Some cards crash in games with fast timing.", False)
        self.t_fan = self.option(oc, "Log fan speed", "Adds fan RPM to the log and writes telemetry_log.csv.", False)
        self.t_keepfan = self.option(oc, "Keep my fan curve", "Saves your Adrenalin fan curve and restores it after tuning and at logon.", True)
        self.t_auto = self.option(oc, "Apply at Windows logon", "Re-applies the result at sign-in, with crash-reboot protection.", True)
        pl = tk.Frame(oc, bg=PANEL)
        pl.pack(fill="x", padx=16, pady=(8, 14))
        tk.Label(pl, text="Power limit", font=F_BODY, fg=TEXT, bg=PANEL).pack(side="left")
        self.pl_plus = self.small_btn(pl, "+", lambda: self.bump_power(1))
        self.pl_plus.pack(side="right")
        self.pl_label = tk.Label(pl, text="0 %", font=("Bahnschrift", 12, "bold"), fg=TEXT, bg=PANEL, width=6)
        self.pl_label.pack(side="right")
        self.pl_minus = self.small_btn(pl, "–", lambda: self.bump_power(-1))
        self.pl_minus.pack(side="right")

        # --- actions
        self.start_btn = tk.Button(left, text="Start tuning", font=("Bahnschrift", 13, "bold"), fg="#FFFFFF", bg=RED,
                                   activebackground=RED_HI, activeforeground="#FFFFFF", relief="flat", bd=0, cursor="hand2",
                                   command=self.start_tuning)
        self.start_btn.pack(fill="x", pady=(14, 8), ipady=11)
        row = tk.Frame(left, bg=BG)
        row.pack(fill="x")
        self.flat_btn(row, "Reset to factory", self.reset_to_factory).pack(side="left", fill="x", expand=True, padx=(0, 4))
        self.flat_btn(row, "Open log file", self.open_debug_log).pack(side="left", fill="x", expand=True, padx=(4, 0))

        # --- live values
        grid = tk.Frame(right, bg=BG)
        grid.pack(fill="x")
        self.metric = {}
        for i, (key, label) in enumerate(TILES):
            cell = tk.Frame(grid, bg=PANEL, highlightbackground=LINE, highlightthickness=1)
            cell.grid(row=i // 4, column=i % 4, sticky="nsew", padx=(0 if i % 4 == 0 else 8, 0), pady=(0, 8))
            grid.columnconfigure(i % 4, weight=1, uniform="t")
            tk.Label(cell, text=label, font=F_SMALL, fg=MUTED, bg=PANEL, anchor="w").pack(fill="x", padx=12, pady=(9, 0))
            var = tk.StringVar(value="–")
            tk.Label(cell, textvariable=var, font=F_VALUE, fg=TEXT, bg=PANEL, anchor="w").pack(fill="x", padx=12, pady=(0, 9))
            self.metric[key] = var

        # --- phases
        ph = tk.Frame(right, bg=BG)
        ph.pack(fill="x", pady=(4, 10))
        self.phase_lbl = {}
        for i, (key, label) in enumerate(PHASES):
            l = tk.Label(ph, text=label, font=F_SMALL, fg=MUTED, bg=RAISED, pady=6)
            l.grid(row=0, column=i, sticky="ew", padx=(0 if i == 0 else 6, 0))
            ph.columnconfigure(i, weight=1, uniform="p")
            self.phase_lbl[key] = l

        # --- log
        lc = tk.Frame(right, bg=TERM, highlightbackground=LINE, highlightthickness=1)
        lc.pack(fill="both", expand=True)
        sb = tk.Scrollbar(lc)
        sb.pack(side="right", fill="y")
        self.log_text = tk.Text(lc, bg=TERM, fg="#B9C0CC", font=F_MONO, relief="flat", bd=0, wrap="word",
                                padx=12, pady=10, state="disabled", yscrollcommand=sb.set, insertbackground=TEXT)
        self.log_text.pack(fill="both", expand=True)
        sb.config(command=self.log_text.yview)
        for tag, color in (("ok", MINT), ("err", RED_HI), ("warn", AMBER), ("tele", "#7FB6E6"), ("hdr", TEXT)):
            self.log_text.tag_config(tag, foreground=color)
        self.write_log("Close games and other AI programs, pick a preset and press Start tuning.")
        self.write_log("The screen may go black for a moment while the tuner looks for the limit - that is expected.")

    def option(self, parent, title, hint, value):
        row = tk.Frame(parent, bg=PANEL)
        row.pack(fill="x", padx=16, pady=5)
        t = Toggle(row, value)
        t.pack(side="right", padx=(8, 0))
        tk.Label(row, text=title, font=F_BODY, fg=TEXT, bg=PANEL, anchor="w").pack(fill="x")
        tk.Label(row, text=hint, font=F_SMALL, fg=MUTED, bg=PANEL, anchor="w", justify="left", wraplength=250).pack(fill="x")
        return t

    def small_btn(self, parent, text, cmd):
        return tk.Button(parent, text=text, font=("Segoe UI", 11, "bold"), fg=TEXT, bg=RAISED, activebackground=LINE,
                         activeforeground=TEXT, relief="flat", bd=0, width=3, cursor="hand2", command=cmd)

    def flat_btn(self, parent, text, cmd):
        return tk.Button(parent, text=text, font=F_BODY, fg=TEXT, bg=RAISED, activebackground=LINE, activeforeground=TEXT,
                         relief="flat", bd=0, cursor="hand2", pady=8, command=cmd)

    # ------------------------------------------------------------------ interaction
    def select_preset(self, key):
        if self.is_running:
            return
        self.preset = key
        for k, (row, n, h) in self.preset_rows.items():
            on = k == key
            bg = RAISED if on else PANEL
            row.config(bg=bg, highlightbackground=RED if on else PANEL)
            n.config(bg=bg)
            h.config(bg=bg)

    def bump_power(self, step):
        if self.is_running:
            return
        self.power_limit = max(-10, min(10, self.power_limit + step))
        self.pl_label.config(text=f"{self.power_limit:+d} %" if self.power_limit else "0 %")

    def set_phase(self, active):
        keys = [k for k, _ in PHASES]
        idx = keys.index(active) if active in keys else -1
        for i, k in enumerate(keys):
            lbl = self.phase_lbl[k]
            if i < idx or active == "completed":
                lbl.config(bg=RAISED, fg=MINT)
            elif i == idx:
                lbl.config(bg=RED, fg="#FFFFFF")
            else:
                lbl.config(bg=RAISED, fg=MUTED)

    def on_telemetry(self, data):
        def _update():
            m = self.metric
            if data.get("gpu_name"):
                self.gpu_badge.config(text=data["gpu_name"])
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
        for t in (self.t_fast, self.t_fan, self.t_keepfan, self.t_auto):
            t.enabled = not running

    def start_tuning(self):
        if self.is_running:
            return
        self.lock(True)
        self.start_btn.config(state="disabled", text="Tuning in progress …", bg=RAISED)
        self.log_text.config(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.config(state="disabled")
        opts = dict(safety_mode=self.preset, fast_timing=self.t_fast.get(), power_limit=self.power_limit,
                    log_fan=self.t_fan.get(), autostart=self.t_auto.get(), keep_fan=self.t_keepfan.get())

        def worker():
            self.tuner = RDNA4AutoTuner(log_callback=self.append_log, telemetry_callback=self.on_telemetry, **opts)
            ok = self.tuner.run()

            def finish():
                self.lock(False)
                if ok:
                    self.set_phase("completed")
                    self.start_btn.config(state="normal", text="Sweet spot applied – run again", bg=MINT, fg="#0B1A14",
                                          activebackground=MINT)
                else:
                    self.start_btn.config(state="normal", text="Try again", bg=RED, fg="#FFFFFF", activebackground=RED_HI)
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
