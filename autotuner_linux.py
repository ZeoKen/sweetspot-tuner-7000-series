#!/usr/bin/env python3
import argparse
import signal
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
from datetime import datetime

os.environ["DRI_PRIME"] = "1"

from linux_sysfs_bridge import RDNA4LinuxSysfsBridge
import preflight
import smart_engine

WORK_DIR = os.path.dirname(os.path.abspath(__file__))
STATE_FILE = os.path.join(WORK_DIR, "tuner_state_linux.json")
LOG_FILE = os.path.join(WORK_DIR, "tuner_debug_linux.log")
SUMMARY_PATH = os.path.join(WORK_DIR, "RDNA4_Linux_SweetSpot_Summary.txt")
SYSTEMD_SERVICE_PATH = "/etc/systemd/system/rdna4-sweetspot.service"

MAX_HOTSPOT_TEMP_C = 94.0
VRAM_MAX_OFFSET_MHZ = 350
AI_STRESS_SCRIPT = os.path.join(WORK_DIR, "ai_stress.py")
AI_STRESS_RESULT = os.path.join(WORK_DIR, "ai_stress_result_linux.json")
TELEMETRY_CSV = os.path.join(WORK_DIR, "telemetry_log_linux.csv")
AI_HARDEN_STEP_MV = 6
AI_HARDEN_MAX_ROUNDS = 12      # Phase 1 rarely fails before the preset floor -> room to walk back
THERMAL_CONFIRM_SAMPLES = 4    # a single bogus sensor sample must not abort the run
# Same goals as the Windows tuner (autotuner.py GOAL_PROFILES) – keep both in sync.
GOAL_PROFILES = {
    "gamer": {"label": "Performance", "pl_mode": "up", "pl_max_pct": 10, "pl_floor_pct": 0, "pl_max_loss": 0.0,
              "objective": "perf", "pl_grid": [0, 5, 10], "clock_grid": [0, 100, 200]},
    "balanced": {"label": "Balanced", "pl_mode": "down", "pl_max_pct": 0, "pl_floor_pct": -10, "pl_max_loss": 0.03,
                 "objective": "edp", "pl_grid": [0, -5, -10, -15], "clock_grid": [0, -100]},
    "efficiency": {"label": "Efficiency", "pl_mode": "down", "pl_max_pct": 0, "pl_floor_pct": -20, "pl_max_loss": 0.10,
                   "objective": "eff", "pl_grid": [0, -10, -20, -30], "clock_grid": [0, -200, -400]},
}

