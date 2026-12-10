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
BRIDGE_EXE = os.path.join(WORK_DIR, "rdna3_adlx_bridge.exe")
APP_NAME = "RX 7000 Sweet-Spot Tuner"
PLACEHOLDER_GPU = "AMD Radeon RDNA 3 GPU"
CHEATSHEET_PATH = os.path.join(WORK_DIR, "Adrenalin_Manuelle_Werte.txt")
AI_STRESS_SCRIPT = os.path.join(WORK_DIR, "ai_stress.py")
AI_STRESS_RESULT = os.path.join(WORK_DIR, "ai_stress_result.json")
TELEMETRY_CSV = os.path.join(WORK_DIR, "telemetry_log.csv")
THERMAL_CONFIRM_SAMPLES = 4    # a single bogus sensor sample must not abort the run
# Python mit ROCm-PyTorch für den KI-Stresstest (überschreibbar per Umgebungsvariable RDNA3_AI_PYTHON)
def _ai_python_candidates():
    r"""ROCm-PyTorch Python for the optional AI soak. v3.5.6 only looked at <parent of the program folder>\06_ComfyUI_Studio
    \venv_rocm – started from another folder (e.g. Portable_Release) the soak silently disappeared. Now: env variable,
    then every parent folder (up to 4 levels) and E:\AI, the venv the AI Studio currently uses first."""
    out = [os.environ.get("RDNA3_AI_PYTHON", "")]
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
AUTOSTART_TASKS = ["RX7000_SweetSpot_AutoApply"]
# v4: seconds the card gets before and after a memory clock change (the GDDR6 retrains; done at the stock core voltage)
VRAM_SWITCH_SETTLE_S = 1.5
# v4: bridge commands that retrain the GPU memory (--reset, --set-vram) may take far longer than the 10 s read timeout
BRIDGE_SLOW_TIMEOUT_S = 60

MAX_HOTSPOT_TEMP_C = 94.0
VRAM_MAX_OFFSET_MHZ = 350

GOAL_PROFILES = {
    "gamer": {
        "label": "Performance",
        "pl_mode": "up",
        "pl_max_pct": 20,
        "pl_floor_pct": 0,
        "pl_max_loss": 0.0,
        # v3.5.12 goal optimizer (smart_engine.search_power): metric + measured grid power limit x max-clock offset
        "objective": "perf", "pl_grid": [0, 5, 10, 15, 20], "clock_grid": [0, 100, 200],
    },
    "balanced": {
        "label": "Balanced",
        "pl_mode": "down",
        "pl_max_pct": 0,
        "pl_floor_pct": -10,
        "pl_max_loss": 0.03,
        "objective": "edp", "pl_grid": [0, -5, -10], "clock_grid": [0, -100],
    },
    "efficiency": {
        "label": "Efficiency",
        "pl_mode": "down",
        "pl_max_pct": 0,
        "pl_floor_pct": -10,
        "pl_max_loss": 0.10,
        "objective": "eff", "pl_grid": [0, -10], "clock_grid": [0, -200, -400],
    },
}

