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
MIN_UV_OFFSET_MV = -115
UV_COARSE_STEP_MV = 10
UV_FINE_STEP_MV = 5
SAFETY_MARGIN_MV = 10

VRAM_COARSE_STEP_MHZ = 20
VRAM_FINE_STEP_MHZ = 10
VRAM_MAX_OFFSET_MHZ = 300
SAFETY_MARGIN_MHZ = 15

GLSL_INIT_SHADER = b"""#version 430
layout(local_size_x = 256) in;
layout(std430, binding = 0) buffer DataBuf {
    vec4 data[];
};
void main() {
    uint idx = gl_GlobalInvocationID.x;
    uint lane = idx & 1023u;
    float base = 0.5f + float(lane) * 0.00048828125f;
    data[idx] = vec4(base, base * 1.1f, base * 1.2f, base * 1.3f);
}
"""

GLSL_CORE_SHADER = b"""#version 430
layout(local_size_x = 256) in;
layout(std430, binding = 0) buffer DataBuf {
    vec4 data[];
};
shared vec4 s_tile[256];
uniform int u_iters;
uniform float u_gain;
uniform float u_bias;
void main() {
    uint idx = gl_GlobalInvocationID.x;
    uint lid = gl_LocalInvocationID.x;
    uint partner = idx ^ 512u;
    vec4 v = data[idx];
    vec4 p = data[partner];
    s_tile[lid] = v + p * 0.0001f;
    barrier();
    vec4 lds_val = s_tile[lid ^ 13u] * 0.0000001f;
    for (int i = 0; i < u_iters; ++i) {
        v = fma(v, vec4(u_gain), vec4(u_bias) + lds_val);
        vec4 r = inversesqrt(abs(v) + vec4(1.0001f));
        v = sin(v) * cos(v) + v + r * 0.00001f;
    }
    data[idx] = v;
}
"""

