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
import smart_engine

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
def _ai_python_candidates():
    r"""ROCm-PyTorch Python for the optional AI soak. v3.5.6 only looked at <parent of the program folder>\06_ComfyUI_Studio
    \venv_rocm – started from another folder (e.g. Portable_Release) the soak silently disappeared. Now: env variable,
    then every parent folder (up to 4 levels) and E:\AI, the venv the AI Studio currently uses first."""
    out = [os.environ.get("RDNA4_AI_PYTHON", "")]
    roots, d = [], WORK_DIR
    for _ in range(5):
        roots.append(d)
        d = os.path.dirname(d)
    roots.append("E:\\AI")
    for r in roots:
        comfy = os.path.join(r, "06_ComfyUI_Studio")
        if not os.path.isdir(comfy):
            continue
        envs = ["venv_rocm102", "venv_rocm"]
        try:
            active = open(os.path.join(r, "07_Studio", "data", "comfy_umgebung.txt"), encoding="utf-8").read().strip()
            if active:
                envs.insert(0, active)
        except Exception:
            pass
        out += [os.path.join(comfy, e, "Scripts", "python.exe") for e in envs]
    return out


AI_PYTHON_CANDIDATES = _ai_python_candidates()
AI_HARDEN_STEP_MV = 6          # so viel Spannung kommt je gescheitertem KI-Lauf zurück
AI_HARDEN_MAX_ROUNDS = 12      # Phase 1 rarely fails before the preset floor, so Phase 3 needs room to walk back (14/10 mV steps)
AI_FAIL_EXTRA_MV = 6           # extra reserve when the hardening needed back-offs: the value sits close to the edge
AUTOSTART_TASKS = ["RDNA4_SweetSpot_AutoApply", "RX9070XT_SweetSpot_AutoApply"]

MAX_HOTSPOT_TEMP_C = 94.0
VRAM_MAX_OFFSET_MHZ = 350
AUTO_PL_MAX_LOSS = 0.02        # Default efficiency loss budget (2 %)
AUTO_PL_FLOOR_PCT = -20        # Capped at -20 % so heavy 3D loads (e.g. Steel Nomad) stay within ~2 %

GOAL_PROFILES = {
    "gamer": {
        "label": "Performance",
        "pl_mode": "up",
        "pl_max_pct": 10,
        "pl_floor_pct": 0,
        "pl_max_loss": 0.0,
        # v3.5.12 goal optimizer (smart_engine.search_power): metric + measured grid power limit x max-clock offset
        "objective": "perf", "pl_grid": [0, 5, 10], "clock_grid": [0, 100, 200],
    },
    "balanced": {
        "label": "Balanced",
        "pl_mode": "down",
        "pl_max_pct": 0,
        "pl_floor_pct": -10,
        "pl_max_loss": 0.03,
        "objective": "edp", "pl_grid": [0, -5, -10, -15], "clock_grid": [0, -100],
    },
    "efficiency": {
        "label": "Efficiency",
        "pl_mode": "down",
        "pl_max_pct": 0,
        "pl_floor_pct": -20,
        "pl_max_loss": 0.10,
        "objective": "eff", "pl_grid": [0, -10, -20, -30], "clock_grid": [0, -200, -400],
    },
}