SAFETY_PROFILES = {
    # max_uv_floor_mv: RDNA 3 (RX 7800 XT reports: daily-stable about -50...-100 mV; provisional, recalibrate from logs)
    "rock_solid": {
        "label": "Stable",
        "max_uv_floor_mv": -100,
        "vram_max_offset_mhz": 250
    },
    "balanced": {
        "label": "Standard",
        "max_uv_floor_mv": -130,
        "vram_max_offset_mhz": 300
    },
    "aggressive": {
        "label": "Aggressive",
        "max_uv_floor_mv": -160,
        "vram_max_offset_mhz": VRAM_MAX_OFFSET_MHZ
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
    Primary source: rdna3_adlx_bridge.exe --list-gpus (exact GPUTYPE_DISCRETE + unique_id + pci_bus).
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
    return PLACEHOLDER_GPU


RDNA3_NAME_RE = re.compile(r'RX\s*7\d{3}', re.I)


def is_rdna3(gpu_name, limits):
    """This build supports AMD Radeon RX 7000 only: the name matches RX 7xxx AND the driver reports an absolute
    (positive) voltage range (a driver reporting an offset range, volt_min <= 0, is not an RX 7000)."""
    return bool(RDNA3_NAME_RE.search(str(gpu_name or ""))) and int((limits or {}).get("volt_min") or 0) > 0

# RX 7000 power-limit range (smart_engine.RDNA3_PL_RANGE); also the answer when the driver cannot be asked
RDNA3_PL_RANGE = smart_engine.RDNA3_PL_RANGE


def power_limit_range(gpu_id=None):
    """(min %, max %) the tuner may use: the driver's power-limit range (bridge --get-limits) inside the RX 7000 range;
    RDNA3_PL_RANGE if the driver cannot be asked."""
    args = [BRIDGE_EXE] + (["--gpu", str(gpu_id)] if gpu_id is not None else []) + ["--get-limits"]
    try:
        r = json.loads(subprocess.run(args, capture_output=True, text=True, timeout=10,
                                      creationflags=CREATE_NO_WINDOW).stdout.strip() or "{}")
        lo, hi = int(r["power_min"]), int(r["power_max"])
        if lo < hi:
            return smart_engine.rdna3_pl_range(lo, hi)
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        pass
    return RDNA3_PL_RANGE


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


_LOGON_SCRIPT = r"""# RX 7000 Sweet-Spot Tuner - staged logon apply (generated, safe to read)
# Stages: wait, reset, power_uv, vram, clock, fan, verify, desktop. The canary file holds the stage in progress;
# if the PC hangs or goes black, the next logon degrades the values; two failed logons switch auto-apply off.
param([string]$Dir = '__DIR__', [string]$Bridge = '', [string]$Stress = '', [string]$TaskName = '__TASK__', [switch]$Fast,
       [ValidateSet('auto','crash','clean','cpu')][string]$ShutdownProbe = 'auto')
if (-not $Bridge) { $Bridge = Join-Path $Dir 'rdna3_adlx_bridge.exe' }
$valsFile = Join-Path $Dir 'sweetspot_values.json'
$canary = Join-Path $Dir 'boot_canary.lock'
$log = Join-Path $Dir 'watchdog.log'
$appTitle = 'RX 7000 Sweet-Spot Tuner'
function Note($m) { Add-Content -Path $log -Value ("[" + (Get-Date -Format s) + "] " + $m) }
function Nap([int]$s) { if (-not $Fast -and $s -gt 0) { Start-Sleep -Seconds $s } }
function Box([string]$text) {
    if ($Fast) { return }
    try {
        Add-Type -AssemblyName System.Windows.Forms
        [System.Windows.Forms.MessageBox]::Show($text, $appTitle) | Out-Null
    } catch {}
}
$gpuArgs = @()
$v = $null
try {
    $v = Get-Content $valsFile -Raw | ConvertFrom-Json
    if ($null -ne $v.gpu_id -and "$($v.gpu_id)" -ne "") { $gpuArgs = @('--gpu', "$($v.gpu_id)") }
} catch {}
if ($null -eq $v) { Note 'sweetspot_values.json missing or unreadable - nothing applied'; exit 1 }
if ($null -eq $v.PSObject.Properties['bad_logons']) { $v | Add-Member -NotePropertyName bad_logons -NotePropertyValue 0 }
if ($null -eq $v.PSObject.Properties['disabled']) { $v | Add-Member -NotePropertyName disabled -NotePropertyValue $false }
if (-not $Stress) {
    $se = if ($v.stress_exe) { "$($v.stress_exe)" } else { 'rdna3_stress.exe' }
    $Stress = Join-Path $Dir $se
}
function SetProp([string]$n, $val) { $v | Add-Member -NotePropertyName $n -NotePropertyValue $val -Force }
function Call([string[]]$a) {
    try {
        $o = & $Bridge @gpuArgs @a 2>$null | Out-String
        $j = $o | ConvertFrom-Json
        if ($null -eq $j) { return [pscustomobject]@{ error = 'no JSON' } }
        return $j
    } catch {
        return [pscustomobject]@{ error = 'no JSON' }
    }
}
function Save { $v | ConvertTo-Json | Set-Content -Path $valsFile -Encoding UTF8 }
function Stage([string]$s) { Set-Content -Path $canary -Value $s; Note "stage $s" }
function Degrade([string]$st) {
    if (($st -in 'vram', 'clock', 'fan', 'verify', 'desktop') -and ($v.vram_oc -or $null -ne $v.clock_cap)) {
        $v.vram_oc = $false; $v.fast_timing = 0; $v.clock_cap = $null
        Note "previous logon failed at stage $st -> VRAM overclock and clock cap are no longer applied at logon"
    } else {
        $v.uv_mv = [math]::Min(0, [int]$v.uv_mv + 10)
        Note "previous logon failed at stage $st -> +10 mV"
    }
}
function SwitchOff {
    $v.disabled = $true
    schtasks /Change /TN $TaskName /DISABLE 2>&1 | Out-Null
    Call @('--reset') | Out-Null
    Save
    Remove-Item $canary -Force -ErrorAction SilentlyContinue
    Note "auto-apply switched off after $($v.bad_logons) failed logons"
    Box "Auto-apply was switched off after $($v.bad_logons) failed logons. Factory settings are active. Re-run the tuner (preset Stable) to get new values."
    exit 1
}
# a failed logon: factory values, count it, optionally degrade the values, switch off at the second failure
function FailNow([string]$why, [string]$degradeStage = '') {
    Note $why
    Call @('--reset') | Out-Null
    $v.bad_logons = [int]$v.bad_logons + 1
    if ($degradeStage) { Degrade $degradeStage }
    if ($v.bad_logons -ge 2) { SwitchOff }
    Save
    Remove-Item $canary -Force -ErrorAction SilentlyContinue
    exit 1
}
# was the last shutdown unexpected (Kernel-Power 41 / EventLog 6008 after the canary was written)?
function UncleanShutdownSince([datetime]$t) {
    if ($ShutdownProbe -in 'crash','cpu') { return $true }
    if ($ShutdownProbe -eq 'clean') { return $false }
    try {
        $e = @(Get-WinEvent -FilterHashtable @{LogName='System'; Id=41,6008; StartTime=$t} -ErrorAction SilentlyContinue |
               Where-Object { ($_.Id -eq 41 -and $_.ProviderName -match 'Kernel-Power') -or ($_.Id -eq 6008 -and $_.ProviderName -eq 'EventLog') })
        return ($e.Count -gt 0)
    } catch { return $true }
}
# WHEA machine checks: a core WATCHDOG TIMEOUT (MCA bank 5 = execution unit on Ryzen, extended error code 0) means a core
# waited too long on a device - typically the GPU hanging while its settings change; it counts like any other crash.
# Every other machine check (cache / register parity ...) is a real CPU fault and is never held against the GPU values.
function IsCpuWdt($e) {
    $d = ([xml]$e.ToXml()).Event.EventData.Data
    $b = ($d | Where-Object { $_.Name -eq 'MCABank' }).'#text'
    $s = ($d | Where-Object { $_.Name -eq 'MciStat' }).'#text'
    return [bool]($b -eq '5' -and $s -and ((([Convert]::ToUInt64($s.Substring(2), 16)) -shr 16) -band 0x3F) -eq 0)
}
function IsCpuFault($e) { [bool](([xml]$e.ToXml()).Event.EventData.Data | Where-Object { $_.Name -eq 'MCABank' }) -and -not (IsCpuWdt $e) }
function CpuCrashSince([datetime]$t) {
    if ($ShutdownProbe -eq 'cpu') { return $true }
    if ($ShutdownProbe -ne 'auto') { return $false }
    try {
        $e = @(Get-WinEvent -FilterHashtable @{LogName='System'; ProviderName='Microsoft-Windows-WHEA-Logger'; StartTime=$t} -ErrorAction SilentlyContinue |
               Where-Object { $_.Level -in 1,2 -and (IsCpuFault $_) })
        return ($e.Count -gt 0)
    } catch { return $false }
}

# 1. disabled after repeated failures
if ($v.disabled) {
    Note 'auto-apply disabled after repeated failed logons - re-run the tuner to re-enable'
    exit 0
}

# 2. canary left by the previous logon = it did not finish
if (Test-Path $canary) {
    $st = "$(Get-Content $canary -Raw)".Trim()
    $cwhen = (Get-Item $canary).LastWriteTime
    if ($st -eq 'wait' -or -not (UncleanShutdownSince $cwhen)) {
        Note "leftover canary (stage $st) without an unexpected shutdown - ignored, not counted"
        Remove-Item $canary -Force -ErrorAction SilentlyContinue
    } elseif (CpuCrashSince $cwhen) {
        Note "leftover canary (stage $st): Windows logged a CPU fault (WHEA machine check, not a watchdog timeout) - the CPU / system crashed, not the GPU values; not counted (check BIOS PBO / Curve Optimizer and memory overclock)"
        SetProp 'events_checked' (Get-Date).ToString('o')
        Remove-Item $canary -Force -ErrorAction SilentlyContinue
    } else {
        $v.bad_logons = [int]$v.bad_logons + 1
        Degrade $st
        SetProp 'events_checked' (Get-Date).ToString('o')
        if ($v.bad_logons -ge 2) { SwitchOff }
        Call @('--reset') | Out-Null
        Save
        Remove-Item $canary -Force -ErrorAction SilentlyContinue
        exit 1
    }
}

# 3. self-heal from the event log
$healed = $false
try {
    $since = if ($v.events_checked) { [datetime]::Parse($v.events_checked) } else { [datetime]::Parse($v.last_apply) }
    SetProp 'events_checked' (Get-Date).ToString('o')
    # filtered by level / id inside the event log service: an unfiltered scan of a weeks-long window took minutes
    $ev = @(@(Get-WinEvent -FilterHashtable @{LogName='System'; Level=1,2; StartTime=$since} -ErrorAction SilentlyContinue |
              Where-Object { ($_.ProviderName -match 'amdkmdag|amduw|WHEA') -or ($_.Id -eq 41 -and $_.ProviderName -match 'Kernel-Power') }) +
            @(Get-WinEvent -FilterHashtable @{LogName='System'; Id=4101; StartTime=$since} -ErrorAction SilentlyContinue |
              Where-Object { $_.ProviderName -eq 'Display' }))
    $cpuMce = @($ev | Where-Object { $_.ProviderName -match 'WHEA' -and (IsCpuFault $_) })
    if ($cpuMce.Count -gt 0) {
        # a CPU crash also leaves Kernel-Power 41 - none of these events is held against the GPU values
        Note ("CPU fault(s) in the event log (" + $cpuMce.Count + "x since last apply, WHEA machine check) - CPU / system instability, GPU values kept (check BIOS PBO / Curve Optimizer and memory overclock)")
        $ev = @()
    }
    if ($ev.Count -gt 0 -and ($v.uv_mv -lt 0 -or ($v.vram_oc -and $v.vram_mhz -gt $v.base_vram_mhz))) {
        $old = "$($v.uv_mv) mV / $($v.vram_mhz) MHz"
        $v.uv_mv = [math]::Min(0, $v.uv_mv + $v.heal_mv)
        if ($v.vram_oc -and $v.vram_mhz -gt $v.base_vram_mhz) { $v.vram_mhz = [math]::Max($v.base_vram_mhz, $v.vram_mhz - $v.heal_vram_mhz) }
        $v.heals = $v.heals + 1
        $healed = $true
        Note ("Driver reset / power event seen in the event log (" + $ev.Count + "x since last apply) -> safer values: " + $old + " -> $($v.uv_mv) mV / $($v.vram_mhz) MHz")
    }
} catch { Note ("Event log check failed: " + $_) }

# 4. wait for the driver
Nap __EXTRA__
Stage 'wait'
$ready = $false
$tries = if ($Fast) { 1 } else { 24 }
for ($i = 0; $i -lt $tries; $i++) {
    $s = Call @('--status')
    if ($null -eq $s.PSObject.Properties['error']) { $ready = $true; break }
    Nap 5
}
if (-not $ready) {
    Note 'driver not ready after 120 s - skipped'
    Remove-Item $canary -Force -ErrorAction SilentlyContinue
    exit 0
}
Nap 20

# 5. reset + driver change check
Stage 'reset'
Call @('--reset') | Out-Null
Nap 2
# a new AMD driver can change how far a card undervolts -> safer values once and a message to re-tune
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

# 6. VRAM - switched right after the reset, at the STOCK core voltage (owner's RX 7800 XT: every restart came while a new
# memory clock was applied under an undervolt; the GDDR6 retrains on every memory clock change)
Stage 'vram'
if ($v.vram_oc) {
    $r = Call @('--set-vram', $v.vram_mhz, $v.fast_timing)
    if ($r.error) { FailNow "set-vram rejected: $($r.error)" 'vram' }
}
Nap 5

# 7. power limit + voltage
Stage 'power_uv'
if ($v.power_pct -ne 0) { Call @('--set-power', $v.power_pct) | Out-Null }
$r = Call @('--set-uv', $v.uv_mv)
if ($r.error) { FailNow "set-uv rejected: $($r.error)" }
$absMv = $r.readback_mv
Nap 3

# 8. clock cap
Stage 'clock'
if ($null -ne $v.clock_cap) { Call @('--set-clock', $v.clock_cap) | Out-Null }
Nap 2

# 9. fan
Stage 'fan'
if ($null -ne $v.fan) { Call @('--set-fan', $v.fan[0], $v.fan[1]) | Out-Null }

# 10. read back and compare
Stage 'verify'
function Check($ap) {
    $bad = @()
    if ($null -ne $ap.volt_mv -and $null -ne $absMv -and [int]$ap.volt_mv -ne [int]$absMv) { $bad += 'uv' }
    if ($v.vram_oc) {
        if ($null -ne $ap.vram_mhz -and [math]::Abs([int]$ap.vram_mhz - [int]$v.vram_mhz) -gt 10) { $bad += 'vram' }
        elseif ($null -ne $ap.fast_timing -and [int]$ap.fast_timing -ne [int]$v.fast_timing) { $bad += 'vram' }
    }
    if ($null -ne $ap.power_pct -and [int]$ap.power_pct -ne [int]$v.power_pct) { $bad += 'power' }
    if ($null -ne $v.clock_cap -and $null -ne $ap.max_freq -and [math]::Abs([int]$ap.max_freq - [int]$v.clock_cap) -gt 10) { $bad += 'clock' }
    return $bad
}
$applied = Call @('--get-applied')
if ($null -eq $applied.PSObject.Properties['error']) {
    $bad = @(Check $applied)
    if ($bad.Count -gt 0) {
        foreach ($b in $bad) {
            Note "readback mismatch ($b): applied = $($applied | ConvertTo-Json -Compress) - re-issuing once"
            switch ($b) {
                'uv'    { Call @('--set-uv', $v.uv_mv) | Out-Null }
                'vram'  { Call @('--set-uv', 0) | Out-Null; Nap 2; Call @('--set-vram', $v.vram_mhz, $v.fast_timing) | Out-Null; Nap 2; Call @('--set-uv', $v.uv_mv) | Out-Null }
                'power' { Call @('--set-power', $v.power_pct) | Out-Null }
                'clock' { Call @('--set-clock', $v.clock_cap) | Out-Null }
            }
        }
        Nap 2
        $applied = Call @('--get-applied')
        if ($null -eq $applied.PSObject.Properties['error']) {
            foreach ($b in @(Check $applied)) { Note "readback still differs after re-issue ($b)" }
        }
    }
}

# 11. light-load check
Stage 'desktop'
if (Test-Path $Stress) {
    $sa = @('--test', 'desktop', '--seconds', '30', '--quiet')
    if ($null -ne $v.pci_bus -and "$($v.pci_bus)" -ne '') { $sa += @('--pci-bus', "$($v.pci_bus)") }
    & $Stress @sa 2>$null | Out-Null
    $code = $LASTEXITCODE
    if ($code -eq 3) {
        Note 'desktop check could not run (exit 3) - skipped'
    } elseif ($code -ne 0) {
        FailNow "desktop light-load check failed (exit $code) -> factory values" 'desktop'
    }
} else {
    Note 'desktop check skipped (rdna3_stress.exe missing)'
}

# 12. idle window with the canary still in place, then done
Nap 60
$v.bad_logons = 0
$v.last_apply = (Get-Date).ToString('o')
Save
Remove-Item $canary -Force -ErrorAction SilentlyContinue
Note 'logon apply verified'
if ($drvChanged) {
    Box "A new AMD graphics driver was installed.`n`nA new driver can change how far your card undervolts, so the Sweet-Spot Tuner applied safer values: $($v.uv_mv) mV / $($v.vram_mhz) MHz.`nRe-run the tuner for verified values with this driver."
}
if ($healed) {
    Box "Windows reported a graphics driver reset or power event since the last start.`n`nThe Sweet-Spot Tuner applied safer values: $($v.uv_mv) mV / $($v.vram_mhz) MHz.`nRe-run the tuner (preset Stable) for new verified values."
}
exit 0
"""


def render_logon_script(work_dir, task_name, extra_wait_s=0):
    """Full PowerShell text of the logon-apply script. extra_wait_s: extra sleep before the driver wait
    (used when the task could not be registered with /DELAY)."""
    return (_LOGON_SCRIPT.replace("__DIR__", str(work_dir).replace("'", "''"))
            .replace("__TASK__", str(task_name).replace("'", "''"))
            .replace("__EXTRA__", str(int(extra_wait_s))))


class RDNA3AutoTuner:
    def __init__(self, log_callback=None, telemetry_callback=None, safety_mode="balanced",
                 fast_timing=False, power_limit=0, log_fan=False, autostart=True, keep_fan=True,
                 vram_oc=True, power_mode=None, goal_mode="balanced",
                 use_clock_cap=False, boost_limit_stock=False, vram_only_min=0,
                 gpu_id=None, pci_bus=None):
        # vram_oc: search a higher GDDR6 clock (default). Off = only the voltage is tuned, VRAM stays at factory clock.
        # power_mode: "off" (driver default), "manual" (power_limit %), "auto" (goal search in smart_engine).
        self.gpu_id = gpu_id
        try:
            self.pci_bus = int(pci_bus) if pci_bus is not None and int(pci_bus) >= 0 else None
        except Exception:
            self.pci_bus = None
        self.vram_oc = bool(vram_oc)
        self.use_clock_cap = bool(use_clock_cap)   # boost-clock cap (Stable/Standard), see smart_engine.PRESETS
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
        self.drv_limits = {}
        self.last_report_md = ""
        self.result_plain = None
        self._est_total_sec = self._estimate_total_seconds()
        self.push_progress(0.02, phase="baseline")
        self.logged_renderer = False
        self.last_valid_clk = 2400
        self.last_valid_pwr = 215
        self.last_vram_jitter = 0.0
        self._run_start_t = None
        self._est_total_sec = 240.0
        self._progress_val = 0.0

    def request_stop(self):
        self.stop_event.set()

    def load_state(self):
        return {
            "gpu_name": PLACEHOLDER_GPU,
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
        # baseline (~25 s) + smart engine plan + final measurement/export (~20 s)
        return 45.0 + smart_engine.estimate_seconds(self.safety_mode, self.vram_oc, self.power_mode)

    def push_progress(self, target_frac=None, phase=None):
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
    # Fatal WHEA machine checks (owner's Ryzen 7 5800X3D + RX 7800 XT, 2026-12-05): all were MCA bank 5 (execution unit on
    # Ryzen) with extended error code 0 = core WATCHDOG TIMEOUT – a core waited too long on a device. They came only while
    # the tuner switched the GPU memory clock under an undervolt (a run without VRAM overclock was clean, OCCT CPU+RAM
    # 60 min clean), so a watchdog timeout is a system hang caused by the GPU step, not a CPU fault. Every OTHER machine
    # check (cache / register parity, ...) is a real CPU fault and is never held against the GPU.
    _CPU_MCE = "([bool](([xml]$_.ToXml()).Event.EventData.Data | Where-Object { $_.Name -eq 'MCABank' }))"
    _CPU_WDT = ("(& { $d = ([xml]$_.ToXml()).Event.EventData.Data; "
                "$b = ($d | Where-Object { $_.Name -eq 'MCABank' }).'#text'; $s = ($d | Where-Object { $_.Name -eq 'MciStat' }).'#text'; "
                "[bool]($b -eq '5' -and $s -and ((([Convert]::ToUInt64($s.Substring(2),16)) -shr 16) -band 0x3F) -eq 0) })")
    _CPU_FAULT = "(" + _CPU_MCE + " -and -not " + _CPU_WDT + ")"
    _TDR_FILTER = ("($_.Id -eq 4101 -and $_.ProviderName -eq 'Display') -or "
                   "($_.ProviderName -match 'amdkmdag|amduw' -and $_.Level -in 1,2) -or "
                   "($_.ProviderName -match 'WHEA' -and $_.Level -in 1,2 -and -not " + _CPU_FAULT + ")")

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
            "elseif ($_.ProviderName -match 'WHEA' -and " + self._CPU_WDT + ") { 'WHEA-WDT ' + $_.Id } "
            "elseif ($_.ProviderName -match 'WHEA' -and " + self._CPU_MCE + ") { 'WHEA-CPU ' + $_.Id } "
            "elseif ($_.Id -eq 6008) { 'SHUT ' + (($_.Properties[1].Value + ' ' + $_.Properties[0].Value) -replace '[^\\x20-\\x7E]', '') } "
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
            elif l.startswith("WHEA-WDT "):
                out.insert(0, f"CPU core watchdog timeout (WHEA {l[9:]}, MCA bank 5) – a core waited too long on a device, "
                              "typically the graphics card hanging = system hang")
            elif l.startswith("WHEA-CPU "):
                out.insert(0, f"CPU machine-check error (WHEA {l[9:]}, processor core) – the CPU crashed, not the graphics card")
            elif "WHEA" in l:
                out.append(f"hardware error reported ({l})")
            elif l.endswith(" 4101"):
                out.append("GPU driver reset (Display 4101)")
            elif l.startswith("SHUT "):
                out.append(f"unexpected shutdown at {l[5:]} (EventLog 6008, last heartbeat)")
        seen = []
        for o in out:
            if o not in seen:
                seen.append(o)
        return "; ".join(seen[:5])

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

    def cpu_mce_counts(self, days=30):
        """Fatal WHEA machine checks in the last `days` days: (CPU faults, core watchdog timeouts, newest fault timestamp)."""
        ps_cmd = (
            "$e = @(Get-WinEvent -FilterHashtable @{LogName='System'; ProviderName='Microsoft-Windows-WHEA-Logger'; "
            f"StartTime=(Get-Date).AddDays(-{int(days)})}} -ErrorAction SilentlyContinue | "
            "Where-Object { $_.Level -in 1,2 -and " + self._CPU_MCE + " }); "
            "$f = @($e | Where-Object { -not " + self._CPU_WDT + " }); $f.Count; $e.Count - $f.Count; "
            "$f | Select-Object -First 1 | ForEach-Object { $_.TimeCreated.ToString('yyyy-MM-dd HH:mm') }"
        )
        res = subprocess.run(["powershell", "-NoProfile", "-Command", ps_cmd], capture_output=True, text=True, timeout=20,
                             creationflags=CREATE_NO_WINDOW)
        lines = [l.strip() for l in (res.stdout or "").splitlines() if l.strip()]
        num = [int(l) for l in lines[:2] if l.isdigit()]
        return (num[0] if num else 0), (num[1] if len(num) > 1 else 0), (lines[2] if len(lines) > 2 else "")

    def preflight_event_log(self):
        """Before tuning: real driver resets in the last 30 min (card already unstable?), CPU faults / core watchdog
        timeouts in the last 30 days and harmless noise that is ignored."""
        try:
            n, what = self._win_events(1800, self._TDR_FILTER)
            noise, nw = self._win_events(1800, "($_.ProviderName -match 'Display|WHEA|amdkmdag|amduw') -and -not ("
                                         + self._TDR_FILTER + ") -and -not ($_.Level -in 1,2 -and " + self._CPU_FAULT + ")")
            cpu, wdt, cpu_last = self.cpu_mce_counts(30)
        except Exception:
            return
        if n:
            self.log(f"[!] Windows logged {n} real driver reset(s) / hardware error(s) in the last 30 min BEFORE tuning "
                     f"({'; '.join(what)}). If they happened at factory settings, run More options -> Stability check -> Factory.")
        if cpu:
            self.log(f"[!] Windows logged {cpu} fatal CPU fault(s) (WHEA machine check, processor core) in the last 30 days "
                     f"(latest {cpu_last}). The CPU / system crashes on its own, so a restart during tuning may not be the "
                     "graphics card. Check the BIOS (PBO / Curve Optimizer, memory overclock DOCP / EXPO), CPU temperatures, "
                     "and test the CPU alone (OCCT, y-cruncher) before trusting the GPU results.")
        if wdt:
            self.log(f"[i] {wdt} restart(s) with a CPU core watchdog timeout (WHEA 18, MCA bank 5) in the last 30 days – a "
                     "core waited on a device that stopped answering, typically the graphics card hanging (on an RX 7800 XT: "
                     "while the memory clock was changed under an undervolt). Not a CPU defect by itself.")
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
        if self.gpu_id is not None and args and args[0] not in ("--gpu", "--list-gpus"):
            args = ["--gpu", str(self.gpu_id)] + args
        if not os.path.exists(BRIDGE_EXE):
            err = f"Bridge binary missing at: {BRIDGE_EXE}"
            if not quiet:
                self.log(f"[DEBUG] {err}")
            return {"error": err}
        try:
            # memory retraining (reset / memory clock or timing change) can keep the driver busy far longer than a read
            cmd = next((a for a in args if a.startswith("--") and a != "--gpu"), "")
            tmo = BRIDGE_SLOW_TIMEOUT_S if cmd in ("--reset", "--set-vram") else 10
            res = subprocess.run([BRIDGE_EXE] + args, capture_output=True, text=True, timeout=tmo, creationflags=CREATE_NO_WINDOW)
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

        hwnd = user32.CreateWindowExW(0, "STATIC", "RDNA3Compute", 0, 0, 0, 64, 64, 0, 0, 0, 0)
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
        if n and n != PLACEHOLDER_GPU:
            return n
        return _gpu_name_cached(self.gpu_id)

    def ai_engine(self):
        """Which AI test runs (v3.5.15): a ROCm PyTorch on the PC (most complete: + VAE convolution, VRAM patterns) or the
        built-in AI test pack (ai_pack.py: AMD's hipBLASLt downloaded once by the user, run natively by rdna3_aiprobe –
        the same FP16 matrix kernel that failed under undervolt). Returns ("torch", python) | ("native", exe) | (None, why)."""
        if self.ai_python() and os.path.exists(AI_STRESS_SCRIPT):
            return "torch", self.ai_python()
        import ai_pack
        if ai_pack.ready(WORK_DIR, self._active_gpu_name()):
            return "native", ai_pack.probe_exe(WORK_DIR)
        st = ai_pack.status(WORK_DIR)
        if st["installed"] and not st["probe"]:
            return None, "rdna3_aiprobe.exe missing next to the program"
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
            if gname and gname != PLACEHOLDER_GPU:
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

    def ab_compute(self, final_uv, final_vram, perf=None):
        """v3.5.11 (owner logs 2026-11-24: factory measured at the START on a 48-55 °C card, tuned at the END on a hot card
        -> "265 -> 270 W, +1.3 %" although the power-limit step had just measured 296 -> 269 W). Measure factory and tuned
        back to back at the same temperature, so the result compares like with like.
        perf: optional callable (SmartEngine.perf_bench) – the game-like perf test runs right after each GFLOPS reading;
        returns (factory, tuned) perf results as the third element (None when not run / not usable)."""
        self.call_bridge(["--reset"], quiet=True)          # factory values (the fan curve is re-applied by call_bridge)
        time.sleep(0.8)
        self.cooldown_gate(target_c=64.0, max_wait_sec=15)
        _, s_clk, s_pwr, s_gf = self.run_gpu_validation_pass(6, mode="core_uv")
        s_pf = perf() if perf else None
        self.call_bridge(["--set-uv", final_uv])
        self.call_bridge(["--set-vram", final_vram, self.ft])
        if self.clock_cap is not None:
            self.call_bridge(["--set-clock", self.clock_cap], quiet=True)
        self.reapply_power()
        time.sleep(0.8)
        self.cooldown_gate(target_c=64.0, max_wait_sec=15)
        _, f_clk, f_pwr, f_gf = self.run_gpu_validation_pass(6, mode="core_uv")
        f_pf = perf() if perf else None
        self.log(f"    -> same-temperature comparison: factory {s_gf} GFLOPS at {s_pwr} W | tuned {f_gf} GFLOPS at {f_pwr} W")
        if s_pf and f_pf:
            self.log(f"    -> same-temperature perf test: factory {s_pf['score']:.2f} fps at {s_pf['power_w']:.0f} W | "
                     f"tuned {f_pf['score']:.2f} fps at {f_pf['power_w']:.0f} W ({(f_pf['score'] / s_pf['score'] - 1) * 100:+.1f} %)")
        return (s_clk, s_pwr, s_gf), (f_clk, f_pwr, f_gf), (s_pf, f_pf)

    def reapply_power(self):
        """A driver reset also resets the power limit - put the chosen limit back."""
        if self.power_limit != 0:
            self.call_bridge(["--set-power", self.power_limit], quiet=True)

    def fan_args(self):
        if not (self.keep_fan and self.fan_cfg):
            return None
        return [1 if self.fan_cfg.get("zero_rpm") else 0, ",".join(f"{int(t)}:{int(sp)}" for t, sp in self.fan_cfg["curve"])]

    def apply_and_install_autostart(self, uv_mv, vram_mhz, summary_line):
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

        gpu_name = self.state.get("gpu_name", PLACEHOLDER_GPU)
        mode_label = self.profile_cfg["label"]
        if self.clock_cap is not None:
            ci = self.smart_clock_cap_info()
            default = int(ci.get("default") or 0) if ci.get("supported") else 0
            clock_line = f"{self.clock_cap} MHz (stock {default} MHz)" if default else f"{self.clock_cap} MHz"
        else:
            clock_line = "driver default"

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
     - Max Frequency (MHz)    : {vram_mhz} MHz {"(pattern test + hot VRAM soak, 0 errors)" if self.vram_oc else "(factory - not tuned)"}
  3. Power Tuning             : Enabled
     - Power Limit (%)        : {self.power_limit} %
  4. Max Frequency (MHz)      : {clock_line}

[INFO]: Max Voltage is the RDNA 3 voltage ceiling; lowering it shifts the
        whole voltage curve, idle clocks included. If a game, video or
        the desktop crashes: raise Max Voltage by 10 mV.
====================================================================
"""
        with open(CHEATSHEET_PATH, "w", encoding="utf-8") as f:
            f.write(cheatsheet)

        if os.path.exists(BRIDGE_EXE) and self.autostart:
            self.install_logon_apply(uv_mv, vram_mhz, fa)

    def _volt_line(self, uv_mv):
        """Adrenalin shows an absolute max voltage on RX 7000 (stock + offset)."""
        stock = int((self.drv_limits or {}).get("volt_default") or (self.drv_limits or {}).get("volt_max") or 0)
        if stock > 0:
            return f"Max Voltage (mV)       : {stock + int(uv_mv)} mV (stock {stock} mV {int(uv_mv):+d} mV)"
        return f"Max Voltage (mV)       : stock {int(uv_mv):+d} mV (absolute value - stock not readable)"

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
        """Logon task: applies the values silently, staged and verified (script: render_logon_script).
        1. Delayed start, driver-ready wait, then reset -> power/voltage -> VRAM -> clock -> fan, read back and a 30 s
           light-load desktop check. A canary file marks the stage in progress; after an unexpected shutdown the next logon
           degrades the values, and two failed logons switch auto-apply off.
        2. Self-healing: if Windows logged a display-driver reset / power event since the last check, the values are made
           safer (+10 mV, -15 MHz VRAM) before applying, the user gets a message, and the change is written to
           watchdog.log. All values live in sweetspot_values.json (readable, editable)."""
        values = {
            "uv_mv": int(uv_mv), "vram_mhz": int(vram_mhz), "vram_oc": bool(self.vram_oc), "fast_timing": int(self.ft),
            "base_vram_mhz": int(self.state.get("base_vram_mhz", 2500)), "power_pct": int(self.power_limit),
            "clock_cap": self.clock_cap, "fan": fa, "heal_mv": 10, "heal_vram_mhz": 15, "heals": 0,
            "gpu_id": self.gpu_id, "pci_bus": self.pci_bus, "gpu_name": self.state.get("gpu_name"),
            "driver": self.driver_version(),
            "bad_logons": 0, "disabled": False, "stress_exe": "rdna3_stress.exe",
            "last_apply": datetime.now().astimezone().isoformat(timespec="seconds"),
        }
        values["events_checked"] = values["last_apply"]
        vals_path = os.path.join(WORK_DIR, "sweetspot_values.json")
        with open(vals_path, "w", encoding="utf-8") as f:
            json.dump(values, f, indent=2)
        try:                                       # a stale canary must not degrade the freshly tuned values
            os.remove(os.path.join(WORK_DIR, "boot_canary.lock"))
        except FileNotFoundError:
            pass
        ps1 = os.path.join(WORK_DIR, "apply_sweetspot.ps1")
        with open(ps1, "w", encoding="utf-8-sig") as f:
            f.write(render_logon_script(WORK_DIR, AUTOSTART_TASKS[0]))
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
        task_cmd = f'schtasks /Create /F /TN "{AUTOSTART_TASKS[0]}" /TR "{tr}" /SC ONLOGON /DELAY 0001:00 /RL HIGHEST'
        r = subprocess.run(task_cmd, shell=True, capture_output=True, text=True, creationflags=CREATE_NO_WINDOW)
        if r.returncode != 0:
            # /DELAY not accepted on this Windows build: register without it; the script then waits 40 s itself.
            with open(ps1, "w", encoding="utf-8-sig") as f:
                f.write(render_logon_script(WORK_DIR, AUTOSTART_TASKS[0], extra_wait_s=40))
            task_cmd = f'schtasks /Create /F /TN "{AUTOSTART_TASKS[0]}" /TR "{tr}" /SC ONLOGON /RL HIGHEST'
            r = subprocess.run(task_cmd, shell=True, capture_output=True, text=True, creationflags=CREATE_NO_WINDOW)
        if r.returncode == 0:
            self.log("Logon task installed: applies about 1 minute after sign-in, staged and verified (watchdog.log).")
        else:
            self.log(f"[!] Logon task could not be created: {(r.stderr or r.stdout).strip()[:160]}")

    # ------------------------------------------------------------------------------------------------
    # Smart engine platform contract (see smart_engine.REQUIRED_PLATFORM_METHODS).
    # ------------------------------------------------------------------------------------------------
    def vram_search_offset(self):
        """VRAM search span: preset offset, never above the driver's maximum (RX 7000 cards have lower limits than the preset span)."""
        off = int(self.profile_cfg.get("vram_max_offset_mhz", VRAM_MAX_OFFSET_MHZ))
        dmax = int((getattr(self, "drv_limits", {}) or {}).get("vram_max") or 0)
        if dmax > 0:
            off = max(0, min(off, dmax - int(self.state.get("base_vram_mhz", 2500))))
        return off

    def smart_apply(self, uv, vram, cap):
        # v4 (owner's RX 7800 XT, 3 restarts 2026-12-05): every restart in the VRAM search came WHILE a new memory clock
        # was applied with the core at -102 mV (CPU core watchdog timeout = the GPU hung the bus); the same run without
        # VRAM overclock finished clean. The GDDR6 retrains on every memory clock change, so the switch now happens only
        # when the memory clock / timing really changes, at the STOCK core voltage, with the card allowed to settle.
        ok = True
        if vram is not None:
            cur = self.call_bridge(["--get-applied"], quiet=True)
            try:
                same = ("error" not in cur and abs(int(cur["vram_mhz"]) - int(vram)) <= 5
                        and int(cur["fast_timing"]) == int(self.ft))
            except (KeyError, TypeError, ValueError):
                same = False
            if not same:
                self.call_bridge(["--set-uv", 0], quiet=True)
                time.sleep(VRAM_SWITCH_SETTLE_S)
                rv = self.call_bridge(["--set-vram", vram, self.ft], quiet=True)
                ok = "error" not in rv              # a rejected VRAM clock must never be "tested" (it would not be set)
                time.sleep(VRAM_SWITCH_SETTLE_S)
        r = self.call_bridge(["--set-uv", uv], quiet=True)
        ok = ok and "error" not in r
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

    def at_factory(self):
        """True when the driver reports factory voltage, memory clock / timing and power limit (read back, not assumed)."""
        ap, lim = self.call_bridge(["--get-applied"], quiet=True), self.call_bridge(["--get-limits"], quiet=True)
        try:
            return ("error" not in ap and "error" not in lim and int(ap["volt_mv"]) == int(lim["volt_default"])
                    and abs(int(ap["vram_mhz"]) - int(lim["vram_default"])) <= 5 and int(ap.get("fast_timing", 0)) == 0
                    and int(ap.get("power_pct", 0)) == 0)
        except (KeyError, TypeError, ValueError):
            return False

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
        if "error" in r or "min" not in r or int(r["min"]) < 0:
            return {"supported": False}
        return {"supported": True, "mode": "absolute",
                "min": int(r["min"]), "max": int(r["max"]), "default": int(r.get("default", 0))}

    def smart_power_trace(self, seconds, interval_ms=100):
        """Board power / clock every interval_ms (rdna3_adlx_bridge --monitor) in the background for at most `seconds`.
        Returns stop() -> [(arrival time, watts, MHz)], or None if the bridge cannot start. --status starts a new bridge
        process per reading (~1 s apart): only ~10 readings over a 10 s perf-test window, ±5 W between grid points."""
        args = [BRIDGE_EXE] + (["--gpu", str(self.gpu_id)] if self.gpu_id is not None else []) + \
               ["--monitor", f"{seconds:g}", str(int(interval_ms))]
        try:
            proc = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                                    creationflags=CREATE_NO_WINDOW)
        except OSError:
            return None
        samples = []

        def reader():
            for line in proc.stdout:
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                if d.get("w"):
                    samples.append((time.time(), float(d["w"]), int(d.get("mhz") or 0)))
        th = threading.Thread(target=reader, daemon=True)
        th.start()

        def stop():
            if proc.poll() is None:
                proc.kill()
            th.join(timeout=2)
            return list(samples)
        return stop

    def smart_set_power(self, pct):
        r = self.call_bridge(["--set-power", pct], quiet=True)
        if "error" in r:
            return False
        self.power_limit = int(pct)
        return True

    def smart_power_range(self):
        return power_limit_range(self.gpu_id)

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
            self.log("[ERROR] The test engine rdna3_stress.exe is missing next to the program.")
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
        if not is_rdna3(gpu_name, self.drv_limits):
            self.log(f"[ERROR] This build supports AMD Radeon RX 7000 (RDNA 3) only – detected: {gpu_name}.")
            return None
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
        self.apply_and_install_autostart(int(uv), int(vram or self.state.get("base_vram_mhz", 2425)),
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
        uv_floor = self.profile_cfg["max_uv_floor_mv"]

        self.log("=" * 72)
        self.log(f" {APP_NAME.upper()} (SMART SEARCH: ERROR-COUNTING rdna3_stress ENGINE)")
        self.log(" Hardware      : Built for AMD Radeon RX 7000 (RDNA 3, RX 7800 XT tested)")
        self.log(f" Goal / Mode   : {self.goal_cfg['label']} | Stability: {self.profile_cfg['label']}")
        sc = smart_engine.PRESETS.get(self.safety_mode, smart_engine.PRESETS["balanced"])
        self.log(" Search        : UV 20 mV staircase -> 2 mV bisection | VRAM 25 -> 5 MHz | power limit by goal")
        self.log(f" Reserve       : +{sc['uv_guard']} mV core | -{sc['vram_guard']} MHz VRAM | hardening {sc['confirm_runs']}x{sc['confirm_s']} s suite + cold boost (+ AI soak {sc['ai_s']} s if available)")
        self.log("=" * 72)

        if not admin_status:
            self.log("[ERROR] Administrator privileges missing! Right-click the .exe -> 'Run as Administrator'.")
            self.open_log_on_failure()
            return False

        try:
            for task in AUTOSTART_TASKS:
                subprocess.run(f'schtasks /Delete /TN "{task}" /F', shell=True, capture_output=True, creationflags=CREATE_NO_WINDOW)
            self.log("Removed previous auto-apply logon tasks (a crash-reboot during tuning now always boots with factory values).")
            self.log("Phase 0: Detecting RX 7000 hardware & measuring stock compute + VRAM bandwidth...")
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
            # v4 (owner's RX 7800 XT, 2026-12-06): the start reset after a run with Fast timing (2578 MHz, -78 mV) hung for
            # ~28 s in ResetToFactory – the memory retrains (clock AND timing change) while the core is undervolted. The
            # core goes to stock voltage first (same rule as every memory switch), the reset gets a long timeout, and a
            # timeout only aborts the run if the card is really not back at factory values.
            self.call_bridge(["--set-uv", 0], quiet=True)
            time.sleep(VRAM_SWITCH_SETTLE_S)
            reset_res = self.call_bridge(["--reset"])
            if "error" in reset_res:
                time.sleep(3)
                if self.at_factory():
                    self.log(f"[!] The driver answered the reset slowly ({str(reset_res['error'])[:100]}) – the card is "
                             "back at factory values, continuing.")
                else:
                    self.log(f"[ERROR] ADLX Bridge reset failed: {reset_res['error']}")
                    self.open_log_on_failure()
                    return False

            time.sleep(0.8)
            if self.power_limit != 0:
                pl_res = self.call_bridge(["--set-power", self.power_limit], quiet=True)
                if "error" in pl_res:
                    self.log(f"[!] Power limit {self.power_limit:+d}% could not be set ({str(pl_res['error'])[:120]}). "
                             "Rebuild rdna3_adlx_bridge.exe (Build_Windows.bat) - continuing at the driver default.")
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
            # a 2500 MHz fallback could be an overclock on some cards.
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
            if self.drv_limits.get("volt_min") is not None:
                self.log(f"    -> driver voltage range {self.drv_limits.get('volt_min')}..{self.drv_limits.get('volt_max')} mV "
                         f"(stock {self.drv_limits.get('volt_default')} mV, absolute) | VRAM {self.drv_limits.get('vram_min')}..{self.drv_limits.get('vram_max')} MHz")
            if not is_rdna3(gpu_name, self.drv_limits):
                self.log(f"[ERROR] This build supports AMD Radeon RX 7000 (RDNA 3) only – detected: {gpu_name}.")
                return False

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

            # ==================================================================
            # SMART ENGINE (rdna3_stress): error-counting search of voltage, VRAM, power limit + hardening.
            # ==================================================================
            if not smart_engine.tool_path(WORK_DIR):
                self.log("[ERROR] rdna3_stress.exe is missing next to the tuner – run Build_Windows.bat.")
                self.open_log_on_failure()
                return False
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
                self.call_bridge(["--reset"], quiet=True)
                self.state["phase"] = "failed"
                self.save_state()
                self.log(f"[ERROR] The test engine could not run (reason: {reason}).")
                self.open_log_on_failure()
                return False

            # ==================================================================
            # FINAL MEASUREMENT + EXPORT (power limit and hardening were done by the smart engine)
            # ==================================================================
            if self.stop_event.is_set():
                self.call_bridge(["--reset"], quiet=True)
                self.log("[!] Tuning stopped by user. GPU reset to factory settings.")
                return False
            if self.state["phase"] == "completed":
                final_uv = self.state["best_stable_uv_mv"]
                final_vram = self.state["best_stable_vram_mhz"]
                self.state["phase"] = "ai_hardening"
                self.smart_progress(0, "harden")           # power limit + hardening were done by the smart engine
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
                (s_clk, s_pwr, s_gf), (final_clk, final_pwr, final_gflops), (s_pf, f_pf) = self.ab_compute(
                    final_uv, final_vram, perf=eng.perf_bench if smart_engine.PERF_GOAL else None)
                if s_gf > 0 and s_pwr > 0:                # compare with factory at the SAME temperature (v3.5.11)
                    base_clk, base_pwr, base_gflops = s_clk, s_pwr, s_gf
                    base_eff = round(base_gflops / max(1.0, base_pwr), 2)
                _, _, _, final_bw_gbps = self.run_gpu_validation_pass(4, mode="vram_ecc")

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
                    + (f" | Perf test: {s_pf['score']:.2f} -> {f_pf['score']:.2f} fps ({(f_pf['score'] / s_pf['score'] - 1) * 100:+.1f}%)"
                       if s_pf and f_pf else "")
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
                self.last_report_md = (
                    f"### {APP_NAME} Result\n"
                    f"- **GPU:** {gpu_name}\n"
                    f"- **Goal / Stability:** {self.goal_cfg['label']} / {self.profile_cfg['label']}\n"
                    f"- **Voltage Offset:** `{final_uv} mV`\n"
                    f"- **VRAM Clock:** `{final_vram} MHz` (Fast Timing: `{'On' if self.ft else 'Off'}`)\n"
                    f"- **Power Limit:** `{self.power_limit:+d} %` ({self.power_mode})\n"
                    f"- **AI Verified:** `{'Yes' if self.state.get('ai_verified') else 'Built-in soak'}`\n"
                    f"- **Telemetry:** {summary}\n"
                ) + self._build_llm_digest()
                self.emit_telemetry(phase="completed", progress=1.0, eta_sec=0, uv_mv=final_uv, vram_mhz=final_vram, gflops=final_gflops, eff=final_eff)
                self.apply_and_install_autostart(final_uv, final_vram, summary)
                self.log("=" * 72)
                self.log(" SUCCESS! Error-counted, hardened sweet spot applied:")
                self.log(f"   * Safety Preset  : {self.profile_cfg['label']}")
                self.log(f"   * AI Verified    : {'YES – survived the full AI soak' if self.state.get('ai_verified') else 'no – AI soak unavailable or unusable on this system, verified with the built-in soak instead'}")
                self.log(f"   * Voltage Offset : {final_uv} mV (2 mV edge search + reserve + hardening)")
                self.log(f"   * VRAM Clock     : {final_vram} MHz " + ("(pattern test + GPU-timed bandwidth, confirmed at near-full VRAM)" if self.vram_oc else "(factory - VRAM overclock off)"))
                pl_line = {"off": "driver default", "manual": f"{self.power_limit:+d} % (manual)"}.get(self.power_mode)
                if self.power_mode == "auto":
                    r = self.pl_result or {}
                    if r.get("perf_pwr0") and r.get("perf_pwr") and "perf_loss" in r:
                        measured = f" - {r['perf_pwr0']} W -> {r['perf_pwr']} W, perf test {r['perf_loss']:+.1f} %"
                    elif r.get("pwr") and r.get("pwr0"):
                        measured = f" - {r['pwr0']} W -> {r['pwr']} W, compute {r['loss']:+.1f} %"
                    else:
                        measured = ""
                    pl_line = (f"{self.power_limit:+d} % (auto, {self.goal_mode})"
                               + (" - card too hot at 0 %, lower limit chosen for heat" if r.get("thermal") else measured))
                    # v3.5.23 (user report: "122 W -> 107 W" in the result, but the final voltage was
                    # 56 mV higher than during that measurement and the same-temperature comparison showed 112 -> 111 W)
                    if measured and "uv" in r and final_uv - int(r["uv"]) >= 10:
                        pl_line += (f" (measured during the search at {int(r['uv'])} mV – the final voltage is "
                                    f"{final_uv - int(r['uv'])} mV higher, see Real Telemetry for the result)")
                self.log(f"   * Power Limit    : {pl_line}")
                self.log("   * Max Clock      : " + ((f"{self.cap_mhz:+d} MHz offset (" + ("more clock for Max FPS" if self.cap_mhz > 0 else "goal optimizer / light-load spike protection") + ")") if self.clock_cap is not None and self.cap_mhz else "driver default"))
                self.log("   * Verified by    : rdna3_stress – zero wrong results (compute, FP16 matrix, ray tracing, VRAM patterns, transients)")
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
    for fname in ("Adrenalin_Manuelle_Werte.txt", "tuner_debug.log"):
        src = os.path.join(base_dir, fname)
        if os.path.isfile(src):
            stem, ext = os.path.splitext(fname)
            dst = os.path.join(hist_dir, f"{stem}_{ts}_{safe_gpu}_{safe_pre}{ext}")
            try:
                shutil.copy2(src, dst)
            except Exception:
                pass


if __name__ == "__main__":
    RDNA3AutoTuner().run()
