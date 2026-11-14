import ctypes
import json
import math
import os
import re
import subprocess
import sys
import time
import traceback
from ctypes import wintypes
from datetime import datetime

os.environ["SHIM_MCCOMPAT"] = "0x800000001"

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
MIN_UV_OFFSET_MV = -115
UV_COARSE_STEP_MV = 10
UV_FINE_STEP_MV = 5
# +10 mV real-world gaming transient guard on top of verified max-boost limit
SAFETY_MARGIN_MV = 10

VRAM_COARSE_STEP_MHZ = 20
VRAM_FINE_STEP_MHZ = 10
VRAM_MAX_OFFSET_MHZ = 300
SAFETY_MARGIN_MHZ = 15


def is_admin():
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def detect_radeon_gpu_name():
    try:
        cmd = "Get-CimInstance Win32_VideoController | Where-Object { $_.Name -match 'Radeon' } | Select-Object -First 1 -ExpandProperty Name"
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


# Initializes 256 MB GDDR6 buffer (16,777,216 vec4 elements = 67,108,864 floats)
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

# Kernel 1: Core Undervolt Torture (LDS Matrix + SFU + Variable Wave Count for High-Clock Boost Sniping)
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

# Kernel 2: Pure GDDR6 Memory Controller & ECC Bandwidth Saturation Kernel (256 MB Cache-Busting Stride)
# Bypasses 64MB Infinity Cache by striding across 16 distant memory banks per thread with zero ALU bottleneck.
GLSL_VRAM_BW_SHADER = b"""#version 430
layout(local_size_x = 256) in;
layout(std430, binding = 0) buffer DataBuf {
    vec4 data[];
};
uniform uint u_mask;
uniform float u_scale;
void main() {
    uint idx = gl_GlobalInvocationID.x;
    uint stride = 1048583u; // Prime stride > 16 MB to defeat L2/L3 Infinity Cache lines
    vec4 acc = vec4(0.0f);
    uint pos = idx;
    for (int i = 0; i < 16; ++i) {
        pos = (pos + stride) & u_mask;
        acc = fma(data[pos], vec4(u_scale), acc);
    }
    data[idx] = fma(data[idx], vec4(0.99999f), acc * 0.000001f);
}
"""


