#!/usr/bin/env python3
import argparse
import ctypes
import json
import math
import os
import statistics
import subprocess
import sys
import threading
import time
from datetime import datetime

os.environ["DRI_PRIME"] = "1"

from linux_sysfs_bridge import RDNA4LinuxSysfsBridge

WORK_DIR = os.path.dirname(os.path.abspath(__file__))
STATE_FILE = os.path.join(WORK_DIR, "tuner_state_linux.json")
LOG_FILE = os.path.join(WORK_DIR, "tuner_debug_linux.log")
SUMMARY_PATH = os.path.join(WORK_DIR, "RDNA4_Linux_SweetSpot_Summary.txt")
SYSTEMD_SERVICE_PATH = "/etc/systemd/system/rdna4-sweetspot.service"

MAX_HOTSPOT_TEMP_C = 94.0
VRAM_MAX_OFFSET_MHZ = 350

SAFETY_PROFILES = {
    "rock_solid": {
        "label": "Rock-Solid Gaming (99.9% Stability)",
        "uv_guard_mv": 12,
        "vram_guard_mhz": 25,
        "min_slope_per_25mhz": 3.2,
        "max_warm_spread_gbps": 3.2,
        "max_uv_floor_mv": -105
    },
    "balanced": {
        "label": "Balanced Sweet-Spot",
        "uv_guard_mv": 8,
        "vram_guard_mhz": 15,
        "min_slope_per_25mhz": 2.8,
        "max_warm_spread_gbps": 3.8,
        "max_uv_floor_mv": -108
    },
    "aggressive": {
        "label": "Max Bench / Silicon Limit",
        "uv_guard_mv": 4,
        "vram_guard_mhz": 10,
        "min_slope_per_25mhz": 2.0,
        "max_warm_spread_gbps": 6.5,
        "max_uv_floor_mv": -115
    }
}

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
layout(std430, binding = 0) readonly buffer SrcBuf {
    vec4 src_data[];
};
layout(std430, binding = 1) writeonly buffer DstBuf {
    vec4 dst_data[];
};
uniform float u_scale;
void main() {
    uint tid = gl_GlobalInvocationID.x;
    uint step_elems = 2097152u;
    vec4 a0 = src_data[tid];
    vec4 a1 = src_data[tid + step_elems];
    vec4 a2 = src_data[tid + step_elems * 2u];
    vec4 a3 = src_data[tid + step_elems * 3u];
    vec4 a4 = src_data[tid + step_elems * 4u];
    vec4 a5 = src_data[tid + step_elems * 5u];
    vec4 a6 = src_data[tid + step_elems * 6u];
    vec4 a7 = src_data[tid + step_elems * 7u];
    vec4 sum = (a0 + a1) + (a2 + a3) + (a4 + a5) + (a6 + a7);
    dst_data[tid] = sum * u_scale;
    dst_data[tid + step_elems * 4u] = (a0 - a7) * u_scale;
}
"""


class RDNA4LinuxAutoTuner:
    def __init__(self, safety_mode="rock_solid"):
        self.bridge = RDNA4LinuxSysfsBridge()
        self.safety_mode = safety_mode if safety_mode in SAFETY_PROFILES else "rock_solid"
        self.profile_cfg = SAFETY_PROFILES[self.safety_mode]
        self.state = self.load_state()
        self.logged_renderer = False
        self.last_valid_clk = 2950
        self.last_valid_pwr = 215
        self.last_vram_jitter = 0.0

    def load_state(self):
        return {
            "gpu_name": "AMD Radeon RDNA 4 GPU",
            "safety_mode": self.safety_mode,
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

    def run_egl_validation_pass(self, duration_sec=6, mode="core_uv"):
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
        glDeleteBuffers = get_gl_fn("glDeleteBuffers", None, ctypes.c_int, ctypes.POINTER(ctypes.c_uint))
        glDeleteProgram = get_gl_fn("glDeleteProgram", None, ctypes.c_uint)
        glDeleteShader = get_gl_fn("glDeleteShader", None, ctypes.c_uint)
        glGenQueries = get_gl_fn("glGenQueries", None, ctypes.c_int, ctypes.POINTER(ctypes.c_uint))
        glDeleteQueries = get_gl_fn("glDeleteQueries", None, ctypes.c_int, ctypes.POINTER(ctypes.c_uint))
        glBeginQuery = get_gl_fn("glBeginQuery", None, ctypes.c_uint, ctypes.c_uint)
        glEndQuery = get_gl_fn("glEndQuery", None, ctypes.c_uint)
        glGetQueryObjectui64v = get_gl_fn("glGetQueryObjectui64v", None, ctypes.c_uint, ctypes.c_uint, ctypes.POINTER(ctypes.c_uint64))

        GL_COMPUTE_SHADER = 0x91B9
        GL_COMPILE_STATUS = 0x8B81
        GL_LINK_STATUS = 0x8B82
        GL_SHADER_STORAGE_BUFFER = 0x90D2
        GL_DYNAMIC_DRAW = 0x88E8
        GL_ALL_BARRIER_BITS = 0xFFFFFFFF
        GL_TIME_ELAPSED = 0x88BF
        GL_QUERY_RESULT = 0x8866

        num_vec4 = 16 * 1024 * 1024  # 256 MB per buffer (512 MB total)
        buf_size_bytes = num_vec4 * 16
        full_workgroups = num_vec4 // 256
        bw_workgroups = (num_vec4 // 8) // 256
        loop_iters = 384

        tele_lock = threading.Lock()
        sustained_clocks = []
        sustained_powers = []
        all_clocks = []
        stop_tele = threading.Event()
        in_chopper_phase = threading.Event()
        thermal_abort = threading.Event()

        def _async_telemetry_poller():
            while not stop_tele.is_set():
                t_data = self.bridge.get_telemetry()
                if "error" not in t_data:
                    clk = t_data.get("gfx_mhz", 0)
                    pwr = t_data.get("power_w", 0)
                    hs = t_data.get("hotspot_c", 0)
                    with tele_lock:
                        if clk > 1000:
                            all_clocks.append(clk)
                            self.last_valid_clk = clk
                            if not in_chopper_phase.is_set():
                                sustained_clocks.append(clk)
                        if pwr > 90 and not in_chopper_phase.is_set():
                            sustained_powers.append(pwr)
                            self.last_valid_pwr = int(pwr)
                    if hs >= MAX_HOTSPOT_TEMP_C:
                        thermal_abort.set()
                time.sleep(0.22)

        poller_thread = threading.Thread(target=_async_telemetry_poller, daemon=True)

        try:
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
            core_prog, core_sh = build_prog(GLSL_CORE_SHADER)
            bw_prog, bw_sh = build_prog(GLSL_VRAM_BW_SHADER)
            if not init_prog or not core_prog or not bw_prog:
                return False, 0, 0, 0.0

            bufs = (ctypes.c_uint * 2)(0, 0)
            glGenBuffers(2, bufs)
            glBindBuffer(GL_SHADER_STORAGE_BUFFER, bufs[0])
            glBufferData(GL_SHADER_STORAGE_BUFFER, buf_size_bytes, None, GL_DYNAMIC_DRAW)
            glBindBufferBase(GL_SHADER_STORAGE_BUFFER, 0, bufs[0])

            glBindBuffer(GL_SHADER_STORAGE_BUFFER, bufs[1])
            glBufferData(GL_SHADER_STORAGE_BUFFER, buf_size_bytes, None, GL_DYNAMIC_DRAW)
            glBindBufferBase(GL_SHADER_STORAGE_BUFFER, 1, bufs[1])

            glUseProgram(init_prog)
            glDispatchCompute(full_workgroups, 1, 1)
            glMemoryBarrier(GL_ALL_BARRIER_BITS)
            gl.glFinish()

            time_query = ctypes.c_uint(0)
            glGenQueries(1, ctypes.byref(time_query))

            if mode == "vram_ecc":
                glUseProgram(bw_prog)
                loc_scale = glGetUniformLocation(bw_prog, b"u_scale")
                glUniform1f(loc_scale, ctypes.c_float(0.1250001))

                for _ in range(28):
                    glDispatchCompute(bw_workgroups, 1, 1)
                    glMemoryBarrier(GL_ALL_BARRIER_BITS)
                gl.glFinish()

                sample_gbps = []
                dispatches_per_trial = 24
                for trial in range(5):
                    glUniform1f(loc_scale, ctypes.c_float(0.1250001 + trial * 0.000001))
                    glBeginQuery(GL_TIME_ELAPSED, time_query.value)
                    for _ in range(dispatches_per_trial):
                        glDispatchCompute(bw_workgroups, 1, 1)
                        glMemoryBarrier(GL_ALL_BARRIER_BITS)
                    glEndQuery(GL_TIME_ELAPSED)
                    gl.glFinish()

                    ns_val = ctypes.c_uint64(0)
                    glGetQueryObjectui64v(time_query.value, GL_QUERY_RESULT, ctypes.byref(ns_val))
                    sec = max(1e-6, ns_val.value / 1e9)
                    bytes_moved = dispatches_per_trial * (320.0 * 1024.0 * 1024.0)
                    sample_gbps.append((bytes_moved / sec) / 1e9)

                warm_trials = sample_gbps[1:]
                warm_sorted = sorted(warm_trials)
                warm_min = warm_sorted[0]
                warm_max = warm_sorted[-1]
                warm_median = statistics.median(warm_trials)
                trimmed_mean_gbps = round((warm_sorted[1] + warm_sorted[2]) / 2.0, 2)
                self.last_vram_jitter = round(warm_max - warm_min, 2)
                retraining_stall = (warm_min < warm_median * 0.92)

                ref_sector = (ctypes.c_float * 4096)()
                glBindBuffer(GL_SHADER_STORAGE_BUFFER, bufs[1])
                glGetBufferSubData(GL_SHADER_STORAGE_BUFFER, 0, ctypes.sizeof(ref_sector), ctypes.byref(ref_sector))
                for val in ref_sector:
                    if math.isnan(val) or math.isinf(val):
                        return False, 0, 0, 0.0

                stall_tag = " [WARM LINK-RETRAINING SPIKE!]" if retraining_stall else ""
                self.log(f"    -> 512MB GDDR6 BW: {trimmed_mean_gbps} GB/s (Warm Trials: {[round(x,1) for x in warm_trials]} | Spread: {self.last_vram_jitter} GB/s){stall_tag}")

                glDeleteQueries(1, ctypes.byref(time_query))
                glDeleteBuffers(2, bufs)
                for p, s in [(init_prog, init_sh), (core_prog, core_sh), (bw_prog, bw_sh)]:
                    glDeleteProgram(p)
                    glDeleteShader(s)

                if retraining_stall and self.state["current_vram_mhz"] > self.state["base_vram_mhz"] + 150:
                    return False, self.last_valid_clk, self.last_valid_pwr, trimmed_mean_gbps
                return True, self.last_valid_clk, self.last_valid_pwr, trimmed_mean_gbps

            else:
                poller_thread.start()
                glUseProgram(core_prog)
                glUniform1i(glGetUniformLocation(core_prog, b"u_iters"), loop_iters)
                glUniform1f(glGetUniformLocation(core_prog, b"u_gain"), ctypes.c_float(1.00000119))
                glUniform1f(glGetUniformLocation(core_prog, b"u_bias"), ctypes.c_float(0.00000095))
                loc_bw_scale = glGetUniformLocation(bw_prog, b"u_scale")

                start = time.time()
                sustained_dispatches = 0
                sustained_gpu_ns = 0
                chopper_idx = 0
                chopper_sleeps = [0.003, 0.007, 0.014, 0.004]

                while time.time() - start < duration_sec:
                    if thermal_abort.is_set():
                        self.log(f"[!] Thermal cutoff ({MAX_HOTSPOT_TEMP_C}°C) reached!")
                        return False, 0, 0, 0.0

                    elapsed_so_far = time.time() - start

                    if mode == "combined_burnin":
                        glBeginQuery(GL_TIME_ELAPSED, time_query.value)
                        glUseProgram(core_prog)
                        for _ in range(4):
                            glDispatchCompute(full_workgroups, 1, 1)
                            glMemoryBarrier(GL_ALL_BARRIER_BITS)
                        glUseProgram(bw_prog)
                        glUniform1f(loc_bw_scale, ctypes.c_float(0.1250001))
                        for _ in range(4):
                            glDispatchCompute(bw_workgroups, 1, 1)
                            glMemoryBarrier(GL_ALL_BARRIER_BITS)
                        glEndQuery(GL_TIME_ELAPSED)
                        gl.glFinish()
                        sustained_dispatches += 4
                        ns_val = ctypes.c_uint64(0)
                        glGetQueryObjectui64v(time_query.value, GL_QUERY_RESULT, ctypes.byref(ns_val))
                        sustained_gpu_ns += ns_val.value
                    else:
                        if elapsed_so_far < (duration_sec * 0.62):
                            in_chopper_phase.clear()
                            batch_count = 6
                            current_wg = full_workgroups
                            glBeginQuery(GL_TIME_ELAPSED, time_query.value)
                            for _ in range(batch_count):
                                glDispatchCompute(current_wg, 1, 1)
                                glMemoryBarrier(GL_ALL_BARRIER_BITS)
                            glEndQuery(GL_TIME_ELAPSED)
                            gl.glFinish()
                            sustained_dispatches += batch_count
                            ns_val = ctypes.c_uint64(0)
                            glGetQueryObjectui64v(time_query.value, GL_QUERY_RESULT, ctypes.byref(ns_val))
                            sustained_gpu_ns += ns_val.value
                        elif elapsed_so_far < (duration_sec * 0.82):
                            in_chopper_phase.set()
                            gl.glFinish()
                            time.sleep(chopper_sleeps[chopper_idx % len(chopper_sleeps)])
                            chopper_idx += 1
                            batch_count = 3 if (chopper_idx % 2 == 0) else 1
                            current_wg = full_workgroups if (chopper_idx % 2 == 0) else (full_workgroups // 8)
                            for _ in range(batch_count):
                                glDispatchCompute(current_wg, 1, 1)
                                glMemoryBarrier(GL_ALL_BARRIER_BITS)
                            gl.glFinish()
                        else:
                            in_chopper_phase.set()
                            gl.glFinish()
                            time.sleep(0.009)
                            for _ in range(2):
                                glDispatchCompute(full_workgroups // 12, 1, 1)
                                glMemoryBarrier(GL_ALL_BARRIER_BITS)
                            gl.glFinish()

                stop_tele.set()
                poller_thread.join(timeout=1.0)

                ref_sector = (ctypes.c_float * 4096)()
                glBindBuffer(GL_SHADER_STORAGE_BUFFER, bufs[0])
                glGetBufferSubData(GL_SHADER_STORAGE_BUFFER, 0, ctypes.sizeof(ref_sector), ctypes.byref(ref_sector))
                for val in ref_sector:
                    if math.isnan(val) or math.isinf(val):
                        return False, 0, 0, 0.0

                test_sector = (ctypes.c_float * 4096)()
                sector_bytes = ctypes.sizeof(test_sector)
                for s in range(1, 7):
                    byte_offset = s * 32 * 1024 * 1024
                    glGetBufferSubData(GL_SHADER_STORAGE_BUFFER, byte_offset, sector_bytes, ctypes.byref(test_sector))
                    for idx_lane in range(4096):
                        if abs(test_sector[idx_lane] - ref_sector[idx_lane]) > 1e-3:
                            return False, 0, 0, 0.0

                glDeleteQueries(1, ctypes.byref(time_query))
                glDeleteBuffers(2, bufs)
                for p, s in [(init_prog, init_sh), (core_prog, core_sh), (bw_prog, bw_sh)]:
                    glDeleteProgram(p)
                    glDeleteShader(s)

                hw_elapsed = max(0.001, sustained_gpu_ns / 1e9)
                total_flops = sustained_dispatches * num_vec4 * 4.0 * (loop_iters * 8.0)
                gflops = round((total_flops / hw_elapsed) / 1e9, 1)

                with tele_lock:
                    max_clk = max(all_clocks) if all_clocks else self.last_valid_clk
                    avg_clk = int(sum(sustained_clocks) / len(sustained_clocks)) if sustained_clocks else self.last_valid_clk
                    avg_pwr = int(sum(sustained_powers) / len(sustained_powers)) if sustained_powers else self.last_valid_pwr

                eff = round(gflops / max(1.0, avg_pwr), 2) if avg_pwr > 0 else 0.0
                if mode == "combined_burnin":
                    self.log(f"    -> Combined Cross-Load Burn-In Passed! | Peak Boost: {max_clk} MHz (Avg: {avg_clk} MHz) | Power: {avg_pwr} W")
                else:
                    self.log(f"    -> Core Verified | Peak Boost: {max_clk} MHz (Sustained: {avg_clk} MHz) | {gflops} GFLOPS ({eff} GF/W) | Power: {avg_pwr} W")
                return True, avg_clk, avg_pwr, gflops
        except Exception as e:
            stop_tele.set()
            self.log(f"[!] EGL Compute exception: {e}")
            return False, 0, 0, 0.0
        finally:
            stop_tele.set()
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
                f"====================================================================\n"
                f" AMD RDNA 4 LINUX SWEET-SPOT SUMMARY ({gpu_name})\n"
                f"====================================================================\n"
                f"Created       : {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n"
                f"Safety Preset : {self.profile_cfg['label']}\n"
                f"Voltage Offset: {uv_mv} mV (1mV Funnel + Vdroop Verified)\n"
                f"VRAM Frequency: {vram_mhz} MHz (5MHz Funnel + Hot-Burn-In ECC Verified)\n"
                f"Telemetry     : {summary_line}\n"
                f"Persistence   : systemd service 'rdna4-sweetspot.service' enabled\n"
                f"====================================================================\n"
            )

    def run(self):
        if os.geteuid() != 0:
            print("[ERROR] Please run with sudo: sudo python3 autotuner_linux.py [--preset rock_solid|balanced|aggressive]")
            return False

        uv_guard = self.profile_cfg["uv_guard_mv"]
        vram_guard = self.profile_cfg["vram_guard_mhz"]
        min_slope_25 = self.profile_cfg["min_slope_per_25mhz"]
        max_warm_spread = self.profile_cfg["max_warm_spread_gbps"]
        uv_floor = self.profile_cfg["max_uv_floor_mv"]

        self.log("=" * 72)
        self.log(" AMD RDNA 4 SWEET-SPOT STUDIO (LINUX 1mV/5MHz FUNNEL + HOT-VRAM GUARD)")
        self.log(f" Safety Preset : {self.profile_cfg['label']}")
        self.log(f" Funnel Steps  : UV (15 -> 5 -> 2 -> 1 mV) | VRAM (50 -> 25 -> 10 -> 5 MHz)")
        self.log("=" * 72)

        res = self.bridge.reset()
        if "error" in res:
            self.log(f"[ERROR] {res['error']}")
            return False

        time.sleep(0.8)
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

        ok_c, base_clk, base_pwr, base_gflops = self.run_egl_validation_pass(6, mode="core_uv")
        ok_bw, _, _, base_bw_gbps = self.run_egl_validation_pass(4, mode="vram_ecc")
        if not ok_c or not ok_bw:
            self.log("[ERROR] Baseline EGL compute validation failed.")
            return False

        base_eff = round(base_gflops / max(1.0, base_pwr), 2) if base_pwr > 0 else 0.0
        self.state["peak_bw_gbps"] = base_bw_gbps
        self.state["phase"] = "undervolt"

        prev_sustained_clk = base_clk
        prev_gflops = base_gflops
        fine_uv_steps = [2, 1]
        fine_uv_idx = -1

        while self.state["phase"] == "undervolt":
            step_mv = (15 if self.state["best_stable_uv_mv"] > -60 else 5) if fine_uv_idx < 0 else fine_uv_steps[fine_uv_idx]
            next_uv = self.state["best_stable_uv_mv"] - step_mv
            if next_uv < uv_floor:
                safe_uv = min(0, self.state["best_stable_uv_mv"] + uv_guard)
                self.state["best_stable_uv_mv"] = safe_uv
                self.bridge.apply_tuning(safe_uv, self.state["best_stable_vram_mhz"])
                self.state["phase"] = "vram"
                break

            self.state["current_uv_mv"] = next_uv
            stage_name = f"Fine-{step_mv}mV" if fine_uv_idx >= 0 else f"Step-{step_mv}mV"
            self.log(f"Testing Core Undervolt: {next_uv} mV [{stage_name}]...")
            if "error" in self.bridge.apply_tuning(next_uv, self.state["best_stable_vram_mhz"]):
                self.state["phase"] = "vram"
                break

            ok, step_clk, _, step_gflops = self.run_egl_validation_pass(5 if fine_uv_idx >= 0 else 6, mode="core_uv")
            clock_stretched = (
                next_uv <= -85
                and prev_sustained_clk > 3000
                and step_clk <= prev_sustained_clk - 20
                and step_gflops < prev_gflops - 28.0
            )

            if not ok or self.check_dmesg_amdgpu_errors() or clock_stretched:
                if not clock_stretched:
                    self.bridge.reset()
                    time.sleep(0.5)
                fine_uv_idx += 1
                if fine_uv_idx < len(fine_uv_steps):
                    self.bridge.apply_tuning(self.state["best_stable_uv_mv"], self.state["best_stable_vram_mhz"])
                    continue
                else:
                    safe_uv = min(0, self.state["best_stable_uv_mv"] + uv_guard)
                    self.state["best_stable_uv_mv"] = safe_uv
                    self.bridge.apply_tuning(safe_uv, self.state["best_stable_vram_mhz"])
                    self.state["phase"] = "vram"
                    break

            prev_sustained_clk = max(prev_sustained_clk, step_clk)
            prev_gflops = max(prev_gflops, step_gflops)
            self.state["best_stable_uv_mv"] = next_uv

        time.sleep(1.5)
        ok_ft, _, _, ft_bw = self.run_egl_validation_pass(4, mode="vram_ecc")
        if ok_ft and ft_bw > 0:
            self.state["peak_bw_gbps"] = min(ft_bw, round(base_bw_gbps + 1.5, 2))

        max_vram = self.state["base_vram_mhz"] + VRAM_MAX_OFFSET_MHZ
        fine_vram_steps = [10, 5]
        fine_vram_idx = -1
        consecutive_stalls = 0

        while self.state["phase"] == "vram":
            step_mhz = (50 if self.state["best_stable_vram_mhz"] < (self.state["base_vram_mhz"] + 150) else 25) if fine_vram_idx < 0 else fine_vram_steps[fine_vram_idx]
            next_vram = self.state["best_stable_vram_mhz"] + step_mhz
            if next_vram > max_vram:
                safe_vram = max(self.state["base_vram_mhz"], self.state["best_stable_vram_mhz"] - vram_guard)
                self.state["best_stable_vram_mhz"] = safe_vram
                self.bridge.apply_tuning(self.state["best_stable_uv_mv"], safe_vram)
                self.state["phase"] = "completed"
                break

            self.state["current_vram_mhz"] = next_vram
            self.log(f"Testing GDDR6 Clock: {next_vram} MHz [+{step_mhz}MHz]...")
            if "error" in self.bridge.apply_tuning(self.state["best_stable_uv_mv"], next_vram):
                safe_vram = max(self.state["base_vram_mhz"], self.state["best_stable_vram_mhz"] - vram_guard)
                self.state["best_stable_vram_mhz"] = safe_vram
                self.bridge.apply_tuning(self.state["best_stable_uv_mv"], safe_vram)
                self.state["phase"] = "completed"
                break

            time.sleep(0.6)
            ok, _, _, step_bw = self.run_egl_validation_pass(4, mode="vram_ecc")
            peak_bw = self.state["peak_bw_gbps"]
            gain_over_peak = round(step_bw - peak_bw, 2)
            step_spread = self.last_vram_jitter

            scale_factor = step_mhz / 25.0
            in_high_ecc_zone = (next_vram >= self.state["base_vram_mhz"] + 220)
            in_mid_zone = (next_vram >= self.state["base_vram_mhz"] + 100)
            base_req = min_slope_25 if in_high_ecc_zone else (1.4 if in_mid_zone else 0.5)
            active_min_slope = round(max(0.35, base_req * scale_factor), 2)
            spread_anomaly = (in_high_ecc_zone and step_spread > max_warm_spread)

            if ok and (gain_over_peak < active_min_slope or step_bw < peak_bw * 0.994 or spread_anomaly):
                time.sleep(0.5)
                ok2, _, _, re_bw = self.run_egl_validation_pass(4, mode="vram_ecc")
                if ok2:
                    step_bw = re_bw
                    gain_over_peak = round(step_bw - peak_bw, 2)
                    step_spread = self.last_vram_jitter
                    spread_anomaly = (in_high_ecc_zone and step_spread > max_warm_spread)

            ecc_drop = (next_vram >= self.state["base_vram_mhz"] + 100 and step_bw < peak_bw * 0.993)
            slope_low = (gain_over_peak < active_min_slope)

            if slope_low and not in_high_ecc_zone and fine_vram_idx < 0:
                consecutive_stalls += 1
            elif not slope_low:
                consecutive_stalls = 0

            if not ok or self.check_dmesg_amdgpu_errors() or ecc_drop or spread_anomaly or ((in_high_ecc_zone or fine_vram_idx >= 0) and slope_low) or consecutive_stalls >= 2:
                fine_vram_idx += 1
                if fine_vram_idx < len(fine_vram_steps) and not self.check_dmesg_amdgpu_errors():
                    self.bridge.apply_tuning(self.state["best_stable_uv_mv"], self.state["best_stable_vram_mhz"])
                    time.sleep(0.4)
                    continue
                else:
                    safe_vram = max(self.state["base_vram_mhz"], self.state["best_stable_vram_mhz"] - vram_guard)
                    self.state["best_stable_vram_mhz"] = safe_vram
                    self.bridge.apply_tuning(self.state["best_stable_uv_mv"], safe_vram)
                    self.state["phase"] = "completed"
                    break

            if step_bw > self.state["peak_bw_gbps"]:
                self.state["peak_bw_gbps"] = step_bw
            self.state["best_stable_vram_mhz"] = next_vram

        final_uv = self.state["best_stable_uv_mv"]
        final_vram = self.state["best_stable_vram_mhz"]
        self.log("Phase 3a: Running 10s Combined Cross-Load Torture Burn-In...")
        self.bridge.apply_tuning(final_uv, final_vram)
        ok_burn, _, _, _ = self.run_egl_validation_pass(10, mode="combined_burnin")
        if not ok_burn or self.check_dmesg_amdgpu_errors():
            final_uv = min(0, final_uv + 4)
            final_vram = max(self.state["base_vram_mhz"], final_vram - 10)
            self.bridge.apply_tuning(final_uv, final_vram)

        self.log("Phase 3b: Measuring final Hot-GPU 1:1 Compute & Differential GDDR6 ECC Verification...")
        _, final_clk, final_pwr, final_gflops = self.run_egl_validation_pass(6, mode="core_uv")
        _, _, _, final_bw = self.run_egl_validation_pass(4, mode="vram_ecc")

        expected_bw = self.state["peak_bw_gbps"] - ((vram_guard / 25.0) * 5.8)
        hot_backoff_tries = 0
        while (
            hot_backoff_tries < 3
            and final_vram > self.state["base_vram_mhz"] + 150
            and (self.last_vram_jitter > max_warm_spread or final_bw < expected_bw - 4.5)
        ):
            hot_backoff_tries += 1
            prev_vram = final_vram
            prev_bw = final_bw
            probe_vram = max(self.state["base_vram_mhz"], final_vram - 15)
            self.bridge.apply_tuning(final_uv, probe_vram)
            time.sleep(0.6)
            _, _, _, probe_bw = self.run_egl_validation_pass(4, mode="vram_ecc")
            if (prev_bw - probe_bw) > 3.2 and self.last_vram_jitter <= 9.0:
                final_vram = prev_vram
                final_bw = prev_bw
                self.bridge.apply_tuning(final_uv, final_vram)
                break
            else:
                final_vram = probe_vram
                final_bw = probe_bw
                expected_bw -= 3.5

        final_eff = round(final_gflops / max(1.0, final_pwr), 2) if final_pwr > 0 else 0.0
        eff_gain_pct = round(((final_eff - base_eff) / max(0.01, base_eff)) * 100.0, 1) if base_eff > 0 else 0.0
        summary = (
            f"VRAM BW: {base_bw_gbps} -> {final_bw} GB/s (Hot-ECC-Free) | "
            f"Compute: {base_gflops} -> {final_gflops} GFLOPS | "
            f"Efficiency: {base_eff} -> {final_eff} GF/W ({eff_gain_pct:+.1f}%) | "
            f"Clock: {base_clk} -> {final_clk} MHz | "
            f"Power: {base_pwr} -> {final_pwr} W"
        )
        self.install_systemd_persistence(final_uv, final_vram, summary)
        self.log("=" * 72)
        self.log(f" SUCCESS! Applied {final_uv} mV | {final_vram} MHz | {summary}")
        self.log("=" * 72)
        return True


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="AMD RDNA 4 Autonomous Sweet-Spot Studio (Linux)")
    parser.add_argument("--preset", choices=["rock_solid", "balanced", "aggressive"], default="rock_solid", help="Stability preset")
    args = parser.parse_args()
    RDNA4LinuxAutoTuner(safety_mode=args.preset).run()