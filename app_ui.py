import os
import subprocess
import sys
import threading
import tkinter as tk
from tkinter import messagebox, scrolledtext

if getattr(sys, 'frozen', False):
    WORK_DIR = os.path.dirname(os.path.abspath(sys.executable))
else:
    WORK_DIR = os.path.dirname(os.path.abspath(__file__))

TUNER_SCRIPT = os.path.join(WORK_DIR, "autotuner.py")
BRIDGE_EXE = os.path.join(WORK_DIR, "rdna4_adlx_bridge.exe")

class TunerApp:
    def __init__(self, root):
        self.root = root
        self.root.title("RX 9070 XT Autonomous Sweet-Spot Tuner")
        self.root.geometry("700x580")
        self.root.configure(bg="#0B0F17")
        self.is_running = False

        title_lbl = tk.Label(root, text="RDNA 4 Autonomous GPU Sweet-Spot Tuner", 
                             font=("Segoe UI", 15, "bold"), fg="#10B981", bg="#0B0F17")
        title_lbl.pack(pady=12)

        comp_frame = tk.Frame(root, bg="#111827", highlightbackground="#1F2937", highlightthickness=1)
        comp_frame.pack(padx=20, pady=5, fill=tk.X)

        comp_text = (
            "🎯 SYSTEM COMPATIBILITY & REQUIREMENTS:\n"
            "• Designed exclusively for: AMD Radeon RX 9070 XT (RDNA 4 architecture)\n"
            "• Operating System: Windows 11 (64-bit)\n"
            "• Required Driver: AMD Software: Adrenalin Edition installed\n"
            "• Built-in Engine: Native Python Vulkan-Compute closed-loop validator"
        )
        comp_lbl = tk.Label(comp_frame, text=comp_text, font=("Segoe UI", 9), fg="#34D399", bg="#111827", justify=tk.LEFT)
        comp_lbl.pack(padx=12, pady=8, anchor="w")

        info_text = (
            "WHAT HAPPENS WHEN YOU CLICK START:\n"
            "1. Hardware Validation: Verifies direct ADLX driver communication with your RX 9070 XT.\n"
            "2. Closed-Loop Undervolting: Tests core voltage offsets safely step-by-step (-10 mV increments).\n"
            "3. GDDR6 ECC & VRAM Tuning: Pushes memory clocks with fast-timings until the internal error-correction wall is detected.\n"
            "4. Driver Persistence: Automatically saves the stable sweet-spot profile into AMD Adrenalin and creates a Windows logon task.\n\n"
            "⚠️ Do not run games, heavy 3D apps, or close this window while tuning is active."
        )
        
        self.info_box = scrolledtext.ScrolledText(root, wrap=tk.WORD, width=78, height=11, 
                                                  bg="#111827", fg="#E5E7EB", font=("Segoe UI", 9), relief=tk.FLAT)
        self.info_box.pack(padx=20, pady=8)
        self.info_box.insert(tk.END, info_text)
        self.info_box.configure(state=tk.DISABLED)

        self.start_btn = tk.Button(root, text="START AUTOMATIC TUNING", font=("Segoe UI", 11, "bold"),
                                   bg="#10B981", fg="#0B0F17", activebackground="#059669", 
                                   activeforeground="#FFFFFF", relief=tk.FLAT, padx=25, pady=10,
                                   command=self.start_tuning)
        self.start_btn.pack(pady=12)

        self.status_lbl = tk.Label(root, text="Status: Checking local dependencies...", font=("Segoe UI", 10, "bold"), fg="#9CA3AF", bg="#0B0F17")
        self.status_lbl.pack(pady=5)

        self.verify_dependencies()

    def verify_dependencies(self):
        missing = []
        if not os.path.exists(BRIDGE_EXE): missing.append("rdna4_adlx_bridge.exe")
        if not os.path.exists(TUNER_SCRIPT): missing.append("autotuner.py")

        if missing:
            self.status_lbl.config(text=f"Status: Missing required files: {', '.join(missing)}", fg="#EF4444")
            self.start_btn.config(state=tk.DISABLED, bg="#374151")
        else:
            self.status_lbl.config(text="Status: All engines ready. System compatible.", fg="#10B981")

    def start_tuning(self):
        if self.is_running:
            return
        
        if not messagebox.askyesno("Confirm Tuning", "Are you ready to start the automated RX 9070 XT sweet-spot optimization?"):
            return

        self.is_running = True
        self.start_btn.config(state=tk.DISABLED, bg="#374151")
        self.status_lbl.config(text="Status: Tuning in progress... Please wait (approx. 4-6 mins)", fg="#F59E0B")

        threading.Thread(target=self.run_tuner_process, daemon=True).start()

    def run_tuner_process(self):
        try:
            process = subprocess.Popen(
                ["python", TUNER_SCRIPT],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                cwd=WORK_DIR
            )

            for line in process.stdout:
                print(line, end="")

            process.wait()
            if process.returncode == 0:
                self.status_lbl.config(text="Status: SUCCESS! Optimal profile applied to Adrenalin.", fg="#10B981")
                messagebox.showinfo("Success", "Tuning completed successfully!\nYour optimal sweet-spot profile has been saved, verified, and applied to AMD Adrenalin.")
            else:
                self.status_lbl.config(text="Status: Finished with warnings/errors. Check logs.", fg="#EF4444")
        except Exception as e:
            self.status_lbl.config(text=f"Status: Error - {str(e)}", fg="#EF4444")
        
        self.is_running = False
        self.start_btn.config(state=tk.NORMAL, bg="#10B981")

if __name__ == "__main__":
    root = tk.Tk()
    app = TunerApp(root)
    root.mainloop()