SAFETY_PROFILES = {
    "rock_solid": {
        "label": "Stable",
        "uv_guard_mv": 24,
        "vram_guard_mhz": 25,
        "min_slope_per_25mhz": 3.2,
        "max_warm_spread_gbps": 3.2,
        "max_uv_floor_mv": -115,
        "classic_uv_floor_mv": -55,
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
        "classic_uv_floor_mv": -65,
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
        "classic_uv_floor_mv": -75,
        "ai_soak_sec": 90,
        "burnin_sec": 20,
        "ai_margin_mv": 0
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


class RDNA4LinuxAutoTuner:
    def __init__(self, safety_mode="rock_solid", power_limit=0, log_fan=False, ai_python=None, persist=True, experimental_legacy=False, stop_event=None,
                 power_mode=None, goal_mode="balanced", use_clock_cap=False, smart_mode=True, assume_yes=False, boost_limit_stock=False, vram_only_min=0,
                 gpu=None):
        self.boost_limit_stock = bool(boost_limit_stock)
        self.vram_only_min = int(vram_only_min or 0)
        self.gpu_spec = gpu
        self.bridge = RDNA4LinuxSysfsBridge(gpu=gpu)
        self.pci_bus = self.bridge.pci_bus if getattr(self.bridge, "pci_bus", -1) >= 0 else None
        self.power_mode = power_mode or ("manual" if int(power_limit) else "off")
        self.goal_mode = goal_mode if goal_mode in GOAL_PROFILES else "balanced"
        self.goal_cfg = GOAL_PROFILES[self.goal_mode]
        self.use_clock_cap = bool(use_clock_cap)
        self.smart_mode = bool(smart_mode)
        self.assume_yes = bool(assume_yes)
        self.clock_cap = None
        self.cap_mhz = 0
        self.pl_result = None
        self.experimental_legacy = bool(experimental_legacy)
        self.stop_event = stop_event or threading.Event()
        signal.signal(signal.SIGINT, lambda *_: self.stop_event.set())
        signal.signal(signal.SIGTERM, lambda *_: self.stop_event.set())
        self.power_limit = int(power_limit) if self.power_mode == "manual" else 0
        self.log_fan = bool(log_fan)
        self.ai_python_arg = ai_python
        self.persist = bool(persist)
        self.last_fan = 0
        self._fan_csv_t = 0.0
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
        self.state["history"].append(line)
        self.save_state()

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
                     "Close other GPU apps and check the power profile (power-profile-daemon / amdgpu power_dpm_force_performance_level) if this repeats.")
            return f" | GPU only up to {top} MHz (low)"
        return f" | GPU up to {top} MHz"

    def note_telemetry(self, tele):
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

    def ai_python(self):
        """Python with a ROCm build of PyTorch – anywhere (ai_python_finder, same search as Windows); --ai-python or
        RDNA4_AI_PYTHON override. Verified once, then cached in ai_python.txt."""
        if getattr(self, "_ai_py", 0) != 0:
            return self._ai_py
        import ai_python_finder
        py, info = ai_python_finder.find(WORK_DIR, explicit=self.ai_python_arg, log=self.log,
                                         extra_roots=[os.path.dirname(WORK_DIR), os.path.dirname(os.path.dirname(WORK_DIR))])
        self.log(f"AI soak Python: {py} ({info})" if py else f"AI soak: {info}")
        self._ai_py = py
        return py

    def run_ai_stress(self, py, seconds, native=None):
        """Real AI workload (ROCm PyTorch, or the native AI test pack). Returns ('pass'|'fail'|'skip'|'thermal', text)."""
        try:
            if os.path.exists(AI_STRESS_RESULT):
                os.remove(AI_STRESS_RESULT)
            import ai_pack
            gpu_args = []
            if self.pci_bus is not None:
                gpu_args += ["--pci-bus", str(self.pci_bus)]
            gname = self.state.get("gpu_name")
            if gname and gname != "AMD Radeon RDNA 4 GPU":
                gpu_args += ["--gpu", str(gname)]
            cmd = ([native, "--pack", ai_pack.pack_dir(WORK_DIR), "--seconds", str(int(seconds)), "--out", AI_STRESS_RESULT] + gpu_args
                   if native else [py, AI_STRESS_SCRIPT, "--seconds", str(int(seconds)), "--out", AI_STRESS_RESULT] + gpu_args)
            proc = subprocess.Popen(cmd,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception as e:
            return "skip", f"could not start: {e}"
        t0 = last_note = time.time()
        hot_hits = 0
        clks, pws = [], []
        self._in_ai_test = True
        while proc.poll() is None:
            if self.stop_event.is_set():
                proc.kill()
                self._in_ai_test = False
                return "aborted", "Aborted by user"
            time.sleep(1.5)
            tele = self.bridge.get_telemetry()
            if "error" not in tele:
                self.note_telemetry(tele)
                clks.append(int(tele.get("gfx_mhz", 0) or 0)); pws.append(float(tele.get("power_w", 0) or 0))
                hs = tele.get("hotspot_c", 0)
                hot_hits = hot_hits + 1 if (MAX_HOTSPOT_TEMP_C <= hs < 130) else 0
                if hot_hits >= THERMAL_CONFIRM_SAMPLES:
                    proc.kill()
                    self._in_ai_test = False
                    return "thermal", f"hotspot limit {MAX_HOTSPOT_TEMP_C} C reached"
            if time.time() - last_note > 30:
                last_note = time.time()
                self.log(f"    ... AI soak running ({int(time.time() - t0)}/{int(seconds)} s)")
            if time.time() - t0 > seconds + 240:
                proc.kill()
                self._in_ai_test = False
                return "fail", "AI stress test hung (timeout)"
        self._in_ai_test = False
        clock_txt = self._clock_note(clks, pws)
        info = {}
        try:
            with open(AI_STRESS_RESULT, "r", encoding="utf-8") as f:
                info = json.load(f)
        except Exception:
            pass
        detail = (f"{info.get('cycles', 0)} runs of the 768 {info.get('modes', 'FP16').replace('+', '/')} matrices (hipBLASLt, AI test pack) | {info.get('seconds', 0)} s"
                  if native else
                  f"{info.get('cycles', 0)} cycles | {info.get('vram_gb', 0)} GB VRAM held | "
                  f"{info.get('checked_gb', 0)} GB re-verified | {info.get('seconds', 0)} s")
        if proc.returncode == 0 and info.get("ok"):
            return "pass", detail + clock_txt
        if proc.returncode == 3:
            return "skip", info.get("reason", "test not runnable")
        return "fail", info.get("reason") or f"AI process crashed (exit code {proc.returncode})"

    def run_builtin_soak(self, seconds):
        """Dependency-free long soak for systems without a ROCm PyTorch: alternates the combined core+VRAM burn-in
        with the transient pass (sustained load, load chopping, partial-load boost) for the full soak time."""
        t0 = time.time()
        i = 0
        while time.time() - t0 < seconds:
            if self.stop_event.is_set():
                return "aborted", "Aborted by user"
            mode = "combined_burnin" if i % 2 == 0 else "core_uv"
            dur = int(max(8, min(30, seconds - (time.time() - t0))))
            self.thermal_tripped = False
            ok, _, _, _ = self.run_egl_validation_pass(dur, mode=mode)
            if getattr(self, "thermal_tripped", False):
                return "thermal", f"hotspot limit {MAX_HOTSPOT_TEMP_C} C reached"
            if not ok:
                return "fail", f"built-in soak failed in pass {i + 1} ({mode})"
            if self.check_dmesg_amdgpu_errors():
                return "fail", "driver reset / hardware error logged during built-in soak"
            i += 1
            if i % 3 == 0:
                self.log(f"    ... built-in soak running ({int(time.time() - t0)}/{int(seconds)} s)")
        return "pass", f"built-in soak: {i} passes | {int(time.time() - t0)} s"

    def ai_hardening(self, uv, vram):
        """Phase 3: the candidate must survive a long real AI workload; on failure voltage (and later VRAM clock)
        is given back until one complete soak passes, then the preset reserve is added."""
        soak, burn, margin = self.profile_cfg["ai_soak_sec"], self.profile_cfg["burnin_sec"], self.profile_cfg["ai_margin_mv"]
        base_vram = self.state["base_vram_mhz"]
        py = self.ai_python() if os.path.exists(AI_STRESS_SCRIPT) else None
        if py:
            self.bridge.reset()
            self._apply_power_limit()
            time.sleep(1.5)
            verdict, text = self.run_ai_stress(py, 25)
            self.log(f"Phase 3 pre-check (stock settings, 25 s AI load): {verdict.upper()} - {text}")
            if verdict != "pass":
                py = None
        if not py:
            self.log("[!] AI stress test unavailable (no Python with GPU-enabled PyTorch; use --ai-python /path/to/venv/bin/python). "
                     "Using the built-in soak for the same duration instead.")
        self.state["ai_verified"] = False
        self.state["hardening_failed"] = False
        for rnd in range(1, AI_HARDEN_MAX_ROUNDS + 1):
            self.state["current_uv_mv"], self.state["current_vram_mhz"] = uv, vram
            self.state["phase"] = "ai_hardening"
            self.save_state()
            self.bridge.apply_tuning(uv, vram)
            time.sleep(1.0)
            self.log(f"Phase 3 round {rnd}: {uv} mV | {vram} MHz -> {burn}s cross-load burn-in" + (f" + {soak}s AI soak..." if py else f" + {soak}s built-in soak..."))
            ok_burn, _, _, _ = self.run_egl_validation_pass(burn, mode="combined_burnin")
            verdict, text = ("pass", "EGL only") if ok_burn else ("fail", "cross-load burn-in failed")
            if ok_burn:
                verdict, text = self.run_ai_stress(py, soak) if py else self.run_builtin_soak(soak)
            kernel_err = self.check_dmesg_amdgpu_errors()
            if verdict == "thermal":
                self.log(f"[!] {text}. Aborting hardening - improve cooling, then re-run.")
                break
            if verdict == "skip":
                self.log(f"[!] AI soak skipped: {text}")
                py = None
                verdict, text = self.run_builtin_soak(soak)
                if verdict == "thermal":
                    self.log(f"[!] {text}. Aborting hardening - improve cooling, then re-run.")
                    break
            if verdict == "pass" and not kernel_err:
                self.state["ai_verified"] = bool(py)
                final_uv = min(0, uv + margin)
                self.log(f"[OK] Round {rnd} passed ({text}). Adding +{margin} mV preset reserve -> {final_uv} mV | {vram} MHz")
                return final_uv, vram
            reason = "amdgpu error in kernel log" if (kernel_err and verdict == "pass") else text
            self.log(f" [!] Round {rnd} FAILED: {reason}")
            self.bridge.reset()
            self._apply_power_limit()
            time.sleep(4.0)
            # Same back-off as the Windows tuner: big steps while far from the edge, then finer.
            early = rnd <= 3 or any(k in reason.lower() for k in ("zyklus 0", "cycle 0", "burn-in"))
            uv = min(0, uv + (14 if early else 10))
            hard = bool(kernel_err) or any(k in reason for k in ("abgestürzt", "hängt", "Laufzeitfehler", "Exit-Code"))
            if hard or any(k in reason for k in ("Speicherfehler", "Übertragungsfehler")) or uv == 0:
                vram = max(base_vram, vram - 15)
            self.log(f" -> Backing off to {uv} mV | {vram} MHz")
            if uv == 0 and vram == base_vram:
                break
        self.log("[!] No AI-stable point found within the back-off budget -> keeping factory voltage and VRAM clock.")
        self.state["hardening_failed"] = True
        return 0, base_vram

    # ------------------------------------------------------------------------------------------------
    # Smart engine platform contract (see smart_engine.REQUIRED_PLATFORM_METHODS) – mirrors autotuner.py.
    # ------------------------------------------------------------------------------------------------
    def vram_search_offset(self, base):
        """VRAM search span: preset offset, never above the driver's maximum (RX 6000/7000 have much lower limits)."""
        off = int(self.profile_cfg.get("vram_max_offset_mhz", VRAM_MAX_OFFSET_MHZ))
        dmax = int((getattr(self, "drv_limits", {}) or {}).get("vram_max") or 0)
        if dmax > 0:
            off = max(0, min(off, dmax - int(base)))
        return off

    def smart_apply(self, uv, vram, cap):
        r = self.bridge.set_uv(uv)
        ok = "error" not in r
        if vram is not None:
            ok = ok and "error" not in self.bridge.set_vram(vram)   # a rejected clock must never be "tested"
        if cap is not None:
            self.bridge.set_clock_cap(cap)
        return ok

    def smart_reset(self):
        self.bridge.reset()
        time.sleep(1.0)
        self._apply_power_limit()

    def smart_status(self):
        t = self.bridge.get_telemetry()
        if "error" in t:
            return {}
        try:
            self.note_telemetry(t)
        except Exception:
            pass
        return {"power_w": t.get("power_w"), "gpu_mhz": t.get("gpu_mhz"), "hotspot_c": t.get("hotspot_c")}

    def smart_driver_reset_since(self, t0):
        # v3.5.19: honour t0 – a long test (hardening 120-240 s) must see a reset from its start, not only the last 20 s
        return bool(self.check_dmesg_amdgpu_errors(since_epoch=t0))

    def smart_clock_cap_info(self):
        return self.bridge.clock_cap_info()

    def ab_compute(self, final_uv, final_vram):
        """v3.5.11 (owner logs 2026-11-24: factory measured at the START on a 48-55 °C card, tuned at the END on a hot card
        -> "265 -> 270 W, +1.3 %" although the power-limit step had just measured 296 -> 269 W). Measure factory and tuned
        back to back at the same temperature, so the result compares like with like."""
        self.bridge.reset()
        time.sleep(0.8)
        _, s_clk, s_pwr, s_gf = self.run_egl_validation_pass(6, mode="core_uv")
        self.bridge.apply_tuning(final_uv, final_vram)
        if self.clock_cap is not None:
            self.bridge.set_clock_cap(self.clock_cap)
        if int(getattr(self, "power_limit", 0) or 0) != 0:
            self.bridge.set_power_limit(int(self.power_limit))
        time.sleep(0.8)
        _, f_clk, f_pwr, f_gf = self.run_egl_validation_pass(6, mode="core_uv")
        self.log(f"    -> same-temperature comparison: factory {s_gf} GFLOPS at {s_pwr} W | tuned {f_gf} GFLOPS at {f_pwr} W")
        return (s_clk, s_pwr, s_gf), (f_clk, f_pwr, f_gf)

    def smart_set_power(self, pct):
        if int(pct) == 0:
            res = self.bridge.set_power_limit(0)
        else:
            res = self.bridge.set_power_limit(int(pct))
        if "error" in res:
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
                box["r"] = self.run_egl_validation_pass(int(seconds), mode="combined_burnin")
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
        py = self.ai_python() if os.path.exists(AI_STRESS_SCRIPT) else None
        if py:
            return self.run_ai_stress(py, seconds)
        import ai_pack
        if ai_pack.ready(WORK_DIR, self.state.get("gpu_name")):          # v3.5.15: native AI test pack (experimental on Linux)
            return self.run_ai_stress(None, seconds, native=ai_pack.probe_exe(WORK_DIR))
        return ("skip", "no ROCm PyTorch and no AI test pack (./autotuner_linux.py --ai-pack-install)")

    def smart_cooldown(self, target_c, max_wait_s):
        t0 = time.time()
        while time.time() - t0 < max_wait_s:
            hs = (self.bridge.get_telemetry() or {}).get("hotspot_c") or 0
            if 0 < hs <= target_c:
                return
            time.sleep(1.5)

    def smart_progress(self, remaining_s, stage):
        now = time.time()
        if now - getattr(self, "_last_prog_print", 0) > 15:
            self._last_prog_print = now
            m, sec = divmod(int(remaining_s) + 20, 60)
            print(f"    ... about {m} min {sec:02d} s left ({stage})", flush=True)

    def _apply_power_limit(self):
        if self.power_limit != 0:
            res = self.bridge.set_power_limit(self.power_limit)
            if "error" in res:
                self.log(f"[!] Power limit {self.power_limit:+d}% could not be set: {res['error']}")
                self.power_limit = 0

    def check_dmesg_amdgpu_errors(self, since_epoch=None):
        """amdgpu reset / timeout / page fault in the kernel log since `since_epoch` (default: the last 20 s).
        v3.5.19: `dmesg --since` only exists in util-linux >= 2.37 – on older systems it failed silently and a GPU reset was
        never seen. Now plain `dmesg` is read and filtered by its own timestamps (seconds since boot, /proc/uptime)."""
        try:
            res = subprocess.run(["dmesg"], capture_output=True, text=True, timeout=5)
            with open("/proc/uptime") as f:
                boot = time.time() - float(f.read().split()[0])
            since = (time.time() - 20) if since_epoch is None else float(since_epoch)
            keywords = ["gpu reset", "job timed out", "ring gfx", "page fault", "hardware error"]
            for line in res.stdout.splitlines():
                l = line.lower()
                # v3.5.9: corrected machine-check / PCIe AER messages ("[Hardware Error]: Corrected error ...") are harmless
                # and must not fail a test (same fix as the Windows WHEA filter).
                if not any(k in l for k in keywords) or "corrected" in l:
                    continue
                m = re.match(r"\s*\[\s*(\d+(?:\.\d+)?)\]", line)
                if not m or boot + float(m.group(1)) < since - 1.0:
                    continue                                      # older than the window (or no timestamp: unknown age)
                return True
            return False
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
        hot_hits = [0]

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
                    self.note_telemetry(t_data)
                    hot_hits[0] = hot_hits[0] + 1 if (MAX_HOTSPOT_TEMP_C <= hs < 130) else 0
                    if hot_hits[0] >= THERMAL_CONFIRM_SAMPLES:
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
                for trial in range(6):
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

                warm_trials = sample_gbps[2:]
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
                    if self.stop_event.is_set():
                        return False, 0, 0, 0.0
                    if thermal_abort.is_set():
                        self.log(f"[!] Thermal cutoff ({MAX_HOTSPOT_TEMP_C}°C) reached!")
                        self.thermal_tripped = True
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
        """Boot service with crash canary + self-healing (same rules as the Windows logon task):
        if the kernel log of the previous boot shows an amdgpu GPU reset / ring timeout, the values are made
        safer (+10 mV, -15 MHz VRAM) before applying, logged to watchdog_linux.log."""
        self.bridge.apply_tuning(uv_mv, vram_mhz)
        if self.clock_cap is not None:
            self.bridge.set_clock_cap(self.clock_cap)
        gpu_name = self.state.get("gpu_name", "AMD Radeon RDNA 4 GPU")
        if not self.persist:
            self.log("Persistence disabled (--no-persist): values are active until the next reboot.")
            return
        vals = {"uv_mv": int(uv_mv), "vram_mhz": int(vram_mhz), "base_vram_mhz": int(self.state.get("base_vram_mhz", 2500)),
                "power_pct": int(self.power_limit), "clock_cap": self.clock_cap, "heal_mv": 10, "heal_vram_mhz": 15, "heals": 0,
                "gpu": self.bridge.pci_slot or self.bridge.card_name or self.gpu_spec, "pci_bus": self.pci_bus, "gpu_name": gpu_name}
        vals_path = os.path.join(WORK_DIR, "sweetspot_values_linux.json")
        with open(vals_path, "w", encoding="utf-8") as f:
            json.dump(vals, f, indent=2)
        apply_py = os.path.join(WORK_DIR, "apply_sweetspot_linux.py")
        with open(apply_py, "w", encoding="utf-8") as f:
            f.write(f'''#!/usr/bin/env python3
"""Boot apply for the RDNA 4 Sweet-Spot Tuner (generated): canary + self-healing, then apply via linux_sysfs_bridge."""
import json, os, subprocess, sys, time
sys.path.insert(0, {WORK_DIR!r})
from linux_sysfs_bridge import RDNA4LinuxSysfsBridge
D = {WORK_DIR!r}
vals_path, canary, log = os.path.join(D, "sweetspot_values_linux.json"), os.path.join(D, "boot_canary_linux.lock"), os.path.join(D, "watchdog_linux.log")
def note(m):
    open(log, "a").write(time.strftime("[%Y-%m-%dT%H:%M:%S] ") + m + "\\n")
v = json.load(open(vals_path)) if os.path.exists(vals_path) else {{}}
b = RDNA4LinuxSysfsBridge(gpu=v.get("gpu"))
if os.path.exists(canary):
    b.reset(); os.remove(canary); note("Previous boot crashed right after applying -> factory values this time."); sys.exit(1)
try:
    k = subprocess.run(["journalctl", "-k", "-b", "-1", "--no-pager", "-q"], capture_output=True, text=True, timeout=20).stdout.lower()
    if any(x in k for x in ("gpu reset", "ring gfx", "job timed out", "gpu recovery")) and (v["uv_mv"] < 0 or v["vram_mhz"] > v["base_vram_mhz"]):
        old = f"{{v['uv_mv']}} mV / {{v['vram_mhz']}} MHz"
        v["uv_mv"] = min(0, v["uv_mv"] + v["heal_mv"]); v["vram_mhz"] = max(v["base_vram_mhz"], v["vram_mhz"] - v["heal_vram_mhz"]); v["heals"] += 1
        note(f"amdgpu reset in the last boot -> safer values: {{old}} -> {{v['uv_mv']}} mV / {{v['vram_mhz']}} MHz")
        json.dump(v, open(vals_path, "w"), indent=2)
except Exception as e:
    note(f"kernel log check failed: {{e}}")
open(canary, "w").write("1")
b.reset()
if v["power_pct"]:
    b.set_power_limit(v["power_pct"])
b.apply_tuning(v["uv_mv"], v["vram_mhz"])
if v.get("clock_cap") is not None:
    b.set_clock_cap(v["clock_cap"])
time.sleep(15)
os.remove(canary)
''')
        os.chmod(apply_py, 0o755)
        service_content = f"""[Unit]
Description=AMD RDNA 4 Sweet-Spot GPU profile with crash canary + self-healing ({gpu_name})
After=multi-user.target

[Service]
Type=oneshot
ExecStart=/usr/bin/python3 "{apply_py}"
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
                f"Voltage Offset: {uv_mv} mV (undervolt, verified)\n"
                f"VRAM Frequency: {vram_mhz} MHz (verified)\n"
                f"Power Limit   : {self.power_limit:+d} %\n"
                f"Max Clock     : {f'{self.cap_mhz:+d} MHz offset' if self.clock_cap is not None else '0 (driver default)'}\n"
                f"Note          : negative voltage offset = undervolt, not an overclock; heat and fan noise only drop\n"
                f"                with a lower power limit (goal efficiency). Game crash -> raise the offset by 10 mV.\n"
                f"Telemetry     : {summary_line}\n"
                f"Persistence   : systemd service 'rdna4-sweetspot.service' enabled\n"
                f"====================================================================\n"
            )

    def _check_stop(self):
        if self.stop_event.is_set():
            self.log("[STOP] Tuning aborted by user - resetting GPU to factory defaults...")
            self.bridge.reset()
            raise KeyboardInterrupt("Aborted by user")

    def run_check(self, mode="stock", uv=0, vram=None, power=0, minutes=10):
        """Stability check without tuning (v3.5.8, Kad-ffs' stock/manual validation): 'stock' factory values or 'custom'
        own values (--uv/--vram/--pl). Nothing is searched; the GPU is reset to factory afterwards (the systemd service
        re-applies tuned values at the next boot). Returns True / False / None."""
        if os.geteuid() != 0:
            print("[ERROR] Please run with sudo.")
            return None
        if not smart_engine.tool_path(WORK_DIR):
            self.log("[ERROR] The test engine rdna4_stress is missing next to the program.")
            return None
        label = "factory settings" if mode == "stock" else "your own values"
        self.log("=" * 72)
        self.log(f" STABILITY CHECK – {label} ({int(minutes)} min, no tuning)")
        self.log("=" * 72)
        self.bridge.reset()
        tele = self.bridge.get_telemetry()
        if "error" in tele:
            self.log(f"[ERROR] {tele['error']}")
            return None
        gpu_name = tele.get("gpu_name", "AMD Radeon GPU")
        if re.search(r"RX\s*[67]\d{3}", str(gpu_name), re.I) and not self.experimental_legacy:
            self.log(f"[!] {gpu_name}: re-run with --experimental-legacy.")
            return None
        lim = tele.get("limits") or {}
        base = int(lim.get("mclk_cur") or 0) or tele.get("vram_mhz", 2500)
        if mode == "stock":
            uv, vram, power = 0, None, 0
        if vram is not None and int(vram) == base:
            vram = None
        eng = smart_engine.SmartEngine(self, WORK_DIR, self.safety_mode, vram_oc=vram is not None, use_clock_cap=False,
                                       base_vram=base, gpu_name=gpu_name, pci_bus=self.pci_bus)
        try:
            res = eng.validate(int(uv or 0), vram, int(power or 0), None, minutes, label)
        finally:
            self.bridge.reset()
        ok = res.get("ok")
        self.log("=" * 72)
        if ok:
            self.log(f" RESULT: STABLE – {label}: no wrong result in {int(minutes)} min ({res.get('rounds')} rounds).")
        elif ok is False:
            self.log(f" RESULT: NOT STABLE – {label}: {res.get('why')}.")
            if mode == "stock":
                self.log("   Errors already at FACTORY settings – not caused by tuning (other OC tool, driver, hardware).")
        else:
            self.log(f" RESULT: check not finished ({res.get('why')}).")
        self.log("   GPU reset to factory values; tuned values come back at the next boot (systemd service).")
        self.log("=" * 72)
        return ok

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
        smart_planned = bool(self.smart_mode and smart_engine.tool_path(WORK_DIR))
        self.log(" AMD RDNA 4 SWEET-SPOT TUNER (LINUX · EXPERIMENTAL) " + ("(SMART SEARCH: ERROR-COUNTING rdna4_stress ENGINE)" if smart_planned else "(CLASSIC 1mV/5MHz FUNNEL)"))
        self.log(f" Hardware Mode : {'Experimental RDNA 2/3 (sysfs OD)' if self.experimental_legacy else 'Built for RX 9070 XT (also RX 9070 / 9060 XT) | Linux CLI is experimental'}")
        self.log(f" Safety Preset : {self.profile_cfg['label']}")
        self.log(" Search        : UV 20 mV staircase -> 2 mV bisection | VRAM 25 -> 5 MHz | power limit by goal" if smart_planned
                 else " Funnel Steps  : UV (15 -> 5 -> 2 -> 1 mV) | VRAM (25 -> 10 -> 5 MHz)")
        self.log("=" * 72)

        try:
            preflight.cli_prompt(self.assume_yes)
        except Exception as e:
            self.log(f"[Pre-flight] skipped: {e}")
        res = self.bridge.reset()
        if "error" in res:
            self.log(f"[ERROR] {res['error']}")
            return False

        self._apply_power_limit()
        if self.power_limit != 0:
            self.log(f"Power limit set to {self.power_limit:+d}% - all tests run (and are only valid) at this limit.")
        time.sleep(0.8)
        tele = self.bridge.get_telemetry()
        if "error" in tele:
            self.log(f"[ERROR] {tele['error']}")
            return False

        gpu_name = tele.get("gpu_name", "AMD Radeon RDNA 4 GPU")
        self.state["gpu_name"] = gpu_name
        # RDNA 2/3 only with --experimental-legacy (same gate as the Windows app's "Experimental: RX 6000 / 7000")
        if re.search(r"RX\s*[67]\d{3}", str(gpu_name), re.I) and not self.experimental_legacy:
            self.log(f"[!] {gpu_name} is an RX 6000/7000 card (RDNA 2/3). Re-run with --experimental-legacy to tune it (experimental).")
            return False
        lim = tele.get("limits") or {}
        self.drv_limits = lim
        # stock memory clock from pp_od_clk_voltage (idle hwmon reads ~100 MHz); the old 2500 fallback was a
        # Windows "effective" number and wrong on Linux (real clock, e.g. 1000 on RX 6800 XT, 1249 on RX 7900 XTX)
        base_vram = int(lim.get("mclk_cur") or 0) or tele.get("vram_mhz", 2500)
        if base_vram < 300:
            base_vram = 2500
        bus_tag = f" ({self.bridge.card_name}, PCI bus {self.pci_bus})" if self.pci_bus is not None else ""
        self.log(f"Detected GPU: {gpu_name}{bus_tag} | stock memory clock {base_vram} MHz (driver range {lim.get('vram_min')}..{lim.get('vram_max')}) | "
                 f"voltage offset range {lim.get('vo_min')}..{lim.get('vo_max')} mV")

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

        # SMART ENGINE (rdna4_stress) – identical to the Windows tuner; classic funnel below is the fallback.
        smart_used = False
        if self.smart_mode and smart_engine.tool_path(WORK_DIR):
            eng = smart_engine.SmartEngine(
                self, WORK_DIR, self.safety_mode, vram_oc=True, use_clock_cap=self.use_clock_cap, base_vram=base_vram,
                vram_max_offset=self.vram_search_offset(base_vram), uv_floor=uv_floor,
                gpu_name=gpu_name, power_mode=self.power_mode, goal_cfg=self.goal_cfg, manual_power=self.power_limit,
                pci_bus=self.pci_bus)
            eng.boost_limit_stock = bool(getattr(self, 'boost_limit_stock', False))
            eng.vram_only_min = int(getattr(self, 'vram_only_min', 0) or 0)
            resd = eng.search()
            if self.stop_event.is_set():
                self.bridge.reset()
                self.log("[STOP] Tuning aborted by user - GPU reset to factory defaults.")
                return False
            reason = (eng.result or {}).get("reason")
            if resd:
                smart_used = True
                self.clock_cap, self.cap_mhz = resd.get("cap"), int(resd.get("cap_mhz") or 0)
                self.pl_result = eng.pl_result
                self.state["ai_verified"] = bool(eng.cfg.get("ai_s"))
                self.state["best_stable_uv_mv"] = resd["uv"]
                self.state["best_stable_vram_mhz"] = resd["vram"]
                self.state["phase"] = "completed"
            elif reason in ("not_stable", "factory_unstable", "too_hot"):
                self.bridge.reset()
                self.state["phase"] = "failed"
                self.save_state()
                self.log(" RESULT: " + ("wrong results already at FACTORY settings – nothing was tuned." if reason == "factory_unstable"
                                       else (f"TOO HOT TO VERIFY – hotspot reached {smart_engine.MAX_HOTSPOT_C:.0f} °C even with full fans "
                                             "(cooling limit, not an instability; improve airflow or choose Quiet & cool)."
                                             if reason == "too_hot" else "NOT STABLE – no undervolt survived the hardening."))
                         + " Factory values are active; nothing is persisted. Previous values (if any): RDNA4_Linux_SweetSpot_Summary.txt.")
                return False
            else:
                self.log("Classic search is used instead (stress tool unavailable).")
                self.bridge.reset()
                self._apply_power_limit()
        elif self.smart_mode:
            self.log("[!] rdna4_stress not found – using the classic search (build it with ./build_linux.sh).")
        if not smart_used:
            # v3.5.14: the classic search cannot count wrong results – never let it go deep (see Windows tuner)
            c_floor = int(self.profile_cfg.get("classic_uv_floor_mv", -60))
            if uv_floor < c_floor:
                uv_floor = c_floor
                self.log(f"[!] Classic search cannot count wrong results – voltage search limited to {uv_floor} mV.")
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

        if not smart_used:
            time.sleep(1.5)
            ok_ft, _, _, ft_bw = self.run_egl_validation_pass(4, mode="vram_ecc")
            if ok_ft and ft_bw > 0:
                self.state["peak_bw_gbps"] = min(ft_bw, round(base_bw_gbps + 1.5, 2))

        max_vram = self.state["base_vram_mhz"] + self.vram_search_offset(self.state["base_vram_mhz"])   # never above the driver maximum
        fine_vram_steps = [10, 5]
        fine_vram_idx = -1
        consecutive_stalls = 0

        while self.state["phase"] == "vram":
            step_mhz = 25 if fine_vram_idx < 0 else fine_vram_steps[fine_vram_idx]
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
        if not smart_used:
            self.log("Phase 3a: AI hardening - candidate values must survive a long real AI workload...")
            final_uv, final_vram = self.ai_hardening(final_uv, final_vram)
        if not smart_used and self.state.get("hardening_failed"):
            self.bridge.reset()
            self.state["phase"] = "failed"
            self.save_state()
            self.log(" RESULT: NOT STABLE – no undervolt survived the AI hardening. Factory values are active; nothing is persisted.")
            return False
        self.state["phase"] = "completed"
        self.state["best_stable_uv_mv"] = final_uv
        self.state["best_stable_vram_mhz"] = final_vram
        self.bridge.apply_tuning(final_uv, final_vram)
        if self.clock_cap is not None:
            self.bridge.set_clock_cap(self.clock_cap)
        self.save_state()

        self.log("Phase 3b: Measuring final Hot-GPU 1:1 Compute & Differential GDDR6 ECC Verification...")
        (s_clk, s_pwr, s_gf), (final_clk, final_pwr, final_gflops) = self.ab_compute(final_uv, final_vram)
        if s_gf > 0 and s_pwr > 0:                        # compare with factory at the SAME temperature (v3.5.11)
            base_clk, base_pwr, base_gflops = s_clk, s_pwr, s_gf
            base_eff = round(base_gflops / max(1.0, base_pwr), 2)
        _, _, _, final_bw = self.run_egl_validation_pass(4, mode="vram_ecc")

        expected_bw = self.state["peak_bw_gbps"] - ((vram_guard / 25.0) * 5.8)
        hot_backoff_tries = 0
        while (
            not smart_used
            and hot_backoff_tries < 3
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
        if self.clock_cap is not None:
            self.log(f" Max clock   : {self.cap_mhz:+d} MHz offset (" + ("more clock for Max FPS" if self.cap_mhz > 0 else "goal optimizer / light-load spike protection") + ")")
        if self.pl_result:
            r = self.pl_result
            self.log(f" Power limit : {r['pct']:+d} % (auto, {self.goal_mode}) - "
                     + ("card too hot at 0 %, lower limit chosen for heat" if r.get("thermal") else
                        f"{r.get('pwr0', 0)} W -> {r.get('pwr', 0)} W, speed {float(r.get('loss') or 0):+.1f} %"))
            if not r.get("thermal") and "uv" in r and final_uv - int(r["uv"]) >= 10:     # v3.5.23, see autotuner.py
                self.log(f"               (measured during the search at {int(r['uv'])} mV – the final voltage is "
                         f"{final_uv - int(r['uv'])} mV higher, see the summary line for the result)")
        if smart_used:
            self.log(" Verified by : rdna4_stress – zero wrong results (compute, FP16 matrix, ray tracing, VRAM patterns, transients)")
        self.log(f" AI verified: {'YES - survived the AI soak' if self.state.get('ai_verified') else 'no (optional ROCm/PyTorch AI soak not used)'}")
        self.log("=" * 72)
        return True


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="AMD RDNA 4 Autonomous Sweet-Spot Studio (Linux)")
    parser.add_argument("--preset", choices=["stable", "standard", "aggressive", "rock_solid", "balanced"], default="stable",
                        help="Stability preset: stable (zero errors, largest reserve) | standard | aggressive")
    parser.add_argument("--goal", choices=["performance", "balanced", "efficiency"], default="balanced", help="Goal for the automatic power limit")
    parser.add_argument("--power", choices=["auto", "off", "manual"], default=None, help="Power limit mode (default: auto, or manual if --power-limit is given)")
    parser.add_argument("--power-limit", type=int, default=0, help="Manual power limit in percent relative to default, e.g. -5")
    parser.add_argument("--clock-cap", action="store_true", help="Niche option: trim the highest boost clock (Stable -100 / Standard -50 MHz) – only if games crash in menus/cutscenes")
    parser.add_argument("--no-clock-cap", action="store_true", help=argparse.SUPPRESS)   # old flag, now the default
    parser.add_argument("--classic", action="store_true", help="Use the classic EGL funnel instead of the rdna4_stress engine")
    parser.add_argument("--yes", action="store_true", help="Close interfering programs without asking")
    parser.add_argument("--log-fan", action="store_true", help="Append fan speed to result lines and write telemetry_log_linux.csv")
    parser.add_argument("--experimental-legacy", action="store_true", help="Allow experimental RDNA 2/3 (RX 6000/7000) OverDrive tuning via sysfs")
    parser.add_argument("--ai-python", default=None, help="Python interpreter with ROCm PyTorch for the AI soak (e.g. ~/ComfyUI/venv/bin/python)")
    parser.add_argument("--no-persist", action="store_true", help="Do not install the systemd service")
    parser.add_argument("--no-boost-above-stock", action="store_true", help="Tuned card never boosts above its stock clock")
    parser.add_argument("--vram-only", type=int, metavar="MIN", default=0, help="Tune and test ONLY the VRAM (core/power stay at factory), then MIN minutes VRAM test")
    parser.add_argument("--vram-test", type=int, metavar="MIN", default=0, help="Only test the VRAM at the current settings for MIN minutes (no tuning)")
    parser.add_argument("--check", choices=["stock", "custom"], default=None,
                        help="Stability check without tuning: 'stock' = factory settings, 'custom' = own values (--uv/--vram/--pl)")
    parser.add_argument("--uv", type=int, default=0, help="Voltage offset in mV for --check custom, e.g. -60")
    parser.add_argument("--vram", type=int, default=None, help="Memory clock in MHz for --check custom (empty = factory)")
    parser.add_argument("--pl", type=int, default=0, help="Power limit in percent for --check custom")
    parser.add_argument("--minutes", type=int, default=10, help="Duration of --check in minutes (default 10)")
    parser.add_argument("--list-gpus", action="store_true", help="List detected AMD GPUs (card, PCI bus, type, OverDrive) and exit")
    parser.add_argument("--gpu", default=None, help="Select GPU by DRM card (e.g. card1), PCI slot (0000:03:00.0) or bus (bus:3)")
    parser.add_argument("--ai-pack-install", metavar="GPU_NAME", nargs="?", const="auto", default=None,
                        help="Download the AI test pack (AMD hipBLASLt, ~90 MB, experimental on Linux) and exit")
    parser.add_argument("--ai-pack-remove", action="store_true", help="Delete the AI test pack and exit")
    parser.add_argument("--reset", action="store_true",
                        help="Back to factory: reset voltage, memory clock, power limit and clock cap, remove the boot service, exit")
    args = parser.parse_args()
    if args.list_gpus:
        from linux_sysfs_bridge import list_amd_gpus
        gpus = list_amd_gpus()
        if not gpus:
            print("No AMD GPUs detected.")
            sys.exit(1)
        for g in gpus:
            od = "OverDrive OK" if g["overdrive"] else "no OverDrive"
            print(f"  {g['card']}  |  bus {g['pci_bus']} ({g['pci_slot']})  |  {g['type']:10s}  |  {g['vram_mb']} MB  |  {od}  |  {g['name']}")
        sys.exit(0)
    if args.reset:      # v3.5.17: the Linux counterpart of the app's "Back to factory" button
        ok = True
        try:
            r = RDNA4LinuxSysfsBridge(gpu=args.gpu).reset()
            if isinstance(r, dict) and r.get("error"):
                raise RuntimeError(r["error"])
            print("GPU reset to factory values.")
        except Exception as e:
            ok = False
            print(f"GPU reset failed: {e} (run with sudo?)")
        if os.path.exists(SYSTEMD_SERVICE_PATH):
            try:
                subprocess.run(["systemctl", "disable", "--now", "rdna4-sweetspot.service"], check=False,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                os.remove(SYSTEMD_SERVICE_PATH)
                subprocess.run(["systemctl", "daemon-reload"], check=False)
                print("Boot service rdna4-sweetspot.service removed.")
            except Exception as e:
                ok = False
                print(f"Could not remove the boot service: {e} (run with sudo?)")
        sys.exit(0 if ok else 1)
    if args.ai_pack_install or args.ai_pack_remove:
        import ai_pack
        if args.ai_pack_remove:
            print("AI test pack removed." if ai_pack.remove(WORK_DIR) else "Could not remove the AI test pack.")
            sys.exit(0)
        name = args.ai_pack_install
        if name == "auto":
            b = RDNA4LinuxSysfsBridge(gpu=args.gpu)
            name = b.gpu_name() if b.device else ""
            name = name or os.environ.get("RDNA4_GPU_NAME", "AMD Radeon RX 9070 XT")
        ok, msg = ai_pack.install(WORK_DIR, name, progress=lambda f, s: print(f"\r{int(f * 100):3d} %  {s}" + " " * 8, end="", flush=True))
        print("\n" + ("AI test pack ready: " if ok else "AI test pack failed: ") + msg)
        sys.exit(0 if ok else 1)
    if args.check:
        preset = {"stable": "rock_solid", "standard": "balanced"}.get(args.preset, args.preset)
        t = RDNA4LinuxAutoTuner(safety_mode=preset, persist=False, experimental_legacy=args.experimental_legacy,
                                ai_python=args.ai_python, assume_yes=args.yes, gpu=args.gpu)
        r = t.run_check(args.check, args.uv, args.vram, args.pl, args.minutes)
        sys.exit(0 if r else (2 if r is False else 1))
    if args.vram_test:
        t = RDNA4LinuxAutoTuner(persist=False, gpu=args.gpu)
        extra = ["--pci-bus", str(t.pci_bus)] if t.pci_bus is not None else []
        sys.exit(0 if smart_engine.manual_vram_test(WORK_DIR, args.vram_test, t.log, t.smart_driver_reset_since, extra_args=extra) else 2)
    preset = {"stable": "rock_solid", "standard": "balanced"}.get(args.preset, args.preset)
    goal = {"performance": "gamer"}.get(args.goal, args.goal)
    power_mode = args.power or ("manual" if args.power_limit else "auto")
    t = RDNA4LinuxAutoTuner(safety_mode=preset, power_limit=args.power_limit, log_fan=args.log_fan,
                            ai_python=args.ai_python, persist=not args.no_persist, experimental_legacy=args.experimental_legacy,
                            power_mode=power_mode, goal_mode=goal, use_clock_cap=args.clock_cap and not args.no_clock_cap,
                            smart_mode=not args.classic, assume_yes=args.yes, boost_limit_stock=args.no_boost_above_stock,
                            vram_only_min=args.vram_only, gpu=args.gpu)
    try:
        t.run()
    except KeyboardInterrupt:
        raise
    except Exception:
        # v3.5.11 (Reddit, tsoltan): never leave the last TEST value applied after a crash
        import traceback
        t.log(f"[FATAL CRASH]\n{traceback.format_exc()}")
        try:
            res = t.bridge.reset()
            t.log("[!] Could not reset the card – reset it manually." if isinstance(res, dict) and "error" in res
                  else "Card reset to factory values after the crash – nothing from this run is applied.")
        except Exception:
            t.log("[!] Could not reset the card – reset it manually.")
        sys.exit(1)
