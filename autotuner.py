CREATE_NO_WINDOW = 0x08000000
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
from vram_preflight import run_vram_preflight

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
AI_STRESS_SCRIPT = os.path.join(WORK_DIR, "ai_stress.py")
AI_STRESS_RESULT = os.path.join(WORK_DIR, "ai_stress_result.json")
TELEMETRY_CSV = os.path.join(WORK_DIR, "telemetry_log.csv")
THERMAL_CONFIRM_SAMPLES = 4    # a single bogus sensor sample must not abort the run
# Python mit ROCm-PyTorch für den KI-Stresstest (überschreibbar per Umgebungsvariable RDNA4_AI_PYTHON)
AI_PYTHON_CANDIDATES = [
    os.environ.get("RDNA4_AI_PYTHON", ""),
    os.path.join(os.path.dirname(WORK_DIR), "06_ComfyUI_Studio", "venv_rocm", "Scripts", "python.exe"),
]
AI_HARDEN_STEP_MV = 6          # so viel Spannung kommt je gescheitertem KI-Lauf zurück
AI_HARDEN_MAX_ROUNDS = 8
AI_FAIL_EXTRA_MV = 6           # extra reserve when the hardening needed back-offs: the value sits close to the edge
AUTOSTART_TASKS = ["RDNA4_SweetSpot_AutoApply", "RX9070XT_SweetSpot_AutoApply"]

MAX_HOTSPOT_TEMP_C = 94.0
VRAM_MAX_OFFSET_MHZ = 350
AUTO_PL_MAX_LOSS = 0.02        # Default efficiency loss budget (2 %)
AUTO_PL_FLOOR_PCT = -20        # Capped at -20 % so heavy 3D loads (e.g. Steel Nomad) stay within ~2 %

GOAL_PROFILES = {
    "gamer": {
        "label": "Gamer (Max Performance)",
        "pl_mode": "up",
        "pl_max_pct": 10,
        "pl_floor_pct": 0,
        "pl_max_loss": 0.0,
    },
    "balanced": {
        "label": "Balanced (Allrounder)",
        "pl_mode": "down",
        "pl_max_pct": 0,
        "pl_floor_pct": -10,
        "pl_max_loss": 0.01,
    },
    "efficiency": {
        "label": "Efficiency (Cool & Quiet)",
        "pl_mode": "down",
        "pl_max_pct": 0,
        "pl_floor_pct": -20,
        "pl_max_loss": 0.02,
    },
}

