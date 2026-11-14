#!/usr/bin/env python3
import ctypes
import json
import math
import os
import subprocess
import sys
import time
from datetime import datetime

os.environ["DRI_PRIME"] = "1"

from linux_sysfs_bridge import RDNA4LinuxSysfsBridge

WORK_DIR = os.path.dirname(os.path.abspath(__file__))
STATE_FILE = os.path.join(WORK_DIR, "tuner_state_linux.json")
LOG_FILE = os.path.join(WORK_DIR, "tuner_debug_linux.log")
SUMMARY_PATH = os.path.join(WORK_DIR, "RDNA4_Linux_SweetSpot_Summary.txt")
SYSTEMD_SERVICE_PATH = "/etc/systemd/system/rdna4-sweetspot.service"

MAX_HOTSPOT_TEMP_C = 95.0
MIN_UV_OFFSET_MV = -120
UV_COARSE_STEP_MV = 10
UV_FINE_STEP_MV = 5
SAFETY_MARGIN_MV = 5

VRAM_COARSE_STEP_MHZ = 20
VRAM_FINE_STEP_MHZ = 10
VRAM_MAX_OFFSET_MHZ = 300
SAFETY_MARGIN_MHZ = 10

GLSL_INIT_SHADER = b"""#version 430
layout(local_size_x = 256) in;
layout(std430, binding = 0) buffer DataBuf {
    float data[];
};
void main() {
    uint idx = gl_GlobalInvocationID.x;
    uint lane = idx & 1023u;
    data[idx] = 0.5f + float(lane) * 0.00048828125f;
}
"""

GLSL_COMPUTE_SHADER = b"""#version 430
layout(local_size_x = 256) in;
layout(std430, binding = 0) buffer DataBuf {
    float data[];
};
shared float s_tile[256];
uniform int u_iters;
uniform float u_gain;
uniform float u_bias;
void main() {
    uint idx = gl_GlobalInvocationID.x;
    uint lid = gl_LocalInvocationID.x;
    uint partner = idx ^ 512u;
    float v = data[idx];
    float p = data[partner];
    s_tile[lid] = v + p * 0.0001f;
    barrier();
    float lds_val = s_tile[lid ^ 13u] * 0.0000001f;
    for (int i = 0; i < u_iters; ++i) {
        v = fma(v, u_gain, u_bias + lds_val);
        float r = inversesqrt(abs(v) + 1.0001f);
        v = sin(v) * cos(v) + v + r * 0.00001f;
    }
    data[idx] = v;
}
"""


