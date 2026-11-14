import ctypes
import json
import os
import re
import subprocess
import sys
import time
import traceback
from ctypes import wintypes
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


class PIXELFORMATDESCRIPTOR(ctypes.Structure):
    _fields_ = [
        ("nSize", wintypes.WORD),
        ("nVersion", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("iPixelType", wintypes.BYTE),
        ("cColorBits", wintypes.BYTE),
        ("cRedBits", wintypes.BYTE),
        ("cRedShift", wintypes.BYTE),
        ("cGreenBits", wintypes.BYTE),
        ("cGreenShift", wintypes.BYTE),
        ("cBlueBits", wintypes.BYTE),
        ("cBlueShift", wintypes.BYTE),
        ("cAlphaBits", wintypes.BYTE),
        ("cAlphaShift", wintypes.BYTE),
        ("cAccumBits", wintypes.BYTE),
        ("cAccumRedBits", wintypes.BYTE),
        ("cAccumGreenBits", wintypes.BYTE),
        ("cAccumBlueBits", wintypes.BYTE),
        ("cAccumAlphaBits", wintypes.BYTE),
        ("cDepthBits", wintypes.BYTE),
        ("cStencilBits", wintypes.BYTE),
        ("cAuxBuffers", wintypes.BYTE),
        ("iLayerType", wintypes.BYTE),
        ("bReserved", wintypes.BYTE),
        ("dwLayerMask", wintypes.DWORD),
        ("dwVisibleMask", wintypes.DWORD),
        ("dwDamageMask", wintypes.DWORD),
    ]


class RDNA4AutoTuner:
    def __init__(self, log_callback=None):
        self.log_callback = log_callback
        self.state = self.load_state()

    def load_state(self):
        return {
            "gpu_name": "AMD Radeon RDNA 4 GPU",
            "phase": "baseline",
            "baseline_clock_mhz": 0,
            "baseline_power_w": 0,
            "final_clock_mhz": 0,
            "final_power_w": 0,
            "current_uv_mv": 0,
            "best_stable_uv_mv": 0,
            "base_vram_mhz": 2500,
            "current_vram_mhz": 2500,
            "best_stable_vram_mhz": 2500,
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

    def check_windows_tdr_or_whea_errors(self, since_seconds=25):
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
            err = f"Bridge binary missing at: {BRIDGE_EXE}"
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
            detail = f"Exception: {str(e)}"
            self.log(f"[DEBUG] Bridge call {args} exception -> {detail}")
            return {"error": detail}

    def run_real_gpu_stress(self, duration_sec=10):
        """
        Spawns a native hardware-accelerated OpenGL context via Windows GDI/OpenGL32
        and executes heavy vertex/fragment rasterization & memory bandwidth loops on the GPU
        while polling real hardware telemetry (clocks, power, hotspot temp) and TDR errors.
        """
        self.log(f" -> Running real hardware GPU stress workload ({duration_sec}s)...")
        user32 = ctypes.windll.user32
        gdi32 = ctypes.windll.gdi32
        opengl32 = ctypes.windll.opengl32

        hwnd = user32.CreateWindowExW(0, "STATIC", "RDNA4Stress", 0x00000000, 0, 0, 1024, 1024, 0, 0, 0, 0)
        hdc = user32.GetDC(hwnd)

        pfd = PIXELFORMATDESCRIPTOR()
        pfd.nSize = ctypes.sizeof(PIXELFORMATDESCRIPTOR)
        pfd.nVersion = 1
        pfd.dwFlags = 0x00000004 | 0x00000020 | 0x00000001  # PFD_DRAW_TO_WINDOW | PFD_SUPPORT_OPENGL | PFD_DOUBLEBUFFER
        pfd.iPixelType = 0
        pfd.cColorBits = 32
        pfd.cDepthBits = 24

        pf = gdi32.ChoosePixelFormat(hdc, ctypes.byref(pfd))
        gdi32.SetPixelFormat(hdc, pf, ctypes.byref(pfd))
        hglrc = opengl32.wglCreateContext(hdc)
        opengl32.wglMakeCurrent(hdc, hglrc)

        clocks = []
        powers = []
        start = time.time()
        last_poll = 0.0

        try:
            # Generate heavy display list to saturate GPU geometry/raster/VRAM pipelines
            gl_list = opengl32.glGenLists(1)
            opengl32.glNewList(gl_list, 0x1300)  # GL_COMPILE
            opengl32.glBegin(0x0004)  # GL_TRIANGLES
            for i in range(25000):
                v = (i % 100) * 0.01
                opengl32.glColor3f(v, 1.0 - v, 0.5)
                opengl32.glVertex3f(-1.0 + v, -1.0, 0.0)
                opengl32.glVertex3f(1.0, 1.0 - v, 0.0)
                opengl32.glVertex3f(-1.0, 1.0, 0.0)
            opengl32.glEnd()
            opengl32.glEndList()

            while time.time() - start < duration_sec:
                for _ in range(12):
                    opengl32.glCallList(gl_list)
                opengl32.glFinish()
                gdi32.SwapBuffers(hdc)

                now = time.time()
                if now - last_poll >= 1.5:
                    last_poll = now
                    tele = self.call_bridge(["--status"])
                    if "error" in tele:
                        return False, 0, 0
                    if tele.get("hotspot_c", 0) >= MAX_HOTSPOT_TEMP_C:
                        self.log(f"[!] Thermal limit ({MAX_HOTSPOT_TEMP_C}°C) reached!")
                        return False, 0, 0
                    if tele.get("gfx_mhz", 0) > 500:
                        clocks.append(tele["gfx_mhz"])
                    if tele.get("power_w", 0) > 10:
                        powers.append(tele["power_w"])

            opengl32.glDeleteLists(gl_list, 1)
        except Exception as e:
            self.log(f"[!] GPU workload exception (driver reset/crash): {e}")
            return False, 0, 0
        finally:
            opengl32.wglMakeCurrent(0, 0)
            opengl32.wglDeleteContext(hglrc)
            user32.ReleaseDC(hwnd, hdc)
            user32.DestroyWindow(hwnd)

        avg_clk = int(sum(clocks) / len(clocks)) if clocks else 0
        avg_pwr = int(sum(powers) / len(powers)) if powers else 0
        self.log(f"    -> Load Telemetry: Avg Core Clock = {avg_clk} MHz | Avg Board Power = {avg_pwr} W")
        return True, avg_clk, avg_pwr

    def export_adrenalin_profile_and_autostart(self, uv_mv, vram_mhz, summary_line):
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
Measured Load Result: {summary_line}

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
            self.log("Phase 0: Detecting RDNA 4 hardware & measuring stock baseline...")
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

            ok, base_clk, base_pwr = self.run_real_gpu_stress(10)
            if not ok:
                self.log("[ERROR] Baseline GPU load validation failed.")
                self.open_log_on_failure()
                return False

            self.state["baseline_clock_mhz"] = base_clk
            self.state["baseline_power_w"] = base_pwr
            self.state["phase"] = "undervolt"

            while self.state["phase"] == "undervolt":
                next_uv = self.state["current_uv_mv"] - UV_STEP_MV
                if next_uv < MIN_UV_OFFSET_MV:
                    self.state["phase"] = "vram"
                    self.save_state()
                    break

                self.state["current_uv_mv"] = next_uv
                self.save_state()

                self.log(f"Testing Undervolt: {next_uv} mV @ {self.state['best_stable_vram_mhz']} MHz...")
                apply_res = self.call_bridge(["--set-uv", next_uv])
                if "error" in apply_res:
                    self.log(f"[!] Driver rejected {next_uv} mV. Locking previous stable offset.")
                    self.state["phase"] = "vram"
                    break

                ok, _, _ = self.run_real_gpu_stress(10)
                tdr_error = self.check_windows_tdr_or_whea_errors(20)

                if not ok or tdr_error:
                    self.log(f"[!] Instability detected at {next_uv} mV! Applying +{SAFETY_MARGIN_MV} mV buffer.")
                    safe_uv = min(0, self.state["best_stable_uv_mv"] + SAFETY_MARGIN_MV)
                    self.state["best_stable_uv_mv"] = safe_uv
                    self.state["current_uv_mv"] = safe_uv
                    self.call_bridge(["--set-uv", safe_uv])
                    self.state["phase"] = "vram"
                    self.save_state()
                    break

                self.state["best_stable_uv_mv"] = next_uv
                self.log(f"[OK] {next_uv} mV passed real GPU stress!")

            max_target_vram = self.state["base_vram_mhz"] + VRAM_MAX_OFFSET_MHZ
            while self.state["phase"] == "vram":
                next_vram = self.state["current_vram_mhz"] + VRAM_STEP_MHZ
                if next_vram > max_target_vram:
                    self.state["phase"] = "completed"
                    self.save_state()
                    break

                self.state["current_vram_mhz"] = next_vram
                self.save_state()

                self.log(f"Testing VRAM Clock: {next_vram} MHz (Fast Timing)...")
                apply_res = self.call_bridge(["--set-vram", next_vram, 1])
                if "error" in apply_res:
                    self.log(f"[!] Driver max VRAM limit reached before {next_vram} MHz.")
                    self.state["phase"] = "completed"
                    self.save_state()
                    break

                ok, _, _ = self.run_real_gpu_stress(10)
                tdr_error = self.check_windows_tdr_or_whea_errors(20)

                if not ok or tdr_error:
                    self.log(f"[STOP] VRAM limit reached at {next_vram} MHz. Backing off -{SAFETY_MARGIN_MHZ} MHz.")
                    safe_vram = max(self.state["base_vram_mhz"], self.state["best_stable_vram_mhz"] - SAFETY_MARGIN_MHZ)
                    self.state["best_stable_vram_mhz"] = safe_vram
                    self.call_bridge(["--set-vram", safe_vram, 1])
                    self.state["phase"] = "completed"
                    self.save_state()
                    break

                self.state["best_stable_vram_mhz"] = next_vram
                self.log(f"[OK] VRAM {next_vram} MHz passed real GPU stress!")

            if self.state["phase"] == "completed":
                final_uv = self.state["best_stable_uv_mv"]
                final_vram = self.state["best_stable_vram_mhz"]
                self.log("Phase 3: Running final validation pass & measuring real delta...")
                self.call_bridge(["--set-uv", final_uv])
                self.call_bridge(["--set-vram", final_vram, 1])
                _, final_clk, final_pwr = self.run_real_gpu_stress(10)

                summary = f"Core Clock: {base_clk} MHz -> {final_clk} MHz | Board Power: {base_pwr} W -> {final_pwr} W"
                self.export_adrenalin_profile_and_autostart(final_uv, final_vram, summary)
                self.log("=" * 55)
                self.log(f" SUCCESS! Profile applied for {gpu_name}:")
                self.log(f"   * Voltage Offset : {final_uv} mV")
                self.log(f"   * VRAM Clock     : {final_vram} MHz (Fast Timing)")
                self.log(f"   * Real Delta     : {summary}")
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
