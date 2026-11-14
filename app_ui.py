import os
import sys
import threading
import tkinter as tk
from tkinter import messagebox, scrolledtext

from autotuner import RDNA4AutoTuner

if getattr(sys, 'frozen', False):
    WORK_DIR = os.path.dirname(os.path.abspath(sys.executable))
else:
    WORK_DIR = os.path.dirname(os.path.abspath(__file__))

BRIDGE_EXE = os.path.join(WORK_DIR, "rdna4_adlx_bridge.exe")


class TunerApp:
    def __init__(self, root):
        self.root = root
        self.root.title("AMD RDNA 4 Autonomous Sweet-Spot Tuner")
        self.root.geometry("720x620")
        self.root.configure(bg="#0B0F17")
        self.is_running = False

        title_lbl = tk.Label(root, text="AMD RDNA 4 Autonomous Sweet-Spot Tuner",
                             font=("Segoe UI", 15, "bold"), fg="#10B981", bg="#0B0F17")
        title_lbl.pack(pady=12)

        comp_frame = tk.Frame(root, bg="#111827", highlightbackground="#1F2937", highlightthickness=1)
        comp_frame.pack(padx=20, pady=5, fill=tk.X)

        comp_text = (
            "🎯 SYSTEM COMPATIBILITY & REQUIREMENTS:\n"
            "• Supported GPUs: All AMD Radeon RDNA 4 Cards (RX 9070 XT, RX 9070, RX 9060 XT, etc.)\n"
            "• Operating System: Windows 10 / 11 (64-bit) — Run as Administrator\n"
            "• Required Driver: Official AMD Software: Adrenalin Edition installed\n"
            "• Zero External Dependencies: Standalone ADLX hardware bridge + built-in validator"
        )
        comp_lbl = tk.Label(comp_frame, text=comp_text, font=("Segoe UI", 9), fg="#34D399", bg="#111827", justify=tk.LEFT)
        comp_lbl.pack(padx=12, pady=8, anchor="w")

        info_text = (
            "WHAT HAPPENS WHEN YOU CLICK START:\n"
            "1. Auto-Detection: Identifies your RDNA 4 GPU & baseline memory clocks via AMD ADLX.\n"
            "2. Closed-Loop Undervolting: Lowers core voltage safely in -10 mV steps until stability limit.\n"
            "3. GDDR6 VRAM Tuning: Optimizes memory clocks with Fast-Timings enabled.\n"
            "4. Persistence: Saves the sweet-spot profile into AMD Adrenalin + Windows logon task.\n\n"
            "⚠️ Do not run games or close this window while tuning is active.\n"
            "------------------------------------------------------------------------------------\n"
        )

        self.info_box = scrolledtext.ScrolledText(root, wrap=tk.WORD, width=82, height=14,
                                                  bg="#111827", fg="#E5E7EB", font=("Consolas", 9), relief=tk.FLAT)
        self.info_box.pack(padx=20, pady=8)
        self.info_box.insert(tk.END, info_text)
        self.info_box.configure(state=tk.DISABLED)

        self.start_btn = tk.Button(root, text="START AUTOMATIC TUNING", font=("Segoe UI", 11, "bold"),
                                   bg="#10B981", fg="#0B0F17", activebackground="#059669",
                                   activeforeground="#FFFFFF", relief=tk.FLAT, padx=25, pady=10,
                                   command=self.start_tuning)
        self.start_btn.pack(pady=10)

        self.status_lbl = tk.Label(root, text="Status: Checking local dependencies...", font=("Segoe UI", 10, "bold"), fg="#9CA3AF", bg="#0B0F17")
        self.status_lbl.pack(pady=5)

        self.verify_dependencies()

    def append_log(self, text):
        def _insert():
            self.info_box.configure(state=tk.NORMAL)
            self.info_box.insert(tk.END, text + "\n")
            self.info_box.see(tk.END)
            self.info_box.configure(state=tk.DISABLED)
        self.root.after(0, _insert)

    def verify_dependencies(self):
        if not os.path.exists(BRIDGE_EXE):
            self.status_lbl.config(text="Status: Missing rdna4_adlx_bridge.exe in the same folder!", fg="#EF4444")
            self.start_btn.config(state=tk.DISABLED, bg="#374151")
        else:
            self.status_lbl.config(text="Status: ADLX Bridge ready. Click Start to begin.", fg="#10B981")

    def start_tuning(self):
        if self.is_running:
            return

        if not messagebox.askyesno("Confirm Tuning", "Start automated sweet-spot optimization for your RDNA 4 GPU?"):
            return

        self.is_running = True
        self.start_btn.config(state=tk.DISABLED, bg="#374151")
        self.status_lbl.config(text="Status: Tuning in progress... Please wait (approx. 3-5 mins)", fg="#F59E0B")

        threading.Thread(target=self.run_tuner_thread, daemon=True).start()

    def run_tuner_thread(self):
        try:
            tuner = RDNA4AutoTuner(log_callback=self.append_log)
            success = tuner.run()
            if success:
                self.root.after(0, lambda: self.status_lbl.config(text="Status: SUCCESS! Optimal profile applied to Adrenalin.", fg="#10B981"))
                self.root.after(0, lambda: messagebox.showinfo("Success", "Tuning completed successfully!\nYour optimal sweet-spot profile has been saved and applied to AMD Adrenalin."))
            else:
                self.root.after(0, lambda: self.status_lbl.config(text="Status: Tuning aborted or failed. Check log above.", fg="#EF4444"))
        except Exception as e:
            self.root.after(0, lambda: self.status_lbl.config(text=f"Status: Error - {str(e)}", fg="#EF4444"))

        self.is_running = False
        self.root.after(0, lambda: self.start_btn.config(state=tk.NORMAL, bg="#10B981"))


if __name__ == "__main__":
    root = tk.Tk()
    app = TunerApp(root)
    root.mainloop()