import ctypes
import os
import subprocess
import sys
import threading
import tkinter as tk
from tkinter import messagebox

from autotuner import BRIDGE_EXE, LOG_FILE, RDNA4AutoTuner, detect_radeon_gpu_name

BG_MAIN = "#090B10"
BG_CARD = "#121621"
BG_TERM = "#06080C"
BORDER_CLR = "#1F2637"
AMD_RED = "#ED1C24"
AMD_RED_HOVER = "#FF333B"
ACCENT_CYAN = "#00E5FF"
ACCENT_GREEN = "#00E676"
ACCENT_WARN = "#FFB300"
TEXT_PRIMARY = "#F3F6FA"
TEXT_MUTED = "#7E8B9B"


def apply_win11_dark_titlebar(root):
    try:
        root.update()
        hwnd = ctypes.windll.user32.GetParent(root.winfo_id())
        val = ctypes.c_int(1)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(val), ctypes.sizeof(val))
    except Exception:
        pass


class SweetSpotDashboardApp:
    def __init__(self, root):
        self.root = root
        self.root.title("AMD RDNA 4 Autonomous Sweet-Spot Studio — 1mV / 5MHz Funnel Edition")
        self.root.geometry("980x720")
        self.root.minsize(920, 660)
        self.root.configure(bg=BG_MAIN)
        apply_win11_dark_titlebar(self.root)

        self.is_running = False
        self.gpu_name = detect_radeon_gpu_name()
        self.safety_mode_var = tk.StringVar(value="rock_solid")
        self.build_ui()

    def build_ui(self):
        tk.Frame(self.root, bg=AMD_RED, height=3).pack(fill="x", side="top")

        hdr = tk.Frame(self.root, bg=BG_MAIN, padx=22, pady=10)
        hdr.pack(fill="x")

        title_col = tk.Frame(hdr, bg=BG_MAIN)
        title_col.pack(side="left", fill="x", expand=True)

        tk.Label(
            title_col,
            text="RDNA 4 AUTONOMOUS SWEET-SPOT STUDIO",
            font=("Segoe UI", 15, "bold"),
            fg=TEXT_PRIMARY,
            bg=BG_MAIN
        ).pack(anchor="w")

        tk.Label(
            title_col,
            text="Progressive Multi-Stage Funnel (15→5→2→1 mV & 50→25→10→5 MHz) • Zero-Poll ECC Detector • Cross-Load Burn-In",
            font=("Segoe UI", 9),
            fg=TEXT_MUTED,
            bg=BG_MAIN
        ).pack(anchor="w", pady=(2, 0))

        badge_frame = tk.Frame(hdr, bg=BG_CARD, highlightbackground=AMD_RED, highlightthickness=1, padx=12, pady=6)
        badge_frame.pack(side="right")
        self.gpu_badge = tk.Label(
            badge_frame,
            text=f"GPU: {self.gpu_name}",
            font=("Consolas", 10, "bold"),
            fg=ACCENT_CYAN,
            bg=BG_CARD
        )
        self.gpu_badge.pack()

        # 3-Column Equal-Width Stability Preset Bar (guarantees all 3 buttons are always visible!)
        preset_outer = tk.Frame(self.root, bg=BG_MAIN, padx=22, pady=4)
        preset_outer.pack(fill="x")

        tk.Label(
            preset_outer,
            text="SELECT STABILITY PRESET (3 MODES):",
            font=("Segoe UI", 8, "bold"),
            fg=TEXT_MUTED,
            bg=BG_MAIN
        ).pack(anchor="w", pady=(0, 4))

        preset_grid = tk.Frame(preset_outer, bg=BG_MAIN)
        preset_grid.pack(fill="x")
        for c in range(3):
            preset_grid.grid_columnconfigure(c, weight=1, uniform="preset_cols")

        presets = [
            ("rock_solid", "🛡️ 1. Rock-Solid Gaming (+12mV / -20MHz Guard)"),
            ("balanced", "⚖️ 2. Balanced Sweet-Spot (+8mV / -10MHz Guard)"),
            ("aggressive", "🔥 3. Max Silicon Limit (+4mV / -5MHz Guard)")
        ]
        for idx, (val, text) in enumerate(presets):
            cell = tk.Frame(preset_grid, bg=BG_CARD, highlightbackground=BORDER_CLR, highlightthickness=1)
            cell.grid(row=0, column=idx, sticky="ew", padx=(0 if idx == 0 else 6, 0))
            rb = tk.Radiobutton(
                cell,
                text=text,
                variable=self.safety_mode_var,
                value=val,
                font=("Segoe UI", 9, "bold"),
                fg=TEXT_PRIMARY,
                bg=BG_CARD,
                selectcolor=BG_MAIN,
                activebackground=BG_CARD,
                activeforeground=ACCENT_CYAN,
                indicatoron=1,
                padx=8,
                pady=6,
                anchor="w"
            )
            rb.pack(fill="x", expand=True)

        # Phase Stepper Indicator Bar
        phase_bar = tk.Frame(self.root, bg=BG_MAIN, padx=22, pady=6)
        phase_bar.pack(fill="x")
        self.phase_labels = {}
        phases = [
            ("baseline", "01  STOCK BASELINE"),
            ("undervolt", "02  FUNNEL CORE UV (15→1mV)"),
            ("vram", "03  FUNNEL GDDR6 (50→5MHz)"),
            ("completed", "04  BURN-IN VERIFIED")
        ]
        for idx, (key, title) in enumerate(phases):
            lbl = tk.Label(
                phase_bar,
                text=title,
                font=("Segoe UI", 9, "bold"),
                fg=TEXT_MUTED,
                bg=BG_CARD,
                padx=10,
                pady=6,
                highlightbackground=BORDER_CLR,
                highlightthickness=1
            )
            lbl.pack(side="left", fill="x", expand=True, padx=(0 if idx == 0 else 6, 0))
            self.phase_labels[key] = lbl

        # 6 Telemetry Metric Cards
        cards_frame = tk.Frame(self.root, bg=BG_MAIN, padx=22, pady=6)
        cards_frame.pack(fill="x")

        self.metric_vars = {}
        card_specs = [
            ("gfx_mhz", "CORE CLOCK", "-- MHz", ACCENT_CYAN),
            ("vram_mhz", "GDDR6 CLOCK", "-- MHz", ACCENT_CYAN),
            ("hotspot_c", "HOTSPOT TEMP", "-- °C", ACCENT_WARN),
            ("power_w", "BOARD POWER", "-- W", TEXT_PRIMARY),
            ("gflops", "THROUGHPUT", "-- GF/GBps", ACCENT_GREEN),
            ("eff", "EFFICIENCY", "-- GF/W", ACCENT_GREEN),
        ]

        for idx, (key, title, default_val, color) in enumerate(card_specs):
            card = tk.Frame(
                cards_frame,
                bg=BG_CARD,
                highlightbackground=BORDER_CLR,
                highlightthickness=1,
                padx=10,
                pady=8
            )
            card.pack(side="left", fill="both", expand=True, padx=(0 if idx == 0 else 6, 0))

            tk.Label(card, text=title, font=("Segoe UI", 8, "bold"), fg=TEXT_MUTED, bg=BG_CARD).pack(anchor="w")
            val_var = tk.StringVar(value=default_val)
            self.metric_vars[key] = val_var
            tk.Label(card, textvariable=val_var, font=("Consolas", 13, "bold"), fg=color, bg=BG_CARD).pack(anchor="w", pady=(3, 0))

        # Terminal Output Console
        term_outer = tk.Frame(self.root, bg=BG_MAIN, padx=22, pady=4)
        term_outer.pack(fill="both", expand=True)

        term_box = tk.Frame(term_outer, bg=BG_TERM, highlightbackground=BORDER_CLR, highlightthickness=1)
        term_box.pack(fill="both", expand=True)

        scrollbar = tk.Scrollbar(term_box, bg=BG_CARD)
        scrollbar.pack(side="right", fill="y")

        self.log_text = tk.Text(
            term_box,
            bg=BG_TERM,
            fg=TEXT_PRIMARY,
            font=("Consolas", 9),
            bd=0,
            padx=12,
            pady=10,
            yscrollcommand=scrollbar.set,
            state="disabled"
        )
        self.log_text.pack(side="left", fill="both", expand=True)
        scrollbar.config(command=self.log_text.yview)

        self.log_text.tag_config("ok", foreground=ACCENT_GREEN)
        self.log_text.tag_config("warn", foreground=ACCENT_WARN)
        self.log_text.tag_config("err", foreground=AMD_RED)
        self.log_text.tag_config("tele", foreground=ACCENT_CYAN)
        self.log_text.tag_config("hdr", foreground="#FFFFFF", font=("Consolas", 9, "bold"))

        # Bottom Control Bar
        ctrl = tk.Frame(self.root, bg=BG_MAIN, padx=22, pady=12)
        ctrl.pack(fill="x", side="bottom")

        self.start_btn = tk.Button(
            ctrl,
            text="▶  START AUTONOMOUS SWEET-SPOT TUNING",
            font=("Segoe UI", 11, "bold"),
            bg=AMD_RED,
            fg="#FFFFFF",
            activebackground=AMD_RED_HOVER,
            activeforeground="#FFFFFF",
            bd=0,
            padx=22,
            pady=10,
            cursor="hand2",
            command=self.start_tuning
        )
        self.start_btn.pack(side="left", fill="x", expand=True)

        self.reset_btn = tk.Button(
            ctrl,
            text="↺  FACTORY RESET",
            font=("Segoe UI", 9, "bold"),
            bg=BG_CARD,
            fg=TEXT_PRIMARY,
            activebackground=BORDER_CLR,
            activeforeground="#FFFFFF",
            bd=0,
            padx=14,
            pady=11,
            cursor="hand2",
            command=self.reset_to_factory
        )
        self.reset_btn.pack(side="left", padx=(10, 0))

        self.log_btn = tk.Button(
            ctrl,
            text="📄  OPEN DEBUG LOG",
            font=("Segoe UI", 9, "bold"),
            bg=BG_CARD,
            fg=ACCENT_CYAN,
            activebackground=BORDER_CLR,
            activeforeground="#FFFFFF",
            bd=0,
            padx=14,
            pady=11,
            cursor="hand2",
            command=self.open_debug_log
        )
        self.log_btn.pack(side="left", padx=(10, 0))

        self.append_log("Ready. Choose one of the 3 Stability Presets above and click START.")

    def highlight_phase(self, active_phase):
        for key, lbl in self.phase_labels.items():
            if key == active_phase:
                lbl.config(fg="#FFFFFF", bg=AMD_RED, highlightbackground=AMD_RED)
            else:
                lbl.config(fg=TEXT_MUTED, bg=BG_CARD, highlightbackground=BORDER_CLR)

    def on_telemetry(self, data):
        def _update():
            if "gpu_name" in data and data["gpu_name"]:
                self.gpu_badge.config(text=f"GPU: {data['gpu_name']}")
            if "phase" in data:
                self.highlight_phase(data["phase"])
            if "gfx_mhz" in data and data["gfx_mhz"]:
                self.metric_vars["gfx_mhz"].set(f"{data['gfx_mhz']} MHz")
            if "vram_mhz" in data and data["vram_mhz"]:
                self.metric_vars["vram_mhz"].set(f"{data['vram_mhz']} MHz")
            if "hotspot_c" in data and data["hotspot_c"] is not None:
                self.metric_vars["hotspot_c"].set(f"{int(data['hotspot_c'])} °C")
            if "power_w" in data and data["power_w"] is not None:
                self.metric_vars["power_w"].set(f"{int(data['power_w'])} W")
            if "gflops" in data and data["gflops"]:
                self.metric_vars["gflops"].set(f"{data['gflops']}")
            if "eff" in data and data["eff"]:
                self.metric_vars["eff"].set(f"{data['eff']} GF/W")
        self.root.after(0, _update)

    def append_log(self, line):
        def _write():
            self.log_text.config(state="normal")
            tag = None
            if "[OK]" in line or "SUCCESS!" in line:
                tag = "ok"
            elif "[ERROR]" in line or "[FATAL" in line:
                tag = "err"
            elif "[!]" in line or "[ECC" in line:
                tag = "warn"
            elif "->" in line or "[OpenGL" in line:
                tag = "tele"
            elif "===" in line:
                tag = "hdr"

            if tag:
                self.log_text.insert("end", line + "\n", tag)
            else:
                self.log_text.insert("end", line + "\n")
            self.log_text.see("end")
            self.log_text.config(state="disabled")
        self.root.after(0, _write)

    def start_tuning(self):
        if self.is_running:
            return
        self.is_running = True
        chosen_mode = self.safety_mode_var.get()
        self.start_btn.config(state="disabled", text="⏳  PROGRESSIVE FUNNEL TUNING IN PROGRESS...", bg="#374151")
        self.log_text.config(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.config(state="disabled")

        def _worker():
            tuner = RDNA4AutoTuner(
                log_callback=self.append_log,
                telemetry_callback=self.on_telemetry,
                safety_mode=chosen_mode
            )
            ok = tuner.run()
            def _finish():
                self.is_running = False
                if ok:
                    self.start_btn.config(state="normal", text="✔  FUNNEL SWEET-SPOT VERIFIED & APPLIED (CLICK TO RE-RUN)", bg=ACCENT_GREEN, fg="#000000")
                else:
                    self.start_btn.config(state="normal", text="▶  RETRY AUTONOMOUS SWEET-SPOT TUNING", bg=AMD_RED, fg="#FFFFFF")
            self.root.after(0, _finish)

        threading.Thread(target=_worker, daemon=True).start()

    def reset_to_factory(self):
        if self.is_running:
            return
        try:
            subprocess.run([BRIDGE_EXE, "--reset"], capture_output=True, timeout=8)
            subprocess.run('schtasks /Delete /TN "RDNA4_SweetSpot_AutoApply" /F', shell=True, capture_output=True)
            self.append_log("[OK] GPU reset to factory defaults and Windows logon task removed.")
        except Exception as e:
            self.append_log(f"[ERROR] Factory reset failed: {e}")

    def open_debug_log(self):
        if os.path.exists(LOG_FILE):
            subprocess.Popen(["notepad.exe", LOG_FILE])
        else:
            messagebox.showinfo("Debug Log", "No tuner_debug.log file found yet. Start a tuning pass first.")


if __name__ == "__main__":
    root = tk.Tk()
    app = SweetSpotDashboardApp(root)
    root.mainloop()