GLSL_VRAM_BW_SHADER = b"""#version 430
layout(local_size_x = 256) in;
layout(std430, binding = 0) buffer DataBuf {
    vec4 data[];
};
uniform uint u_mask;
uniform float u_scale;
void main() {
    uint idx = gl_GlobalInvocationID.x;
    uint stride = 1048583u;
    vec4 acc = vec4(0.0f);
    uint pos = idx;
    for (int i = 0; i < 16; ++i) {
        pos = (pos + stride) & u_mask;
        acc = fma(data[pos], vec4(u_scale), acc);
    }
    data[idx] = fma(data[idx], vec4(0.99999f), acc * 0.000001f);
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
            "baseline_bw_gbps": 0.0,
            "peak_bw_gbps": 0.0,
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

    def run_egl_validation_pass(self, duration_sec=8, mode="core_uv"):
        if mode == "vram_ecc":
            self.log(f" -> Running 256MB GDDR6 Cache-Busting Bandwidth & ECC Detector ({duration_sec}s)...")
        else:
            self.log(f" -> Running Dual-Stage Core Stress (Full-Load + Max-Boost Sniper, {duration_sec}s)...")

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
        glUniform1ui = get_gl_fn("glUniform1ui", None, ctypes.c_int, ctypes.c_uint)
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
        num_vec4 = 16 * 1024 * 1024
        buf_size_bytes = num_vec4 * 16
        loop_iters = 256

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
            active_src = GLSL_VRAM_BW_SHADER if mode == "vram_ecc" else GLSL_CORE_SHADER
            stress_prog, stress_sh = build_prog(active_src)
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

            full_workgroups = num_vec4 // 256
            glUseProgram(init_prog)
            glDispatchCompute(full_workgroups, 1, 1)
            glMemoryBarrier(GL_ALL_BARRIER_BITS)
            gl.glFinish()

            glUseProgram(stress_prog)
            if mode == "vram_ecc":
                glUniform1ui(glGetUniformLocation(stress_prog, b"u_mask"), ctypes.c_uint(num_vec4 - 1))
                glUniform1f(glGetUniformLocation(stress_prog, b"u_scale"), ctypes.c_float(1.00000119))
            else:
                glUniform1i(glGetUniformLocation(stress_prog, b"u_iters"), loop_iters)
                glUniform1f(glGetUniformLocation(stress_prog, b"u_gain"), ctypes.c_float(1.00000119))
                glUniform1f(glGetUniformLocation(stress_prog, b"u_bias"), ctypes.c_float(0.00000095))

            start = time.time()
            last_poll = 0.0

            while time.time() - start < duration_sec:
                elapsed_so_far = time.time() - start
                if mode == "core_uv" and elapsed_so_far > (duration_sec * 0.62):
                    gl.glFinish()
                    time.sleep(0.012)
                    current_wg = full_workgroups // 8
                else:
                    current_wg = full_workgroups

                if has_hw_timer:
                    glBeginQuery(GL_TIME_ELAPSED, time_query.value)

                glDispatchCompute(current_wg, 1, 1)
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
                        return False, 0, 0, 0.0
                    if tele.get("gfx_mhz", 0) > 300:
                        clocks.append(tele["gfx_mhz"])
                    if tele.get("power_w", 0) > 5:
                        powers.append(tele["power_w"])

            wall_elapsed = max(0.001, time.time() - start)
            hw_elapsed = (gpu_active_ns / 1e9) if gpu_active_ns > 0 else wall_elapsed

            ref_sector = (ctypes.c_float * 4096)()
            glGetBufferSubData(GL_SHADER_STORAGE_BUFFER, 0, ctypes.sizeof(ref_sector), ctypes.byref(ref_sector))
            for val in ref_sector:
                if math.isnan(val) or math.isinf(val):
                    return False, 0, 0, 0.0

            test_sector = (ctypes.c_float * 4096)()
            sector_bytes = ctypes.sizeof(test_sector)
            for s in range(1, 8):
                byte_offset = s * 32 * 1024 * 1024
                glGetBufferSubData(GL_SHADER_STORAGE_BUFFER, byte_offset, sector_bytes, ctypes.byref(test_sector))
                for idx_lane in range(4096):
                    if abs(test_sector[idx_lane] - ref_sector[idx_lane]) > 1e-3:
                        return False, 0, 0, 0.0

            if has_hw_timer:
                glDeleteQueries(1, ctypes.byref(time_query))
            glDeleteBuffers(1, ctypes.byref(ssbo))
            glDeleteProgram(init_prog)
            glDeleteShader(init_sh)
            glDeleteProgram(stress_prog)
            glDeleteShader(stress_sh)

            avg_clk = int(sum(clocks) / len(clocks)) if clocks else 0
            avg_pwr = int(sum(powers) / len(powers)) if powers else 0

            if mode == "vram_ecc":
                total_bytes = dispatches * num_vec4 * 288.0
                gbps = round((total_bytes / hw_elapsed) / 1e9, 2)
                self.log(f"    -> 256MB GDDR6 Bandwidth: {gbps} GB/s (HW-Timer) | Clock: {avg_clk} MHz | Power: {avg_pwr} W")
                return True, avg_clk, avg_pwr, gbps
            else:
                total_flops = dispatches * num_vec4 * 4.0 * (loop_iters * 8.0)
                gflops = round((total_flops / hw_elapsed) / 1e9, 1)
                self.log(f"    -> Core Verified | {gflops} GFLOPS | Clock: {avg_clk} MHz | Power: {avg_pwr} W")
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
                f"Voltage Offset: {uv_mv} mV\n"
                f"VRAM Frequency: {vram_mhz} MHz\n"
                f"Measured Telemetry: {summary_line}\n"
            )

    def run(self):
        if os.geteuid() != 0:
            print("[ERROR] Please run with sudo: sudo python3 autotuner_linux.py")
            return False

        self.log("=" * 64)
        self.log(" AMD RDNA 4 SWEET-SPOT STUDIO (LINUX 256MB GDDR6 ECC EDITION)")
        self.log("=" * 64)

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

        ok_c, base_clk, base_pwr, base_gflops = self.run_egl_validation_pass(7, mode="core_uv")
        ok_bw, _, _, base_bw_gbps = self.run_egl_validation_pass(6, mode="vram_ecc")
        if not ok_c or not ok_bw:
            self.log("[ERROR] Baseline EGL compute stress failed.")
            return False

        self.state["peak_bw_gbps"] = base_bw_gbps
        self.state["phase"] = "undervolt"

        while self.state["phase"] == "undervolt":
            next_uv = self.state["current_uv_mv"] - UV_COARSE_STEP_MV
            if next_uv < MIN_UV_OFFSET_MV:
                safe_uv = min(0, self.state["best_stable_uv_mv"] + SAFETY_MARGIN_MV)
                self.state["best_stable_uv_mv"] = safe_uv
                self.bridge.apply_tuning(safe_uv, self.state["best_stable_vram_mhz"])
                self.state["phase"] = "vram"
                break

            self.state["current_uv_mv"] = next_uv
            self.log(f"Testing Core Undervolt: {next_uv} mV...")
            if "error" in self.bridge.apply_tuning(next_uv, self.state["best_stable_vram_mhz"]):
                self.state["phase"] = "vram"
                break

            ok, _, _, _ = self.run_egl_validation_pass(8, mode="core_uv")
            if not ok or self.check_dmesg_amdgpu_errors():
                mid_uv = self.state["best_stable_uv_mv"] - UV_FINE_STEP_MV
                self.bridge.reset()
                time.sleep(0.5)
                if "error" not in self.bridge.apply_tuning(mid_uv, self.state["best_stable_vram_mhz"]):
                    ok_mid, _, _, _ = self.run_egl_validation_pass(8, mode="core_uv")
                    if ok_mid and not self.check_dmesg_amdgpu_errors():
                        self.state["best_stable_uv_mv"] = mid_uv

                safe_uv = min(0, self.state["best_stable_uv_mv"] + SAFETY_MARGIN_MV)
                self.state["best_stable_uv_mv"] = safe_uv
                self.bridge.apply_tuning(safe_uv, self.state["best_stable_vram_mhz"])
                self.state["phase"] = "vram"
                break

            self.state["best_stable_uv_mv"] = next_uv

        max_vram = self.state["base_vram_mhz"] + VRAM_MAX_OFFSET_MHZ
        plateau_strikes = 0

        while self.state["phase"] == "vram":
            next_vram = self.state["current_vram_mhz"] + VRAM_COARSE_STEP_MHZ
            if next_vram > max_vram:
                safe_vram = max(self.state["base_vram_mhz"], self.state["best_stable_vram_mhz"] - SAFETY_MARGIN_MHZ)
                self.state["best_stable_vram_mhz"] = safe_vram
                self.bridge.apply_tuning(self.state["best_stable_uv_mv"], safe_vram)
                self.state["phase"] = "completed"
                break

            self.state["current_vram_mhz"] = next_vram
            self.log(f"Testing GDDR6 Clock: {next_vram} MHz...")
            if "error" in self.bridge.apply_tuning(self.state["best_stable_uv_mv"], next_vram):
                self.state["phase"] = "completed"
                break

            ok, _, _, step_bw = self.run_egl_validation_pass(7, mode="vram_ecc")
            peak_bw = self.state["peak_bw_gbps"]
            ecc_drop = (peak_bw > 0 and step_bw < peak_bw * 0.992)
            no_scaling = (peak_bw > 0 and step_bw <= peak_bw * 1.0015)

            if no_scaling and not ecc_drop:
                plateau_strikes += 1
            else:
                plateau_strikes = 0

            if not ok or self.check_dmesg_amdgpu_errors() or ecc_drop or plateau_strikes >= 2:
                safe_vram = max(self.state["base_vram_mhz"], self.state["best_stable_vram_mhz"] - SAFETY_MARGIN_MHZ)
                self.state["best_stable_vram_mhz"] = safe_vram
                self.bridge.apply_tuning(self.state["best_stable_uv_mv"], safe_vram)
                self.state["phase"] = "completed"
                break

            if step_bw > self.state["peak_bw_gbps"]:
                self.state["peak_bw_gbps"] = step_bw
            self.state["best_stable_vram_mhz"] = next_vram

        final_uv = self.state["best_stable_uv_mv"]
        final_vram = self.state["best_stable_vram_mhz"]
        _, final_clk, final_pwr, final_gflops = self.run_egl_validation_pass(7, mode="core_uv")
        _, _, _, final_bw = self.run_egl_validation_pass(6, mode="vram_ecc")

        summary = f"VRAM BW: {base_bw_gbps} -> {final_bw} GB/s | Compute: {base_gflops} -> {final_gflops} GFLOPS | Clock: {base_clk} -> {final_clk} MHz | Power: {base_pwr} -> {final_pwr} W"
        self.install_systemd_persistence(final_uv, final_vram, summary)
        self.log(f"SUCCESS! Applied {final_uv} mV | {final_vram} MHz | {summary}")
        return True


if __name__ == "__main__":
    RDNA4LinuxAutoTuner().run()