SAFETY_PROFILES = {
    "rock_solid": {
        "label": "Stable",
        "uv_guard_mv": 24,
        "vram_guard_mhz": 25,
        "min_slope_per_25mhz": 3.2,
        "max_warm_spread_gbps": 3.2,
        "max_uv_floor_mv": -115,
        "classic_uv_floor_mv": -55,          # v3.5.14: limit of the classic fallback (no error counting)
        "vram_max_offset_mhz": 250,
        "ai_soak_sec": 300,
        "burnin_sec": 45,
        "ai_margin_mv": 4
    },
    "balanced": {
        "label": "Standard",
        "uv_guard_mv": 14,
        "vram_guard_mhz": 15,
        "min_slope_per_25mhz": 2.8,
        "max_warm_spread_gbps": 3.8,
        "max_uv_floor_mv": -125,
        "classic_uv_floor_mv": -65,          # v3.5.14: limit of the classic fallback (no error counting)
        "vram_max_offset_mhz": 300,
        "ai_soak_sec": 180,
        "burnin_sec": 30,
        "ai_margin_mv": 3
    },
    "aggressive": {
        "label": "Aggressive",
        "uv_guard_mv": 6,
        "vram_guard_mhz": 10,
        "min_slope_per_25mhz": 2.0,
        "max_warm_spread_gbps": 6.5,
        "max_uv_floor_mv": -135,
        "classic_uv_floor_mv": -75,          # v3.5.14: limit of the classic fallback (no error counting)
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


_GPU_NAME = {}


def _is_integrated_radeon(name, vram_mb=0):
    """True for integrated AMD APUs/iGPUs (e.g. AM5 Ryzen 'AMD Radeon(TM) Graphics'), False for discrete GPUs."""
    lc = str(name or "").lower().strip()
    if re.search(r"\brx\s*\d{3,4}\b", lc) or "pro " in lc or "instinct" in lc or re.search(r"\bw[67]\d{3}\b", lc) or " r9 " in lc or "fury" in lc:
        return False
    if any(k in lc for k in ("radeon(tm) graphics", "radeon graphics", "vega ", "780m", "890m", "680m", "610m")):
        return True
    return 0 < int(vram_mb or 0) <= 2048


def list_radeon_gpus():
    """Return all detected AMD GPUs, sorted with discrete GPUs first (largest VRAM first) and iGPUs last.
    Primary source: rdna4_adlx_bridge.exe --list-gpus (exact GPUTYPE_DISCRETE + unique_id + pci_bus).
    Fallback: WMI Win32_VideoController (classified so AM5 iGPUs never shadow a discrete RX card)."""
    gpus = []
    if os.path.exists(BRIDGE_EXE):
        try:
            r = subprocess.run([BRIDGE_EXE, "--list-gpus"], capture_output=True, text=True, timeout=8, creationflags=CREATE_NO_WINDOW)
            for line in reversed((r.stdout or "").splitlines()):
                line = line.strip()
                if line.startswith("{"):
                    data = json.loads(line)
                    for g in (data.get("gpus") or []):
                        name = str(g.get("name") or "AMD Radeon GPU")
                        vram_mb = int(g.get("vram_mb") or 0)
                        gtype = str(g.get("type") or "undefined").lower()
                        if gtype not in ("discrete", "integrated"):
                            gtype = "integrated" if _is_integrated_radeon(name, vram_mb) else "discrete"
                        uid = g.get("unique_id")
                        bus = g.get("pci_bus")
                        gpus.append({
                            "index": int(g.get("index", len(gpus))),
                            "unique_id": int(uid) if uid is not None else None,
                            "pci_bus": int(bus) if bus is not None and int(bus) >= 0 else None,
                            "name": name,
                            "type": gtype,
                            "vram_mb": vram_mb,
                            "device_id": str(g.get("device_id") or ""),
                            "pnp": str(g.get("pnp") or ""),
                        })
                    break
        except Exception:
            gpus = []
    if not gpus:
        try:
            cmd = ("$g = @(Get-CimInstance Win32_VideoController | Where-Object { $_.Name -match 'Radeon' } | "
                   "Select-Object Name, AdapterRAM, PNPDeviceID); $g | ConvertTo-Json -Compress")
            res = subprocess.run(["powershell", "-NoProfile", "-Command", cmd], capture_output=True, text=True, timeout=8, creationflags=CREATE_NO_WINDOW)
            raw = (res.stdout or "").strip()
            if raw:
                items = json.loads(raw)
                if isinstance(items, dict):
                    items = [items]
                for i, it in enumerate(items or []):
                    name = str(it.get("Name") or "").strip()
                    if not name:
                        continue
                    vram_mb = int(it.get("AdapterRAM") or 0) // (1024 * 1024)
                    gtype = "integrated" if _is_integrated_radeon(name, vram_mb) else "discrete"
                    gpus.append({
                        "index": i, "unique_id": None, "pci_bus": None,
                        "name": name, "type": gtype, "vram_mb": vram_mb,
                        "device_id": "", "pnp": str(it.get("PNPDeviceID") or ""),
                    })
        except Exception:
            pass
    gpus.sort(key=lambda g: (0 if g.get("type") == "discrete" else 1, -int(g.get("vram_mb") or 0), int(g.get("index", 0))))
    return gpus


def pick_default_gpu(gpus, preferred_uid=None):
    """Pick the requested GPU (if still present), otherwise the first discrete AMD GPU (never an iGPU when a dGPU exists)."""
    if not gpus:
        return None
    if preferred_uid is not None and str(preferred_uid).strip() != "":
        s = str(preferred_uid).strip()
        for g in gpus:
            if g.get("unique_id") is not None and str(g["unique_id"]) == s:
                return g
            if s.startswith("bus:") and g.get("pci_bus") is not None and f"bus:{g['pci_bus']}" == s:
                return g
    for g in gpus:
        if g.get("type") == "discrete":
            return g
    return gpus[0]


def _gpu_name_cached(gpu_id=None):
    key = str(gpu_id) if gpu_id is not None else "default"
    if key not in _GPU_NAME:
        _GPU_NAME[key] = detect_radeon_gpu_name(gpu_id=gpu_id)
    return _GPU_NAME[key]


def detect_radeon_gpu_name(gpu_id=None):
    g = pick_default_gpu(list_radeon_gpus(), preferred_uid=gpu_id)
    if g and g.get("name"):
        return g["name"]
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
    // v3.5.7 race fix (GitLab issue #1, reported by Kad-ffs): idx ^ 512 lay in ANOTHER workgroup that writes data[] in
    // the same dispatch -> read/write race -> false \"bit-flips\" on healthy GPUs. idx ^ 128 stays inside this 256-wide
    // workgroup, and every read happens before barrier(), every write after it.
    uint partner = idx ^ 128u;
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
            // race fix: neighbours rewrite .xyz in this dispatch; .w is never written here -> read only .w
            float sw = data[fetch_idx].w;
            vec4 sph = vec4(sw, sw * 1.37f, sw * 1.71f, sw);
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
                 vram_oc=True, power_mode=None, goal_mode="balanced", experimental_rdna23=False,
                 use_clock_cap=False, smart_mode=True, boost_limit_stock=False, vram_only_min=0,
                 gpu_id=None, pci_bus=None):
        # vram_oc: search a higher GDDR6 clock (default). Off = only the voltage is tuned, VRAM stays at factory clock.
        # power_mode: "off" (driver default), "manual" (power_limit %), "auto" (efficiency search, see auto_power_limit).
        self.gpu_id = gpu_id
        try:
            self.pci_bus = int(pci_bus) if pci_bus is not None and int(pci_bus) >= 0 else None
        except Exception:
            self.pci_bus = None
        self.vram_oc = bool(vram_oc)
        self.use_clock_cap = bool(use_clock_cap)   # boost-clock cap (Stable/Standard), see smart_engine.PRESETS
        self.smart_mode = bool(smart_mode)         # use rdna4_stress + smart_engine when available
        self.clock_cap = None                      # value for "--set-clock" (None = driver default)
        self.cap_mhz = 0
        self._smart_rem = None
        # fast_timing: Adrenalin "Fast Timing" for GDDR6. Off by default - several cards crash in games with it.
        self.ft = 1 if (fast_timing and self.vram_oc) else 0
        self.power_mode = power_mode or ("manual" if int(power_limit) else "off")
        self.power_limit = int(power_limit) if self.power_mode == "manual" else 0
        self.pl_result = None
        self.log_fan = bool(log_fan)
        self.autostart = bool(autostart)
        self.boost_limit_stock = bool(boost_limit_stock)   # option: tuned card never boosts above its stock clock
        self.vram_only_min = int(vram_only_min or 0)       # toggle "VRAM only": minutes of the long VRAM test (0 = normal tuning)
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
        self.state.pop("fast_timing_disabled", None)       # only valid for the run that switched it off
        self._run_start_t = time.time()
        self._progress_val = 0.0
        self.stop_event = threading.Event()
        self.experimental_rdna23 = bool(experimental_rdna23)
        self.is_legacy_rdna = False
        self.drv_limits = {}
        self.last_report_title = ""
        self.last_report_md = ""
        self.result_plain = None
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
        if getattr(self, "smart_mode", False) and smart_engine.tool_path(WORK_DIR):
            # baseline (~25 s) + smart engine plan + final measurement/export (~20 s)
            return 45.0 + smart_engine.estimate_seconds(self.safety_mode, self.vram_oc, self.power_mode)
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
        if getattr(self, "smart_mode", False) and smart_engine.tool_path(WORK_DIR):
            target_frac = None      # smart engine: progress is purely time-planned (smooth, no jumps)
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

    def _clock_note(self, clks, pws):
        """v3.5.17: how hard did the AI test drive the GPU? Undervolt errors need high clocks - on the owner's card the
        AI test ran at ~2.2 GHz one evening and passed even at -163 mV. Logs the reached clock/power and warns when the
        test peaked far below the highest clock this run has seen under the tuner's own load."""
        clks = sorted(c for c in clks if c > 300)
        if not clks:
            return ""
        top = clks[-1]
        p90 = clks[int(0.9 * (len(clks) - 1))]
        pmax = max(pws) if pws else 0
        ref = getattr(self, "_max_gfx_seen", 0)
        self.log(f"    AI test load: GPU clock up to {top} MHz (90 % of readings <= {p90} MHz), power up to {int(pmax)} W"
                 + (f" - highest clock in this run so far: {ref} MHz" if ref else ""))
        if ref and top < 0.85 * ref:
            self.log(f"    [!] The GPU did not boost during the AI test ({top} MHz vs {ref} MHz under the tuner's own load). "
                     "Its result is less meaningful - the tuner's own tests and the reserve still apply. "
                     "Close other GPU apps and check the Windows power plan if this repeats.")
            return f" | GPU only up to {top} MHz (low)"
        return f" | GPU up to {top} MHz"

    def note_telemetry(self, tele):
        """Remember fan speed and (if enabled) append one telemetry row per second to telemetry_log.csv."""
        fan = int(tele.get("fan_rpm", 0) or 0)
        try:
            g = int(tele.get("gfx_mhz", 0) or 0)
            if 300 < g < 4000 and not getattr(self, "_in_ai_test", False):
                self._max_gfx_seen = max(getattr(self, "_max_gfx_seen", 0), g)
        except Exception:
            pass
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

    def _build_llm_digest(self):
        """Compact diagnostic digest (<1500 chars) for Reddit comments & LLM analysis."""
        lines = []
        try:
            with open(LOG_FILE, "r", encoding="utf-8", errors="ignore") as f:
                raw = f.readlines()
            keep_tokens = (
                "Goal / Mode", "Detected GPU:", "[OpenGL Hardware Context]",
                "Saved your current fan curve", "Options:", "Reached preset UV floor",
                "[ECC BOUNDARY]", "Exact 5MHz ECC-Free Peak", "Auto power limit",
                "Phase 3 pre-check", "Phase 3 round", "FAILED:", "Backing off to",
                "Round ", "WARNING: Abnormally low", "Thermal cutoff"
            )
            for ln in raw:
                s = ln.strip()
                if any(tok in s for tok in keep_tokens):
                    if len(s) > 22 and s[0] == "[" and s[20] == "]":
                        s = s[22:].strip()
                    lines.append(s)
        except Exception:
            pass
        if not lines:
            return ""
        body = "\n".join(lines[-28:])
        return "\n\n<details>\n<summary>Diagnostic Digest (compact log for debugging)</summary>\n\n```text\n" + body + "\n```\n</details>"
    def log(self, msg):
        ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        line = f"[{ts}] {msg}"
        if getattr(self, "last_fan", 0) and any(k in msg for k in ("Done", "Complete", "Final", "Hotspot", "Thermal")):
            line = f"{line}\n[{ts}] Fan speed: {self.last_fan} RPM"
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

    # Only events that really mean "the GPU driver crashed / the hardware failed" count:
    #   - Display 4101 ("display driver amdkmdag stopped responding and has recovered" = TDR)
    #   - errors (level 1-2) of the AMD kernel driver (amdkmdag / amduw)
    #   - FATAL WHEA errors (level 1-2)
    # v3.5.9 (Reddit, kaiserdx 2026-11-24): the old filter matched every event of the providers "Display" and "WHEA",
    # incl. CORRECTED hardware errors (WHEA 17/19/47, level 3 = warning – e.g. PCIe link corrections, common on some
    # boards/risers, harmless) and display hot-plug messages (monitors switched off). On such a PC EVERY test "failed"
    # even at 0 mV / factory memory clock, the stress tool was declared unusable, and the result was "NOT STABLE".
    _TDR_FILTER = ("($_.Id -eq 4101 -and $_.ProviderName -eq 'Display') -or "
                   "($_.ProviderName -match 'amdkmdag|amduw' -and $_.Level -in 1,2) -or "
                   "($_.ProviderName -match 'WHEA' -and $_.Level -in 1,2)")

    def _win_events(self, since_seconds, where):
        ps_cmd = (
            f"$e = @(Get-WinEvent -FilterHashtable @{{LogName='System'; StartTime=(Get-Date).AddSeconds(-{int(since_seconds)})}} "
            f"-ErrorAction SilentlyContinue | Where-Object {{ {where} }}); $e.Count; "
            "$e | Select-Object -First 3 | ForEach-Object { $_.ProviderName + ' ' + $_.Id + ' (level ' + $_.Level + ')' }"
        )
        res = subprocess.run(["powershell", "-NoProfile", "-Command", ps_cmd], capture_output=True, text=True, timeout=12,
                             creationflags=CREATE_NO_WINDOW)
        lines = [l.strip() for l in (res.stdout or "").splitlines() if l.strip()]
        return (int(lines[0]) if lines and lines[0].isdigit() else 0), lines[1:]

    def smart_crash_info(self, since_epoch):
        """v3.5.21: why did Windows go down after a tuning test? Reads the System log since the test started.
        Kernel-Power 41 with bugcheck 0 = sudden power-off / hard reset (no blue screen) – typical for a power supply
        that trips on load jumps; a bugcheck code = blue screen (0x116 / 0x117 / 0x141 = GPU driver timeout)."""
        secs = int(max(60, time.time() - int(since_epoch) + 120))
        ps_cmd = (
            f"Get-WinEvent -FilterHashtable @{{LogName='System'; StartTime=(Get-Date).AddSeconds(-{secs})}} -ErrorAction SilentlyContinue | "
            "Where-Object { ($_.Id -eq 41 -and $_.ProviderName -match 'Kernel-Power') -or ($_.Id -eq 1001 -and $_.ProviderName -match 'BugCheck') "
            "-or ($_.Id -eq 6008) -or ($_.ProviderName -match 'WHEA' -and $_.Level -in 1,2) -or ($_.Id -eq 4101 -and $_.ProviderName -eq 'Display') } | "
            "Select-Object -First 8 | ForEach-Object { if ($_.Id -eq 41) { 'KP41 ' + ('{0:X}' -f [int64]$_.Properties[0].Value) } "
            "else { $_.ProviderName + ' ' + $_.Id } }"
        )
        try:
            res = subprocess.run(["powershell", "-NoProfile", "-Command", ps_cmd], capture_output=True, text=True, timeout=15,
                                 creationflags=CREATE_NO_WINDOW)
        except Exception:
            return ""
        lines = [l.strip() for l in (res.stdout or "").splitlines() if l.strip()]
        out = []
        for l in lines:
            if l.startswith("KP41 "):
                code = l[5:]
                if code in ("0", ""):
                    out.append("Kernel-Power 41 without a blue screen = sudden power-off / hard reset (power supply protection "
                               "or reset button)")
                else:
                    gpu = " – GPU driver timeout" if code.upper() in ("116", "117", "141") else ""
                    out.append(f"Kernel-Power 41 after a blue screen (stop code 0x{code}{gpu})")
            elif "WHEA" in l:
                out.append(f"hardware error reported ({l})")
            elif l.endswith(" 4101"):
                out.append("GPU driver reset (Display 4101)")
            elif l.endswith(" 6008"):
                out.append("unexpected shutdown (EventLog 6008)")
        seen = []
        for o in out:
            if o not in seen:
                seen.append(o)
        return "; ".join(seen[:4])

    def check_windows_tdr_or_whea_errors(self, since_seconds=20):
        try:
            n, what = self._win_events(since_seconds, self._TDR_FILTER)
        except Exception:
            return False
        if n > 0:
            key = "; ".join(what)
            if key and key != getattr(self, "_last_tdr_seen", ""):
                self._last_tdr_seen = key
                self.log(f" [i] Windows event log: {key} -> counted as driver reset / hardware error.")
        return n > 0

    def preflight_event_log(self):
        """Before tuning: real driver resets in the last 30 min (card already unstable?) and harmless noise that is ignored."""
        try:
            n, what = self._win_events(1800, self._TDR_FILTER)
            noise, nw = self._win_events(1800, "($_.ProviderName -match 'Display|WHEA|amdkmdag|amduw') -and -not ("
                                         + self._TDR_FILTER + ")")
        except Exception:
            return
        if n:
            self.log(f"[!] Windows logged {n} real driver reset(s) / hardware error(s) in the last 30 min BEFORE tuning "
                     f"({'; '.join(what)}). If they happened at factory settings, run More options -> Stability check -> Factory.")
        if noise:
            self.log(f"[i] {noise} harmless Windows events in the last 30 min (corrected hardware errors / display messages, "
                     f"e.g. {'; '.join(nw[:2])}) – ignored, they are not driver resets.")

    def call_bridge(self, args, quiet=False):
        res = self._call_bridge(args, quiet)
        # v3.5.7 (reported by Kad-ffs): "--reset" also resets the fan curve, and the saved curve was only put back at the
        # very end – during tuning the card ran on the factory fan curve despite "Keep fan curve" (thermal cutoffs).
        # Now the user's curve is re-applied after EVERY reset.
        if args and args[0] == "--reset" and not getattr(self, "_final_reset", False):
            fa = self.fan_args() if getattr(self, "fan_cfg", None) else None
            if fa:
                self._call_bridge(["--set-fan"] + fa, quiet=True)
        return res

    def _call_bridge(self, args, quiet=False):
        args = [str(a) for a in args]
        if self.is_legacy_rdna and len(args) >= 2 and args[0] == "--set-uv" and "--legacy-abs" not in args:
            args = args + ["--legacy-abs"]
        if self.gpu_id is not None and args and args[0] not in ("--gpu", "--list-gpus"):
            args = ["--gpu", str(self.gpu_id)] + args
        if not os.path.exists(BRIDGE_EXE):
            err = f"Bridge binary missing at: {BRIDGE_EXE}"
            if not quiet:
                self.log(f"[DEBUG] {err}")
            return {"error": err}
        try:
            res = subprocess.run([BRIDGE_EXE] + args, capture_output=True, text=True, timeout=10, creationflags=CREATE_NO_WINDOW)
            out = res.stdout.strip()
            err_out = res.stderr.strip()
            rc = res.returncode
            rc_hex = hex(rc & 0xFFFFFFFF) if rc != 0 else "0x0"

            if out:
                try:
                    parsed = json.loads(out)
                    if "error" in parsed and not quiet:
                        self.log(f"[DEBUG] Bridge reported error on {args}: {parsed['error']}")
                    elif "error" not in parsed:
                        if self.gpu_id is None and parsed.get("unique_id") is not None:
                            self.gpu_id = parsed["unique_id"]
                        if self.pci_bus is None and parsed.get("pci_bus") is not None and int(parsed["pci_bus"]) >= 0:
                            self.pci_bus = int(parsed["pci_bus"])
                    return parsed
                except Exception:
                    pass

            detail = f"ExitCode={rc} ({rc_hex}) | stdout='{out}' | stderr='{err_out}'"
            if not quiet:
                self.log(f"[DEBUG] Bridge call {args} failed -> {detail}")
            return {"error": detail}
        except OSError as e:
            if getattr(e, "winerror", None) == 4551:
                detail = (f"Windows Application Control / Smart App Control blocked {os.path.basename(BRIDGE_EXE)} (WinError 4551). "
                          "Allow/unblock the extracted tuner folder in Windows Security -> App & browser control (or AppLocker/WDAC policy), or run from source.")
            else:
                detail = f"Exception: {str(e)}"
            if not quiet:
                self.log(f"[DEBUG] Bridge call {args} exception -> {detail}")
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
                for trial in range(6):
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

                warm_trials = sample_gbps[2:]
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
                    self.log(f"    -> Divergent-Branch Shader Stress (RT-style, not hardware RT) Passed! | Peak Boost: {max_clk} MHz (Avg: {avg_clk} MHz) | Power: {avg_pwr} W")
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
        """Python with a ROCm build of PyTorch – anywhere on the PC (ai_python_finder: PATH, py launcher, conda,
        ComfyUI portable/venv, any venv up to 3 folder levels below drive roots / home; verified, then cached)."""
        if getattr(self, "_ai_py", 0) != 0:
            return self._ai_py
        import ai_python_finder
        roots, d = [], WORK_DIR
        for _ in range(4):
            d = os.path.dirname(d); roots.append(d)
        py, info = ai_python_finder.find(WORK_DIR, log=self.log, extra_roots=roots)
        self.log(f"AI soak Python: {py} ({info})" if py else f"AI soak: {info}")
        self._ai_py = py
        return py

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

    def _active_gpu_name(self):
        n = self.state.get("gpu_name")
        if n and n != "AMD Radeon RDNA 4 GPU":
            return n
        return _gpu_name_cached(self.gpu_id)

    def ai_engine(self):
        """Which AI test runs (v3.5.15): a ROCm PyTorch on the PC (most complete: + VAE convolution, VRAM patterns) or the
        built-in AI test pack (ai_pack.py: AMD's hipBLASLt downloaded once by the user, run natively by rdna4_aiprobe –
        the same FP16 matrix kernel that failed under undervolt). Returns ("torch", python) | ("native", exe) | (None, why)."""
        if self.ai_python() and os.path.exists(AI_STRESS_SCRIPT):
            return "torch", self.ai_python()
        import ai_pack
        if ai_pack.ready(WORK_DIR, self._active_gpu_name()):
            return "native", ai_pack.probe_exe(WORK_DIR)
        st = ai_pack.status(WORK_DIR)
        if st["installed"] and not st["probe"]:
            return None, "rdna4_aiprobe.exe missing next to the program"
        if st["installed"]:
            return None, f"the AI test pack is for {st['arch']}, not for this GPU – set it up again"
        return None, "AI test not set up – press \"Set up AI test\" in the app (one-time ~90 MB download from AMD)"

    def run_ai_stress(self, seconds):
        """Echter KI-Stresstest (ROCm-PyTorch oder KI-Testpaket). Rückgabe: ('pass'|'fail'|'skip'|'thermal', Text).
        v3.5.16: with PyTorch AND the AI test pack, a third of the time runs the pack (FP16 + FP8 + INT8 matrices on the
        matrix cores), the rest PyTorch (FP16 + VAE convolution + VRAM) - both must pass."""
        kind, what = self.ai_engine()
        if not kind:
            return "skip", what
        if kind == "torch":
            import ai_pack
            if ai_pack.ready(WORK_DIR, self._active_gpu_name()):
                n = max(20, int(seconds) // 3)
                v1, d1 = self._run_ai_proc("native", ai_pack.probe_exe(WORK_DIR), n)
                if v1 not in ("pass", "skip"):
                    return v1, d1
                v2, d2 = self._run_ai_proc("torch", what, max(10, int(seconds) - n))
                return v2, (f"{d2} + {d1}" if v2 == "pass" and v1 == "pass" else d2)
        return self._run_ai_proc(kind, what, seconds)

    def _run_ai_proc(self, kind, what, seconds):
        py = what
        try:
            if os.path.exists(AI_STRESS_RESULT):
                os.remove(AI_STRESS_RESULT)
        except Exception:
            pass
        t0 = time.time()
        try:
            import ai_pack
            gpu_args = []
            if self.pci_bus is not None:
                gpu_args += ["--pci-bus", str(self.pci_bus)]
            gname = self._active_gpu_name()
            if gname and gname != "AMD Radeon RDNA 4 GPU":
                gpu_args += ["--gpu", gname]
            cmd = ([what, "--pack", ai_pack.pack_dir(WORK_DIR), "--seconds", str(int(seconds)), "--out", AI_STRESS_RESULT] + gpu_args
                   if kind == "native" else
                   [py, "-X", "utf8", AI_STRESS_SCRIPT, "--seconds", str(int(seconds)), "--out", AI_STRESS_RESULT] + gpu_args)
            proc = subprocess.Popen(cmd,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                    creationflags=0x08000000 if os.name == "nt" else 0)
        except Exception as e:
            return "skip", f"Start fehlgeschlagen: {e}"
        thermal = False
        hot_hits = 0
        last_note = t0
        clks, pws = [], []
        self._in_ai_test = True
        while proc.poll() is None:
            if self.stop_event.is_set():
                proc.kill()
                self._in_ai_test = False
                return "aborted", "Aborted by user"
            time.sleep(1.5)
            tele = self.call_bridge(["--status"], quiet=True)
            if "error" not in tele:
                hs = tele.get("hotspot_c", 0)
                self.emit_telemetry(gfx_mhz=tele.get("gfx_mhz", 0), vram_mhz=tele.get("vram_mhz", self.state["current_vram_mhz"]),
                                    hotspot_c=hs, power_w=tele.get("power_w", 0), uv_mv=self.state["current_uv_mv"],
                                    phase=self.state["phase"])
                self.note_telemetry(tele)
                clks.append(int(tele.get("gfx_mhz", 0) or 0)); pws.append(float(tele.get("power_w", 0) or 0))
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
                self._in_ai_test = False
                return "fail", "KI-Stresstest hängt (Zeitüberschreitung)"
        self._in_ai_test = False
        if thermal:
            return "thermal", f"Hotspot-Grenze {MAX_HOTSPOT_TEMP_C}°C erreicht"
        clock_txt = self._clock_note(clks, pws)
        rc = proc.returncode
        info = {}
        try:
            with open(AI_STRESS_RESULT, "r", encoding="utf-8") as f:
                info = json.load(f)
        except Exception:
            pass
        detail = (f"{info.get('cycles', 0)} runs of the 768 {info.get('modes', 'FP16').replace('+', '/')} matrices (hipBLASLt, AI test pack) | {info.get('seconds', 0)} s"
                  if kind == "native" else
                  f"{info.get('cycles', 0)} cycles | {info.get('vram_gb', 0)} GB VRAM held | "
                  f"{info.get('checked_gb', 0)} GB re-verified | {info.get('seconds', 0)} s")
        if rc == 0 and info.get("ok"):
            return "pass", detail + clock_txt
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

    def ab_compute(self, final_uv, final_vram):
        """v3.5.11 (owner logs 2026-11-24: factory measured at the START on a 48-55 °C card, tuned at the END on a hot card
        -> "265 -> 270 W, +1.3 %" although the power-limit step had just measured 296 -> 269 W). Measure factory and tuned
        back to back at the same temperature, so the result compares like with like."""
        self.call_bridge(["--reset"], quiet=True)          # factory values (the fan curve is re-applied by call_bridge)
        time.sleep(0.8)
        self.cooldown_gate(target_c=64.0, max_wait_sec=15)
        _, s_clk, s_pwr, s_gf = self.run_gpu_validation_pass(6, mode="core_uv")
        self.call_bridge(["--set-uv", final_uv])
        self.call_bridge(["--set-vram", final_vram, self.ft])
        if self.clock_cap is not None:
            self.call_bridge(["--set-clock", self.clock_cap], quiet=True)
        self.reapply_power()
        time.sleep(0.8)
        self.cooldown_gate(target_c=64.0, max_wait_sec=15)
        _, f_clk, f_pwr, f_gf = self.run_gpu_validation_pass(6, mode="core_uv")
        self.log(f"    -> same-temperature comparison: factory {s_gf} GFLOPS at {s_pwr} W | tuned {f_gf} GFLOPS at {f_pwr} W")
        return (s_clk, s_pwr, s_gf), (f_clk, f_pwr, f_gf)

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
        ai_available = (self.ai_engine()[0] is not None and not busy)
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
            self.log(f"AI stress test not available ({'GPU busy' if busy else self.ai_engine()[1]}) -> using the built-in soak for the same duration.")
        self.state["ai_verified"] = False
        self.state["hardening_failed"] = False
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
            verdict, text = self.run_ai_stress(soak) if ai_available else self.run_builtin_soak(soak)
            if verdict == "skip":
                self.log(f"[!] AI soak skipped: {text}")
                ai_available = False
                verdict, text = self.run_builtin_soak(soak)
            if verdict == "pass" and not self.stop_event.is_set():
                ok_burn, _, _, _ = self.run_gpu_validation_pass(burn, mode="combined_burnin")
                if not ok_burn:
                    verdict, text = "fail", "Cross-load burn-in failed"
                else:
                    self.log("    -> Running mandatory 30s divergent-branch shader stress (RT-style)...")
                    ok_rt, _, _, _ = self.run_gpu_validation_pass(30, mode="rt_stress")
                    if not ok_rt:
                        verdict, text = "fail", "Divergent-branch shader stress failed"
                    else:
                        self.log("    -> Running mandatory 20s Cutscene Transient check...")
                        ok_cut, _, _, _ = self.run_gpu_validation_pass(20, mode="cutscene_spike")
                        if not ok_cut:
                            verdict, text = "fail", "Cutscene transient check failed"
            tdr = self.check_windows_tdr_or_whea_errors(int(time.time() - t_round) + 10)
            if self.stop_event.is_set() or verdict == "aborted":
                break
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
                if not locals().get("_did_probe", False) and rnd > 1 and uv <= -20 and rnd < AI_HARDEN_MAX_ROUNDS:
                    best_uv = final_uv
                    probed_uv = uv - 4
                    _did_probe = True
                    uv = probed_uv
                    self.log(f" -> Verified {best_uv} mV (raw {uv + 4} mV) | {vram} MHz; probing cautiously to {uv} mV")
                    continue
                return final_uv, vram
            reason = "driver reset / WHEA event in Windows log" if (tdr and verdict == "pass") else text
            mem_fault = any(k in reason for k in ("Speicherfehler", "Übertragungsfehler"))
            # Hard crash (AI process died / hung, or Windows logged a driver reset): GDDR6 is a likely co-culprit,
            # so step VRAM back too – not only the core voltage.
            hard_crash = bool(tdr) or any(k in reason for k in ("abgestürzt", "hängt", "Laufzeitfehler", "Exit-Code"))
            self.log(f" [!] Round {rnd} FAILED: {reason}")
            self.call_bridge(["--reset"])
            time.sleep(4.0)
            if self.power_limit != 0:
                self.call_bridge(["--set-power", self.power_limit], quiet=True)
            _early_fail = any(k in str(locals().get("reason", "")).lower() for k in ("zyklus 0", "cycle 0", "pass 1", "burn-in"))
            if mem_fault:
                vram = max(base_vram, vram - 20)
                if "probed_uv" in locals() and probed_uv is not None:
                    uv = best_uv
                    probed_uv = None
                else:
                    uv = min(0, uv + 6)
            elif "probed_uv" in locals() and probed_uv is not None:
                uv = best_uv
                probed_uv = None
                self.log(f" -> Probe step failed; reverting to last verified good {uv} mV | {vram} MHz")
                return uv, vram
            else:
                _step_back = 14 if (_early_fail or rnd <= 3) else 10
                uv = min(0, uv + _step_back)
                if getattr(self, "vram_oc", False) and (hard_crash or uv == 0):
                    vram = max(base_vram, vram - 15)
                    if hard_crash:
                        self.log(" -> Hard crash / driver reset: also stepping GDDR6 back by 15 MHz")
            self.log(f" -> Backing off to {uv} mV | {vram} MHz")
            if uv == 0 and vram == base_vram:
                break
        if self.power_limit != 0:
            self.power_limit = 0
            self.call_bridge(["--set-power", 0], quiet=True)
            self.log(" -> Resetting power limit to 0 % because UV backed off to factory voltage.")
        self.log("[!] No AI-stable point found within the back-off budget -> keeping factory voltage, VRAM clock and power limit.")
        self.state["hardening_failed"] = True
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
        if self.clock_cap is not None:
            self.call_bridge(["--set-clock", self.clock_cap], quiet=True)
        self.reapply_power()

        gpu_name = self.state.get("gpu_name", "AMD Radeon RDNA 4 GPU")
        safe_tag = re.sub(r'[^A-Za-z0-9]', '', gpu_name) or "RDNA4"
        mode_label = self.profile_cfg["label"]

        xml_content = f"""<?xml version="1.0" encoding="UTF-8"?>
<LON>
    <Profile Name="SpawnItems_{safe_tag}_SweetSpot" Version="2">
        <Device Name="{gpu_name}" ID="0">
            <Feature Name="ManualGFXTuning">
                <Property Name="MaxFrequencyOffset" Value="{self.cap_mhz}" />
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
     - {self._volt_line(uv_mv)}
  2. VRAM Tuning              : Enabled
     - Memory Timing          : {"Fast Timing" if self.ft else "Default"}
     - Max Frequency (MHz)    : {vram_mhz} MHz {("(pattern test + hot VRAM soak, 0 errors)" if getattr(self, "smart_used", False) else "(5MHz Funnel + Hot-Burn-In ECC Verified)") if self.vram_oc else "(factory - not tuned)"}
  3. Power Tuning             : Enabled
     - Power Limit (%)        : {self.power_limit} %
  4. Max Frequency Offset     : {f"{self.cap_mhz:+d} MHz" if self.clock_cap is not None else "0 (driver default)"}

[INFO]: A negative voltage offset is an UNDERVOLT (less voltage for the
        same clock), not an overclock. At the same power limit the card
        turns the saved power into a slightly higher clock - temperature
        and fan noise only drop with a lower power limit / max frequency
        (goal "Quiet & cool"). If a game crashes: raise the voltage offset
        by 10 mV (e.g. -50 -> -40 mV) and test again.
====================================================================
"""
        with open(CHEATSHEET_PATH, "w", encoding="utf-8") as f:
            f.write(cheatsheet)

        if os.path.exists(BRIDGE_EXE) and self.autostart:
            self.install_logon_apply(uv_mv, vram_mhz, fa)

    def _volt_line(self, uv_mv):
        """Adrenalin shows an offset on RX 9000, but an absolute max voltage on RX 6000/7000 (stock + offset)."""
        if self.is_legacy_rdna:
            stock = int((self.drv_limits or {}).get("volt_default") or (self.drv_limits or {}).get("volt_max") or 0)
            if stock > 0:
                return f"Max Voltage (mV)       : {stock + int(uv_mv)} mV (stock {stock} mV {int(uv_mv):+d} mV)"
            return f"Max Voltage (mV)       : stock {int(uv_mv):+d} mV (absolute value - stock not readable)"
        return f"Voltage Offset (mV)    : {uv_mv} mV"

    def driver_version(self):
        """AMD driver version (Win32_VideoController.DriverVersion) – stored with the values; the logon script compares."""
        try:
            gname = str(self.state.get("gpu_name") or "").replace("'", "''")
            ps = (
                "$c = @(Get-CimInstance Win32_VideoController -ErrorAction SilentlyContinue | Where-Object { $_.Name -like '*Radeon*' }); "
                f"$v = ($c | Where-Object {{ '{gname}' -and $_.Name -eq '{gname}' }} | Select-Object -First 1).DriverVersion; "
                "if (-not $v) { $v = ($c | Where-Object { $_.Name -match 'RX\\s*\\d' } | Select-Object -First 1).DriverVersion }; "
                "if (-not $v) { $v = ($c | Select-Object -First 1).DriverVersion }; $v"
            )
            r = subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                               capture_output=True, text=True, timeout=15, creationflags=CREATE_NO_WINDOW)
            return r.stdout.strip() or None
        except Exception:
            return None

    def install_logon_apply(self, uv_mv, vram_mhz, fa):
        """Logon task: applies the values silently, with two safety nets.
        1. Boot canary: if the previous logon crashed within 15 s of applying, start with factory values.
        2. Self-healing: if Windows logged a display-driver reset (event 4101 / amdkmdag) since the last apply,
           the values are made safer (+10 mV, -15 MHz VRAM) before applying, the user gets a message, and the
           change is written to watchdog.log. All values live in sweetspot_values.json (readable, editable)."""
        values = {
            "uv_mv": int(uv_mv), "vram_mhz": int(vram_mhz), "vram_oc": bool(self.vram_oc), "fast_timing": int(self.ft),
            "base_vram_mhz": int(self.state.get("base_vram_mhz", 2500)), "power_pct": int(self.power_limit),
            "clock_cap": self.clock_cap, "fan": fa, "heal_mv": 10, "heal_vram_mhz": 15, "heals": 0,
            "legacy_abs": bool(self.is_legacy_rdna),
            "gpu_id": self.gpu_id, "pci_bus": self.pci_bus, "gpu_name": self.state.get("gpu_name"),
            "driver": self.driver_version(),
            "last_apply": datetime.now().astimezone().isoformat(timespec="seconds"),
        }
        vals_path = os.path.join(WORK_DIR, "sweetspot_values.json")
        with open(vals_path, "w", encoding="utf-8") as f:
            json.dump(values, f, indent=2)
        ps1 = os.path.join(WORK_DIR, "apply_sweetspot.ps1")
        script = r"""# RDNA 4 Sweet-Spot Tuner – logon apply with crash canary + self-healing (generated, safe to read)
$dir = '__DIR__'
$bridge = Join-Path $dir 'rdna4_adlx_bridge.exe'
$valsFile = Join-Path $dir 'sweetspot_values.json'
$canary = Join-Path $dir 'boot_canary.lock'
$log = Join-Path $dir 'watchdog.log'
function Note($m) { Add-Content -Path $log -Value ("[" + (Get-Date -Format s) + "] " + $m) }
$v = $null
$gpuArgs = @()
if (Test-Path $valsFile) {
    try {
        $v = Get-Content $valsFile -Raw | ConvertFrom-Json
        if ($null -ne $v.gpu_id -and "$($v.gpu_id)" -ne "") { $gpuArgs = @('--gpu', "$($v.gpu_id)") }
    } catch {}
}
if (Test-Path $canary) {
    & $bridge @gpuArgs --reset | Out-Null
    Remove-Item $canary -Force
    Note 'Previous logon crashed right after applying -> factory values this time.'
    exit 1
}
if ($null -eq $v) { $v = Get-Content $valsFile -Raw | ConvertFrom-Json }
$healed = $false
try {
    $since = [datetime]::Parse($v.last_apply)
    $ev = @(Get-WinEvent -FilterHashtable @{LogName='System'; StartTime=$since} -ErrorAction SilentlyContinue |
            Where-Object { ($_.Id -eq 4101 -and $_.ProviderName -eq 'Display') -or ($_.ProviderName -match 'amdkmdag|amduw' -and $_.Level -in 1,2) })
    if ($ev.Count -gt 0 -and ($v.uv_mv -lt 0 -or ($v.vram_oc -and $v.vram_mhz -gt $v.base_vram_mhz))) {
        $old = "$($v.uv_mv) mV / $($v.vram_mhz) MHz"
        $v.uv_mv = [math]::Min(0, $v.uv_mv + $v.heal_mv)
        if ($v.vram_oc -and $v.vram_mhz -gt $v.base_vram_mhz) { $v.vram_mhz = [math]::Max($v.base_vram_mhz, $v.vram_mhz - $v.heal_vram_mhz) }
        $v.heals = $v.heals + 1
        $healed = $true
        Note ("Driver reset seen in the event log (" + $ev.Count + "x since last apply) -> safer values: " + $old + " -> $($v.uv_mv) mV / $($v.vram_mhz) MHz")
    }
} catch { Note ("Event log check failed: " + $_) }
New-Item -ItemType File -Path $canary -Force | Out-Null
& $bridge @gpuArgs --reset | Out-Null
# v3.5.7: a new AMD driver can change how far a card undervolts (Reddit reports with 26.11.2). New driver -> safer
# values once (+15 mV, -25 MHz VRAM) and a message to re-tune.
$drvCtl = @(Get-CimInstance Win32_VideoController -ErrorAction SilentlyContinue | Where-Object { $_.Name -like '*Radeon*' })
$drvNow = ($drvCtl | Where-Object { $v.gpu_name -and $_.Name -eq $v.gpu_name } | Select-Object -First 1).DriverVersion
if (-not $drvNow) { $drvNow = ($drvCtl | Where-Object { $_.Name -match 'RX\s*\d' } | Select-Object -First 1).DriverVersion }
if (-not $drvNow) { $drvNow = ($drvCtl | Select-Object -First 1).DriverVersion }
$drvChanged = $false
if ($v.driver -and $drvNow -and ($drvNow -ne $v.driver)) {
    $old = "$($v.uv_mv) mV / $($v.vram_mhz) MHz"
    $v.uv_mv = [math]::Min(0, $v.uv_mv + 15)
    if ($v.vram_oc -and $v.vram_mhz -gt $v.base_vram_mhz) { $v.vram_mhz = [math]::Max($v.base_vram_mhz, $v.vram_mhz - 25) }
    Note ("AMD driver changed (" + $v.driver + " -> " + $drvNow + ") -> safer values: " + $old + " -> $($v.uv_mv) mV / $($v.vram_mhz) MHz")
    $v.driver = $drvNow
    $drvChanged = $true
}
if ($v.power_pct -ne 0) { & $bridge @gpuArgs --set-power $v.power_pct | Out-Null }
if ($v.legacy_abs) { & $bridge @gpuArgs --set-uv $v.uv_mv --legacy-abs | Out-Null } else { & $bridge @gpuArgs --set-uv $v.uv_mv | Out-Null }
if ($v.vram_oc) { & $bridge @gpuArgs --set-vram $v.vram_mhz $v.fast_timing | Out-Null }
if ($null -ne $v.clock_cap) { & $bridge @gpuArgs --set-clock $v.clock_cap | Out-Null }
if ($null -ne $v.fan) { & $bridge @gpuArgs --set-fan $v.fan[0] $v.fan[1] | Out-Null }
$v.last_apply = (Get-Date).ToString('o')
$v | ConvertTo-Json | Set-Content -Path $valsFile -Encoding UTF8
if ($drvChanged) {
    Add-Type -AssemblyName System.Windows.Forms
    [System.Windows.Forms.MessageBox]::Show("A new AMD graphics driver was installed.`n`nA new driver can change how far your card undervolts, so the Sweet-Spot Tuner applied safer values: $($v.uv_mv) mV / $($v.vram_mhz) MHz.`nRe-run the tuner for verified values with this driver.", 'RDNA 4 Sweet-Spot Tuner') | Out-Null
}
if ($healed) {
    Add-Type -AssemblyName System.Windows.Forms
    [System.Windows.Forms.MessageBox]::Show("Windows reported a graphics driver reset since the last start.`n`nThe Sweet-Spot Tuner applied safer values: $($v.uv_mv) mV / $($v.vram_mhz) MHz.`nRe-run the tuner (preset Stable) for new verified values.", 'RDNA 4 Sweet-Spot Tuner') | Out-Null
}
Start-Sleep -Seconds 15
Remove-Item $canary -Force -ErrorAction SilentlyContinue
""".replace("__DIR__", WORK_DIR.replace("'", "''"))
        with open(ps1, "w", encoding="utf-8-sig") as f:
            f.write(script)
        # keep the .bat as a manual helper (double-click = apply now)
        with open(os.path.join(WORK_DIR, "apply_sweetspot.bat"), "w", encoding="ascii") as bf:
            bf.write('@echo off\r\npowershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0apply_sweetspot.ps1"\r\n')
        tr = f'powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File \\"{ps1}\\"'
        # v3.5.14 (owner: a PowerShell window stayed open after every Windows start): at logon, before the desktop is ready,
        # -WindowStyle Hidden often fails to hide the console. Windows 11 can start it without any console (conhost --headless).
        try:
            if sys.getwindowsversion().build >= 22000 and os.path.exists(os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "conhost.exe")):
                tr = "conhost.exe --headless " + tr
        except Exception:
            pass
        task_cmd = f'schtasks /Create /F /TN "RDNA4_SweetSpot_AutoApply" /TR "{tr}" /SC ONLOGON /RL HIGHEST'
        r = subprocess.run(task_cmd, shell=True, capture_output=True, text=True, creationflags=CREATE_NO_WINDOW)
        if r.returncode == 0:
            self.log("Logon task installed: applies silently, crash canary + self-healing after driver resets (watchdog.log).")
        else:
            self.log(f"[!] Logon task could not be created: {(r.stderr or r.stdout).strip()[:160]}")

    # ------------------------------------------------------------------------------------------------
    # Smart engine platform contract (see smart_engine.REQUIRED_PLATFORM_METHODS) – Linux implements the same.
    # ------------------------------------------------------------------------------------------------
    def vram_search_offset(self):
        """VRAM search span: preset offset, never above the driver's maximum (RX 6000/7000 have much lower limits)."""
        off = int(self.profile_cfg.get("vram_max_offset_mhz", VRAM_MAX_OFFSET_MHZ))
        dmax = int((getattr(self, "drv_limits", {}) or {}).get("vram_max") or 0)
        if dmax > 0:
            off = max(0, min(off, dmax - int(self.state.get("base_vram_mhz", 2500))))
        return off

    def smart_apply(self, uv, vram, cap):
        r = self.call_bridge(["--set-uv", uv], quiet=True)
        ok = "error" not in r
        if vram is not None:
            rv = self.call_bridge(["--set-vram", vram, self.ft], quiet=True)
            ok = ok and "error" not in rv          # a rejected VRAM clock must never be "tested" (it would not be set)
        if cap is not None:
            self.call_bridge(["--set-clock", cap], quiet=True)
        self.emit_telemetry(uv_mv=uv, vram_mhz=vram or self.state.get("base_vram_mhz"))
        return ok

    def smart_set_fast_timing(self, on):
        """Engine switched Fast Timing off because it was not stable hot (v3.5.8)."""
        self.ft = 1 if on else 0
        if not on:
            self.state["fast_timing_disabled"] = True
        return True

    def smart_reset(self):
        self.call_bridge(["--reset"], quiet=True)
        time.sleep(1.0)
        self.reapply_power()

    def smart_status(self):
        t = self.call_bridge(["--status"], quiet=True)
        if "error" in t:
            return {}
        try:
            self.note_telemetry(t)
        except Exception:
            pass
        self.emit_telemetry(hotspot_c=t.get("hotspot_c"), power_w=t.get("power_w"), gfx_mhz=t.get("gpu_mhz"))
        return {"power_w": t.get("power_w"), "gpu_mhz": t.get("gpu_mhz"), "hotspot_c": t.get("hotspot_c")}

    def smart_driver_reset_since(self, t0):
        return self.check_windows_tdr_or_whea_errors(int(max(5, time.time() - t0 + 2)))

    def smart_clock_cap_info(self):
        r = self.call_bridge(["--get-clock"], quiet=True)
        if "error" in r or "min" not in r:
            return {"supported": False}
        return {"supported": True, "mode": "offset" if int(r["min"]) < 0 else "absolute",
                "min": int(r["min"]), "max": int(r["max"]), "default": int(r.get("default", 0))}

    def smart_set_power(self, pct):
        r = self.call_bridge(["--set-power", pct], quiet=True)
        if "error" in r:
            return False
        self.power_limit = int(pct)
        return True

    def smart_measure(self, seconds):
        # v3.5.11 (owner 2026-11-24 12:27: hung for 12+ min at "Step 3/4: power limit" with -75 mV / 2858 MHz, card idle
        # at 55 W): the in-process graphics measurement has no timeout – a driver hang blocked the whole tuner. Run it in
        # a worker thread with a deadline; a hang counts as "not stable" and the engine resets the card.
        box = {}
        self.thermal_tripped = False

        def work():
            try:
                box["r"] = self.run_gpu_validation_pass(int(seconds), mode="combined_burnin")
            except Exception as e:
                box["e"] = e
        th = threading.Thread(target=work, daemon=True)
        th.start()
        th.join(float(seconds) + 45.0)
        if th.is_alive() or "r" not in box:
            self.log("[!] The power measurement did not finish (driver hang / reset) – counted as NOT stable at these values.")
            self.measure_hung = True
            return {"ok": False, "gflops": 0, "power_w": 0, "clock_mhz": 0, "hung": True}
        ok, clk, pwr, gf = box["r"]
        return {"ok": bool(ok) and gf > 0, "gflops": gf, "power_w": pwr, "clock_mhz": clk,
                "thermal": bool(getattr(self, "thermal_tripped", False))}

    def smart_ai_soak(self, seconds):
        kind, why = self.ai_engine()
        if not kind:
            return ("skip", why)
        busy = self.gpu_busy_with_ai()
        if busy:
            return ("skip", f"port {busy} busy (AI Studio / ComfyUI running)")
        return self.run_ai_stress(seconds)

    def smart_fan_boost(self, on):
        """v3.5.12: fans to (nearly) full speed for a repeated hardening round after a hotspot stop, then back.
        Keeps the user's temperature points; zero-RPM off while boosted. Returns False if the bridge cannot do it."""
        if on:
            cur = self.fan_cfg if self.fan_cfg else self.call_bridge(["--get-fan"], quiet=True)
            if not cur or "error" in cur or not cur.get("curve"):
                return False
            self._fan_before = cur
            temps = sorted(int(t) for t, _ in cur["curve"])
            speeds = [60, 80, 100, 100, 100, 100, 100, 100][:len(temps)]
            r = self._call_bridge(["--set-fan", 0, ",".join(f"{t}:{s}" for t, s in zip(temps, speeds))], quiet=True)
            return "error" not in r
        before = getattr(self, "_fan_before", None)
        if before:
            self._call_bridge(["--set-fan", 1 if before.get("zero_rpm") else 0,
                               ",".join(f"{int(t)}:{int(s)}" for t, s in before["curve"])], quiet=True)
            self._fan_before = None
        return True

    def smart_cooldown(self, target_c, max_wait_s):
        self.cooldown_gate(target_c=target_c, max_wait_sec=max_wait_s)

    _SMART_PHASE = {"selfcheck": "baseline", "clock_cap": "undervolt", "voltage": "undervolt", "vram": "vram",
                    "power": "power", "refine": "ai_hardening", "harden": "ai_hardening"}

    def smart_progress(self, remaining_s, stage):
        """Smooth progress: elapsed / (elapsed + remaining). 20 s are added for the final measurement + export."""
        rem = max(0.0, float(remaining_s)) + 20.0
        if self._run_start_t is None:
            self._run_start_t = time.time()
        elapsed = time.time() - self._run_start_t
        frac = min(0.985, elapsed / max(1.0, elapsed + rem))
        self._progress_val = max(self._progress_val, frac)
        kw = {"progress": round(self._progress_val, 4), "eta_sec": int(rem)}
        if stage in self._SMART_PHASE:
            kw["phase"] = self._SMART_PHASE[stage]
        self.emit_telemetry(**kw)

    # ------------------------------------------------------------------ stability check without tuning (v3.5.8)
    # Kad-ffs (Reddit) built "stock validation" and "manual validation" into his fork. Same idea here, with the smart
    # engine's hot tests: check the FACTORY settings (is the card itself stable?), the TUNED values (still stable after a
    # driver update / in summer?) or OWN values (e.g. from Adrenalin). Nothing is searched; afterwards the state that was
    # active before is restored (tuned values if the logon task exists, otherwise factory).
    CHECK_LABEL = {"stock": "factory settings", "tuned": "your tuned values", "custom": "your own values"}

    def _load_values(self):
        try:
            with open(os.path.join(WORK_DIR, "sweetspot_values.json"), "r", encoding="utf-8-sig") as f:
                return json.load(f)
        except Exception:
            return None

    def _logon_task_exists(self):
        for task in AUTOSTART_TASKS:
            r = subprocess.run(f'schtasks /Query /TN "{task}"', shell=True, capture_output=True, creationflags=CREATE_NO_WINDOW)
            if r.returncode == 0:
                return True
        return False

    def _restore_after_check(self, vals):
        self._final_reset = False
        self.call_bridge(["--reset"], quiet=True)           # also re-applies the kept fan curve (call_bridge)
        time.sleep(0.8)
        if vals and self._logon_task_exists():
            self.call_bridge(["--set-uv", int(vals.get("uv_mv", 0))], quiet=True)
            if vals.get("vram_oc"):
                self.call_bridge(["--set-vram", int(vals["vram_mhz"]), int(vals.get("fast_timing", 0))], quiet=True)
            if int(vals.get("power_pct") or 0):
                self.call_bridge(["--set-power", int(vals["power_pct"])], quiet=True)
            if vals.get("clock_cap") is not None:
                self.call_bridge(["--set-clock", vals["clock_cap"]], quiet=True)
            if vals.get("fan"):
                self.call_bridge(["--set-fan"] + list(vals["fan"]), quiet=True)
            self.log("Your tuned values are active again (as at every Windows start).")
        else:
            self.log("Factory values are active again.")

    def run_check(self, mode="stock", uv=0, vram=None, power=None, minutes=10):
        """mode: 'stock' | 'tuned' | 'custom'. Returns True (stable), False (errors) or None (could not run)."""
        self._run_start_t = time.time()
        self._progress_val = 0.0
        self.check_values = None
        label = self.CHECK_LABEL.get(mode, mode)
        vals = self._load_values()
        self.log("=" * 72)
        self.log(f" STABILITY CHECK – {label} ({int(minutes)} min, no tuning)")
        self.log("=" * 72)
        if not smart_engine.tool_path(WORK_DIR):
            self.log("[ERROR] The test engine rdna4_stress.exe is missing next to the program.")
            return None
        cap = None
        if mode == "tuned":
            if not vals:
                self.log("[!] No tuned values found (sweetspot_values.json) – run a tuning first, or check the factory settings.")
                return None
            uv, power, cap = int(vals.get("uv_mv", 0)), int(vals.get("power_pct") or 0), vals.get("clock_cap")
            vram = int(vals["vram_mhz"]) if vals.get("vram_oc") else None
            self.ft = int(vals.get("fast_timing", 0))
        elif mode == "stock":
            uv, vram, power = 0, None, 0
        else:
            uv = int(uv or 0)
            if uv > 0 or uv < -300:
                self.log("[!] Voltage offset must be between -300 and 0 mV.")
                return None
            power = int(power or 0)
        if self.keep_fan:
            fan = self.call_bridge(["--get-fan"], quiet=True)
            if "error" not in fan and fan.get("curve"):
                self.fan_cfg = fan
        tele = self.call_bridge(["--status"])
        if "error" in tele:
            self.log(f"[ERROR] Could not read GPU telemetry: {tele['error']}")
            return None
        gpu_name = tele.get("gpu_name") or detect_radeon_gpu_name(self.gpu_id)
        self.state["gpu_name"] = gpu_name
        lim = self.call_bridge(["--get-limits"], quiet=True)
        self.drv_limits = lim if "error" not in lim else {}
        base = int(self.drv_limits.get("vram_default") or 0)
        if base < 1000:
            base = int((vals or {}).get("base_vram_mhz") or tele.get("vram_mhz") or 2500)
        self.state["base_vram_mhz"] = base
        if bool(re.search(r'RX\s*[67]\d{3}', str(gpu_name), re.I)) or int(self.drv_limits.get("volt_min") or 0) > 0:
            if not self.experimental_rdna23:
                self.log("[!] RX 6000/7000 detected – enable 'Older cards: RX 6000 / 7000' under More options.")
                return None
            self.is_legacy_rdna = True
        if vram is not None:
            vram = int(vram)
            vmax = int(self.drv_limits.get("vram_max") or 0)
            if vram < 1000 or (vmax and vram > vmax):
                self.log(f"[!] Memory clock {vram} MHz is outside the driver range ({self.drv_limits.get('vram_min')}..{vmax} MHz).")
                return None
            if vram == base:
                vram = None
        bus_tag = f" (PCI bus {self.pci_bus})" if self.pci_bus is not None else ""
        self.log(f"GPU: {gpu_name}{bus_tag} | factory memory clock {base} MHz | hotspot now {tele.get('hotspot_c', '?')} °C")
        self.call_bridge(["--reset"], quiet=True)
        time.sleep(0.8)
        eng = smart_engine.SmartEngine(self, WORK_DIR, self.safety_mode, vram_oc=vram is not None, use_clock_cap=False,
                                       base_vram=base, gpu_name=gpu_name, pci_bus=self.pci_bus)
        try:
            res = eng.validate(uv, vram, power, cap, minutes, label)
        finally:
            self._restore_after_check(vals)
        ok = res.get("ok")
        self.check_values = (uv, vram, power) if ok and mode == "custom" else None
        hot = f", hotspot up to {res['hot_max']} °C" if res.get("hot_max") else ""
        self.log("=" * 72)
        if ok:
            self.log(f" RESULT: STABLE – {label}: no wrong result in {int(minutes)} min ({res.get('rounds', 0)} rounds of every "
                     f"load pattern{hot}).")
        elif ok is False:
            self.log(f" RESULT: NOT STABLE – {label}: {res.get('why')}.")
            self.log({"stock": "   Your card makes errors even at FACTORY settings – this is not caused by tuning. Close other "
                               "tuning tools, reset Adrenalin to default, check the driver; if it stays, it is a case for warranty.",
                      "tuned": "   Your tuned values are no longer stable (driver update, warmer room?). Run the tuner again – "
                               "\"Safest\" gives the biggest margin.",
                      "custom": "   Less undervolt (e.g. 10–20 mV closer to 0) or a lower memory clock, then check again."}.get(mode, ""))
        else:
            self.log(f" RESULT: check not finished ({res.get('why')}).")
        self.log("=" * 72)
        self.result_plain = {"check": True, "mode": mode, "ok": ok, "why": res.get("why", ""), "minutes": int(minutes),
                             "rounds": res.get("rounds", 0), "hot_max": res.get("hot_max"), "uv": uv, "vram": vram, "power": power}
        self.emit_telemetry(**({"phase": "completed"} if ok else {}), progress=1.0, eta_sec=0)
        return ok

    def keep_checked_values(self):
        """After a passed check of own values: apply them permanently (Adrenalin profile + logon task)."""
        if not self.check_values:
            return False
        uv, vram, power = self.check_values
        self.vram_oc = vram is not None
        self.power_limit = int(power or 0)
        self.clock_cap, self.cap_mhz = None, 0
        self.export_adrenalin_profile_and_autostart(int(uv), int(vram or self.state.get("base_vram_mhz", 2500)),
                                                    "own values – stability check passed")
        self.log(f"[OK] Own values applied and kept at Windows start: {uv} mV | VRAM {vram or 'factory'} | power limit {self.power_limit:+d} %.")
        return True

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
        self.state.pop("fast_timing_disabled", None)
        admin_status = is_admin()
        gpu_wmi = detect_radeon_gpu_name(self.gpu_id)
        uv_guard = self.profile_cfg["uv_guard_mv"]
        vram_guard = self.profile_cfg["vram_guard_mhz"]
        min_slope_25 = self.profile_cfg["min_slope_per_25mhz"]
        max_warm_spread = self.profile_cfg["max_warm_spread_gbps"]
        uv_floor = self.profile_cfg["max_uv_floor_mv"]

        self.log("=" * 72)
        smart_planned = bool(getattr(self, "smart_mode", False) and smart_engine.tool_path(WORK_DIR))
        self.log(" AMD RDNA 4 SWEET-SPOT TUNER " + ("(SMART SEARCH: ERROR-COUNTING rdna4_stress ENGINE)" if smart_planned else "(CLASSIC 1mV/5MHz FUNNEL)"))
        self.log(" Hardware      : Built for RX 9070 XT (also RX 9070 / 9060 XT) | Experimental: RDNA 2/3 (RX 6000/7000)")
        self.log(f" Goal / Mode   : {self.goal_cfg['label']} | Stability: {self.profile_cfg['label']}")
        if smart_planned:
            sc = smart_engine.PRESETS.get(self.safety_mode, smart_engine.PRESETS["balanced"])
            self.log(" Search        : UV 20 mV staircase -> 2 mV bisection | VRAM 25 -> 5 MHz | power limit by goal")
            self.log(f" Reserve       : +{sc['uv_guard']} mV core | -{sc['vram_guard']} MHz VRAM | hardening {sc['confirm_runs']}x{sc['confirm_s']} s suite + cold boost (+ AI soak {sc['ai_s']} s if available)")
        else:
            self.log(" Funnel Steps  : UV (15 -> 5 -> 2 -> 1 mV) | VRAM (25 -> 10 -> 5 MHz)")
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
            self.preflight_event_log()
            if self.keep_fan:
                fan = self.call_bridge(["--get-fan"], quiet=True)
                if "error" not in fan and fan.get("curve"):
                    self.fan_cfg = fan
                    self.state["fan_curve"] = fan
                    pts = " | ".join(f"{t}C:{sp}%" for t, sp in fan["curve"])
                    self.log(f"Saved your current fan curve ({pts} | Zero RPM {'on' if fan.get('zero_rpm') else 'off'}). "
                             "Keeping your custom fan curve active during tuning and at every logon.")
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
            # Driver ranges + factory defaults (bridge --get-limits). Idle telemetry often reads ~100 MHz VRAM, and
            # RX 6000 cards have a 2000 MHz stock clock – the old 2500 MHz fallback would have been an overclock.
            lim = self.call_bridge(["--get-limits"], quiet=True)
            self.drv_limits = lim if "error" not in lim else {}
            if int(self.drv_limits.get("vram_default") or 0) >= 1000:
                detected_vram = int(self.drv_limits["vram_default"])
            elif detected_vram < 1000 and int(self.drv_limits.get("vram_cur") or 0) >= 1000:
                detected_vram = int(self.drv_limits["vram_cur"])
            if detected_vram < 1000:
                detected_vram = 2500

            self.state["base_vram_mhz"] = detected_vram
            self.state["current_vram_mhz"] = detected_vram
            self.state["best_stable_vram_mhz"] = detected_vram

            self.emit_telemetry(gpu_name=gpu_name, phase="baseline", vram_mhz=detected_vram, uv_mv=0)
            bus_tag = f" (PCI bus {self.pci_bus})" if self.pci_bus is not None else ""
            self.log(f"Detected GPU: {gpu_name}{bus_tag} | Base VRAM: {detected_vram} MHz | Hotspot: {tele.get('hotspot_c', '?')}°C")
            is_rdna23 = bool(re.search(r'RX\s*[67]\d{3}', str(gpu_name), re.I)) or int(self.drv_limits.get("volt_min") or 0) > 0
            if is_rdna23 and self.drv_limits.get("volt_min") is not None:
                self.log(f"    -> driver voltage range {self.drv_limits.get('volt_min')}..{self.drv_limits.get('volt_max')} mV "
                         f"(stock {self.drv_limits.get('volt_default')} mV, absolute) | VRAM {self.drv_limits.get('vram_min')}..{self.drv_limits.get('vram_max')} MHz")
            if is_rdna23:
                if not self.experimental_rdna23:
                    self.log("[!] Detected RX 6000/7000 GPU. Enable 'Older cards: RX 6000 / 7000' under More options (experimental).")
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
            # SMART ENGINE (rdna4_stress): error-counting search of voltage, VRAM, power limit + hardening.
            # Falls back to the classic funnel below if the stress tool is missing or unusable.
            # ==================================================================
            smart_used = False
            if self.smart_mode and smart_engine.tool_path(WORK_DIR):
                eng = smart_engine.SmartEngine(
                    self, WORK_DIR, self.safety_mode, vram_oc=self.vram_oc, use_clock_cap=self.use_clock_cap,
                    base_vram=self.state["base_vram_mhz"],
                    vram_max_offset=self.vram_search_offset(),
                    uv_floor=uv_floor, gpu_name=gpu_name, power_mode=self.power_mode, goal_cfg=self.goal_cfg,
                    manual_power=self.power_limit, pci_bus=self.pci_bus)
                eng.boost_limit_stock = bool(getattr(self, 'boost_limit_stock', False))
                eng.vram_only_min = int(getattr(self, 'vram_only_min', 0) or 0)
                res = eng.search()
                if self.stop_event.is_set():
                    self.call_bridge(["--reset"], quiet=True)
                    self.log("[!] Tuning stopped by user. GPU reset to factory settings.")
                    return False
                reason = (eng.result or {}).get("reason")
                if res:
                    smart_used = True
                    self.smart_used = True
                    self.clock_cap, self.cap_mhz = res.get("cap"), int(res.get("cap_mhz") or 0)
                    self.pl_result = eng.pl_result or self.pl_result
                    self.state["ai_verified"] = bool(eng.cfg.get("ai_s"))
                    self.state["smart_engine"] = True
                    self.state["best_stable_uv_mv"] = self.state["current_uv_mv"] = res["uv"]
                    self.state["best_stable_vram_mhz"] = self.state["current_vram_mhz"] = res["vram"]
                    self.state["phase"] = "completed"
                    self.save_state()
                elif reason in ("not_stable", "factory_unstable", "too_hot"):
                    self.call_bridge(["--reset"], quiet=True)
                    self.state["phase"] = "failed"
                    self.save_state()
                    self.log("=" * 72)
                    if reason == "factory_unstable":
                        self.log(" RESULT: the GPU produces wrong results already at FACTORY settings – nothing was tuned.")
                    elif reason == "too_hot":
                        self.log(f" RESULT: TOO HOT TO VERIFY – the hotspot reached the tuner's limit ({smart_engine.MAX_HOTSPOT_C:.0f} °C) "
                                 "even with the fans at full speed. Not an instability: improve airflow or choose Quiet & cool, then re-run.")
                    else:
                        self.log(" RESULT: NOT STABLE – no undervolt survived the hardening within the round budget.")
                    self.log("   Factory voltage, VRAM clock and power limit are active; nothing is applied at logon.")
                    self.log("   Tip: previous working values (if any) are archived in the 'history' folder (Adrenalin_Manuelle_Werte_*.txt) – re-apply via Stability check -> Own values.")
                    self.log("=" * 72)
                    archive_run_outputs(WORK_DIR, gpu_name, self.profile_cfg["label"] + "_NOT_STABLE")
                    self.open_log_on_failure()
                    return False
                else:
                    self.log("Classic search is used instead (stress tool unavailable).")
                    self.call_bridge(["--reset"], quiet=True)
                    time.sleep(0.8)
                    self.reapply_power()
            elif self.smart_mode:
                self.log("[!] rdna4_stress not found next to the tuner – using the classic search (run Build_Windows.bat).")
            if not smart_used:
                # v3.5.14 (Reddit, staticm00nlight): the classic search only notices crashes, not wrong results – it ran down
                # to the -115 mV floor and ended at -87 mV, which failed Stellar Blade. Without error counting it may never go deep.
                c_floor = int(self.profile_cfg.get("classic_uv_floor_mv", -60))
                if uv_floor < c_floor:
                    uv_floor = c_floor
                    self.log(f"[!] Classic search cannot count wrong results – voltage search limited to {uv_floor} mV "
                             f"(+{uv_guard} mV reserve on top).")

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
            max_target_vram = self.state["base_vram_mhz"] + self.vram_search_offset()   # never above the driver maximum
            fine_vram_steps = [10, 5]
            fine_vram_idx = -1
            consecutive_stalls = 0

            while self.state["phase"] == "vram":
                if self.stop_event.is_set():
                    break
                if fine_vram_idx < 0:
                    step_mhz = 25 if self.state["best_stable_vram_mhz"] < (self.state["base_vram_mhz"] + 150) else 25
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
                if smart_used:
                    pass                                   # power limit + hardening were done by the smart engine
                elif self.power_mode == "auto":
                    self.state["phase"] = "power"
                    self.push_progress(0.56, phase="power")
                    self.cooldown_gate(target_c=62.0, max_wait_sec=15)
                    self.auto_power_limit()
                self.state["phase"] = "ai_hardening"
                if smart_used:
                    self.smart_progress(0, "harden")
                else:
                    self.push_progress(0.68, phase="ai_hardening")
                if not smart_used:
                    self.log("Phase 3a: AI hardening – candidate values must survive a long real AI workload...")
                    final_uv, final_vram = self.ai_hardening(final_uv, final_vram)
                if self.state.get("hardening_failed") and not self.stop_event.is_set():
                    self.call_bridge(["--reset"], quiet=True)
                    self.state["phase"] = "failed"
                    self.save_state()
                    self.log("=" * 72)
                    self.log(" RESULT: NOT STABLE – no undervolt survived the AI hardening within the round budget.")
                    self.log("   Factory voltage, VRAM clock and power limit are active; nothing is applied at logon.")
                    self.log("   Tip: previous working values (if any) are archived in the 'history' folder (Adrenalin_Manuelle_Werte_*.txt) – re-apply via Stability check -> Own values.")
                    self.log("   Tips: close overlays/recorders/AI apps, try the 'Stable' preset, VRAM timing = Default,")
                    self.log("   and post this log – it helps calibrate the presets.")
                    self.log("=" * 72)
                    archive_run_outputs(WORK_DIR, gpu_name, self.profile_cfg["label"] + "_NOT_STABLE")
                    self.open_log_on_failure()
                    return False
                self.state["phase"] = "completed"
                self.state["best_stable_uv_mv"] = final_uv
                self.state["best_stable_vram_mhz"] = final_vram
                self.state["current_uv_mv"] = final_uv
                self.state["current_vram_mhz"] = final_vram
                self.call_bridge(["--set-uv", final_uv])
                self.call_bridge(["--set-vram", final_vram, self.ft])
                if self.clock_cap is not None:
                    self.call_bridge(["--set-clock", self.clock_cap], quiet=True)
                self.save_state()
                time.sleep(0.8)
                self.cooldown_gate(target_c=64.0, max_wait_sec=15)
                self.log("Phase 3b: Measuring final Hot-GPU 1:1 Compute & Thermal GDDR6 ECC Verification...")
                (s_clk, s_pwr, s_gf), (final_clk, final_pwr, final_gflops) = self.ab_compute(final_uv, final_vram)
                if s_gf > 0 and s_pwr > 0:                # compare with factory at the SAME temperature (v3.5.11)
                    base_clk, base_pwr, base_gflops = s_clk, s_pwr, s_gf
                    base_eff = round(base_gflops / max(1.0, base_pwr), 2)
                _, _, _, final_bw_gbps = self.run_gpu_validation_pass(4, mode="vram_ecc")

                # CRITICAL POST-BURN-IN THERMAL ECC CHECK:
                # In your log, 2810 MHz achieved ~670 GB/s when cold, but dropped to 661.96 GB/s (Spread: 6.04 GB/s)
                # right after the 10-second 286W burn-in because hot GDDR6 chips started ECC-retrying at 2810 MHz!
                # If hot post-burn-in bandwidth has high spread (> max_warm_spread) or drops below our verified curve,
                # automatically step down VRAM by -15 MHz until hot bandwidth is 100% rock-solid!
                expected_bw = self.state["peak_bw_gbps"] - ((vram_guard / 25.0) * 5.8)
                hot_backoff_tries = 0
                while (
                    not smart_used
                    and hot_backoff_tries < 3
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
                # plain-language result for the UI result card (v3.5.8)
                self.result_plain = {"uv": final_uv, "vram": final_vram if self.vram_oc else None, "pwr0": base_pwr, "pwr1": final_pwr,
                                     "clk0": base_clk, "clk1": final_clk, "eff_gain": eff_gain_pct,
                                     "ai": bool(self.state.get("ai_verified")), "autostart": bool(getattr(self, "autostart", False))}
                # v3.5.11: keep the result card for the next app start ("your last result")
                self.state["result_plain"] = {**self.result_plain, "date": datetime.now().strftime("%Y-%m-%d %H:%M"),
                                              "preset": self.safety_mode}
                self.save_state()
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
                ) + self._build_llm_digest()
                self.emit_telemetry(phase="completed", progress=1.0, eta_sec=0, uv_mv=final_uv, vram_mhz=final_vram, gflops=final_gflops, eff=final_eff)
                self.export_adrenalin_profile_and_autostart(final_uv, final_vram, summary)
                self.log("=" * 72)
                self.log(" SUCCESS! " + ("Error-counted, hardened" if smart_used else "Progressive-Funnel & Hot-VRAM Verified") + " sweet spot applied:")
                self.log(f"   * Safety Preset  : {self.profile_cfg['label']}")
                self.log(f"   * AI Verified    : {'YES – survived the full AI soak' if self.state.get('ai_verified') else 'no – AI soak unavailable or unusable on this system, verified with the built-in soak instead'}")
                self.log(f"   * Voltage Offset : {final_uv} mV " + ("(2 mV edge search + reserve + hardening)" if smart_used else "(1mV Funnel + Cross-Load Verified)"))
                self.log(f"   * VRAM Clock     : {final_vram} MHz " + (("(pattern test + GPU-timed bandwidth, confirmed at near-full VRAM)" if smart_used else "(5MHz Funnel + Hot-Burn-In ECC Verified)") if self.vram_oc else "(factory - VRAM overclock off)"))
                pl_line = {"off": "driver default", "manual": f"{self.power_limit:+d} % (manual)"}.get(self.power_mode)
                if self.power_mode == "auto":
                    r = self.pl_result or {}
                    pl_line = (f"{self.power_limit:+d} % (auto, {self.goal_mode})"
                               + (" - card too hot at 0 %, lower limit chosen for heat" if r.get("thermal") else
                                  (f" - {r['pwr0']} W -> {r['pwr']} W, compute {r['loss']:+.1f} %" if r.get("pwr") and r.get("pwr0") else "")))
                    # v3.5.23 (Reddit GreenManStrolling, RX 9060 XT: "122 W -> 107 W" in the result, but the final voltage was
                    # 56 mV higher than during that measurement and the same-temperature comparison showed 112 -> 111 W)
                    if r.get("pwr") and r.get("pwr0") and "uv" in r and final_uv - int(r["uv"]) >= 10:
                        pl_line += (f" (measured during the search at {int(r['uv'])} mV – the final voltage is "
                                    f"{final_uv - int(r['uv'])} mV higher, see Real Telemetry for the result)")
                self.log(f"   * Power Limit    : {pl_line}")
                self.log("   * Max Clock      : " + ((f"{self.cap_mhz:+d} MHz offset (" + ("more clock for Max FPS" if self.cap_mhz > 0 else "goal optimizer / light-load spike protection") + ")") if self.clock_cap is not None and self.cap_mhz else "driver default"))
                if smart_used:
                    self.log("   * Verified by    : rdna4_stress – zero wrong results (compute, FP16 matrix, ray tracing, VRAM patterns, transients)")
                self.log(f"   * Real Telemetry : {summary}")
                self.log("=" * 72)
                archive_run_outputs(WORK_DIR, gpu_name, self.profile_cfg["label"])
                subprocess.Popen(["notepad.exe", CHEATSHEET_PATH])
                return True

            self.open_log_on_failure()
            return False

        except Exception:
            self.log(f"[FATAL CRASH]\n{traceback.format_exc()}")
            # v3.5.11 (Reddit, tsoltan): after a crash the last TEST value (raw edge, no reserve) stayed applied.
            # Reset like every other failure exit – not smart_reset(), which re-applies the searched power limit.
            try:
                res = self.call_bridge(["--reset"], quiet=True)
                if isinstance(res, dict) and "error" in res:
                    self.log("[!] Could not reset the card automatically – press 'Undo – back to factory' "
                             "(or 'Reset' in AMD Adrenalin) before you play.")
                else:
                    self.log("Card reset to factory values after the crash – nothing from this run is applied.")
            except Exception:
                self.log("[!] Could not reset the card automatically – press 'Undo – back to factory' (or 'Reset' in AMD Adrenalin).")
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