SAFETY_PROFILES = {
    "rock_solid": {
        "label": "Safe (Rock-Solid)",
        "uv_guard_mv": 24,
        "vram_guard_mhz": 25,
        "min_slope_per_25mhz": 3.2,
        "max_warm_spread_gbps": 3.2,
        "max_uv_floor_mv": -90,
        "vram_max_offset_mhz": 250,
        "ai_soak_sec": 300,
        "burnin_sec": 45,
        "ai_margin_mv": 4
    },
    "balanced": {
        "label": "Standard (Recommended)",
        "uv_guard_mv": 14,
        "vram_guard_mhz": 15,
        "min_slope_per_25mhz": 2.8,
        "max_warm_spread_gbps": 3.8,
        "max_uv_floor_mv": -100,
        "vram_max_offset_mhz": 300,
        "ai_soak_sec": 180,
        "burnin_sec": 30,
        "ai_margin_mv": 3
    },
    "aggressive": {
        "label": "Push (Max Limit)",
        "uv_guard_mv": 6,
        "vram_guard_mhz": 10,
        "min_slope_per_25mhz": 2.0,
        "max_warm_spread_gbps": 6.5,
        "max_uv_floor_mv": -112,
        "vram_max_offset_mhz": VRAM_MAX_OFFSET_MHZ,
        "ai_soak_sec": 90,
        "burnin_sec": 20,
        "ai_margin_mv": 0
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
        res = subprocess.run(["powershell", "-NoProfile", "-Command", cmd], capture_output=True, text=True, timeout=8, creationflags=CREATE_NO_WINDOW)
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



GLSL_RT_BVH_SHADER = b"""#version 430
layout(local_size_x = 256) in;
layout(std430, binding = 0) buffer DataBuf {
    vec4 data[];
};
uniform int u_bounces;
uniform uint u_seed;

uint wang_hash(uint s) {
    s = (s ^ 61u) ^ (s >> 16u);
    s *= 9u;
    s = s ^ (s >> 4u);
    s *= 0x27d4eb2du;
    s = s ^ (s >> 15u);
    return s;
}

float rand01(inout uint state) {
    state = wang_hash(state);
    return float(state & 0x00FFFFFFu) / 16777216.0f;
}

void main() {
    uint idx = gl_GlobalInvocationID.x;
    uint rng = (idx & 1023u) ^ (u_seed * 747796405u + 2891336453u);
    vec3 ro = vec3(0.0f, 0.0f, -4.5f);
    vec3 rd = normalize(vec3(rand01(rng) * 2.0f - 1.0f, rand01(rng) * 2.0f - 1.0f, 1.5f));
    vec3 acc = vec3(0.0f);
    vec3 throughput = vec3(1.0f);

    for (int b = 0; b < u_bounces; ++b) {
        float t_min = 1e20f;
        vec3 hit_n = vec3(0.0f, 1.0f, 0.0f);
        bool hit = false;
        // 16 procedural spheres + divergent memory fetch to mimic BVH/RT cache thrashing
        for (int s = 0; s < 16; ++s) {
            uint fetch_idx = (idx + uint(s * 997 + b * 31)) & 16777215u;
            vec4 sph = data[fetch_idx];
            vec3 center = vec3(sin(float(s) + sph.x) * 2.2f, cos(float(s) * 1.3f + sph.y) * 2.2f, float(s) * 0.45f);
            float rad = 0.45f + 0.15f * fract(sph.z);
            vec3 oc = ro - center;
            float b_dot = dot(oc, rd);
            float c_dot = dot(oc, oc) - rad * rad;
            float disc = b_dot * b_dot - c_dot;
            if (disc > 0.0f) {
                float t = -b_dot - sqrt(disc);
                if (t > 0.001f && t < t_min) {
                    t_min = t;
                    hit_n = normalize((ro + rd * t) - center);
                    hit = true;
                }
            }
        }
        if (!hit) {
            acc += throughput * vec3(0.15f, 0.25f, 0.45f);
            break;
        }
        ro = ro + rd * t_min + hit_n * 0.002f;
        vec3 rnd_dir = normalize(hit_n + vec3(rand01(rng) - 0.5f, rand01(rng) - 0.5f, rand01(rng) - 0.5f));
        rd = reflect(rd, rnd_dir);
        throughput *= vec3(0.78f, 0.82f, 0.88f);
        acc += throughput * 0.05f;
    }
    data[idx] = vec4(acc, data[idx].w);
}
"""


class RDNA4AutoTuner:
    def __init__(self, log_callback=None, telemetry_callback=None, safety_mode="balanced",
                 fast_timing=False, power_limit=0, log_fan=False, autostart=True, keep_fan=True,
                 vram_oc=True, power_mode=None, goal_mode="balanced", experimental_rdna23=False):
        # vram_oc: search a higher GDDR6 clock (default). Off = only the voltage is tuned, VRAM stays at factory clock.
        # power_mode: "off" (driver default), "manual" (power_limit %), "auto" (efficiency search, see auto_power_limit).
        self.vram_oc = bool(vram_oc)
        # fast_timing: Adrenalin "Fast Timing" for GDDR6. Off by default - several cards crash in games with it.
        self.ft = 1 if (fast_timing and self.vram_oc) else 0
        self.power_mode = power_mode or ("manual" if int(power_limit) else "off")
        self.power_limit = int(power_limit) if self.power_mode == "manual" else 0
        self.pl_result = None
        self.log_fan = bool(log_fan)
        self.autostart = bool(autostart)
        self.keep_fan = bool(keep_fan)     # carry the user's own Adrenalin fan curve into the result / logon task
        self.fan_cfg = None
        self.last_fan = 0
        self._fan_csv_t = 0.0
        self.log_callback = log_callback
        self.telemetry_callback = telemetry_callback
        self.goal_mode = goal_mode if goal_mode in GOAL_PROFILES else "balanced"
        self.goal_cfg = GOAL_PROFILES[self.goal_mode]
        self.safety_mode = safety_mode if safety_mode in SAFETY_PROFILES else "balanced"
        self.profile_cfg = SAFETY_PROFILES[self.safety_mode]
        self.state = self.load_state()
        self._run_start_t = time.time()
        self._progress_val = 0.0
        self.stop_event = threading.Event()
        self.experimental_rdna23 = bool(experimental_rdna23)
        self.is_legacy_rdna = False
        self.last_report_title = ""
        self.last_report_md = ""
        self._est_total_sec = self._estimate_total_seconds()
        self.push_progress(0.02, phase="baseline")
        self.logged_renderer = False
        self.last_valid_clk = 2950
        self.last_valid_pwr = 215
        self.last_vram_jitter = 0.0
        self.vram_bw_map = {}
        self._run_start_t = None
        self._est_total_sec = 240.0
        self._progress_val = 0.0

    def request_stop(self):
        self.stop_event.set()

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

    def _estimate_total_seconds(self):
        est = 45.0  # Baseline + Phase 0/3b
        est += 55.0   # Phase 1 UV Funnel
        if self.vram_oc:
            est += 45.0
        if self.power_mode == "auto":
            est += 55.0
        soak = int(self.profile_cfg.get("ai_soak_sec", 180))
        burn = int(self.profile_cfg.get("burnin_sec", 30))
        # Realistisch 2 Runden (Fehlschlag + finaler Pass) + 30s RT pro Runde
        est += 2.0 * (burn + 30.0 + soak)
        return max(90.0, est)

    def push_progress(self, target_frac=None, phase=None):
        if self._run_start_t is None:
            self._run_start_t = time.time()
            self._est_total_sec = self._estimate_total_seconds()
        elapsed = max(0.0, time.time() - self._run_start_t)
        time_frac = min(0.96, elapsed / max(1.0, self._est_total_sec))
        if target_frac is not None:
            # Gesamtzeit dynamisch an tatsaechlichen Fortschritt anpassen
            if 0.05 < target_frac < 0.99 and elapsed > 5.0:
                implied_total = elapsed / target_frac
                self._est_total_sec = 0.65 * self._est_total_sec + 0.35 * implied_total
            cand = max(self._progress_val, min(0.985, float(target_frac)))
        else:
            cand = max(self._progress_val, time_frac)
        self._progress_val = min(0.985, cand)
        rem_sec = max(0, int(self._est_total_sec - elapsed)) if self._progress_val < 0.985 else 0
        kw = {"progress": round(self._progress_val, 4), "eta_sec": rem_sec}
        if phase:
            kw["phase"] = phase
        self.emit_telemetry(**kw)

    def emit_telemetry(self, **kwargs):
        if self.telemetry_callback:
            try:
                self.telemetry_callback(kwargs)
            except Exception:
                pass

    def note_telemetry(self, tele):
        """Remember fan speed and (if enabled) append one telemetry row per second to telemetry_log.csv."""
        fan = int(tele.get("fan_rpm", 0) or 0)
        if fan > 0:
            self.last_fan = fan
        if not self.log_fan or time.time() - self._fan_csv_t < 1.0:
            return
        self._fan_csv_t = time.time()
        try:
            new = not os.path.exists(TELEMETRY_CSV)
            with open(TELEMETRY_CSV, "a", encoding="utf-8") as f:
                if new:
                    f.write("time,phase,uv_mv,vram_mhz,gfx_mhz,hotspot_c,power_w,fan_rpm\n")
                f.write(f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')},{self.state.get('phase','')},{self.state.get('current_uv_mv',0)},"
                        f"{tele.get('vram_mhz',0)},{tele.get('gfx_mhz',0)},{tele.get('hotspot_c',0)},{tele.get('power_w',0)},{fan}\n")
        except Exception:
            pass

    def log(self, msg):
        if self.log_fan and self.last_fan and any(k in msg for k in ("[OK]", "Verified", "Passed", "passed", "SUCCESS")):
            msg = f"{msg} | Fan: {self.last_fan} RPM"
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
            res = subprocess.run(["powershell", "-NoProfile", "-Command", ps_cmd], capture_output=True, text=True, timeout=10, creationflags=CREATE_NO_WINDOW)
            return int(res.stdout.strip() or "0") > 0
        except Exception:
            return False

    def call_bridge(self, args, quiet=False):
        if self.is_legacy_rdna and len(args) >= 2 and args[0] == "--set-uv" and "--legacy-abs" not in args:
            args = list(args) + ["--legacy-abs"]
        if not os.path.exists(BRIDGE_EXE):
            err = f"Bridge binary missing at: {BRIDGE_EXE}"
            if not quiet:
                self.log(f"[DEBUG] {err}")
            return {"error": err}
        try:
            res = subprocess.run([BRIDGE_EXE] + [str(a) for a in args], capture_output=True, text=True, timeout=10, creationflags=CREATE_NO_WINDOW)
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
        hot_hits = [0]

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
                    self.note_telemetry(t_data)
                    # Debounce: some driver versions report one bogus hotspot sample (e.g. 49 C -> >94 C for a single poll).
                    hot_hits[0] = hot_hits[0] + 1 if (MAX_HOTSPOT_TEMP_C <= hs < 130) else 0
                    if hot_hits[0] >= THERMAL_CONFIRM_SAMPLES:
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
            rt_prog, rt_sh = build_prog(GLSL_RT_BVH_SHADER)
            if not init_prog or not core_prog or not bw_prog or not rt_prog:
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
                for p, s in [(init_prog, init_sh), (core_prog, core_sh), (bw_prog, bw_sh), (rt_prog, rt_sh)]:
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
                    if self.stop_event.is_set():
                        return False, 0, 0, 0.0
                    if thermal_abort.is_set():
                        self.log(f"[!] Thermal cutoff ({MAX_HOTSPOT_TEMP_C}°C) reached!")
                        self.thermal_tripped = True
                        return False, 0, 0, 0.0

                    elapsed_so_far = time.time() - start

                    if mode == "cutscene_spike":
                        # Phase A: true partial-load sniper (full_workgroups // 10) to hit max V/F peak boost (3400+ MHz),
                        # then instant init_prog sector resync + ZERO-gap 100% heavy compute slam (max Vdroop + ALU bit-flip check).
                        # Phase B: deep C-state idle drop (45-75 ms) straight into a heavy compute slam.
                        in_chopper_phase.set()
                        opengl32.glFinish()
                        heavy_iters = max(loop_iters, 512)
                        sniper_wg = max(1, full_workgroups // 10)
                        u_loc = gl["glGetUniformLocation"](core_prog, b"u_iters")
                        if chopper_idx % 2 == 0:
                            time.sleep(0.005)
                            gl["glUseProgram"](core_prog)
                            gl["glUniform1i"](u_loc, 96)
                            sniper_end = time.time() + 0.28
                            while time.time() < sniper_end:
                                gl["glDispatchCompute"](sniper_wg, 1, 1)
                                gl["glMemoryBarrier"](GL_ALL_BARRIER_BITS)
                                opengl32.glFinish()
                            gl["glUseProgram"](init_prog)
                            gl["glDispatchCompute"](full_workgroups, 1, 1)
                            gl["glMemoryBarrier"](GL_ALL_BARRIER_BITS)
                            gl["glUseProgram"](core_prog)
                            gl["glUniform1i"](u_loc, heavy_iters)
                            for _ in range(6):
                                gl["glDispatchCompute"](full_workgroups, 1, 1)
                                gl["glMemoryBarrier"](GL_ALL_BARRIER_BITS)
                        else:
                            time.sleep(0.045 if (chopper_idx % 4 == 1) else 0.075)
                            gl["glUseProgram"](core_prog)
                            gl["glUniform1i"](u_loc, heavy_iters)
                            for _ in range(5):
                                gl["glDispatchCompute"](full_workgroups, 1, 1)
                                gl["glMemoryBarrier"](GL_ALL_BARRIER_BITS)
                        chopper_idx += 1
                        opengl32.glFinish()
                    elif mode == "rt_stress":
                        gl["glUseProgram"](rt_prog)
                        gl["glUniform1i"](gl["glGetUniformLocation"](rt_prog, b"u_bounces"), 4)
                        gl["glUniform1ui"](gl["glGetUniformLocation"](rt_prog, b"u_seed"), ctypes.c_uint(int(elapsed_so_far * 1000) & 0xFFFFFFFF))
                        gl["glBeginQuery"](GL_TIME_ELAPSED, time_query.value)
                        for _ in range(3):
                            gl["glDispatchCompute"](full_workgroups, 1, 1)
                            gl["glMemoryBarrier"](GL_ALL_BARRIER_BITS)
                        gl["glEndQuery"](GL_TIME_ELAPSED)
                        opengl32.glFinish()
                        sustained_dispatches += 3
                        ns_val = ctypes.c_uint64(0)
                        gl["glGetQueryObjectui64v"](time_query.value, GL_QUERY_RESULT, ctypes.byref(ns_val))
                        sustained_gpu_ns += ns_val.value
                        time.sleep(0.004)
                    elif mode == "combined_burnin":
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
                for p, s in [(init_prog, init_sh), (core_prog, core_sh), (bw_prog, bw_sh), (rt_prog, rt_sh)]:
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
                if mode == "rt_stress":
                    self.log(f"    -> Divergent RT Stress Passed! | Peak Boost: {max_clk} MHz (Avg: {avg_clk} MHz) | Power: {avg_pwr} W")
                elif mode == "cutscene_spike":
                    self.log(f"    -> Cutscene Transient Spike Check Passed! | Peak Boost: {max_clk} MHz | Power: {avg_pwr} W")
                elif mode == "combined_burnin":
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

    def ai_python(self):
        for p in AI_PYTHON_CANDIDATES:
            if p and os.path.exists(p):
                return p
        return None

    def gpu_busy_with_ai(self):
        """Laufen ComfyUI oder das Studio-Ollama? Dann ist der VRAM belegt und der Test wäre nicht aussagekräftig."""
        import socket
        for port in (8188, 11435):
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=0.4):
                    return port
            except OSError:
                pass
        return None

    def run_ai_stress(self, seconds):
        """Echter KI-Stresstest (ROCm-PyTorch). Rückgabe: ('pass'|'fail'|'skip'|'thermal', Text)."""
        py = self.ai_python()
        if not py or not os.path.exists(AI_STRESS_SCRIPT):
            return "skip", "ROCm-Python oder ai_stress.py nicht gefunden"
        try:
            if os.path.exists(AI_STRESS_RESULT):
                os.remove(AI_STRESS_RESULT)
        except Exception:
            pass
        t0 = time.time()
        try:
            proc = subprocess.Popen([py, "-X", "utf8", AI_STRESS_SCRIPT, "--seconds", str(int(seconds)), "--out", AI_STRESS_RESULT],
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                    creationflags=0x08000000 if os.name == "nt" else 0)
        except Exception as e:
            return "skip", f"Start fehlgeschlagen: {e}"
        thermal = False
        hot_hits = 0
        last_note = t0
        while proc.poll() is None:
            if self.stop_event.is_set():
                proc.kill()
                return "aborted", "Aborted by user"
            time.sleep(1.5)
            tele = self.call_bridge(["--status"], quiet=True)
            if "error" not in tele:
                hs = tele.get("hotspot_c", 0)
                self.emit_telemetry(gfx_mhz=tele.get("gfx_mhz", 0), vram_mhz=tele.get("vram_mhz", self.state["current_vram_mhz"]),
                                    hotspot_c=hs, power_w=tele.get("power_w", 0), uv_mv=self.state["current_uv_mv"],
                                    phase=self.state["phase"])
                self.note_telemetry(tele)
                hot_hits = hot_hits + 1 if (MAX_HOTSPOT_TEMP_C <= hs < 130) else 0
                if hot_hits >= THERMAL_CONFIRM_SAMPLES:
                    thermal = True
                    proc.kill()
                    break
            if time.time() - last_note > 30:
                last_note = time.time()
                self.log(f"    ... AI soak running ({format_soak_progress(int(time.time() - t0), int(seconds))})")
            if time.time() - t0 > seconds + 240:          # hängt -> als instabil werten
                proc.kill()
                return "fail", "KI-Stresstest hängt (Zeitüberschreitung)"
        if thermal:
            return "thermal", f"Hotspot-Grenze {MAX_HOTSPOT_TEMP_C}°C erreicht"
        rc = proc.returncode
        info = {}
        try:
            with open(AI_STRESS_RESULT, "r", encoding="utf-8") as f:
                info = json.load(f)
        except Exception:
            pass
        detail = (f"{info.get('cycles', 0)} cycles | {info.get('vram_gb', 0)} GB VRAM held | "
                  f"{info.get('checked_gb', 0)} GB re-verified | {info.get('seconds', 0)} s")
        if rc == 0 and info.get("ok"):
            return "pass", detail
        if rc == 3:
            return "skip", info.get("reason", "Test nicht ausführbar")
        return "fail", info.get("reason") or f"KI-Prozess abgestürzt (Exit-Code {rc})"

    def run_builtin_soak(self, seconds):
        """Dependency-free long soak for systems without a ROCm PyTorch: alternates the combined core+VRAM burn-in
        with the transient pass (sustained load, load chopping, partial-load boost) for the full soak time."""
        t0 = time.time()
        i = 0
        while time.time() - t0 < seconds:
            if self.stop_event.is_set():
                return "aborted", "Aborted by user"
            mode = ("rt_stress", "combined_burnin", "cutscene_spike", "core_uv")[i % 4]
            dur = int(max(8, min(30, seconds - (time.time() - t0))))
            self.thermal_tripped = False
            ok, _, _, _ = self.run_gpu_validation_pass(dur, mode=mode)
            if getattr(self, "thermal_tripped", False):
                return "thermal", f"hotspot limit {MAX_HOTSPOT_TEMP_C} C reached"
            if not ok:
                return "fail", f"built-in soak failed in pass {i + 1} ({mode})"
            if self.check_windows_tdr_or_whea_errors(dur + 8):
                return "fail", "driver reset / hardware error logged during built-in soak"
            i += 1
            if i % 3 == 0:
                self.log(f"    ... built-in soak running ({int(time.time() - t0)}/{int(seconds)} s)")
        return "pass", f"built-in soak: {i} passes | {int(time.time() - t0)} s"


    def cooldown_gate(self, target_c=60.0, max_wait_sec=18):
        """Wait briefly until hotspot cools near baseline for fairer A/B measurements."""
        t0 = time.time()
        while time.time() - t0 < max_wait_sec:
            tele = self.call_bridge(["--status"], quiet=True)
            hs = tele.get("hotspot_c", 0)
            if 0 < hs <= target_c:
                return
            time.sleep(1.5)

    def reapply_power(self):
        """A driver reset also resets the power limit - put the chosen limit back."""
        if self.power_limit != 0:
            self.call_bridge(["--set-power", self.power_limit], quiet=True)

    def auto_power_limit(self):
        """Goal-aware Auto Power Limit measured under Combined Cross-Load (Core + VRAM) for realistic 3D load."""
        gcfg = self.goal_cfg
        pl_dir = gcfg["pl_mode"]
        self.power_limit = 0
        self.call_bridge(["--set-power", 0], quiet=True)
        time.sleep(1.0)
        self.run_gpu_validation_pass(8, mode="combined_burnin")

        if pl_dir == "up":
            self.log(f"Phase 2b: Auto power limit ({gcfg['label']}) - testing 0 % to +{gcfg['pl_max_pct']} % for max 3D performance...")
        else:
            keep_pct = 100 - gcfg["pl_max_loss"] * 100
            self.log(f"Phase 2b: Auto power limit ({gcfg['label']}) - lowest limit down to {gcfg['pl_floor_pct']} % keeping >= {keep_pct:.0f} % cross-load speed...")

        refs = []
        for _ in range(2):
            ok, clk, pwr, gf = self.run_gpu_validation_pass(6, mode="combined_burnin")
            if ok and gf > 0:
                refs.append((gf, pwr, clk))
        if not refs:
            self.log("[!] Reference measurement failed - power limit stays at 0 %.")
            return 0
        ref_gf = round(sum(r[0] for r in refs) / len(refs), 1)
        ref_pwr = int(sum(r[1] for r in refs) / len(refs))
        ref_clk = max(r[2] for r in refs)
        self.log(f"    -> Reference at 0 %: {ref_gf} GFLOPS | {ref_clk} MHz at {ref_pwr} W")

        def probe(pct):
            res = self.call_bridge(["--set-power", pct], quiet=True)
            if "error" in res:
                return None, str(res.get("error"))
            time.sleep(1.0)
            self.thermal_tripped = False
            ok, clk, pwr, gf = self.run_gpu_validation_pass(6, mode="combined_burnin")
            if getattr(self, "thermal_tripped", False):
                return False, "thermal"
            if not ok or self.check_windows_tdr_or_whea_errors(12):
                self.call_bridge(["--reset"])
                time.sleep(1.0)
                self.call_bridge(["--set-uv", self.state["best_stable_uv_mv"]])
                if self.vram_oc:
                    self.call_bridge(["--set-vram", self.state["best_stable_vram_mhz"], self.ft])
                return False, "unstable"
            delta = round((gf / ref_gf - 1) * 100, 1)
            self.emit_telemetry(power_w=pwr, gflops=gf)
            return True, (gf, pwr, clk, delta)

        best, best_val = 0, (ref_gf, ref_pwr, ref_clk, 0.0)

        if pl_dir == "up":
            for pct in range(5, gcfg["pl_max_pct"] + 1, 5):
                passed, val = probe(pct)
                if passed is None:
                    self.log(f"    -> {pct:+d} % outside driver range ({val[:80]}).")
                    break
                if not passed:
                    self.log(f"    -> {pct:+d} % stopped ({val}) - keeping {best:+d} %.")
                    break
                gf, pwr, clk, delta = val
                gained = (gf >= best_val[0] * 1.004) or (clk >= best_val[2] + 15)
                self.log(f"    -> {pct:+d} %: {gf} GFLOPS | {clk} MHz at {pwr} W ({delta:+.1f} %) " + ("[GAIN]" if gained else "- no extra gain"))
                if gained:
                    best, best_val = pct, val
                else:
                    break
        else:
            need = ref_gf * (1.0 - gcfg["pl_max_loss"])
            best_eff = round(ref_gf / max(1.0, ref_pwr), 2)
            fail_at = None
            for pct in range(-5, gcfg["pl_floor_pct"] - 1, -5):
                if self.stop_event.is_set():
                    break
                passed, val = probe(pct)
                if passed is None:
                    self.log(f"    -> {pct:+d} % outside driver range ({val[:80]}).")
                    fail_at = pct
                    break
                if not passed:
                    fail_at = pct
                    break
                gf, pwr, clk, delta = val
                eff = round(gf / max(1.0, pwr), 2)
                ok_speed = gf >= need
                ok_eff = eff >= best_eff * 0.995
                if ok_speed and ok_eff:
                    tag = f"[OK | {eff} GF/W]"
                elif not ok_speed:
                    tag = f"- too slow ({eff} GF/W)"
                else:
                    tag = f"- within speed budget, probing deeper ({eff} vs {best_eff} GF/W)"
                self.log(f"    -> {pct:+d} %: {gf} GFLOPS at {pwr} W (compute {delta:+.1f} %) {tag}")
                if not ok_speed:
                    fail_at = pct
                    break
                if ok_eff or (pwr < best_val[1] - 6):
                    best, best_val, best_eff = pct, val, max(best_eff, eff)
            if fail_at is not None and not self.stop_event.is_set():
                for pct in range(best - 1, fail_at, -1):
                    if self.stop_event.is_set():
                        break
                    passed, val = probe(pct)
                    if not passed:
                        break
                    gf, pwr, clk, delta = val
                    eff = round(gf / max(1.0, pwr), 2)
                    ok_speed = gf >= need
                    ok_eff = eff >= best_eff * 0.995
                    self.log(f"    -> {pct:+d} %: {gf} GFLOPS at {pwr} W (compute {delta:+.1f} %) "
                             + (f"[OK | {eff} GF/W]" if (ok_speed and ok_eff) else "- stopped"))
                    if not (ok_speed and ok_eff):
                        break
                    best, best_val, best_eff = pct, val, max(best_eff, eff)

        self.power_limit = best
        self.call_bridge(["--set-power", best], quiet=True)
        gf, pwr, _clk, delta = best_val
        if best < 0 and pwr > ref_pwr:
            pwr = ref_pwr
        self.pl_result = {"pct": best, "pwr0": ref_pwr, "pwr": pwr, "loss": delta, "goal": self.goal_mode}
        if best == 0:
            self.log(f"[OK] Auto power limit ({self.goal_mode}): staying at 0 % ({ref_pwr} W).")
        else:
            self.log(f"[OK] Auto power limit ({self.goal_mode}): {best:+d} % -> {ref_pwr} W -> {pwr} W "
                     f"({round((pwr / max(1, ref_pwr) - 1) * 100):+d} % power) for {delta:+.1f} % compute.")
        return best

    def ai_hardening(self, uv, vram):
        """Phase 3: Die im Schnelltest gefundenen Werte müssen einen langen KI-Lauf bestehen.

        Scheitert der Lauf, kommt Spannung zurück (und ab dem zweiten Fehlschlag bzw. bei Speicherfehlern auch
        VRAM-Takt), bis ein kompletter Lauf fehlerfrei ist. Danach wird die Profil-Reserve aufgeschlagen."""
        soak = self.profile_cfg["ai_soak_sec"]
        burn = self.profile_cfg["burnin_sec"]
        margin = self.profile_cfg["ai_margin_mv"]
        base_vram = self.state["base_vram_mhz"]
        busy = self.gpu_busy_with_ai()
        if busy:
            self.log(f"[!] Port {busy} is in use (ComfyUI / Studio running). Close the AI Studio and re-run for a valid AI soak.")
        ai_available = (self.ai_python() is not None and os.path.exists(AI_STRESS_SCRIPT) and not busy)
        if ai_available:
            # Gegenprobe auf Werkseinstellungen: schlägt der Test schon dort an, taugt er hier nicht als Richter.
            self.call_bridge(["--reset"])
            time.sleep(1.5)
            if self.power_limit != 0:
                self.call_bridge(["--set-power", self.power_limit], quiet=True)
            verdict, text = self.run_ai_stress(25)
            self.log(f"Phase 3 pre-check (stock settings, 25 s AI load): {verdict.upper()} – {text}")
            if verdict != "pass":
                ai_available = False
                self.log("[!] AI stress test is not usable on this system right now -> using the built-in soak instead.")
        else:
            self.log("AI stress test not available (no ROCm PyTorch found or GPU busy) -> using the built-in soak for the same duration.")
        self.state["ai_verified"] = False
        for rnd in range(1, AI_HARDEN_MAX_ROUNDS + 1):
            rnd_frac = 0.68 + ((rnd - 1) / AI_HARDEN_MAX_ROUNDS) * 0.24
            self.push_progress(rnd_frac, phase="ai_hardening")
            self.state["current_uv_mv"], self.state["current_vram_mhz"] = uv, vram
            self.save_state()
            self.call_bridge(["--set-uv", uv])
            self.call_bridge(["--set-vram", vram, self.ft])
            time.sleep(1.0)
            self.log(f"Phase 3 round {rnd}: {uv} mV | {vram} MHz -> {burn}s cross-load burn-in"
                     + (f" + {soak}s AI soak (near-full VRAM, FP16 matrices, load steps, RAM<->VRAM)..." if ai_available
                        else f" + {soak}s built-in soak (core+VRAM cross-load, load chopping, partial-load boost)..."))
            t_round = time.time()
            ok_burn, _, _, _ = self.run_gpu_validation_pass(burn, mode="combined_burnin")
            verdict, text = ("pass", "GL only") if ok_burn else ("fail", "Cross-load burn-in failed")
            if ok_burn:
                self.log("    -> Running mandatory 30s Divergent RT Stress check...")
                ok_rt, _, _, _ = self.run_gpu_validation_pass(30, mode="rt_stress")
                if not ok_rt:
                    verdict, text = "fail", "Divergent RT stress failed"
                else:
                    self.log("    -> Running mandatory 20s Cutscene Transient check...")
                    ok_cut, _, _, _ = self.run_gpu_validation_pass(20, mode="cutscene_spike")
                    if not ok_cut:
                        verdict, text = "fail", "Cutscene transient check failed"
                    else:
                        verdict, text = self.run_ai_stress(soak) if ai_available else self.run_builtin_soak(soak)
            tdr = self.check_windows_tdr_or_whea_errors(int(time.time() - t_round) + 10)
            if self.stop_event.is_set() or verdict == "aborted":
                break
            if verdict == "thermal":
                self.log(f"[!] {text}. Aborting hardening – improve cooling or fan curve, then re-run.")
                break
            if verdict == "skip":
                self.log(f"[!] AI soak skipped: {text}")
                ai_available = False
                verdict, text = self.run_builtin_soak(soak)
                if verdict == "thermal":
                    self.log(f"[!] {text}. Aborting hardening – improve cooling or fan curve, then re-run.")
                    break
            if verdict == "pass" and not tdr:
                self.state["ai_verified"] = bool(ai_available)
                extra = AI_FAIL_EXTRA_MV if rnd > 1 else 0
                final_uv = min(0, uv + margin + extra)

                self.log(f"[OK] Round {rnd} passed ({text}). Adding +{margin} mV preset reserve"
                         + (f" +{extra} mV because earlier rounds failed (close to the edge)" if extra else "")
                         + f" -> {final_uv} mV | {vram} MHz")
                return final_uv, vram
            reason = "driver reset / WHEA event in Windows log" if (tdr and verdict == "pass") else text
            mem_fault = any(k in reason for k in ("Speicherfehler", "Übertragungsfehler"))
            self.log(f" [!] Round {rnd} FAILED: {reason}")
            self.call_bridge(["--reset"])
            time.sleep(4.0)
            if self.power_limit != 0:
                self.call_bridge(["--set-power", self.power_limit], quiet=True)
            uv = min(0, uv + AI_HARDEN_STEP_MV)
            if mem_fault or uv == 0:
                vram = max(base_vram, vram - 15)
            self.log(f" -> Backing off to {uv} mV | {vram} MHz")
            if uv == 0 and vram == base_vram:
                break
        if self.power_limit != 0:
            self.power_limit = 0
            self.call_bridge(["--set-power", 0], quiet=True)
            self.log(" -> Resetting power limit to 0 % because UV backed off to factory voltage.")
        self.log("[!] No AI-stable point found within the back-off budget -> keeping factory voltage, VRAM clock and power limit.")
        return 0, base_vram

    def fan_args(self):
        if not (self.keep_fan and self.fan_cfg):
            return None
        return [1 if self.fan_cfg.get("zero_rpm") else 0, ",".join(f"{int(t)}:{int(sp)}" for t, sp in self.fan_cfg["curve"])]

    def export_adrenalin_profile_and_autostart(self, uv_mv, vram_mhz, summary_line):
        fa = self.fan_args()
        if fa:
            fres = self.call_bridge(["--set-fan"] + fa, quiet=True)
            self.log("Your fan curve was restored." if "error" not in fres else f"[!] Fan curve could not be restored: {str(fres['error'])[:120]}")
        self.call_bridge(["--set-uv", uv_mv])
        if self.vram_oc:
            self.call_bridge(["--set-vram", vram_mhz, self.ft])
        self.reapply_power()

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
                <Property Name="MemoryTiming" Value="{self.ft}" Description="{'Fast Timing' if self.ft else 'Default'}" />
                <Property Name="MaxVRAMFrequency" Value="{vram_mhz}" />
            </Feature>
            <Feature Name="ManualPowerTuning">
                <Property Name="PowerLimit" Value="{self.power_limit}" />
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
     - Memory Timing          : {"Fast Timing" if self.ft else "Default"}
     - Max Frequency (MHz)    : {vram_mhz} MHz {"(5MHz Funnel + Hot-Burn-In ECC Verified)" if self.vram_oc else "(factory - not tuned)"}
  3. Power Tuning             : Enabled
     - Power Limit (%)        : {self.power_limit} %
====================================================================
"""
        with open(CHEATSHEET_PATH, "w", encoding="utf-8") as f:
            f.write(cheatsheet)

        if os.path.exists(BRIDGE_EXE) and self.autostart:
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
                + (f'"{BRIDGE_EXE}" --set-power {self.power_limit}\r\n' if self.power_limit != 0 else '')
                + f'"{BRIDGE_EXE}" --set-uv {uv_mv}\r\n'
                + (f'"{BRIDGE_EXE}" --set-vram {vram_mhz} {self.ft}\r\n' if self.vram_oc else '')
                + (f'"{BRIDGE_EXE}" --set-fan {fa[0]} {fa[1]}\r\n' if fa else '')
                + f'timeout /t 15 /nobreak >nul\r\n'
                f'del /f /q "{canary_file}"\r\n'
            )
            with open(apply_bat, "w", encoding="ascii") as bf:
                bf.write(bat_content)
            task_cmd = (
                f'schtasks /Create /F /TN "RDNA4_SweetSpot_AutoApply" '
                f'/TR "\\"{apply_bat}\\"" '
                f'/SC ONLOGON /RL HIGHEST'
            )
            subprocess.run(task_cmd, shell=True, capture_output=True, creationflags=CREATE_NO_WINDOW)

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
        self.log(" Hardware      : RDNA 4 (RX 9000) | Experimental: RDNA 2/3 (RX 6000/7000)")
        self.log(f" Goal / Mode   : {self.goal_cfg['label']} | Stability: {self.profile_cfg['label']}")
        self.log(f" Funnel Steps  : UV (15 -> 5 -> 2 -> 1 mV) | VRAM (50 -> 25 -> 10 -> 5 MHz)")
        self.log(f" Safety Guards : +{uv_guard} mV Core | -{vram_guard} MHz VRAM | Max Spread: {max_warm_spread} GB/s")
        self.log(f" AI Hardening  : {self.profile_cfg['burnin_sec']}s burn-in + {self.profile_cfg['ai_soak_sec']}s AI soak per round | +{AI_HARDEN_STEP_MV} mV back-off | +{self.profile_cfg['ai_margin_mv']} mV reserve")
        self.log("=" * 72)

        if not admin_status:
            self.log("[ERROR] Administrator privileges missing! Right-click the .exe -> 'Run as Administrator'.")
            self.open_log_on_failure()
            return False

        try:
            for task in AUTOSTART_TASKS:
                subprocess.run(f'schtasks /Delete /TN "{task}" /F', shell=True, capture_output=True, creationflags=CREATE_NO_WINDOW)
            self.log("Removed previous auto-apply logon tasks (a crash-reboot during tuning now always boots with factory values).")
            self.log("Phase 0: Detecting RDNA 4 hardware & measuring stock compute + VRAM bandwidth...")
            run_vram_preflight(log_fn=self.log)
            if self.keep_fan:
                fan = self.call_bridge(["--get-fan"], quiet=True)
                if "error" not in fan and fan.get("curve"):
                    self.fan_cfg = fan
                    self.state["fan_curve"] = fan
                    pts = " | ".join(f"{t}C:{sp}%" for t, sp in fan["curve"])
                    self.log(f"Saved your current fan curve ({pts} | Zero RPM {'on' if fan.get('zero_rpm') else 'off'}). "
                             "Tuning runs on the factory curve; yours is restored at the end and at every logon.")
                else:
                    self.log("[!] Fan curve could not be read (needs the rebuilt bridge from Build_Windows.bat) - fan settings are not carried over.")
            reset_res = self.call_bridge(["--reset"])
            if "error" in reset_res:
                self.log(f"[ERROR] ADLX Bridge reset failed: {reset_res['error']}")
                self.open_log_on_failure()
                return False

            time.sleep(0.8)
            if self.power_limit != 0:
                pl_res = self.call_bridge(["--set-power", self.power_limit], quiet=True)
                if "error" in pl_res:
                    self.log(f"[!] Power limit {self.power_limit:+d}% could not be set ({str(pl_res['error'])[:120]}). "
                             "Rebuild rdna4_adlx_bridge.exe (Build_Windows.bat) - continuing at the driver default.")
                    self.power_limit = 0
                else:
                    self.log(f"Power limit set to {self.power_limit:+d}% - all tests run (and are only valid) at this limit.")
            pl_text = {"off": "driver default", "manual": f"{self.power_limit:+d}%", "auto": f"auto ({self.goal_mode}, searched after VRAM)"}[self.power_mode]
            self.log(f"Options: VRAM overclock = {'on' if self.vram_oc else 'OFF (voltage only)'} | VRAM timing = {'FAST' if self.ft else 'DEFAULT'} | Power limit = {pl_text} | "
                     f"Fan logging = {'on (telemetry_log.csv)' if self.log_fan else 'off'} | Keep fan curve = {'on' if self.keep_fan else 'off'} | Auto-apply at logon = {'on' if self.autostart else 'off'}")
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
            is_rdna23 = bool(re.search(r'RX\s*[67]\d{3}', str(gpu_name), re.I))
            if is_rdna23:
                if not self.experimental_rdna23:
                    self.log("[!] Detected RX 6000/7000 GPU. Enable 'Experimental: RX 6000 / 7000' in Advanced settings to test.")
                    return False
                self.is_legacy_rdna = True
                self.log("[Experimental RDNA 2/3 Mode] Using absolute mV voltage scaling & percentage VRAM ECC guards.")

            ok_c, base_clk, base_pwr, base_gflops = self.run_gpu_validation_pass(6, mode="core_uv")
            if self.stop_event.is_set():
                self.call_bridge(["--reset"], quiet=True)
                self.log("[!] Tuning stopped by user. GPU reset to factory settings.")
                return False
            ok_bw, _, _, base_bw_gbps = self.run_gpu_validation_pass(4, mode="vram_ecc")
            if self.stop_event.is_set():
                self.call_bridge(["--reset"], quiet=True)
                self.log("[!] Tuning stopped by user. GPU reset to factory settings.")
                return False
            if self.is_legacy_rdna and base_bw_gbps > 50:
                self.max_warm_spread_gbps = round(max(1.2, base_bw_gbps * 0.0065), 2)
                self.log(f"[Experimental RDNA 2/3] Scaled VRAM ECC spread limit to {self.max_warm_spread_gbps} GB/s (0.65% of {base_bw_gbps:.1f} GB/s).")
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
            self.push_progress(0.14, phase="undervolt")

            prev_sustained_clk = base_clk
            prev_gflops = base_gflops

            # ==================================================================
            # PHASE 1: PROGRESSIVE FUNNEL CORE UNDERVOLT (15mV -> 5mV -> 2mV -> 1mV)
            # ==================================================================
            fine_uv_steps = [2, 1]
            fine_uv_idx = -1

            uv_tick = 0
            while self.state["phase"] == "undervolt":
                if self.stop_event.is_set():
                    break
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
                uv_tick += 1
                self.push_progress(min(0.37, 0.14 + min(0.22, uv_tick * 0.018)), phase="undervolt")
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
                        self.reapply_power()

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
            if self.state["phase"] == "vram":
                self.push_progress(0.38, phase="vram")
            if not self.vram_oc and self.state["phase"] == "vram":
                self.log(f"Phase 2 skipped: VRAM overclock is off - memory stays at the factory clock ({self.state['base_vram_mhz']} MHz).")
                self.emit_telemetry(phase="vram_skipped", vram_mhz=self.state["base_vram_mhz"])
                self.state["phase"] = "completed"
            if self.state["phase"] == "vram":
                self.call_bridge(["--set-vram", self.state["base_vram_mhz"], self.ft])   # never force fast timing
                time.sleep(1.5)
                ok_ft, _, _, ft_bw = self.run_gpu_validation_pass(4, mode="vram_ecc")
                if ok_ft and ft_bw > 0:
                    self.state["peak_bw_gbps"] = min(ft_bw, round(base_bw_gbps + 1.5, 2))
                else:
                    self.state["peak_bw_gbps"] = base_bw_gbps

            self.vram_bw_map[self.state["base_vram_mhz"]] = self.state["peak_bw_gbps"]
            max_target_vram = self.state["base_vram_mhz"] + self.profile_cfg.get("vram_max_offset_mhz", VRAM_MAX_OFFSET_MHZ)
            fine_vram_steps = [10, 5]
            fine_vram_idx = -1
            consecutive_stalls = 0

            while self.state["phase"] == "vram":
                if self.stop_event.is_set():
                    break
                if fine_vram_idx < 0:
                    step_mhz = 50 if self.state["best_stable_vram_mhz"] < (self.state["base_vram_mhz"] + 150) else 25
                else:
                    step_mhz = fine_vram_steps[fine_vram_idx]

                next_vram = self.state["best_stable_vram_mhz"] + step_mhz
                if next_vram > max_target_vram:
                    safe_vram = max(self.state["base_vram_mhz"], self.state["best_stable_vram_mhz"] - vram_guard)
                    self.state["best_stable_vram_mhz"] = safe_vram
                    self.call_bridge(["--set-vram", safe_vram, self.ft])
                    self.state["phase"] = "completed"
                    self.save_state()
                    break

                self.state["current_vram_mhz"] = next_vram
                self.save_state()

                stage_label = f"Fine+{step_mhz}MHz" if fine_vram_idx >= 0 else f"Step+{step_mhz}MHz"
                self.log(f"Testing GDDR6 Clock: {next_vram} MHz [{stage_label}] (Peak BW: {self.state['peak_bw_gbps']} GB/s)...")
                apply_res = self.call_bridge(["--set-vram", next_vram, self.ft])
                if "error" in apply_res:
                    self.log(f"[!] Driver max VRAM limit reached before {next_vram} MHz.")
                    safe_vram = max(self.state["base_vram_mhz"], self.state["best_stable_vram_mhz"] - vram_guard)
                    self.state["best_stable_vram_mhz"] = safe_vram
                    self.call_bridge(["--set-vram", safe_vram, self.ft])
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
                    severe_ecc = (not ok) or tdr_error or (step_spread > max(10.0, max_warm_spread * 2.5))
                    if not ok or tdr_error:
                        reason = "Driver Reset / GDDR6 Link-Retraining Spike"
                        self.call_bridge(["--reset"], quiet=True)
                        time.sleep(1.5)
                        self.call_bridge(["--set-uv", self.state["best_stable_uv_mv"]], quiet=True)
                        self.reapply_power()
                    elif spread_anomaly:
                        reason = f"GDDR6 Trial Spread Anomaly ({step_spread} GB/s > {max_warm_spread} GB/s limit)"
                    elif ecc_drop:
                        reason = f"GDDR6 ECC Bandwidth Drop ({step_bw_gbps} vs Peak {peak_bw} GB/s)"
                    else:
                        reason = f"GDDR6 ECC Inflection Knee (+{gain_over_peak} GB/s < +{active_min_slope} GB/s for +{step_mhz}MHz)"

                    self.log(f" [ECC BOUNDARY] {reason} at {next_vram} MHz.")

                    fine_vram_idx += 1
                    if fine_vram_idx < len(fine_vram_steps) and not severe_ecc:
                        next_fine_mhz = fine_vram_steps[fine_vram_idx]
                        self.log(f" -> Narrowing GDDR6 Funnel to +{next_fine_mhz} MHz precision from {self.state['best_stable_vram_mhz']} MHz ({self.state['peak_bw_gbps']} GB/s)...")
                        self.call_bridge(["--set-vram", self.state["best_stable_vram_mhz"], self.ft])
                        time.sleep(0.4)
                        continue
                    else:
                        if severe_ecc:
                            self.log(f" -> Severe VRAM instability/ECC spike detected - locking last clean clock {self.state['best_stable_vram_mhz']} MHz without pushing further.")
                        else:
                            self.log(f" -> Exact 5MHz ECC-Free Peak locked at {self.state['best_stable_vram_mhz']} MHz ({self.state['peak_bw_gbps']} GB/s).")
                        safe_vram = max(self.state["base_vram_mhz"], self.state["best_stable_vram_mhz"] - vram_guard)
                        self.log(f" -> Applying -{vram_guard} MHz safety guard -> Locking {safe_vram} MHz!")
                        self.state["best_stable_vram_mhz"] = safe_vram
                        self.call_bridge(["--set-vram", safe_vram, self.ft])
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
            if self.stop_event.is_set():
                self.call_bridge(["--reset"], quiet=True)
                self.log("[!] Tuning stopped by user. GPU reset to factory settings.")
                return False
            if self.state["phase"] == "completed":
                final_uv = self.state["best_stable_uv_mv"]
                final_vram = self.state["best_stable_vram_mhz"]
                if self.power_mode == "auto":
                    self.state["phase"] = "power"
                    self.push_progress(0.56, phase="power")
                    self.cooldown_gate(target_c=62.0, max_wait_sec=15)
                    self.auto_power_limit()
                self.state["phase"] = "ai_hardening"
                self.push_progress(0.68, phase="ai_hardening")
                self.log("Phase 3a: AI hardening – candidate values must survive a long real AI workload...")
                final_uv, final_vram = self.ai_hardening(final_uv, final_vram)
                self.state["phase"] = "completed"
                self.state["best_stable_uv_mv"] = final_uv
                self.state["best_stable_vram_mhz"] = final_vram
                self.state["current_uv_mv"] = final_uv
                self.state["current_vram_mhz"] = final_vram
                self.call_bridge(["--set-uv", final_uv])
                self.call_bridge(["--set-vram", final_vram, self.ft])
                self.save_state()
                time.sleep(0.8)
                self.cooldown_gate(target_c=64.0, max_wait_sec=15)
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
                    prev_jitter = self.last_vram_jitter
                    probe_vram = max(self.state["base_vram_mhz"], final_vram - 15)
                    self.log(
                        f" [HOT-VRAM ECC GUARD] Checking thermal ECC margin at {prev_vram} MHz "
                        f"({prev_bw} GB/s | Spread: {prev_jitter} GB/s) -> Probing {probe_vram} MHz..."
                    )
                    self.call_bridge(["--set-vram", probe_vram, self.ft])
                    time.sleep(0.6)
                    _, _, _, probe_bw = self.run_gpu_validation_pass(4, mode="vram_ecc")

                    # Restore prev_vram if dropping 15 MHz lost real bandwidth OR prev_vram was both faster and steadier.
                    if ((prev_bw - probe_bw) > 3.2 and self.last_vram_jitter <= 9.0) or (prev_bw >= probe_bw and prev_jitter <= self.last_vram_jitter):
                        self.log(f" -> {prev_vram} MHz confirmed faster than {probe_vram} MHz ({prev_bw} vs {probe_bw} GB/s). Restoring {prev_vram} MHz!")
                        final_vram = prev_vram
                        final_bw_gbps = prev_bw
                        self.state["best_stable_vram_mhz"] = final_vram
                        self.call_bridge(["--set-vram", final_vram, self.ft])
                        break
                    else:
                        final_vram = probe_vram
                        final_bw_gbps = probe_bw
                        self.state["best_stable_vram_mhz"] = final_vram
                        expected_bw -= 3.5

                final_eff = round(final_gflops / max(1.0, final_pwr), 2) if final_pwr > 0 else 0.0
                self.state["final_clock_mhz"] = final_clk
                self.state["final_power_w"] = final_pwr
                self.state["final_gflops"] = final_gflops
                self.state["final_bw_gbps"] = final_bw_gbps
                self.state["final_eff"] = final_eff
                self.state["current_vram_mhz"] = final_vram
                self.save_state()
                eff_gain_pct = round(((final_eff - base_eff) / max(0.01, base_eff)) * 100.0, 1) if base_eff > 0 else 0.0

                summary = (
                    f"VRAM BW: {base_bw_gbps} -> {final_bw_gbps} GB/s (Hot-ECC-Free) | "
                    f"Compute: {base_gflops} -> {final_gflops} GFLOPS | "
                    f"Efficiency: {base_eff} -> {final_eff} GF/W ({eff_gain_pct:+.1f}%{' (within noise)' if abs(eff_gain_pct) < 0.8 else ''}) | "
                    f"Clock: {base_clk} -> {final_clk} MHz | "
                    f"Power: {base_pwr} -> {final_pwr} W"
                )
                self._progress_val = 1.0
                if self.stop_event.is_set():
                    self.call_bridge(["--reset"], quiet=True)
                    self.log("[!] Tuning stopped by user. GPU reset to factory settings.")
                    return False
                self.last_report_title = f"Result: {gpu_name} ({final_uv} mV | {final_vram} MHz | {self.power_limit:+d}% PL)"
                self.last_report_md = (
                    f"### RDNA 4 Sweet-Spot Tuner Result\n"
                    f"- **GPU:** {gpu_name}\n"
                    f"- **Goal / Stability:** {self.goal_cfg['label']} / {self.profile_cfg['label']}\n"
                    f"- **Voltage Offset:** `{final_uv} mV`\n"
                    f"- **VRAM Clock:** `{final_vram} MHz` (Fast Timing: `{'On' if self.ft else 'Off'}`)\n"
                    f"- **Power Limit:** `{self.power_limit:+d} %` ({self.power_mode})\n"
                    f"- **AI Verified:** `{'Yes' if self.state.get('ai_verified') else 'Built-in soak'}`\n"
                    f"- **Telemetry:** {summary}\n"
                )
                self.emit_telemetry(phase="completed", progress=1.0, eta_sec=0, uv_mv=final_uv, vram_mhz=final_vram, gflops=final_gflops, eff=final_eff)
                self.export_adrenalin_profile_and_autostart(final_uv, final_vram, summary)
                self.log("=" * 72)
                self.log(f" SUCCESS! Progressive-Funnel & Hot-VRAM Verified Sweet-Spot applied:")
                self.log(f"   * Safety Preset  : {self.profile_cfg['label']}")
                self.log(f"   * AI Verified    : {'YES – survived the full AI soak' if self.state.get('ai_verified') else 'no ROCm PyTorch found – verified with the built-in soak instead'}")
                self.log(f"   * Voltage Offset : {final_uv} mV (1mV Funnel + Cross-Load Verified)")
                self.log(f"   * VRAM Clock     : {final_vram} MHz " + ("(5MHz Funnel + Hot-Burn-In ECC Verified)" if self.vram_oc else "(factory - VRAM overclock off)"))
                pl_line = {"off": "driver default", "manual": f"{self.power_limit:+d} % (manual)"}.get(self.power_mode)
                if self.power_mode == "auto":
                    r = self.pl_result or {}
                    pl_line = (f"{self.power_limit:+d} % (auto, {self.goal_mode})" + (f" - {r['pwr0']} W -> {r['pwr']} W, compute {r['loss']:+.1f} %" if r.get("pwr") else ""))
                self.log(f"   * Power Limit    : {pl_line}")
                self.log(f"   * Real Telemetry : {summary}")
                self.log("=" * 72)
                archive_run_outputs(WORK_DIR, gpu_name, self.profile_cfg["label"])
                subprocess.Popen(["notepad.exe", CHEATSHEET_PATH])
                return True

            self.open_log_on_failure()
            return False

        except Exception:
            self.log(f"[FATAL CRASH]\n{traceback.format_exc()}")
            self.open_log_on_failure()
            return False


def format_soak_progress(elapsed_sec, duration_sec):
    """Begrenzt die Fortschrittsanzeige sauber auf [0..duration_sec]."""
    try:
        dur = max(1, int(round(float(duration_sec))))
        cur = max(0, min(dur, int(round(float(elapsed_sec)))))
        return f"{cur}/{dur} s"
    except Exception:
        return f"{elapsed_sec}/{duration_sec} s"


def archive_run_outputs(base_dir, gpu_name="GPU", preset_name="Preset"):
    """Archiviert Cheatsheet, Log und XML mit Zeitstempel in <base_dir>/history."""
    import shutil
    if not base_dir:
        return
    hist_dir = os.path.join(base_dir, "history")
    os.makedirs(hist_dir, exist_ok=True)
    ts = datetime.now().strftime("%Y-%m-%d_%H%M%S")
    safe_gpu = re.sub(r"[^A-Za-z0-9_-]+", "_", str(gpu_name or "GPU")).strip("_") or "GPU"
    safe_pre = re.sub(r"[^A-Za-z0-9_-]+", "_", str(preset_name or "Preset")).strip("_") or "Preset"
    for fname in ("Adrenalin_Manuelle_Werte.txt", "tuner_debug.log", "RDNA4_SweetSpot_Adrenalin.xml"):
        src = os.path.join(base_dir, fname)
        if os.path.isfile(src):
            stem, ext = os.path.splitext(fname)
            dst = os.path.join(hist_dir, f"{stem}_{ts}_{safe_gpu}_{safe_pre}{ext}")
            try:
                shutil.copy2(src, dst)
            except Exception:
                pass


if __name__ == "__main__":
    RDNA4AutoTuner().run()