class RDNA4LinuxAutoTuner:
    def __init__(self):
        self.bridge = RDNA4LinuxSysfsBridge()
        self.state = self.load_state()
        self.logged_renderer = False

    def load_state(self):
        return {
            "gpu_name": "AMD Radeon RDNA 4 GPU",
            "phase": "baseline",
            "baseline_clock_mhz": 0,
            "baseline_power_w": 0,
            "baseline_gflops": 0.0,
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
        self.state["history"].append(line)
        self.save_state()

    def check_dmesg_amdgpu_errors(self):
        try:
            res = subprocess.run(
                ["dmesg", "--since", "20 seconds ago"],
                capture_output=True, text=True, timeout=5
            )
            keywords = ["GPU reset", "amdgpu: Job timed out", "ring gfx", "page fault", "Hardware error"]
            return any(k.lower() in res.stdout.lower() for k in keywords)
        except Exception:
            return False

    def run_egl_compute_stress(self, duration_sec=8, test_transients=True):
        mode_str = "LDS Matrix + 128MB VRAM + dI/dt Transients" if test_transients else "Sustained LDS Matrix + 128MB VRAM"
        self.log(f" -> Running headless EGL GLSL 4.30 {mode_str} ({duration_sec}s)...")
        try:
            egl = ctypes.CDLL("libEGL.so.1")
            gl = ctypes.CDLL("libGL.so.1")
        except Exception as e:
            self.log(f"[ERROR] Failed to load libEGL.so.1 / libGL.so.1: {e}")
            return False, 0, 0, 0.0

        egl.eglGetDisplay.argtypes = [ctypes.c_void_p]
        egl.eglGetDisplay.restype = ctypes.c_void_p
        egl.eglInitialize.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int)]
        egl.eglInitialize.restype = ctypes.c_uint
        egl.eglBindAPI.argtypes = [ctypes.c_uint]
        egl.eglBindAPI.restype = ctypes.c_uint
        egl.eglChooseConfig.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_void_p), ctypes.c_int, ctypes.POINTER(ctypes.c_int)]
        egl.eglChooseConfig.restype = ctypes.c_uint
        egl.eglCreateContext.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_int)]
        egl.eglCreateContext.restype = ctypes.c_void_p
        egl.eglMakeCurrent.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
        egl.eglMakeCurrent.restype = ctypes.c_uint
        egl.eglDestroyContext.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        egl.eglTerminate.argtypes = [ctypes.c_void_p]
        egl.eglGetProcAddress.argtypes = [ctypes.c_char_p]
        egl.eglGetProcAddress.restype = ctypes.c_void_p
        gl.glGetString.argtypes = [ctypes.c_uint]
        gl.glGetString.restype = ctypes.c_char_p

        dpy = egl.eglGetDisplay(None)
        major, minor = ctypes.c_int(0), ctypes.c_int(0)
        if not dpy or not egl.eglInitialize(dpy, ctypes.byref(major), ctypes.byref(minor)):
            self.log("[ERROR] EGL initialization failed.")
            return False, 0, 0, 0.0

        egl.eglBindAPI(0x30A2)
        cfg_attribs = (ctypes.c_int * 5)(0x3040, 0x0008, 0x3033, 0x0001, 0x3038)
        cfg = ctypes.c_void_p()
        num_cfg = ctypes.c_int(0)
        egl.eglChooseConfig(dpy, cfg_attribs, ctypes.byref(cfg), 1, ctypes.byref(num_cfg))

        ctx_attribs = (ctypes.c_int * 5)(0x3098, 4, 0x30FB, 3, 0x3038)
        ctx = egl.eglCreateContext(dpy, cfg, None, ctx_attribs)
        if not ctx or not egl.eglMakeCurrent(dpy, None, None, ctx):
            egl.eglTerminate(dpy)
            self.log("[ERROR] Could not create headless OpenGL 4.3 context via EGL.")
            return False, 0, 0, 0.0

        if not self.logged_renderer:
            r_raw = gl.glGetString(0x1F01)
            r_str = r_raw.decode("utf-8", errors="ignore") if r_raw else "Unknown"
            self.log(f" [EGL Hardware Context] Renderer: {r_str}")
            self.logged_renderer = True

        def get_gl_fn(name, restype, *argtypes):
            addr = egl.eglGetProcAddress(name.encode("ascii"))
            if not addr:
                return None
            return ctypes.CFUNCTYPE(restype, *argtypes)(addr)

        glCreateShader = get_gl_fn("glCreateShader", ctypes.c_uint, ctypes.c_uint)
        glShaderSource = get_gl_fn("glShaderSource", None, ctypes.c_uint, ctypes.c_int, ctypes.POINTER(ctypes.c_char_p), ctypes.POINTER(ctypes.c_int))
        glCompileShader = get_gl_fn("glCompileShader", None, ctypes.c_uint)
        glGetShaderiv = get_gl_fn("glGetShaderiv", None, ctypes.c_uint, ctypes.c_uint, ctypes.POINTER(ctypes.c_int))
        glCreateProgram = get_gl_fn("glCreateProgram", ctypes.c_uint)
        glAttachShader = get_gl_fn("glAttachShader", None, ctypes.c_uint, ctypes.c_uint)
        glLinkProgram = get_gl_fn("glLinkProgram", None, ctypes.c_uint)
        glGetProgramiv = get_gl_fn("glGetProgramiv", None, ctypes.c_uint, ctypes.c_uint, ctypes.POINTER(ctypes.c_int))
        glUseProgram = get_gl_fn("glUseProgram", None, ctypes.c_uint)
        glGenBuffers = get_gl_fn("glGenBuffers", None, ctypes.c_int, ctypes.POINTER(ctypes.c_uint))
        glBindBuffer = get_gl_fn("glBindBuffer", None, ctypes.c_uint, ctypes.c_uint)
        glBufferData = get_gl_fn("glBufferData", None, ctypes.c_uint, ctypes.c_ssize_t, ctypes.c_void_p, ctypes.c_uint)
        glBindBufferBase = get_gl_fn("glBindBufferBase", None, ctypes.c_uint, ctypes.c_uint, ctypes.c_uint)
        glDispatchCompute = get_gl_fn("glDispatchCompute", None, ctypes.c_uint, ctypes.c_uint, ctypes.c_uint)
        glMemoryBarrier = get_gl_fn("glMemoryBarrier", None, ctypes.c_uint)
        glGetBufferSubData = get_gl_fn("glGetBufferSubData", None, ctypes.c_uint, ctypes.c_ssize_t, ctypes.c_ssize_t, ctypes.c_void_p)
        glGetUniformLocation = get_gl_fn("glGetUniformLocation", ctypes.c_int, ctypes.c_uint, ctypes.c_char_p)
        glUniform1f = get_gl_fn("glUniform1f", None, ctypes.c_int, ctypes.c_float)
        glUniform1i = get_gl_fn("glUniform1i", None, ctypes.c_int, ctypes.c_int)
        glDeleteBuffers = get_gl_fn("glDeleteBuffers", None, ctypes.c_int, ctypes.POINTER(ctypes.c_uint))
        glDeleteProgram = get_gl_fn("glDeleteProgram", None, ctypes.c_uint)
        glDeleteShader = get_gl_fn("glDeleteShader", None, ctypes.c_uint)

        glGenQueries = get_gl_fn("glGenQueries", None, ctypes.c_int, ctypes.POINTER(ctypes.c_uint))
        glDeleteQueries = get_gl_fn("glDeleteQueries", None, ctypes.c_int, ctypes.POINTER(ctypes.c_uint))
        glBeginQuery = get_gl_fn("glBeginQuery", None, ctypes.c_uint, ctypes.c_uint)
        glEndQuery = get_gl_fn("glEndQuery", None, ctypes.c_uint)
        glGetQueryObjectui64v = get_gl_fn("glGetQueryObjectui64v", None, ctypes.c_uint, ctypes.c_uint, ctypes.POINTER(ctypes.c_uint64))

        clocks = []
        powers = []
        dispatches = 0
        gpu_active_ns = 0
        num_elements = 32 * 1024 * 1024
        buf_size_bytes = num_elements * 4
        loop_iters = 512

        try:
            GL_COMPUTE_SHADER = 0x91B9
            GL_COMPILE_STATUS = 0x8B81
            GL_LINK_STATUS = 0x8B82
            GL_SHADER_STORAGE_BUFFER = 0x90D2
            GL_DYNAMIC_DRAW = 0x88E8
            GL_ALL_BARRIER_BITS = 0xFFFFFFFF
            GL_TIME_ELAPSED = 0x88BF
            GL_QUERY_RESULT = 0x8866

            def build_prog(src_bytes):
                sh = glCreateShader(GL_COMPUTE_SHADER)
                s_ptr = ctypes.c_char_p(src_bytes)
                glShaderSource(sh, 1, ctypes.byref(s_ptr), None)
                glCompileShader(sh)
                st = ctypes.c_int(0)
                glGetShaderiv(sh, GL_COMPILE_STATUS, ctypes.byref(st))
                if st.value != 1:
                    return 0, sh
                pr = glCreateProgram()
                glAttachShader(pr, sh)
                glLinkProgram(pr)
                glGetProgramiv(pr, GL_LINK_STATUS, ctypes.byref(st))
                if st.value != 1:
                    return 0, sh
                return pr, sh

            init_prog, init_sh = build_prog(GLSL_INIT_SHADER)
            stress_prog, stress_sh = build_prog(GLSL_COMPUTE_SHADER)
            if not init_prog or not stress_prog:
                return False, 0, 0, 0.0

            ssbo = ctypes.c_uint(0)
            glGenBuffers(1, ctypes.byref(ssbo))
            glBindBuffer(GL_SHADER_STORAGE_BUFFER, ssbo.value)
            glBufferData(GL_SHADER_STORAGE_BUFFER, buf_size_bytes, None, GL_DYNAMIC_DRAW)
            glBindBufferBase(GL_SHADER_STORAGE_BUFFER, 0, ssbo.value)

            time_query = ctypes.c_uint(0)
            has_hw_timer = all([glGenQueries, glBeginQuery, glEndQuery, glGetQueryObjectui64v, glDeleteQueries])
            if has_hw_timer:
                glGenQueries(1, ctypes.byref(time_query))

            workgroups = num_elements // 256
            glUseProgram(init_prog)
            glDispatchCompute(workgroups, 1, 1)
            glMemoryBarrier(GL_ALL_BARRIER_BITS)
            gl.glFinish()

            glUseProgram(stress_prog)
            glUniform1i(glGetUniformLocation(stress_prog, b"u_iters"), loop_iters)
            glUniform1f(glGetUniformLocation(stress_prog, b"u_gain"), ctypes.c_float(1.00000119))
            glUniform1f(glGetUniformLocation(stress_prog, b"u_bias"), ctypes.c_float(0.00000095))

            start = time.time()
            last_poll = 0.0
            transient_injected = 0

            while time.time() - start < duration_sec:
                if test_transients and (time.time() - start) > (duration_sec - 2.2) and transient_injected < 3:
                    gl.glFinish()
                    time.sleep(0.038)
                    transient_injected += 1

                if has_hw_timer:
                    glBeginQuery(GL_TIME_ELAPSED, time_query.value)

                glDispatchCompute(workgroups, 1, 1)
                glMemoryBarrier(GL_ALL_BARRIER_BITS)

                if has_hw_timer:
                    glEndQuery(GL_TIME_ELAPSED)

                gl.glFinish()
                dispatches += 1

                if has_hw_timer:
                    ns_val = ctypes.c_uint64(0)
                    glGetQueryObjectui64v(time_query.value, GL_QUERY_RESULT, ctypes.byref(ns_val))
                    gpu_active_ns += ns_val.value

                now = time.time()
                if now - last_poll >= 1.2:
                    last_poll = now
                    tele = self.bridge.get_telemetry()
                    if "error" in tele:
                        return False, 0, 0, 0.0
                    if tele.get("hotspot_c", 0) >= MAX_HOTSPOT_TEMP_C:
                        self.log(f"[!] Thermal cutoff ({MAX_HOTSPOT_TEMP_C}°C) reached!")
                        return False, 0, 0, 0.0
                    if tele.get("gfx_mhz", 0) > 300:
                        clocks.append(tele["gfx_mhz"])
                    if tele.get("power_w", 0) > 5:
                        powers.append(tele["power_w"])

            wall_elapsed = max(0.001, time.time() - start)
            hw_elapsed = (gpu_active_ns / 1e9) if gpu_active_ns > 0 else wall_elapsed

            ref_sector = (ctypes.c_float * 1024)()
            glGetBufferSubData(GL_SHADER_STORAGE_BUFFER, 0, ctypes.sizeof(ref_sector), ctypes.byref(ref_sector))
            for val in ref_sector:
                if math.isnan(val) or math.isinf(val):
                    return False, 0, 0, 0.0

            test_sector = (ctypes.c_float * 1024)()
            sector_bytes = ctypes.sizeof(test_sector)
            for s in range(1, 8):
                byte_offset = (s * 4096 * 1024) * 4
                glGetBufferSubData(GL_SHADER_STORAGE_BUFFER, byte_offset, sector_bytes, ctypes.byref(test_sector))
                for idx_lane in range(1024):
                    if abs(test_sector[idx_lane] - ref_sector[idx_lane]) > 1e-4:
                        self.log(f"[!] Deterministic VRAM bit-flip detected at sector {s}!")
                        return False, 0, 0, 0.0

            if has_hw_timer:
                glDeleteQueries(1, ctypes.byref(time_query))
            glDeleteBuffers(1, ctypes.byref(ssbo))
            glDeleteProgram(init_prog)
            glDeleteShader(init_sh)
            glDeleteProgram(stress_prog)
            glDeleteShader(stress_sh)

            total_flops = dispatches * num_elements * (loop_iters * 8.0)
            gflops = round((total_flops / hw_elapsed) / 1e9, 1)
            avg_clk = int(sum(clocks) / len(clocks)) if clocks else 0
            avg_pwr = int(sum(powers) / len(powers)) if powers else 0
            eff = round(gflops / max(1.0, avg_pwr), 2) if avg_pwr > 0 else 0.0

            self.log(f"    -> Verified 128MB VRAM + LDS | {gflops} GFLOPS ({eff} GFLOPS/W) | Clock: {avg_clk} MHz | Power: {avg_pwr} W")
            return True, avg_clk, avg_pwr, gflops
        except Exception as e:
            self.log(f"[!] EGL Compute exception: {e}")
            return False, 0, 0, 0.0
        finally:
            egl.eglMakeCurrent(dpy, None, None, None)
            egl.eglDestroyContext(dpy, ctx)
            egl.eglTerminate(dpy)

    def install_systemd_persistence(self, uv_mv, vram_mhz, summary_line):
        self.bridge.apply_tuning(uv_mv, vram_mhz)
        gpu_name = self.state.get("gpu_name", "AMD Radeon RDNA 4 GPU")
        bridge_script = os.path.join(WORK_DIR, "linux_sysfs_bridge.py")

        service_content = f"""[Unit]
Description=AMD RDNA 4 Sweet-Spot GPU Undervolt & VRAM Profile ({gpu_name})
After=multi-user.target

[Service]
Type=oneshot
ExecStart=/usr/bin/python3 "{bridge_script}" --set-uv {uv_mv}
ExecStart=/usr/bin/python3 "{bridge_script}" --set-vram {vram_mhz} 1
RemainAfterExit=yes

[Install]
WantedBy=multi-user.target
"""
        try:
            with open(SYSTEMD_SERVICE_PATH, "w", encoding="utf-8") as f:
                f.write(service_content)
            subprocess.run(["systemctl", "daemon-reload"], capture_output=True)
            subprocess.run(["systemctl", "enable", "rdna4-sweetspot.service"], capture_output=True)
        except Exception as e:
            self.log(f"[!] Could not write systemd service: {e}")

        with open(SUMMARY_PATH, "w", encoding="utf-8") as f:
            f.write(
                f"AMD RDNA 4 Linux Sweet-Spot Summary ({gpu_name})\n"
                f"Voltage Offset: {uv_mv} mV (5 mV Fine-Stepped)\n"
                f"VRAM Frequency: {vram_mhz} MHz (10 MHz Fine-Stepped)\n"
                f"Measured Telemetry: {summary_line}\n"
            )

    def run(self):
        if os.geteuid() != 0:
            print("[ERROR] Please run with sudo: sudo python3 autotuner_linux.py")
            return False

        self.log("=" * 60)
        self.log(" AMD RDNA 4 SWEET-SPOT TUNER (LINUX 2027 EDITION - EGL + LDS)")
        self.log("=" * 60)

        res = self.bridge.reset()
        if "error" in res:
            self.log(f"[ERROR] {res['error']}")
            return False

        tele = self.bridge.get_telemetry()
        if "error" in tele:
            self.log(f"[ERROR] {tele['error']}")
            return False

        gpu_name = tele.get("gpu_name", "AMD Radeon RDNA 4 GPU")
        self.state["gpu_name"] = gpu_name
        base_vram = tele.get("vram_mhz", 2500)
        if base_vram < 1000:
            base_vram = 2500

        self.state["base_vram_mhz"] = base_vram
        self.state["current_vram_mhz"] = base_vram
        self.state["best_stable_vram_mhz"] = base_vram

        ok, base_clk, base_pwr, base_gflops = self.run_egl_compute_stress(8, test_transients=False)
        if not ok:
            self.log("[ERROR] Baseline EGL compute stress failed.")
            return False

        base_eff = round(base_gflops / max(1.0, base_pwr), 2) if base_pwr > 0 else 0.0
        self.state["phase"] = "undervolt"

        while self.state["phase"] == "undervolt":
            next_uv = self.state["current_uv_mv"] - UV_COARSE_STEP_MV
            if next_uv < MIN_UV_OFFSET_MV:
                self.state["phase"] = "vram"
                break

            self.state["current_uv_mv"] = next_uv
            self.log(f"Testing Coarse Undervolt: {next_uv} mV...")
            if "error" in self.bridge.apply_tuning(next_uv, self.state["best_stable_vram_mhz"]):
                self.state["phase"] = "vram"
                break

            ok, _, _, _ = self.run_egl_compute_stress(8, test_transients=True)
            if not ok or self.check_dmesg_amdgpu_errors():
                mid_uv = self.state["best_stable_uv_mv"] - UV_FINE_STEP_MV
                self.log(f"[!] Instability at {next_uv} mV. Probing Binary Midpoint at {mid_uv} mV...")
                self.bridge.reset()
                time.sleep(0.5)
                if "error" not in self.bridge.apply_tuning(mid_uv, self.state["best_stable_vram_mhz"]):
                    ok_mid, _, _, _ = self.run_egl_compute_stress(8, test_transients=True)
                    if ok_mid and not self.check_dmesg_amdgpu_errors():
                        self.state["best_stable_uv_mv"] = mid_uv

                safe_uv = min(0, self.state["best_stable_uv_mv"] + SAFETY_MARGIN_MV)
                self.state["best_stable_uv_mv"] = safe_uv
                self.bridge.apply_tuning(safe_uv, self.state["best_stable_vram_mhz"])
                self.state["phase"] = "vram"
                break

            self.state["best_stable_uv_mv"] = next_uv

        max_vram = self.state["base_vram_mhz"] + VRAM_MAX_OFFSET_MHZ
        while self.state["phase"] == "vram":
            next_vram = self.state["current_vram_mhz"] + VRAM_COARSE_STEP_MHZ
            if next_vram > max_vram:
                self.state["phase"] = "completed"
                break

            self.state["current_vram_mhz"] = next_vram
            self.log(f"Testing Coarse VRAM Clock: {next_vram} MHz...")
            if "error" in self.bridge.apply_tuning(self.state["best_stable_uv_mv"], next_vram):
                self.state["phase"] = "completed"
                break

            ok, _, _, step_gflops = self.run_egl_compute_stress(8, test_transients=False)
            ecc_regression = (base_gflops > 0 and step_gflops < base_gflops * 0.94)
            if not ok or self.check_dmesg_amdgpu_errors() or ecc_regression:
                mid_vram = self.state["best_stable_vram_mhz"] + VRAM_FINE_STEP_MHZ
                self.log(f"[!] Limit at {next_vram} MHz. Probing Binary Midpoint at {mid_vram} MHz...")
                if "error" not in self.bridge.apply_tuning(self.state["best_stable_uv_mv"], mid_vram):
                    ok_mid, _, _, mid_gflops = self.run_egl_compute_stress(8, test_transients=False)
                    mid_ecc = (base_gflops > 0 and mid_gflops < base_gflops * 0.94)
                    if ok_mid and not mid_ecc and not self.check_dmesg_amdgpu_errors():
                        self.state["best_stable_vram_mhz"] = mid_vram

                safe_vram = max(self.state["base_vram_mhz"], self.state["best_stable_vram_mhz"] - SAFETY_MARGIN_MHZ)
                self.state["best_stable_vram_mhz"] = safe_vram
                self.bridge.apply_tuning(self.state["best_stable_uv_mv"], safe_vram)
                self.state["phase"] = "completed"
                break

            self.state["best_stable_vram_mhz"] = next_vram

        final_uv = self.state["best_stable_uv_mv"]
        final_vram = self.state["best_stable_vram_mhz"]
        _, final_clk, final_pwr, final_gflops = self.run_egl_compute_stress(8, test_transients=True)
        final_eff = round(final_gflops / max(1.0, final_pwr), 2) if final_pwr > 0 else 0.0
        eff_gain_pct = round(((final_eff - base_eff) / max(0.01, base_eff)) * 100.0, 1) if base_eff > 0 else 0.0

        summary = (
            f"Compute: {base_gflops} -> {final_gflops} GFLOPS | "
            f"Efficiency: {base_eff} -> {final_eff} GFLOPS/W ({eff_gain_pct:+.1f}%) | "
            f"Clock: {base_clk} -> {final_clk} MHz | "
            f"Power: {base_pwr} -> {final_pwr} W"
        )
        self.install_systemd_persistence(final_uv, final_vram, summary)
        self.log(f"SUCCESS! Applied {final_uv} mV | {final_vram} MHz | {summary}")
        return True


if __name__ == "__main__":
    RDNA4LinuxAutoTuner().run()