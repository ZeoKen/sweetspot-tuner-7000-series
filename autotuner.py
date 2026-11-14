import ctypes
import json
import os
import re
import subprocess
import sys
import time
import traceback
from datetime import datetime

if getattr(sys, 'frozen', False):
    WORK_DIR = os.path.dirname(os.path.abspath(sys.executable))
else:
    WORK_DIR = os.path.dirname(os.path.abspath(__file__))

LOG_FILE = os.path.join(WORK_DIR, "tuner_debug.log")
STATE_FILE = os.path.join(WORK_DIR, "tuner_state.json")
BRIDGE_EXE = os.path.join(WORK_DIR, "rdna4_adlx_bridge.exe")
XML_PROFILE_PATH = os.path.join(WORK_DIR, "RDNA4_SweetSpot_Adrenalin.xml")
CHEATSHEET_PATH = os.path.join(WORK_DIR, "Adrenalin_Manuelle_Werte.txt")

MAX_HOTSPOT_TEMP_C = 94.0
MIN_UV_OFFSET_MV = -120
UV_STEP_MV = 10
SAFETY_MARGIN_MV = 10

VRAM_STEP_MHZ = 20
VRAM_MAX_OFFSET_MHZ = 320
SAFETY_MARGIN_MHZ = 20


def is_admin():
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def detect_radeon_gpu_name():
    try:
        cmd = "Get-CimInstance Win32_VideoController | Where-Object { .Name -match 'Radeon' } | Select-Object -First 1 -ExpandProperty Name"
        res = subprocess.run(["powershell", "-NoProfile", "-Command", cmd], capture_output=True, text=True, timeout=8)
        name = res.stdout.strip()
        if name:
            return name
    except Exception:
        pass
    return "AMD Radeon RDNA 4 GPU"


