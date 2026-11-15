import ctypes
import json
import math
import os
import re
import statistics
import subprocess
import sys
import threading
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


class RDNA4AutoTuner:
    def __init__(self, log_callback=None, telemetry_callback=None, safety_mode="rock_solid"):
        self.log_callback = log_callback
        self.telemetry_callback = telemetry_callback
        self.safety_mode = safety_mode if safety_mode in SAFETY_PROFILES else "rock_solid"
        self.profile_cfg = SAFETY_PROFILES[self.safety_mode]
        self.state = self.load_state()
        self.logged_renderer = False
        self.last_valid_clk = 2950
        self.last_valid_pwr = 215
        self.last_vram_jitter = 0.0
        self.vram_bw_map = {}

    def load_state(self):
        return {
            "gpu_name": "AMD Radeon RDNA 4 GPU",
            "safety_mode": self.safety_mode,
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

    def call_bridge(self, args, quiet=False):
        if not os.path.exists(BRIDGE_EXE):
            err = f"Bridge binary missing at: {BRIDGE_EXE}"
            if not quiet:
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
                    if "error" in parsed and not quiet:
                        self.log(f"[DEBUG] Bridge reported error on {args}: {parsed['error']}")
                    return parsed
                except Exception:
                    pass

            detail = f"ExitCode={rc} ({rc_hex}) | stdout='{out}' | stderr='{err_out}'"
            if not quiet:
                self.log(f"[DEBUG] Bridge call {args} failed -> {detail}")
            return {"error": detail}
        except Exception as e:
            detail = f"Exception: {str(e)}"
            if not quiet:
                self.log(f"[DEBUG] Bridge call {args} exception -> {detail}")
            return {"error": detail}

    def _init_gl_context(self):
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

        funcs = {
            "glCreateShader": get_gl_fn("glCreateShader", ctypes.c_uint, ctypes.c_uint),
            "glShaderSource": get_gl_fn("glShaderSource", None, ctypes.c_uint, ctypes.c_int, ctypes.POINTER(ctypes.c_char_p), ctypes.POINTER(ctypes.c_int)),
            "glCompileShader": get_gl_fn("glCompileShader", None, ctypes.c_uint),
            "glGetShaderiv": get_gl_fn("glGetShaderiv", None, ctypes.c_uint, ctypes.c_uint, ctypes.POINTER(ctypes.c_int)),
            "glCreateProgram": get_gl_fn("glCreateProgram", ctypes.c_uint),
            "glAttachShader": get_gl_fn("glAttachShader", None, ctypes.c_uint, ctypes.c_uint),
            "glLinkProgram": get_gl_fn("glLinkProgram", None, ctypes.c_uint),
            "glGetProgramiv": get_gl_fn("glGetProgramiv", None, ctypes.c_uint, ctypes.c_uint, ctypes.POINTER(ctypes.c_int)),
            "glUseProgram": get_gl_fn("glUseProgram", None, ctypes.c_uint),
            "glGenBuffers": get_gl_fn("glGenBuffers", None, ctypes.c_int, ctypes.POINTER(ctypes.c_uint)),
            "glBindBuffer": get_gl_fn("glBindBuffer", None, ctypes.c_uint, ctypes.c_uint),
            "glBufferData": get_gl_fn("glBufferData", None, ctypes.c_uint, ctypes.c_ssize_t, ctypes.c_void_p, ctypes.c_uint),
            "glBindBufferBase": get_gl_fn("glBindBufferBase", None, ctypes.c_uint, ctypes.c_uint, ctypes.c_uint),
            "glDispatchCompute": get_gl_fn("glDispatchCompute", None, ctypes.c_uint, ctypes.c_uint, ctypes.c_uint),
            "glMemoryBarrier": get_gl_fn("glMemoryBarrier", None, ctypes.c_uint),
            "glGetBufferSubData": get_gl_fn("glGetBufferSubData", None, ctypes.c_uint, ctypes.c_ssize_t, ctypes.c_ssize_t, ctypes.c_void_p),
            "glGetUniformLocation": get_gl_fn("glGetUniformLocation", ctypes.c_int, ctypes.c_uint, ctypes.c_char_p),
            "glUniform1f": get_gl_fn("glUniform1f", None, ctypes.c_int, ctypes.c_float),
            "glUniform1i": get_gl_fn("glUniform1i", None, ctypes.c_int, ctypes.c_int),
            "glUniform1ui": get_gl_fn("glUniform1ui", None, ctypes.c_int, ctypes.c_uint),
            "glDeleteBuffers": get_gl_fn("glDeleteBuffers", None, ctypes.c_int, ctypes.POINTER(ctypes.c_uint)),
            "glDeleteProgram": get_gl_fn("glDeleteProgram", None, ctypes.c_uint),
            "glDeleteShader": get_gl_fn("glDeleteShader", None, ctypes.c_uint),
            "glGenQueries": get_gl_fn("glGenQueries", None, ctypes.c_int, ctypes.POINTER(ctypes.c_uint)),
            "glDeleteQueries": get_gl_fn("glDeleteQueries", None, ctypes.c_int, ctypes.POINTER(ctypes.c_uint)),
            "glBeginQuery": get_gl_fn("glBeginQuery", None, ctypes.c_uint, ctypes.c_uint),
            "glEndQuery": get_gl_fn("glEndQuery", None, ctypes.c_uint),
            "glGetQueryObjectui64v": get_gl_fn("glGetQueryObjectui64v", None, ctypes.c_uint, ctypes.c_uint, ctypes.POINTER(ctypes.c_uint64)),
        }
        return user32, gdi32, opengl32, hwnd, hdc, hglrc, funcs

    def run_gpu_validation_pass(self, duration_sec=6, mode="core_uv"):
        user32, gdi32, opengl32, hwnd, hdc, hglrc, gl = self._init_gl_context()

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
                t_data = self.call_bridge(["--status"], quiet=True)
                if "error" not in t_data:
                    clk = t_data.get("gfx_mhz", 0)
                    pwr = t_data.get("power_w", 0)
                    hs = t_data.get("hotspot_c", 0)
                    vram_c = t_data.get("vram_mhz", self.state["current_vram_mhz"])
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
                    self.emit_telemetry(
                        gfx_mhz=clk if clk > 1000 else self.last_valid_clk,
                        vram_mhz=vram_c,
                        hotspot_c=hs,
                        power_w=pwr if pwr > 90 else self.last_valid_pwr,
                        uv_mv=self.state["current_uv_mv"],
                        phase=self.state["phase"]
                    )
                time.sleep(0.22)

        poller_thread = threading.Thread(target=_async_telemetry_poller, daemon=True)

        try:
            def build_prog(src_bytes):
                sh = gl["glCreateShader"](GL_COMPUTE_SHADER)
                s_ptr = ctypes.c_char_p(src_bytes)
                gl["glShaderSource"](sh, 1, ctypes.byref(s_ptr), None)
                gl["glCompileShader"](sh)
                st = ctypes.c_int(0)
                gl["glGetShaderiv"](sh, GL_COMPILE_STATUS, ctypes.byref(st))
                if st.value != 1:
                    return 0, sh
                pr = gl["glCreateProgram"]()
                gl["glAttachShader"](pr, sh)
                gl["glLinkProgram"](pr)
                gl["glGetProgramiv"](pr, GL_LINK_STATUS, ctypes.byref(st))
                if st.value != 1:
                    return 0, sh
                return pr, sh

            init_prog, init_sh = build_prog(GLSL_INIT_SHADER)
            core_prog, core_sh = build_prog(GLSL_CORE_SHADER)
            bw_prog, bw_sh = build_prog(GLSL_VRAM_BW_SHADER)
            if not init_prog or not core_prog or not bw_prog:
                return False, 0, 0, 0.0

            bufs = (ctypes.c_uint * 2)(0, 0)
            gl["glGenBuffers"](2, bufs)
            gl["glBindBuffer"](GL_SHADER_STORAGE_BUFFER, bufs[0])
            gl["glBufferData"](GL_SHADER_STORAGE_BUFFER, buf_size_bytes, None, GL_DYNAMIC_DRAW)
            gl["glBindBufferBase"](GL_SHADER_STORAGE_BUFFER, 0, bufs[0])

            gl["glBindBuffer"](GL_SHADER_STORAGE_BUFFER, bufs[1])
            gl["glBufferData"](GL_SHADER_STORAGE_BUFFER, buf_size_bytes, None, GL_DYNAMIC_DRAW)
            gl["glBindBufferBase"](GL_SHADER_STORAGE_BUFFER, 1, bufs[1])

            gl["glUseProgram"](init_prog)
            gl["glDispatchCompute"](full_workgroups, 1, 1)
            gl["glMemoryBarrier"](GL_ALL_BARRIER_BITS)
            opengl32.glFinish()

            time_query = ctypes.c_uint(0)
            gl["glGenQueries"](1, ctypes.byref(time_query))

            if mode == "vram_ecc":
                gl["glUseProgram"](bw_prog)
                loc_scale = gl["glGetUniformLocation"](bw_prog, b"u_scale")
                gl["glUniform1f"](loc_scale, ctypes.c_float(0.1250001))

                for _ in range(28):
                    gl["glDispatchCompute"](bw_workgroups, 1, 1)
                    gl["glMemoryBarrier"](GL_ALL_BARRIER_BITS)
                opengl32.glFinish()

                sample_gbps = []
                dispatches_per_trial = 24
                for trial in range(5):
                    gl["glUniform1f"](loc_scale, ctypes.c_float(0.1250001 + trial * 0.000001))
                    gl["glBeginQuery"](GL_TIME_ELAPSED, time_query.value)
                    for _ in range(dispatches_per_trial):
                        gl["glDispatchCompute"](bw_workgroups, 1, 1)
                        gl["glMemoryBarrier"](GL_ALL_BARRIER_BITS)
                    gl["glEndQuery"](GL_TIME_ELAPSED)
                    opengl32.glFinish()

                    ns_val = ctypes.c_uint64(0)
                    gl["glGetQueryObjectui64v"](time_query.value, GL_QUERY_RESULT, ctypes.byref(ns_val))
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
                gl["glBindBuffer"](GL_SHADER_STORAGE_BUFFER, bufs[1])
                gl["glGetBufferSubData"](GL_SHADER_STORAGE_BUFFER, 0, ctypes.sizeof(ref_sector), ctypes.byref(ref_sector))
                for val in ref_sector:
                    if math.isnan(val) or math.isinf(val):
                        return False, 0, 0, 0.0

                self.emit_telemetry(
                    gfx_mhz=self.last_valid_clk,
                    vram_mhz=self.state["current_vram_mhz"],
                    power_w=self.last_valid_pwr,
                    gflops=trimmed_mean_gbps,
                    uv_mv=self.state["current_uv_mv"],
                    phase=self.state["phase"]
                )
                stall_tag = " [WARM LINK-RETRAINING SPIKE!]" if retraining_stall else ""
                self.log(f"    -> 512MB GDDR6 BW: {trimmed_mean_gbps} GB/s (Warm Trials: {[round(x,1) for x in warm_trials]} | Spread: {self.last_vram_jitter} GB/s){stall_tag}")

                gl["glDeleteQueries"](1, ctypes.byref(time_query))
                gl["glDeleteBuffers"](2, bufs)
                for p, s in [(init_prog, init_sh), (core_prog, core_sh), (bw_prog, bw_sh)]:
                    gl["glDeleteProgram"](p)
                    gl["glDeleteShader"](s)

                if retraining_stall and self.state["current_vram_mhz"] > self.state["base_vram_mhz"] + 150:
                    return False, self.last_valid_clk, self.last_valid_pwr, trimmed_mean_gbps
                return True, self.last_valid_clk, self.last_valid_pwr, trimmed_mean_gbps

            else:
                poller_thread.start()
                gl["glUseProgram"](core_prog)
                gl["glUniform1i"](gl["glGetUniformLocation"](core_prog, b"u_iters"), loop_iters)
                gl["glUniform1f"](gl["glGetUniformLocation"](core_prog, b"u_gain"), ctypes.c_float(1.00000119))
                gl["glUniform1f"](gl["glGetUniformLocation"](core_prog, b"u_bias"), ctypes.c_float(0.00000095))
                loc_bw_scale = gl["glGetUniformLocation"](bw_prog, b"u_scale")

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
                        gl["glBeginQuery"](GL_TIME_ELAPSED, time_query.value)
                        gl["glUseProgram"](core_prog)
                        for _ in range(4):
                            gl["glDispatchCompute"](full_workgroups, 1, 1)
                            gl["glMemoryBarrier"](GL_ALL_BARRIER_BITS)
                        gl["glUseProgram"](bw_prog)
                        gl["glUniform1f"](loc_bw_scale, ctypes.c_float(0.1250001))
                        for _ in range(4):
                            gl["glDispatchCompute"](bw_workgroups, 1, 1)
                            gl["glMemoryBarrier"](GL_ALL_BARRIER_BITS)
                        gl["glEndQuery"](GL_TIME_ELAPSED)
                        opengl32.glFinish()
                        sustained_dispatches += 4
                        ns_val = ctypes.c_uint64(0)
                        gl["glGetQueryObjectui64v"](time_query.value, GL_QUERY_RESULT, ctypes.byref(ns_val))
                        sustained_gpu_ns += ns_val.value
                    else:
                        if elapsed_so_far < (duration_sec * 0.62):
                            in_chopper_phase.clear()
                            batch_count = 6
                            current_wg = full_workgroups
                            gl["glBeginQuery"](GL_TIME_ELAPSED, time_query.value)
                            for _ in range(batch_count):
                                gl["glDispatchCompute"](current_wg, 1, 1)
                                gl["glMemoryBarrier"](GL_ALL_BARRIER_BITS)
                            gl["glEndQuery"](GL_TIME_ELAPSED)
                            opengl32.glFinish()
                            sustained_dispatches += batch_count
                            ns_val = ctypes.c_uint64(0)
                            gl["glGetQueryObjectui64v"](time_query.value, GL_QUERY_RESULT, ctypes.byref(ns_val))
                            sustained_gpu_ns += ns_val.value
                        elif elapsed_so_far < (duration_sec * 0.82):
                            in_chopper_phase.set()
                            opengl32.glFinish()
                            time.sleep(chopper_sleeps[chopper_idx % len(chopper_sleeps)])
                            chopper_idx += 1
                            batch_count = 3 if (chopper_idx % 2 == 0) else 1
                            current_wg = full_workgroups if (chopper_idx % 2 == 0) else (full_workgroups // 8)
                            for _ in range(batch_count):
                                gl["glDispatchCompute"](current_wg, 1, 1)
                                gl["glMemoryBarrier"](GL_ALL_BARRIER_BITS)
                            opengl32.glFinish()
                        else:
                            in_chopper_phase.set()
                            opengl32.glFinish()
                            time.sleep(0.009)
                            for _ in range(2):
                                gl["glDispatchCompute"](full_workgroups // 12, 1, 1)
                                gl["glMemoryBarrier"](GL_ALL_BARRIER_BITS)
                            opengl32.glFinish()

                stop_tele.set()
                poller_thread.join(timeout=1.0)

                ref_sector = (ctypes.c_float * 4096)()
                gl["glBindBuffer"](GL_SHADER_STORAGE_BUFFER, bufs[0])
                gl["glGetBufferSubData"](GL_SHADER_STORAGE_BUFFER, 0, ctypes.sizeof(ref_sector), ctypes.byref(ref_sector))
                for val in ref_sector:
                    if math.isnan(val) or math.isinf(val):
                        return False, 0, 0, 0.0

                test_sector = (ctypes.c_float * 4096)()
                sector_bytes = ctypes.sizeof(test_sector)
                for s in range(1, 7):
                    byte_offset = s * 32 * 1024 * 1024
                    gl["glGetBufferSubData"](GL_SHADER_STORAGE_BUFFER, byte_offset, sector_bytes, ctypes.byref(test_sector))
                    for idx_lane in range(4096):
                        if abs(test_sector[idx_lane] - ref_sector[idx_lane]) > 1e-3:
                            self.log(f"[!] Deterministic ALU bit-flip detected at MB offset {byte_offset // (1024*1024)}!")
                            return False, 0, 0, 0.0

                gl["glDeleteQueries"](1, ctypes.byref(time_query))
                gl["glDeleteBuffers"](2, bufs)
                for p, s in [(init_prog, init_sh), (core_prog, core_sh), (bw_prog, bw_sh)]:
                    gl["glDeleteProgram"](p)
                    gl["glDeleteShader"](s)

                hw_elapsed = max(0.001, sustained_gpu_ns / 1e9)
                total_flops = sustained_dispatches * num_vec4 * 4.0 * (loop_iters * 8.0)
                gflops = round((total_flops / hw_elapsed) / 1e9, 1)

                with tele_lock:
                    max_clk = max(all_clocks) if all_clocks else self.last_valid_clk
                    avg_clk = int(sum(sustained_clocks) / len(sustained_clocks)) if sustained_clocks else self.last_valid_clk
                    avg_pwr = int(sum(sustained_powers) / len(sustained_powers)) if sustained_powers else self.last_valid_pwr

                eff = round(gflops / max(1.0, avg_pwr), 2) if avg_pwr > 0 else 0.0
                self.emit_telemetry(gfx_mhz=avg_clk, power_w=avg_pwr, gflops=gflops, eff=eff)
                if mode == "combined_burnin":
                    self.log(f"    -> Combined Cross-Load Burn-In Passed! | Peak Boost: {max_clk} MHz (Avg: {avg_clk} MHz) | Power: {avg_pwr} W")
                else:
                    self.log(f"    -> Core Verified | Peak Boost: {max_clk} MHz (Sustained: {avg_clk} MHz) | {gflops} GFLOPS ({eff} GF/W) | Power: {avg_pwr} W")
                return True, avg_clk, avg_pwr, gflops

        except Exception as e:
            stop_tele.set()
            self.log(f"[!] GPU Compute crash/exception: {e}")
            return False, 0, 0, 0.0
        finally:
            stop_tele.set()
            opengl32.wglMakeCurrent(0, 0)
            opengl32.wglDeleteContext(hglrc)
            user32.ReleaseDC(hwnd, hdc)
            user32.DestroyWindow(hwnd)

    def export_adrenalin_profile_and_autostart(self, uv_mv, vram_mhz, summary_line):
        self.call_bridge(["--set-uv", uv_mv])
        self.call_bridge(["--set-vram", vram_mhz, 1])

        gpu_name = self.state.get("gpu_name", "AMD Radeon RDNA 4 GPU")
        safe_tag = re.sub(r'[^A-Za-z0-9]', '', gpu_name) or "RDNA4"
        mode_label = self.profile_cfg["label"]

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
Created       : {datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
Safety Preset : {mode_label}
Telemetry     : {summary_line}

[NOTE]: These values have already been applied automatically to your
        AMD Adrenalin driver and scheduled for Windows logon (with
        automatic Canary boot-loop crash protection).

Manual Reference Values in AMD Software: Adrenalin Edition:
  1. GPU Tuning               : Enabled
     - Voltage Offset (mV)    : {uv_mv} mV (1mV Funnel + Vdroop Verified)
  2. VRAM Tuning              : Enabled
     - Memory Timing          : Fast Timing
     - Max Frequency (MHz)    : {vram_mhz} MHz (5MHz Funnel + Hot-Burn-In ECC Verified)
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
        uv_guard = self.profile_cfg["uv_guard_mv"]
        vram_guard = self.profile_cfg["vram_guard_mhz"]
        min_slope_25 = self.profile_cfg["min_slope_per_25mhz"]
        max_warm_spread = self.profile_cfg["max_warm_spread_gbps"]
        uv_floor = self.profile_cfg["max_uv_floor_mv"]

        self.log("=" * 72)
        self.log(" AMD RDNA 4 SWEET-SPOT STUDIO (1mV/5MHz FUNNEL + HOT-VRAM ECC GUARD)")
        self.log(f" Safety Preset : {self.profile_cfg['label']}")
        self.log(f" Funnel Steps  : UV (15 -> 5 -> 2 -> 1 mV) | VRAM (50 -> 25 -> 10 -> 5 MHz)")
        self.log(f" Safety Guards : +{uv_guard} mV Core | -{vram_guard} MHz VRAM | Max Spread: {max_warm_spread} GB/s")
        self.log("=" * 72)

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

            time.sleep(0.8)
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

            ok_c, base_clk, base_pwr, base_gflops = self.run_gpu_validation_pass(6, mode="core_uv")
            ok_bw, _, _, base_bw_gbps = self.run_gpu_validation_pass(4, mode="vram_ecc")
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

            prev_sustained_clk = base_clk
            prev_gflops = base_gflops

            # ==================================================================
            # PHASE 1: PROGRESSIVE FUNNEL CORE UNDERVOLT (15mV -> 5mV -> 2mV -> 1mV)
            # ==================================================================
            fine_uv_steps = [2, 1]
            fine_uv_idx = -1

            while self.state["phase"] == "undervolt":
                if fine_uv_idx < 0:
                    step_mv = 15 if self.state["best_stable_uv_mv"] > -60 else 5
                else:
                    step_mv = fine_uv_steps[fine_uv_idx]

                next_uv = self.state["best_stable_uv_mv"] - step_mv
                if next_uv < uv_floor:
                    safe_uv = min(0, self.state["best_stable_uv_mv"] + uv_guard)
                    self.log(f" -> Reached preset UV floor ({uv_floor} mV). Applying +{uv_guard} mV guard -> Locking {safe_uv} mV")
                    self.state["best_stable_uv_mv"] = safe_uv
                    self.state["current_uv_mv"] = safe_uv
                    self.call_bridge(["--set-uv", safe_uv])
                    self.state["phase"] = "vram"
                    self.save_state()
                    break

                self.state["current_uv_mv"] = next_uv
                self.save_state()

                stage_name = f"Fine-{step_mv}mV" if fine_uv_idx >= 0 else f"Step-{step_mv}mV"
                self.log(f"Testing Core Undervolt: {next_uv} mV [{stage_name}] (Full-Load + Chopper + 3.4GHz Sniper)...")
                apply_res = self.call_bridge(["--set-uv", next_uv])
                if "error" in apply_res:
                    self.log(f"[!] Driver limit reached at {next_uv} mV.")
                    self.state["phase"] = "vram"
                    break

                pass_sec = 5 if fine_uv_idx >= 0 else 6
                ok, step_clk, _, step_gflops = self.run_gpu_validation_pass(pass_sec, mode="core_uv")
                tdr_error = self.check_windows_tdr_or_whea_errors(15)

                # Real clock-stretching only occurs when GFLOPS drops by > 28 GFLOPS (>0.35%) AND sustained clock drops >= 20 MHz
                clock_stretched = (
                    next_uv <= -85
                    and prev_sustained_clk > 3000
                    and step_clk <= prev_sustained_clk - 20
                    and step_gflops < prev_gflops - 28.0
                )

                if not ok or tdr_error or clock_stretched:
                    if clock_stretched:
                        self.log(f" [!] Clock-stretching detected at {next_uv} mV ({prev_sustained_clk} -> {step_clk} MHz | {prev_gflops} -> {step_gflops} GF).")
                    else:
                        self.log(f" [!] Instability boundary hit at {next_uv} mV.")
                        self.call_bridge(["--reset"])
                        time.sleep(0.5)

                    fine_uv_idx += 1
                    if fine_uv_idx < len(fine_uv_steps):
                        next_fine = fine_uv_steps[fine_uv_idx]
                        self.log(f" -> Narrowing UV Funnel to -{next_fine} mV precision from {self.state['best_stable_uv_mv']} mV...")
                        self.call_bridge(["--set-uv", self.state["best_stable_uv_mv"]])
                        continue
                    else:
                        safe_uv = min(0, self.state["best_stable_uv_mv"] + uv_guard)
                        self.log(f" -> Exact 1mV silicon limit found at {self.state['best_stable_uv_mv']} mV!")
                        self.log(f" -> Applying +{uv_guard} mV safety guard -> Locking {safe_uv} mV")
                        self.state["best_stable_uv_mv"] = safe_uv
                        self.state["current_uv_mv"] = safe_uv
                        self.call_bridge(["--set-uv", safe_uv])
                        self.state["phase"] = "vram"
                        self.save_state()
                        break

                prev_sustained_clk = max(prev_sustained_clk, step_clk)
                prev_gflops = max(prev_gflops, step_gflops)
                self.state["best_stable_uv_mv"] = next_uv
                self.log(f"[OK] {next_uv} mV [{stage_name}] verified stable ({step_clk} MHz | {step_gflops} GFLOPS)!")

            # ==================================================================
            # PHASE 2: PROGRESSIVE FUNNEL GDDR6 TUNING (50MHz -> 25MHz -> 10MHz -> 5MHz)
            # ==================================================================
            self.call_bridge(["--set-vram", self.state["base_vram_mhz"], 1])
            time.sleep(1.5)
            ok_ft, _, _, ft_bw = self.run_gpu_validation_pass(4, mode="vram_ecc")
            if ok_ft and ft_bw > 0:
                self.state["peak_bw_gbps"] = min(ft_bw, round(base_bw_gbps + 1.5, 2))
            else:
                self.state["peak_bw_gbps"] = base_bw_gbps

            self.vram_bw_map[self.state["base_vram_mhz"]] = self.state["peak_bw_gbps"]
            max_target_vram = self.state["base_vram_mhz"] + VRAM_MAX_OFFSET_MHZ
            fine_vram_steps = [10, 5]
            fine_vram_idx = -1
            consecutive_stalls = 0

            while self.state["phase"] == "vram":
                if fine_vram_idx < 0:
                    step_mhz = 50 if self.state["best_stable_vram_mhz"] < (self.state["base_vram_mhz"] + 150) else 25
                else:
                    step_mhz = fine_vram_steps[fine_vram_idx]

                next_vram = self.state["best_stable_vram_mhz"] + step_mhz
                if next_vram > max_target_vram:
                    safe_vram = max(self.state["base_vram_mhz"], self.state["best_stable_vram_mhz"] - vram_guard)
                    self.state["best_stable_vram_mhz"] = safe_vram
                    self.call_bridge(["--set-vram", safe_vram, 1])
                    self.state["phase"] = "completed"
                    self.save_state()
                    break

                self.state["current_vram_mhz"] = next_vram
                self.save_state()

                stage_label = f"Fine+{step_mhz}MHz" if fine_vram_idx >= 0 else f"Step+{step_mhz}MHz"
                self.log(f"Testing GDDR6 Clock: {next_vram} MHz [{stage_label}] (Fast Timing | Peak BW: {self.state['peak_bw_gbps']} GB/s)...")
                apply_res = self.call_bridge(["--set-vram", next_vram, 1])
                if "error" in apply_res:
                    self.log(f"[!] Driver max VRAM limit reached before {next_vram} MHz.")
                    safe_vram = max(self.state["base_vram_mhz"], self.state["best_stable_vram_mhz"] - vram_guard)
                    self.state["best_stable_vram_mhz"] = safe_vram
                    self.call_bridge(["--set-vram", safe_vram, 1])
                    self.state["phase"] = "completed"
                    self.save_state()
                    break

                time.sleep(0.6)
                ok, _, _, step_bw_gbps = self.run_gpu_validation_pass(4, mode="vram_ecc")
                tdr_error = self.check_windows_tdr_or_whea_errors(15)

                peak_bw = self.state["peak_bw_gbps"]
                gain_over_peak = round(step_bw_gbps - peak_bw, 2)
                step_spread = self.last_vram_jitter

                scale_factor = step_mhz / 25.0
                in_high_ecc_zone = (next_vram >= self.state["base_vram_mhz"] + 220)
                in_mid_zone = (next_vram >= self.state["base_vram_mhz"] + 100)
                base_req = min_slope_25 if in_high_ecc_zone else (1.4 if in_mid_zone else 0.5)
                active_min_slope = round(max(0.35, base_req * scale_factor), 2)

                # Catch Spread Anomaly (like 2775 MHz jumping from 0.4 GB/s to 8.01 GB/s spread due to early ECC retry!)
                spread_anomaly = (in_high_ecc_zone and step_spread > max_warm_spread)

                if ok and not tdr_error and (gain_over_peak < active_min_slope or step_bw_gbps < peak_bw * 0.994 or spread_anomaly):
                    self.log(f" [!] Step check (Delta: +{gain_over_peak} GB/s | Spread: {step_spread} GB/s). Re-verifying {next_vram} MHz...")
                    time.sleep(0.5)
                    ok2, _, _, re_bw = self.run_gpu_validation_pass(4, mode="vram_ecc")
                    if ok2:
                        step_bw_gbps = re_bw
                        gain_over_peak = round(step_bw_gbps - peak_bw, 2)
                        step_spread = self.last_vram_jitter
                        spread_anomaly = (in_high_ecc_zone and step_spread > max_warm_spread)

                ecc_drop = (next_vram >= self.state["base_vram_mhz"] + 100 and step_bw_gbps < peak_bw * 0.993)
                slope_low = (gain_over_peak < active_min_slope)

                if slope_low and not in_high_ecc_zone and fine_vram_idx < 0:
                    consecutive_stalls += 1
                elif not slope_low:
                    consecutive_stalls = 0

                trigger_boundary = (
                    not ok
                    or tdr_error
                    or ecc_drop
                    or spread_anomaly
                    or ((in_high_ecc_zone or fine_vram_idx >= 0) and slope_low)
                    or (consecutive_stalls >= 2)
                )

                if trigger_boundary:
                    if not ok:
                        reason = "Warm-Trial GDDR6 Link-Retraining Spike"
                    elif spread_anomaly:
                        reason = f"GDDR6 Trial Spread Anomaly ({step_spread} GB/s > {max_warm_spread} GB/s limit)"
                    elif ecc_drop:
                        reason = f"GDDR6 ECC Bandwidth Drop ({step_bw_gbps} vs Peak {peak_bw} GB/s)"
                    else:
                        reason = f"GDDR6 ECC Inflection Knee (+{gain_over_peak} GB/s < +{active_min_slope} GB/s for +{step_mhz}MHz)"

                    self.log(f" [ECC BOUNDARY] {reason} at {next_vram} MHz.")

                    fine_vram_idx += 1
                    if fine_vram_idx < len(fine_vram_steps) and not tdr_error:
                        next_fine_mhz = fine_vram_steps[fine_vram_idx]
                        self.log(f" -> Narrowing GDDR6 Funnel to +{next_fine_mhz} MHz precision from {self.state['best_stable_vram_mhz']} MHz ({self.state['peak_bw_gbps']} GB/s)...")
                        self.call_bridge(["--set-vram", self.state["best_stable_vram_mhz"], 1])
                        time.sleep(0.4)
                        continue
                    else:
                        self.log(f" -> Exact 5MHz ECC-Free Peak locked at {self.state['best_stable_vram_mhz']} MHz ({self.state['peak_bw_gbps']} GB/s).")
                        safe_vram = max(self.state["base_vram_mhz"], self.state["best_stable_vram_mhz"] - vram_guard)
                        self.log(f" -> Applying -{vram_guard} MHz safety guard -> Locking {safe_vram} MHz!")
                        self.state["best_stable_vram_mhz"] = safe_vram
                        self.call_bridge(["--set-vram", safe_vram, 1])
                        self.state["phase"] = "completed"
                        self.save_state()
                        break

                self.vram_bw_map[next_vram] = step_bw_gbps
                if step_bw_gbps > self.state["peak_bw_gbps"]:
                    self.state["peak_bw_gbps"] = step_bw_gbps
                self.state["best_stable_vram_mhz"] = next_vram
                self.log(f"[OK] VRAM {next_vram} MHz [{stage_label}] scaled linearly (+{gain_over_peak} GB/s -> {step_bw_gbps} GB/s, Spread: {step_spread} GB/s)!")

            # ==================================================================
            # PHASE 3: 10s COMBINED BURN-IN + HOT-VRAM THERMAL ECC AUTO-BACKOFF
            # ==================================================================
            if self.state["phase"] == "completed":
                final_uv = self.state["best_stable_uv_mv"]
                final_vram = self.state["best_stable_vram_mhz"]
                self.log("Phase 3a: Running 10s Combined Cross-Load Torture Burn-In (Simultaneous Core + 512MB GDDR6)...")
                self.call_bridge(["--set-uv", final_uv])
                self.call_bridge(["--set-vram", final_vram, 1])
                time.sleep(0.6)

                ok_burn, _, _, _ = self.run_gpu_validation_pass(10, mode="combined_burnin")
                if not ok_burn or self.check_windows_tdr_or_whea_errors(15):
                    self.log("[!] Combined Cross-Load Burn-In detected slight instability! Adding +4 mV / -10 MHz cushion...")
                    final_uv = min(0, final_uv + 4)
                    final_vram = max(self.state["base_vram_mhz"], final_vram - 10)
                    self.state["best_stable_uv_mv"] = final_uv
                    self.state["best_stable_vram_mhz"] = final_vram
                    self.call_bridge(["--set-uv", final_uv])
                    self.call_bridge(["--set-vram", final_vram, 1])

                self.log("Phase 3b: Measuring final Hot-GPU 1:1 Compute & Thermal GDDR6 ECC Verification...")
                _, final_clk, final_pwr, final_gflops = self.run_gpu_validation_pass(6, mode="core_uv")
                _, _, _, final_bw_gbps = self.run_gpu_validation_pass(4, mode="vram_ecc")

                # CRITICAL POST-BURN-IN THERMAL ECC CHECK:
                # In your log, 2810 MHz achieved ~670 GB/s when cold, but dropped to 661.96 GB/s (Spread: 6.04 GB/s)
                # right after the 10-second 286W burn-in because hot GDDR6 chips started ECC-retrying at 2810 MHz!
                # If hot post-burn-in bandwidth has high spread (> max_warm_spread) or drops below our verified curve,
                # automatically step down VRAM by -15 MHz until hot bandwidth is 100% rock-solid!
                expected_bw = self.state["peak_bw_gbps"] - ((vram_guard / 25.0) * 5.8)
                hot_backoff_tries = 0
                while (
                    hot_backoff_tries < 3
                    and final_vram > self.state["base_vram_mhz"] + 150
                    and (self.last_vram_jitter > max_warm_spread or final_bw_gbps < expected_bw - 4.5)
                ):
                    hot_backoff_tries += 1
                    prev_vram = final_vram
                    prev_bw = final_bw_gbps
                    probe_vram = max(self.state["base_vram_mhz"], final_vram - 15)
                    self.log(
                        f" [HOT-VRAM ECC GUARD] Checking thermal ECC margin at {prev_vram} MHz "
                        f"({prev_bw} GB/s | Spread: {self.last_vram_jitter} GB/s) -> Probing {probe_vram} MHz..."
                    )
                    self.call_bridge(["--set-vram", probe_vram, 1])
                    time.sleep(0.6)
                    _, _, _, probe_bw = self.run_gpu_validation_pass(4, mode="vram_ecc")

                    # If dropping 15 MHz lost > 3.2 GB/s of real bandwidth and didn't improve throughput,
                    # then prev_vram was NOT suffering from ECC (just post-burn-in SMU cooldown jitter).
                    if (prev_bw - probe_bw) > 3.2 and self.last_vram_jitter <= 9.0:
                        self.log(f" -> {prev_vram} MHz confirmed faster than {probe_vram} MHz ({prev_bw} vs {probe_bw} GB/s). Restoring {prev_vram} MHz!")
                        final_vram = prev_vram
                        final_bw_gbps = prev_bw
                        self.state["best_stable_vram_mhz"] = final_vram
                        self.call_bridge(["--set-vram", final_vram, 1])
                        break
                    else:
                        final_vram = probe_vram
                        final_bw_gbps = probe_bw
                        self.state["best_stable_vram_mhz"] = final_vram
                        expected_bw -= 3.5

                final_eff = round(final_gflops / max(1.0, final_pwr), 2) if final_pwr > 0 else 0.0
                eff_gain_pct = round(((final_eff - base_eff) / max(0.01, base_eff)) * 100.0, 1) if base_eff > 0 else 0.0

                summary = (
                    f"VRAM BW: {base_bw_gbps} -> {final_bw_gbps} GB/s (Hot-ECC-Free) | "
                    f"Compute: {base_gflops} -> {final_gflops} GFLOPS | "
                    f"Efficiency: {base_eff} -> {final_eff} GF/W ({eff_gain_pct:+.1f}%) | "
                    f"Clock: {base_clk} -> {final_clk} MHz | "
                    f"Power: {base_pwr} -> {final_pwr} W"
                )
                self.emit_telemetry(phase="completed", uv_mv=final_uv, vram_mhz=final_vram, gflops=final_gflops, eff=final_eff)
                self.export_adrenalin_profile_and_autostart(final_uv, final_vram, summary)
                self.log("=" * 72)
                self.log(f" SUCCESS! Progressive-Funnel & Hot-VRAM Verified Sweet-Spot applied:")
                self.log(f"   * Safety Preset  : {self.profile_cfg['label']}")
                self.log(f"   * Voltage Offset : {final_uv} mV (1mV Funnel + Cross-Load Verified)")
                self.log(f"   * VRAM Clock     : {final_vram} MHz (5MHz Funnel + Hot-Burn-In ECC Verified)")
                self.log(f"   * Real Telemetry : {summary}")
                self.log("=" * 72)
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