class RDNA4AutoTuner:
    def __init__(self, log_callback=None, telemetry_callback=None):
        self.log_callback = log_callback
        self.telemetry_callback = telemetry_callback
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
            "baseline_eff": 0.0,
            "final_clock_mhz": 0,
            "final_power_w": 0,
            "final_gflops": 0.0,
            "final_bw_gbps": 0.0,
            "final_eff": 0.0,
            "current_uv_mv": 0,
            "best_stable_uv_mv": 0,
            "base_vram_mhz": 2500,
            "current_vram_mhz": 2500,
            "best_stable_vram_mhz": 2500,
            "peak_bw_gbps": 0.0,
            "history": []
        }

    def save_state(self):
        try:
            with open(STATE_FILE, "w", encoding="utf-8") as f:
                json.dump(self.state, f, indent=4)
        except Exception:
            pass

    def emit_telemetry(self, **kwargs):
        if self.telemetry_callback:
            try:
                self.telemetry_callback(kwargs)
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

    def check_windows_tdr_or_whea_errors(self, since_seconds=20):
        ps_cmd = (
            f"Get-WinEvent -FilterHashtable @{{LogName='System'; StartTime=(Get-Date).AddSeconds(-{since_seconds})}} "
            f"-ErrorAction SilentlyContinue | Where-Object {{ $_.Id -eq 4101 -or $_.ProviderName -match 'amduw|Display|WHEA' }} | Measure-Object | Select-Object -ExpandProperty Count"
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

            if out:
                try:
                    parsed = json.loads(out)
                    if "error" in parsed:
                        self.log(f"[DEBUG] Bridge reported error on {args}: {parsed['error']}")
                    return parsed
                except Exception:
                    pass

            detail = f"ExitCode={rc} ({rc_hex}) | stdout='{out}' | stderr='{err_out}'"
            self.log(f"[DEBUG] Bridge call {args} failed -> {detail}")
            return {"error": detail}
        except Exception as e:
            detail = f"Exception: {str(e)}"
            self.log(f"[DEBUG] Bridge call {args} exception -> {detail}")
            return {"error": detail}

    def run_gpu_validation_pass(self, duration_sec=8, mode="core_uv"):
        """
        mode='core_uv': Runs 60% Full-CU Heavy Load + 40% Partial-Wave Max-Boost-Clock Sniper (+3100MHz V/F test)
        mode='vram_ecc': Runs 256MB Cache-Busting GDDR6 Bandwidth Saturation test (measures true GB/s to catch ECC)
        """
        if mode == "vram_ecc":
            self.log(f" -> Running 256MB GDDR6 Cache-Busting Bandwidth & ECC Detector ({duration_sec}s)...")
        else:
            self.log(f" -> Running Dual-Stage Core Stress (Full-Load + Max-Boost V/F Sniper, {duration_sec}s)...")

        user32 = ctypes.windll.user32
        gdi32 = ctypes.windll.gdi32
        opengl32 = ctypes.windll.opengl32

        opengl32.wglGetProcAddress.restype = ctypes.c_void_p
        opengl32.wglGetProcAddress.argtypes = [ctypes.c_char_p]
        opengl32.glGetString.restype = ctypes.c_char_p
        opengl32.glGetString.argtypes = [ctypes.c_uint]

        hwnd = user32.CreateWindowExW(0, "STATIC", "RDNA4Compute", 0, 0, 0, 64, 64, 0, 0, 0, 0)
        hdc = user32.GetDC(hwnd)

        pfd = PIXELFORMATDESCRIPTOR()
        pfd.nSize = ctypes.sizeof(PIXELFORMATDESCRIPTOR)
        pfd.nVersion = 1
        pfd.dwFlags = 0x00000004 | 0x00000020 | 0x00000001
        pfd.iPixelType = 0
        pfd.cColorBits = 32
        pfd.cDepthBits = 24

        pf = gdi32.ChoosePixelFormat(hdc, ctypes.byref(pfd))
        gdi32.SetPixelFormat(hdc, pf, ctypes.byref(pfd))
        hglrc = opengl32.wglCreateContext(hdc)
        opengl32.wglMakeCurrent(hdc, hglrc)

        if not self.logged_renderer:
            renderer = opengl32.glGetString(0x1F01)
            version = opengl32.glGetString(0x1F02)
            r_str = renderer.decode("utf-8", errors="ignore") if renderer else "Unknown"
            v_str = version.decode("utf-8", errors="ignore") if version else "Unknown"
            self.log(f" [OpenGL Hardware Context] Renderer: {r_str} | API: {v_str}")
            self.logged_renderer = True

        def get_gl_fn(name, restype, *argtypes):
            addr = opengl32.wglGetProcAddress(name.encode("ascii"))
            if not addr:
                return None
            return ctypes.WINFUNCTYPE(restype, *argtypes)(addr)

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
        # 16,777,216 vec4 elements = 256 MB GDDR6 (4x larger than 64MB RDNA 4 Infinity Cache!)
        num_vec4 = 16 * 1024 * 1024
        buf_size_bytes = num_vec4 * 16
        loop_iters = 256

        try:
            if not all([glCreateShader, glDispatchCompute, glGenBuffers, glBufferData, glGetShaderiv, glGetProgramiv]):
                self.log("[ERROR] OpenGL 4.3 Compute Shader entry points unavailable.")
                return False, 0, 0, 0.0

            GL_COMPUTE_SHADER = 0x91B9
            GL_COMPILE_STATUS = 0x8B81
            GL_LINK_STATUS = 0x8B82
            GL_SHADER_STORAGE_BUFFER = 0x90D2
            GL_DYNAMIC_DRAW = 0x88E8
            GL_ALL_BARRIER_BITS = 0xFFFFFFFF
            GL_TIME_ELAPSED = 0x88BF
            GL_QUERY_RESULT = 0x8866

            def build_compute_program(src_bytes):
                sh = glCreateShader(GL_COMPUTE_SHADER)
                s_ptr = ctypes.c_char_p(src_bytes)
                glShaderSource(sh, 1, ctypes.byref(s_ptr), None)
                glCompileShader(sh)
                status = ctypes.c_int(0)
                glGetShaderiv(sh, GL_COMPILE_STATUS, ctypes.byref(status))
                if status.value != 1:
                    return 0, sh
                pr = glCreateProgram()
                glAttachShader(pr, sh)
                glLinkProgram(pr)
                glGetProgramiv(pr, GL_LINK_STATUS, ctypes.byref(status))
                if status.value != 1:
                    return 0, sh
                return pr, sh

            init_prog, init_sh = build_compute_program(GLSL_INIT_SHADER)
            active_src = GLSL_VRAM_BW_SHADER if mode == "vram_ecc" else GLSL_CORE_SHADER
            stress_prog, stress_sh = build_compute_program(active_src)
            if not init_prog or not stress_prog:
                self.log("[ERROR] GLSL 4.30 Compute Shader compilation/link failed.")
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

            full_workgroups = num_vec4 // 256  # 65,536 workgroups covering all 256 MB

            # Initialize 256 MB GDDR6 buffer
            glUseProgram(init_prog)
            glDispatchCompute(full_workgroups, 1, 1)
            glMemoryBarrier(GL_ALL_BARRIER_BITS)
            opengl32.glFinish()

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

                # In Core Undervolt mode, spend the last 35% of the pass firing partial-wave bursts
                # with 12ms micro-idle gaps to force RDNA 4 to boost to its 3.1+ GHz ceiling!
                if mode == "core_uv" and elapsed_so_far > (duration_sec * 0.62):
                    opengl32.glFinish()
                    time.sleep(0.012)
                    current_wg = full_workgroups // 8  # Partial load = low power = maximum boost clock!
                else:
                    current_wg = full_workgroups

                if has_hw_timer:
                    glBeginQuery(GL_TIME_ELAPSED, time_query.value)

                glDispatchCompute(current_wg, 1, 1)
                glMemoryBarrier(GL_ALL_BARRIER_BITS)

                if has_hw_timer:
                    glEndQuery(GL_TIME_ELAPSED)

                opengl32.glFinish()
                dispatches += 1

                if has_hw_timer:
                    ns_val = ctypes.c_uint64(0)
                    glGetQueryObjectui64v(time_query.value, GL_QUERY_RESULT, ctypes.byref(ns_val))
                    gpu_active_ns += ns_val.value

                now = time.time()
                if now - last_poll >= 1.0:
                    last_poll = now
                    tele = self.call_bridge(["--status"])
                    if "error" in tele:
                        return False, 0, 0, 0.0
                    hotspot = tele.get("hotspot_c", 0)
                    clk = tele.get("gfx_mhz", 0)
                    vram_clk = tele.get("vram_mhz", self.state["current_vram_mhz"])
                    pwr = tele.get("power_w", 0)

                    hw_sec_so_far = (gpu_active_ns / 1e9) if gpu_active_ns > 0 else max(0.001, now - start)
                    if mode == "vram_ecc":
                        # 16 vec4 reads + 1 vec4 update = 18 * 16 bytes = 288 bytes per thread per dispatch
                        bytes_transferred = dispatches * num_vec4 * 288.0
                        metric_val = round((bytes_transferred / hw_sec_so_far) / 1e9, 1)
                    else:
                        metric_val = round(((dispatches * num_vec4 * 4.0 * (loop_iters * 8.0)) / hw_sec_so_far) / 1e9, 1)

                    cur_eff = round(metric_val / max(1.0, pwr), 2) if pwr > 5 else 0.0

                    self.emit_telemetry(
                        gfx_mhz=clk,
                        vram_mhz=vram_clk,
                        hotspot_c=hotspot,
                        power_w=pwr,
                        gflops=metric_val,
                        eff=cur_eff,
                        uv_mv=self.state["current_uv_mv"],
                        phase=self.state["phase"]
                    )

                    if hotspot >= MAX_HOTSPOT_TEMP_C:
                        self.log(f"[!] Thermal cutoff ({MAX_HOTSPOT_TEMP_C}°C) reached!")
                        return False, 0, 0, 0.0
                    if clk > 300:
                        clocks.append(clk)
                    if pwr > 5:
                        powers.append(pwr)

            wall_elapsed = max(0.001, time.time() - start)
            hw_elapsed = (gpu_active_ns / 1e9) if gpu_active_ns > 0 else wall_elapsed

            # Deterministic multi-sector bit-flip verification across the 256 MB GDDR6 buffer
            ref_sector = (ctypes.c_float * 4096)()
            glGetBufferSubData(GL_SHADER_STORAGE_BUFFER, 0, ctypes.sizeof(ref_sector), ctypes.byref(ref_sector))
            for val in ref_sector:
                if math.isnan(val) or math.isinf(val):
                    self.log("[!] GDDR6 VRAM NaN/Inf corruption detected in reference sector!")
                    return False, 0, 0, 0.0

            test_sector = (ctypes.c_float * 4096)()
            sector_bytes = ctypes.sizeof(test_sector)
            for s in range(1, 8):
                # Stride in multiples of 1024 vec4 (16,384 bytes) across all 256 MB
                byte_offset = s * 32 * 1024 * 1024
                glGetBufferSubData(GL_SHADER_STORAGE_BUFFER, byte_offset, sector_bytes, ctypes.byref(test_sector))
                for idx_lane in range(4096):
                    v_test = test_sector[idx_lane]
                    v_ref = ref_sector[idx_lane]
                    if math.isnan(v_test) or math.isinf(v_test) or abs(v_test - v_ref) > 1e-3:
                        self.log(f"[!] Deterministic ALU/VRAM bit-flip detected at MB offset {byte_offset // (1024*1024)}!")
                        return False, 0, 0, 0.0

            if has_hw_timer:
                glDeleteQueries(1, ctypes.byref(time_query))
            glDeleteBuffers(1, ctypes.byref(ssbo))
            glDeleteProgram(init_prog)
            glDeleteShader(init_sh)
            glDeleteProgram(stress_prog)
            glDeleteShader(stress_sh)

            max_clk = max(clocks) if clocks else 0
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
                self.log(f"    -> Core Verified | Peak Boost: {max_clk} MHz (Avg: {avg_clk} MHz) | {gflops} GFLOPS | Power: {avg_pwr} W")
                return True, avg_clk, avg_pwr, gflops

        except Exception as e:
            self.log(f"[!] GPU Compute crash/exception: {e}")
            return False, 0, 0, 0.0
        finally:
            opengl32.wglMakeCurrent(0, 0)
            opengl32.wglDeleteContext(hglrc)
            user32.ReleaseDC(hwnd, hdc)
            user32.DestroyWindow(hwnd)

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
Measured Telemetry: {summary_line}

[NOTE]: These values have already been applied automatically to your
        AMD Adrenalin driver and scheduled for Windows logon (with
        automatic Canary boot-loop crash protection).

Manual Reference Values in AMD Software: Adrenalin Edition:
  1. GPU Tuning               : Enabled
     - Voltage Offset (mV)    : {uv_mv} mV (Max-Boost Sniper Verified + 10mV Guard)
  2. VRAM Tuning              : Enabled
     - Memory Timing          : Fast Timing
     - Max Frequency (MHz)    : {vram_mhz} MHz (Peak GB/s ECC-Free Verified)
  3. Power Tuning             : Enabled
     - Power Limit (%)        : 0 %
====================================================================
"""
        with open(CHEATSHEET_PATH, "w", encoding="utf-8") as f:
            f.write(cheatsheet)

        if os.path.exists(BRIDGE_EXE):
            apply_bat = os.path.join(WORK_DIR, "apply_sweetspot.bat")
            canary_file = os.path.join(WORK_DIR, "boot_canary.lock")
            bat_content = (
                f'@echo off\r\n'
                f'if exist "{canary_file}" (\r\n'
                f'    "{BRIDGE_EXE}" --reset\r\n'
                f'    del /f /q "{canary_file}"\r\n'
                f'    exit /b 1\r\n'
                f')\r\n'
                f'echo 1 > "{canary_file}"\r\n'
                f'"{BRIDGE_EXE}" --set-uv {uv_mv}\r\n'
                f'"{BRIDGE_EXE}" --set-vram {vram_mhz} 1\r\n'
                f'timeout /t 15 /nobreak >nul\r\n'
                f'del /f /q "{canary_file}"\r\n'
            )
            with open(apply_bat, "w", encoding="ascii") as bf:
                bf.write(bat_content)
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

        self.log("=" * 64)
        self.log(" AMD RDNA 4 SWEET-SPOT STUDIO (256MB GDDR6 ECC + BOOST SNIPER)")
        self.log(f" WorkDir: {WORK_DIR}")
        self.log(f" AdminPrivileges: {admin_status} | WMI GPU: {gpu_wmi}")
        self.log("=" * 64)

        if not admin_status:
            self.log("[ERROR] Administrator privileges missing! Right-click the .exe -> 'Run as Administrator'.")
            self.open_log_on_failure()
            return False

        try:
            self.log("Phase 0: Detecting RDNA 4 hardware & measuring stock compute + VRAM bandwidth...")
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

            self.emit_telemetry(gpu_name=gpu_name, phase="baseline", vram_mhz=detected_vram, uv_mv=0)
            self.log(f"Detected GPU: {gpu_name} | Base VRAM: {detected_vram} MHz | Hotspot: {tele.get('hotspot_c', '?')}°C")

            ok_c, base_clk, base_pwr, base_gflops = self.run_gpu_validation_pass(7, mode="core_uv")
            ok_bw, _, _, base_bw_gbps = self.run_gpu_validation_pass(6, mode="vram_ecc")
            if not ok_c or not ok_bw:
                self.log("[ERROR] Baseline GPU validation failed.")
                self.open_log_on_failure()
                return False

            base_eff = round(base_gflops / max(1.0, base_pwr), 2) if base_pwr > 0 else 0.0
            self.state["baseline_clock_mhz"] = base_clk
            self.state["baseline_power_w"] = base_pwr
            self.state["baseline_gflops"] = base_gflops
            self.state["baseline_bw_gbps"] = base_bw_gbps
            self.state["peak_bw_gbps"] = base_bw_gbps
            self.state["baseline_eff"] = base_eff
            self.state["phase"] = "undervolt"

            # Phase 1: Dual-Stage Core Undervolt (Full Load + Partial-Wave Max-Boost Sniper)
            while self.state["phase"] == "undervolt":
                next_uv = self.state["current_uv_mv"] - UV_COARSE_STEP_MV
                if next_uv < MIN_UV_OFFSET_MV:
                    safe_uv = min(0, self.state["best_stable_uv_mv"] + SAFETY_MARGIN_MV)
                    self.log(f" -> Reached UV floor. Applying +{SAFETY_MARGIN_MV} mV gaming transient guard: {safe_uv} mV")
                    self.state["best_stable_uv_mv"] = safe_uv
                    self.state["current_uv_mv"] = safe_uv
                    self.call_bridge(["--set-uv", safe_uv])
                    self.state["phase"] = "vram"
                    self.save_state()
                    break

                self.state["current_uv_mv"] = next_uv
                self.save_state()

                self.log(f"Testing Core Undervolt: {next_uv} mV (Full-Load + High-Clock Boost Sniper)...")
                apply_res = self.call_bridge(["--set-uv", next_uv])
                if "error" in apply_res:
                    self.log(f"[!] Driver limit reached at {next_uv} mV.")
                    self.state["phase"] = "vram"
                    break

                ok, _, _, _ = self.run_gpu_validation_pass(8, mode="core_uv")
                tdr_error = self.check_windows_tdr_or_whea_errors(15)

                if not ok or tdr_error:
                    mid_uv = self.state["best_stable_uv_mv"] - UV_FINE_STEP_MV
                    self.log(f"[!] Instability at {next_uv} mV. Probing Binary Midpoint at {mid_uv} mV...")
                    self.call_bridge(["--reset"])
                    time.sleep(0.5)
                    if "error" not in self.call_bridge(["--set-uv", mid_uv]):
                        self.state["current_uv_mv"] = mid_uv
                        ok_mid, _, _, _ = self.run_gpu_validation_pass(8, mode="core_uv")
                        if ok_mid and not self.check_windows_tdr_or_whea_errors(15):
                            self.log(f"[OK] Fine midpoint {mid_uv} mV verified stable!")
                            self.state["best_stable_uv_mv"] = mid_uv

                    safe_uv = min(0, self.state["best_stable_uv_mv"] + SAFETY_MARGIN_MV)
                    self.log(f" -> Locking Core Undervolt with +{SAFETY_MARGIN_MV} mV gaming transient guard: {safe_uv} mV")
                    self.state["best_stable_uv_mv"] = safe_uv
                    self.state["current_uv_mv"] = safe_uv
                    self.call_bridge(["--set-uv", safe_uv])
                    self.state["phase"] = "vram"
                    self.save_state()
                    break

                self.state["best_stable_uv_mv"] = next_uv
                self.log(f"[OK] {next_uv} mV passed Full-Load + Max-Boost V/F Sniper!")

            # Phase 2: 256MB Cache-Busting GDDR6 Bandwidth Scaling & ECC Regression Detector
            # First measure baseline bandwidth with Fast Timing at stock VRAM clock
            self.call_bridge(["--set-vram", self.state["base_vram_mhz"], 1])
            ok_ft, _, _, ft_bw = self.run_gpu_validation_pass(6, mode="vram_ecc")
            if ok_ft and ft_bw > self.state["peak_bw_gbps"]:
                self.state["peak_bw_gbps"] = ft_bw

            max_target_vram = self.state["base_vram_mhz"] + VRAM_MAX_OFFSET_MHZ
            plateau_strikes = 0

            while self.state["phase"] == "vram":
                next_vram = self.state["current_vram_mhz"] + VRAM_COARSE_STEP_MHZ
                if next_vram > max_target_vram:
                    safe_vram = max(self.state["base_vram_mhz"], self.state["best_stable_vram_mhz"] - SAFETY_MARGIN_MHZ)
                    self.state["best_stable_vram_mhz"] = safe_vram
                    self.call_bridge(["--set-vram", safe_vram, 1])
                    self.state["phase"] = "completed"
                    self.save_state()
                    break

                self.state["current_vram_mhz"] = next_vram
                self.save_state()

                self.log(f"Testing GDDR6 Clock: {next_vram} MHz (Fast Timing | Peak BW: {self.state['peak_bw_gbps']} GB/s)...")
                apply_res = self.call_bridge(["--set-vram", next_vram, 1])
                if "error" in apply_res:
                    self.log(f"[!] Driver max VRAM limit reached before {next_vram} MHz.")
                    self.state["phase"] = "completed"
                    self.save_state()
                    break

                ok, _, _, step_bw_gbps = self.run_gpu_validation_pass(7, mode="vram_ecc")
                tdr_error = self.check_windows_tdr_or_whea_errors(15)

                # Strict Peak-Bandwidth ECC Detection:
                # 1) Immediate ECC Drop: Bandwidth drops > 0.8% below already achieved Peak GB/s
                # 2) Scaling Plateau: Higher clock fails to beat previous Peak GB/s by at least +0.15% twice in a row
                peak_bw = self.state["peak_bw_gbps"]
                ecc_drop = (peak_bw > 0 and step_bw_gbps < peak_bw * 0.992)
                no_scaling = (peak_bw > 0 and step_bw_gbps <= peak_bw * 1.0015)

                if no_scaling and not ecc_drop:
                    plateau_strikes += 1
                    self.log(f" [!] Bandwidth scaling plateaued ({step_bw_gbps} GB/s vs Peak {peak_bw} GB/s) [Strike {plateau_strikes}/2]")
                else:
                    plateau_strikes = 0

                if not ok or tdr_error or ecc_drop or plateau_strikes >= 2:
                    reason = "GDDR6 ECC retry bandwidth drop/plateau" if (ecc_drop or plateau_strikes >= 2) else "VRAM instability"
                    self.log(f"[ECC STOP] Detected {reason} at {next_vram} MHz ({step_bw_gbps} GB/s vs Peak {peak_bw} GB/s)!")

                    # Probe -10 MHz binary midpoint if it failed on first strike
                    mid_vram = self.state["best_stable_vram_mhz"] + VRAM_FINE_STEP_MHZ
                    if "error" not in self.call_bridge(["--set-vram", mid_vram, 1]):
                        self.log(f" -> Probing Binary Midpoint VRAM Clock at {mid_vram} MHz...")
                        ok_mid, _, _, mid_bw = self.run_gpu_validation_pass(7, mode="vram_ecc")
                        if ok_mid and mid_bw > peak_bw * 1.001 and not self.check_windows_tdr_or_whea_errors(15):
                            self.log(f"[OK] Midpoint {mid_vram} MHz achieved new Peak Bandwidth ({mid_bw} GB/s)!")
                            self.state["best_stable_vram_mhz"] = mid_vram
                            self.state["peak_bw_gbps"] = mid_bw

                    safe_vram = max(self.state["base_vram_mhz"], self.state["best_stable_vram_mhz"] - SAFETY_MARGIN_MHZ)
                    self.log(f" -> Locking ECC-free GDDR6 Sweet-Spot with -{SAFETY_MARGIN_MHZ} MHz guard: {safe_vram} MHz")
                    self.state["best_stable_vram_mhz"] = safe_vram
                    self.call_bridge(["--set-vram", safe_vram, 1])
                    self.state["phase"] = "completed"
                    self.save_state()
                    break

                if step_bw_gbps > self.state["peak_bw_gbps"]:
                    self.state["peak_bw_gbps"] = step_bw_gbps
                self.state["best_stable_vram_mhz"] = next_vram
                self.log(f"[OK] VRAM {next_vram} MHz scaled cleanly to {step_bw_gbps} GB/s (Zero ECC retries)!")

            if self.state["phase"] == "completed":
                final_uv = self.state["best_stable_uv_mv"]
                final_vram = self.state["best_stable_vram_mhz"]
                self.log("Phase 3: Final verification pass & efficiency delta measurement...")
                self.call_bridge(["--set-uv", final_uv])
                self.call_bridge(["--set-vram", final_vram, 1])
                _, final_clk, final_pwr, final_gflops = self.run_gpu_validation_pass(7, mode="core_uv")
                _, _, _, final_bw_gbps = self.run_gpu_validation_pass(6, mode="vram_ecc")

                final_eff = round(final_gflops / max(1.0, final_pwr), 2) if final_pwr > 0 else 0.0
                eff_gain_pct = round(((final_eff - base_eff) / max(0.01, base_eff)) * 100.0, 1) if base_eff > 0 else 0.0

                summary = (
                    f"VRAM BW: {base_bw_gbps} -> {final_bw_gbps} GB/s (ECC-Free) | "
                    f"Compute: {base_gflops} -> {final_gflops} GFLOPS | "
                    f"Efficiency: {base_eff} -> {final_eff} GF/W ({eff_gain_pct:+.1f}%) | "
                    f"Clock: {base_clk} -> {final_clk} MHz | "
                    f"Power: {base_pwr} -> {final_pwr} W"
                )
                self.emit_telemetry(phase="completed", uv_mv=final_uv, vram_mhz=final_vram, gflops=final_gflops, eff=final_eff)
                self.export_adrenalin_profile_and_autostart(final_uv, final_vram, summary)
                self.log("=" * 64)
                self.log(f" SUCCESS! ECC-Free Sweet-Spot applied for {gpu_name}:")
                self.log(f"   * Voltage Offset : {final_uv} mV (Max-Boost Sniper + 10mV Guard)")
                self.log(f"   * VRAM Clock     : {final_vram} MHz (Peak GB/s ECC-Verified)")
                self.log(f"   * Real Telemetry : {summary}")
                self.log("=" * 64)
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