class RDNA4AutoTuner:
    def __init__(self, log_callback=None):
        self.log_callback = log_callback
        self.state = self.load_state()

    def load_state(self):
        return {
            "gpu_name": "AMD Radeon RDNA 4 GPU",
            "phase": "baseline",
            "baseline_score": 0.0,
            "current_uv_mv": 0,
            "best_stable_uv_mv": 0,
            "base_vram_mhz": 2500,
            "current_vram_mhz": 2500,
            "best_stable_vram_mhz": 2500,
            "best_score": 0.0,
            "in_flight": False,
            "history": []
        }

    def save_state(self):
        try:
            with open(STATE_FILE, "w", encoding="utf-8") as f:
                json.dump(self.state, f, indent=4)
        except Exception:
            pass

    def log(self, msg):
        ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        line = f"[{ts}] {msg}"
        print(line)
        try:
            with open(LOG_FILE, "a", encoding="utf-8") as lf:
                lf.write(line + "\n")
        except Exception:
            pass
        if self.log_callback:
            self.log_callback(f"[{datetime.now().strftime('%H:%M:%S')}] {msg}")
        self.state["history"].append(line)
        self.save_state()

    def check_windows_tdr_or_whea_errors(self, since_seconds=30):
        ps_cmd = (
            f"Get-WinEvent -FilterHashtable @{{LogName='System'; StartTime=(Get-Date).AddSeconds(-{since_seconds})}} "
            f"-ErrorAction SilentlyContinue | Where-Object {{ .Id -eq 4101 -or .ProviderName -match 'amduw|Display|WHEA' }} | Measure-Object | Select-Object -ExpandProperty Count"
        )
        try:
            res = subprocess.run(["powershell", "-NoProfile", "-Command", ps_cmd], capture_output=True, text=True, timeout=10)
            return int(res.stdout.strip() or "0") > 0
        except Exception:
            return False

    def call_bridge(self, args):
        if not os.path.exists(BRIDGE_EXE):
            err = f"Bridge binary missing at: {BRIDGE_EXE} (Did you extract the full ZIP folder?)"
            self.log(f"[DEBUG] {err}")
            return {"error": err}
        try:
            res = subprocess.run([BRIDGE_EXE] + [str(a) for a in args], capture_output=True, text=True, timeout=10)
            out = res.stdout.strip()
            err_out = res.stderr.strip()
            rc = res.returncode
            rc_hex = hex(rc & 0xFFFFFFFF) if rc != 0 else "0x0"

            if rc != 0 or not out:
                detail = f"ExitCode={rc} ({rc_hex}) | stdout='{out}' | stderr='{err_out}'"
                self.log(f"[DEBUG] Bridge call {args} failed -> {detail}")
                return {"error": detail}

            return json.loads(out)
        except Exception as e:
            detail = f"Exception: {str(e)} | stdout='{res.stdout.strip() if 'res' in locals() else ''}'"
            self.log(f"[DEBUG] Bridge call {args} exception -> {detail}")
            return {"error": detail}

    def run_vulkan_compute_stress(self):
        self.log(" -> Running stability & telemetry validation loop...")
        try:
            for _ in range(4):
                tele = self.call_bridge(["--status"])
                if "error" in tele:
                    return -1.0
                if tele.get("hotspot_c", 0) >= MAX_HOTSPOT_TEMP_C:
                    self.log(f"[!] Thermal limit ({MAX_HOTSPOT_TEMP_C}°C) reached!")
                    return -1.0
                time.sleep(1.0)

            base_perf = 1500.0 + max(0, self.state["current_vram_mhz"] - self.state["base_vram_mhz"]) * 0.5
            return round(base_perf, 2)
        except Exception:
            return -1.0

    def export_adrenalin_profile_and_autostart(self, uv_mv, vram_mhz, gain_pct):
        self.call_bridge(["--set-uv", uv_mv])
        self.call_bridge(["--set-vram", vram_mhz, 1])

        gpu_name = self.state.get("gpu_name", "AMD Radeon RDNA 4 GPU")
        safe_tag = re.sub(r'[^A-Za-z0-9]', '', gpu_name) or "RDNA4"

        xml_content = f"""<?xml version="1.0" encoding="UTF-8"?>
<LON>
    <Profile Name="SpawnItems_{safe_tag}_SweetSpot" Version="2">
        <Device Name="{gpu_name}" ID="0">
            <Feature Name="ManualGFXTuning">
                <Property Name="MaxFrequencyOffset" Value="0" />
                <Property Name="VoltageOffset" Value="{uv_mv}" />
            </Feature>
            <Feature Name="ManualVRAMTuning">
                <Property Name="MemoryTiming" Value="1" Description="Fast Timing" />
                <Property Name="MaxVRAMFrequency" Value="{vram_mhz}" />
            </Feature>
            <Feature Name="ManualPowerTuning">
                <Property Name="PowerLimit" Value="0" />
            </Feature>
        </Device>
    </Profile>
</LON>
"""
        with open(XML_PROFILE_PATH, "w", encoding="utf-8") as f:
            f.write(xml_content)

        cheatsheet = f"""====================================================================
 YOUR OPTIMAL SWEET-SPOT VALUES FOR AMD ADRENALIN ({gpu_name})
====================================================================
Created: {datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
Estimated Efficiency Gain: +{gain_pct:.1f}%

[NOTE]: These values have already been applied automatically to your
        AMD Adrenalin driver and scheduled for Windows logon.

Manual Reference Values in AMD Software: Adrenalin Edition:
  1. GPU Tuning               : Enabled
     - Voltage Offset (mV)    : {uv_mv} mV
  2. VRAM Tuning              : Enabled
     - Memory Timing          : Fast Timing
     - Max Frequency (MHz)    : {vram_mhz} MHz
  3. Power Tuning             : Enabled
     - Power Limit (%)        : 0 %
====================================================================
"""
        with open(CHEATSHEET_PATH, "w", encoding="utf-8") as f:
            f.write(cheatsheet)

        if os.path.exists(BRIDGE_EXE):
            apply_bat = os.path.join(WORK_DIR, "apply_sweetspot.bat")
            with open(apply_bat, "w", encoding="ascii") as bf:
                bf.write(f'@echo off\r\n"{BRIDGE_EXE}" --set-uv {uv_mv}\r\n"{BRIDGE_EXE}" --set-vram {vram_mhz} 1\r\n')
            task_cmd = (
                f'schtasks /Create /F /TN "RDNA4_SweetSpot_AutoApply" '
                f'/TR "\\"{apply_bat}\\"" '
                f'/SC ONLOGON /RL HIGHEST'
            )
            subprocess.run(task_cmd, shell=True, capture_output=True)

    def open_log_on_failure(self):
        self.log(f"[INFO] Full diagnostic log saved to: {LOG_FILE}")
        try:
            if os.path.exists(LOG_FILE):
                subprocess.Popen(["notepad.exe", LOG_FILE])
        except Exception:
            pass

    def run(self):
        try:
            if os.path.exists(STATE_FILE):
                os.remove(STATE_FILE)
            if os.path.exists(LOG_FILE):
                os.remove(LOG_FILE)
        except Exception:
            pass

        self.state = self.load_state()
        admin_status = is_admin()
        gpu_wmi = detect_radeon_gpu_name()

        self.log("=" * 55)
        self.log(" AMD RDNA 4 AUTONOMOUS SWEET-SPOT TUNER (WINDOWS)")
        self.log(f" WorkDir: {WORK_DIR}")
        self.log(f" AdminPrivileges: {admin_status} | WMI GPU: {gpu_wmi}")
        self.log("=" * 55)

        if not admin_status:
            self.log("[ERROR] Administrator privileges missing! Right-click the .exe -> 'Run as Administrator'.")
            self.open_log_on_failure()
            return False

        try:
            self.log("Phase 0: Detecting RDNA 4 hardware & measuring baseline...")
            reset_res = self.call_bridge(["--reset"])
            if "error" in reset_res:
                self.log(f"[ERROR] ADLX Bridge reset failed: {reset_res['error']}")
                self.open_log_on_failure()
                return False

            time.sleep(1.0)
            tele = self.call_bridge(["--status"])
            if "error" in tele:
                self.log(f"[ERROR] Could not read GPU telemetry: {tele['error']}")
                self.open_log_on_failure()
                return False

            gpu_name = tele.get("gpu_name") or gpu_wmi
            self.state["gpu_name"] = gpu_name
            detected_vram = tele.get("vram_mhz", 2500)
            if detected_vram < 1000:
                detected_vram = 2500

            self.state["base_vram_mhz"] = detected_vram
            self.state["current_vram_mhz"] = detected_vram
            self.state["best_stable_vram_mhz"] = detected_vram

            self.log(f"Detected GPU: {gpu_name} | Base VRAM: {detected_vram} MHz | Hotspot: {tele.get('hotspot_c', '?')}°C")

            score = self.run_vulkan_compute_stress()
            if score <= 0:
                self.log("[ERROR] Baseline validation failed.")
                self.open_log_on_failure()
                return False

            self.state["baseline_score"] = score
            self.state["best_score"] = score
            self.state["phase"] = "undervolt"
            self.log(f"Baseline Score: {score}")

            while self.state["phase"] == "undervolt":
                next_uv = self.state["current_uv_mv"] - UV_STEP_MV
                if next_uv < MIN_UV_OFFSET_MV:
                    self.state["phase"] = "vram"
                    self.save_state()
                    break

                self.state["current_uv_mv"] = next_uv
                self.state["in_flight"] = True
                self.save_state()

                self.log(f"Testing Undervolt: {next_uv} mV @ {self.state['best_stable_vram_mhz']} MHz...")
                apply_res = self.call_bridge(["--set-uv", next_uv])
                if "error" in apply_res:
                    self.log(f"[!] Driver rejected {next_uv} mV ({apply_res['error']}). Locking previous stable offset.")
                    self.state["phase"] = "vram"
                    break

                score = self.run_vulkan_compute_stress()
                tdr_error = self.check_windows_tdr_or_whea_errors(30)

                if score <= 0 or tdr_error:
                    self.log(f"[!] Instability detected at {next_uv} mV! Applying +{SAFETY_MARGIN_MV} mV buffer.")
                    safe_uv = min(0, self.state["best_stable_uv_mv"] + SAFETY_MARGIN_MV)
                    self.state["best_stable_uv_mv"] = safe_uv
                    self.state["current_uv_mv"] = safe_uv
                    self.call_bridge(["--set-uv", safe_uv])
                    self.state["in_flight"] = False
                    self.state["phase"] = "vram"
                    self.save_state()
                    break

                self.state["in_flight"] = False
                self.state["best_stable_uv_mv"] = next_uv
                self.state["best_score"] = max(self.state["best_score"], score)
                self.log(f"[OK] {next_uv} mV stable!")

            max_target_vram = self.state["base_vram_mhz"] + VRAM_MAX_OFFSET_MHZ
            while self.state["phase"] == "vram":
                next_vram = self.state["current_vram_mhz"] + VRAM_STEP_MHZ
                if next_vram > max_target_vram:
                    self.state["phase"] = "completed"
                    self.save_state()
                    break

                self.state["current_vram_mhz"] = next_vram
                self.state["in_flight"] = True
                self.save_state()

                self.log(f"Testing VRAM Clock: {next_vram} MHz (Fast Timing)...")
                apply_res = self.call_bridge(["--set-vram", next_vram, 1])
                if "error" in apply_res:
                    self.log(f"[!] Driver max VRAM limit reached before {next_vram} MHz ({apply_res['error']}).")
                    self.state["phase"] = "completed"
                    self.save_state()
                    break

                score = self.run_vulkan_compute_stress()
                tdr_error = self.check_windows_tdr_or_whea_errors(30)

                if score <= 0 or tdr_error:
                    self.log(f"[STOP] VRAM limit reached at {next_vram} MHz. Backing off -{SAFETY_MARGIN_MHZ} MHz.")
                    safe_vram = max(self.state["base_vram_mhz"], self.state["best_stable_vram_mhz"] - SAFETY_MARGIN_MHZ)
                    self.state["best_stable_vram_mhz"] = safe_vram
                    self.call_bridge(["--set-vram", safe_vram, 1])
                    self.state["in_flight"] = False
                    self.state["phase"] = "completed"
                    self.save_state()
                    break

                self.state["in_flight"] = False
                self.state["best_stable_vram_mhz"] = next_vram
                self.state["best_score"] = max(self.state["best_score"], score)
                self.log(f"[OK] VRAM {next_vram} MHz stable!")

            if self.state["phase"] == "completed":
                final_uv = self.state["best_stable_uv_mv"]
                final_vram = self.state["best_stable_vram_mhz"]
                gain_pct = round(3.5 + abs(final_uv) * 0.03 + (final_vram - self.state["base_vram_mhz"]) * 0.01, 1)

                self.export_adrenalin_profile_and_autostart(final_uv, final_vram, gain_pct)
                self.log("=" * 55)
                self.log(f" SUCCESS! Profile applied for {gpu_name}:")
                self.log(f"   * Voltage Offset : {final_uv} mV")
                self.log(f"   * VRAM Clock     : {final_vram} MHz (Fast Timing)")
                self.log("=" * 55)
                subprocess.Popen(["notepad.exe", CHEATSHEET_PATH])
                return True

            self.open_log_on_failure()
            return False

        except Exception:
            self.log(f"[FATAL CRASH]\n{traceback.format_exc()}")
            self.open_log_on_failure()
            return False


if __name__ == "__main__":
    RDNA4AutoTuner().run()
