"""Smart search engine of the RX 7000 Sweet-Spot Tuner (Windows, autotuner.py).

Idea in one sentence: instead of waiting for a crash, the native test tool `rdna3_stress` counts WRONG RESULTS
(mirror-verified compute, hardware ray tracing and VRAM patterns). The first wrong bit marks the edge, so the search is
fast and precise, and the final values are proven with zero errors under every load pattern.
Since engine 1.1 the screen also runs FP16 matrix chains (WMMA matrix cores when the driver offers them) at partial
load and after load jumps – the pattern that AI / video work stresses first.

Search order (coordinate search – each value is found where the others are already close to final):
  0. Self-check at factory settings (the test itself must be error-free on this system).
  1. Boost-clock cap (Stable/Standard): trims the highest light-load boost bin, where undervolts fail in games.
  2. Core voltage: staircase (20 mV) until the first error, then bisection to 2 mV.
  3. VRAM clock: 25 MHz steps (pattern errors + bandwidth knee), then 5 MHz bisection.
  4. Power limit: goal-aware search (existing auto_power_limit of each platform).
  5. Core voltage refined at the final VRAM clock + power limit, 2 mV steps.
  6. Preset reserve, then hardening: optional AI soak first (fail-fast), full suite (hot) x N, cold boost test.
     Any error -> back off and repeat. Budget exhausted -> NOT STABLE (factory values, nothing persisted).

The platform object (`p`) supplies the hardware access; see REQUIRED_PLATFORM_METHODS below.
"""
import json
import os
import subprocess
import threading
import time

ENGINE_VERSION = "1.8"   # bump whenever the screen changes: card-profile hints are only reused with the same version

# Platform contract – autotuner.py implements these:
REQUIRED_PLATFORM_METHODS = (
    "log",                  # log(msg)
    "smart_apply",          # smart_apply(uv_mv, vram_mhz|None, clock_cap|None) -> bool  (power limit is kept by the platform)
    "smart_reset",          # smart_reset() -> factory values, then the platform re-applies its power limit if any
    "smart_status",         # smart_status() -> {"power_w", "gpu_mhz", "hotspot_c"} (missing keys allowed)
    "smart_driver_reset_since",  # smart_driver_reset_since(epoch_seconds) -> bool (TDR / amdgpu GPU reset seen)
    "smart_clock_cap_info",  # -> {"supported": bool, "mode": "absolute", "min", "max", "default"} or {}  (max clock in MHz; absolute only)
    "smart_set_power",      # smart_set_power(pct) -> bool; the platform remembers it and re-applies it after resets
    "smart_measure",        # smart_measure(seconds) -> {"ok", "gflops", "power_w", "clock_mhz"} under a realistic 3D-like cross load
    "smart_ai_soak",        # smart_ai_soak(seconds) -> ("pass"|"fail"|"skip"|"thermal", text)
    "smart_cooldown",       # smart_cooldown(target_c, max_wait_s) – idle until the hotspot is below target_c
    "smart_progress",       # smart_progress(remaining_s, stage) – remaining time of the whole engine run (for a smooth bar)
)
# Optional: smart_power_range() -> (min %, max %) of the power limit the driver reports for this card.

# Power-limit range of the RX 7000 series, from reviews: -10 % is the lowest minimum found on any model; +15 % is the
# maximum on most (RX 7800 XT, 7700 XT, 7900 GRE / XT / XTX), RX 7600 +12 %, RX 7600 XT boards +20 %. The tuner only uses
# power limits inside this range AND the card's driver range.
RDNA3_PL_RANGE = (-10, 20)


def rdna3_pl_range(lo, hi):
    """The part of a driver power-limit range (min %, max %) inside RDNA3_PL_RANGE; (0, 0) = leave the power limit alone
    when the two do not overlap around the factory value 0 %."""
    lo, hi = max(RDNA3_PL_RANGE[0], int(lo)), min(RDNA3_PL_RANGE[1], int(hi))
    return (lo, hi) if lo <= 0 <= hi else (0, 0)


# Preset tuning of the engine. Keys match SAFETY_PROFILES ("rock_solid" is shown as "Stable").
PRESETS = {
    "rock_solid": {"label": "Stable", "screen_s": 12, "confirm_s": 240, "confirm_runs": 2, "uv_guard": 20,
                   "vram_guard": 50, "vram_fill": 90, "vram_soak_min": 3, "preheat_s": 120, "clock_cap": -100, "cold_boost_s": 20, "ai_s": 120,
                   "rounds": 8, "backoff_mv": 6, "refine_step": 2, "desktop_s": 120},
    "balanced": {"label": "Standard", "screen_s": 9, "confirm_s": 120, "confirm_runs": 1, "uv_guard": 12,
                 "vram_guard": 25, "vram_fill": 85, "vram_soak_min": 2, "preheat_s": 90, "clock_cap": -50, "cold_boost_s": 15, "ai_s": 60,
                 "rounds": 8, "backoff_mv": 5, "refine_step": 2, "desktop_s": 60},
    "aggressive": {"label": "Aggressive", "screen_s": 7, "confirm_s": 60, "confirm_runs": 1, "uv_guard": 5,
                   "vram_guard": 10, "vram_fill": 80, "vram_soak_min": 1, "preheat_s": 60, "clock_cap": 0, "cold_boost_s": 10, "ai_s": 0,
                   "rounds": 6, "backoff_mv": 4, "refine_step": 2, "desktop_s": 30},
}
MAX_HOTSPOT_C = 94.0
# v3.5.8 "hot testing" (owner 23:22: components must be hot for the whole test, zero VRAM errors for users). Real log
# 23:03: the VRAM steps ran at ~45 W with a cold card, and the warm bandwidth then fell 665 -> 656 GB/s at the edge
# found cold. Every phase is now preheated to the thermal plateau and the VRAM test heats continuously (rdna3_stress 1.8).
PREHEAT_PLATEAU_C = 1.0      # rise per 10 s chunk below this = plateau reached
PREHEAT_HOT_C = 86.0         # or the hotspot is already this hot
VRAM_STEP_S = 8              # VRAM search step (was 5 s): long enough for a hot, settled bandwidth number
VRAM_STEP_MHZ = 25          # VRAM search coarse step; a hang while switching memory clocks is stored one step lower
VRAM_SOAK_DROP_PCT = 1.0     # hot VRAM soak: a bandwidth drop above this = GDDR error-correction retries -> lower clock
STAIR_MV = 20
# Finding (v3.5.20): a computer restart a few minutes into a run was traced to the VRAM step:
# the 8 s VRAM step at an extreme memory clock took 75 s and returned 1,812,326 wrong results, all counted
# in the graphics heater (which reads its data from the same VRAM). The engine took that as "core voltage x memory clock"
# and bisected right next to it (2803 MHz) -> Windows rebooted. A count this large or a test that stalls is a collapse of
# the memory / driver, never a marginal undervolt: reset at once, no probing next to it, remember it as unsafe.
COLLAPSE_ERRORS = 10000      # wrong results in one test from which on it counts as a collapse
STALL_FACTOR = 3.0           # a test running longer than 3x its length + 20 s = the GPU stalled
# v3.5.21 (Reddit, AriGrandeisQT, v3.5.20 log 2026-11-30 20:15: the whole PC restarted at the -40 mV step, the same card
# had run clean down to -135 mV the day before; his v3.5.19 run with memory OC off then ended at 0 mV): a restart that
# close to the factory voltage is not an undervolt edge – it points to the power supply (protection trips on the test's
# load jumps) or the system. Before, every such restart became a permanent "voltage search stops at X+10 mV" in
# card_profile.json, and a few random restarts ratcheted the result towards 0 mV.
HANG_UV_MIN_MV = -45         # restarts at -44 mV or milder (e.g. the -20 / -40 mV staircase steps) are not stored as a voltage edge
GRID_MARGIN_MV = 20         # mV added to the (negative) voltage edge, i.e. moved towards 0 mV, while the power-limit / max-clock grid is measured
# v4.1 (owner's RX 7800 XT, Steel Nomad / Cyberpunk 2077 2026-12-07): the GFLOPS probe measured -0.3 % at -10 % power limit,
# the games lost 2.4-3.5 %; +5 % gave +1.2 % in Steel Nomad. The probe runs from registers at the boost-clock cap (2698 MHz,
# 208 W after the undervolt) – blind to the power limit and to the memory timings. rdna3_stress --test perf (fixed game-like
# frame: graphics + async FP16 matrix on the power limit, random memory reads, streaming reads) now runs at every goal-grid
# point and in the factory-vs-tuned comparison, next to the GFLOPS probe. Since 2026-12-08 the goal optimizer DECIDES by
# it (power limit and max clock); the GFLOPS reading is still taken and logged. False = GFLOPS only, no perf test.
PERF_GOAL = True
PERF_S = 14                 # perf test length per point (incl. warm-up)
PERF_WARMUP_S = 4           # the card is already hot from the GFLOPS reading just before
FT_RESET_SETTLE_S = 4.0     # pause after the factory reset before the Fast Timing diagnosis re-applies values (see vram_reference_retry)


def stage_estimates(cfg, vram_oc, power_mode):
    """Seconds per stage (preset durations + ~4 s per tool call for start-up, calibration and telemetry)."""
    c, o = cfg, 4.0
    return {"selfcheck": 20 + o + 6 + o + (30 if c["ai_s"] else 0),
            "clock_cap": 2,
            "voltage": c["preheat_s"] * 0.6 + 8 * (c["screen_s"] + o) + 3 * c["screen_s"] + o,
            "vram": (c["preheat_s"] * 0.6 + 13 * (VRAM_STEP_S + o) + 2 * (20 + o) + c["vram_soak_min"] * 64) if vram_oc else 0,
            "power": ((20 + 10 * (2 * 6 + 3)) + (10 * (PERF_S + o) if PERF_GOAL else 0)) if power_mode == "auto" else 0,    # v3.5.12 goal optimizer: ~8 grid + 2 refine points (+ perf test each)
            "refine": 5 * (c["screen_s"] + o) + 3 * c["screen_s"] + o + (25 if c["ai_s"] else 0),
            "harden": c["preheat_s"] * 0.3 + c["confirm_runs"] * (c["confirm_s"] + 5) + 15 + c["cold_boost_s"] + c["desktop_s"] + o + (c["ai_s"] + 10 + 40 if c["ai_s"] else 0)}   # + AI probe (15-60 s)


def estimate_seconds(safety_mode, vram_oc=True, power_mode="off"):
    return sum(stage_estimates(PRESETS.get(safety_mode, PRESETS["balanced"]), vram_oc, power_mode).values())


def tool_path(work_dir):
    for ext in (".exe", ".bat"):      # .bat: the offline simulator's wrapper around fake_stress.py
        p = os.path.join(work_dir, "rdna3_stress" + ext)
        if os.path.isfile(p):
            return p
    return None


def manual_vram_test(work_dir, minutes, log, reset_since=None, stop=None, fill=85, strict_bw=False, extra_args=None):
    """Manual VRAM test (Reddit request): only the VRAM pattern test at the CURRENT settings, for a chosen time, in
    1-minute blocks. Reports pattern errors, driver resets and the GPU-timed bandwidth per minute – a falling bandwidth
    means GDDR6 error correction (retries) or memory retraining, which also causes the big transients that end in
    driver timeouts. Settings are not changed. Returns True if clean."""
    tool = tool_path(work_dir)
    if not tool:
        log("[X] rdna3_stress not found next to the program – run Build_Windows.bat.")
        return False
    minutes = max(1, int(minutes))
    log(f"VRAM test: {minutes} min at the current settings, {fill} % of the free VRAM, pattern test + GPU-timed bandwidth per minute...")
    t0, bws, ok = time.time(), [], True
    for m in range(1, minutes + 1):
        if stop is not None and stop.is_set():
            log("Stopped."); break
        try:
            cmd = [tool, "--test", "vram", "--seconds", "60", "--fill", str(fill), "--quiet"] + [str(a) for a in (extra_args or [])]
            p = subprocess.run(cmd, capture_output=True, text=True, timeout=200,
                               creationflags=0x08000000 if os.name == "nt" else 0)
            d = json.loads((p.stdout.strip().splitlines() or ["{}"])[-1])
        except Exception as e:
            log(f"[X] Minute {m}: test did not finish ({e}) – driver hang/reset = VRAM or voltage unstable."); ok = False; break
        bw, err = float(d.get("vram_gbps") or 0), int(d.get("errors") or 0)
        if bw:
            bws.append(bw)
        drop = (bws[0] - bw) / bws[0] * 100 if bws and bw else 0.0
        log(f"Minute {m}/{minutes}: {'[X] ' + str(err) + ' pattern errors' if err else 'no errors'} | {bw:.1f} GB/s"
            + (f" ({-drop:+.1f} % vs. minute 1)" if m > 1 and bw else "") + (f" | PCIe errors {d.get('pcie_errors')}" if d.get("pcie_errors") else ""))
        if err or d.get("device_lost") or d.get("hang"):
            ok = False; break
        if reset_since is not None:
            try:
                if reset_since(t0):
                    log("[X] Windows logged a GPU driver reset during the test."); ok = False; break
            except Exception:
                pass
    if bws and ok:
        spread = (max(bws) - min(bws)) / max(bws) * 100
        if strict_bw and (bws[0] - min(bws)) / bws[0] * 100 > VRAM_SOAK_DROP_PCT:
            log(f"[X] Bandwidth fell by {(bws[0] - min(bws)) / bws[0] * 100:.1f} % while the memory got hot – GDDR6 error-correction "
                "retries (the data was repaired, but this is the edge where games stutter and drivers time out).")
            ok = False
        elif (bws[0] - min(bws)) / bws[0] * 100 > 1.5:
            log(f"[!] Bandwidth fell by {(bws[0] - min(bws)) / bws[0] * 100:.1f} % during the test (no wrong data) – typical for GDDR6 "
                "error-correction retries or retraining when the memory gets warm. Lower the VRAM clock by 25 MHz and test again.")
        else:
            log(f"[OK] VRAM clean for {len(bws)} min, bandwidth stable ({min(bws):.1f}–{max(bws):.1f} GB/s, spread {spread:.1f} %).")
    return ok


# The reserves below (AI edge, no-AI extras) are provisional for RX 7000: recalibrate from owner logs.
# Reserve after a MEASURED AI edge (ROCm probe found the first error and the first clean value): small, because the
# edge is known. Without the AI probe the native tests miss the HIP-only weak spot (finding: native tests clean
# far below the voltage at which a PyTorch 768 matmul already returns wrong results) -> a larger extra reserve when the native
# search hits the preset floor without any error. Owner rule: Stable must never be unstable.
AI_EDGE_RESERVE_MV = {"rock_solid": 10, "balanced": 5, "aggressive": 0}
NO_AI_EXTRA_MV = {"rock_solid": 35, "balanced": 25, "aggressive": 10}
# Log 2026-11-23 15:37: FP16 matrix pack edge -94 mV, AI probe FAIL at -82 (= pack edge + 12 reserve), PASS at -77 / -72;
# the native diag at -82 did not see it. Without an AI judge the pack edge needs this much more than the preset reserve.
# Finding (v3.5.17): a game failed at the FP16 matrix edge + 12 + 12 mV while a shallower setting was game-stable.
# Without an AI judge the game edge can sit >24 mV above the pack edge -> doubled (provisional, collect logs).
NO_AI_PACK_EXTRA_MV = {"rock_solid": 36, "balanced": 24, "aggressive": 12}   # owner 21:44: +25 Standard until the graphics test (rdna3_stress gfx) is validated – Reddit game crashes on v3.4.8
# RDNA 3 game reserve. On RDNA 3 the voltage setting is a maximum voltage that shifts the WHOLE voltage/frequency curve
# (AMD DH3-020: 1150 -> 1125 mV = -25 mV on the entire curve), so idle, desktop, video and capped / variable game loads lose
# voltage too. Full-load tests (TechPowerUp RX 7800 XT review: 850-970 mV minimums in short benchmarks, TechPowerUp adds 50 mV
# itself) do not see that: overclock.net 7800 XT owners report 1080 mV daily-stable, 1025 / 1050 mV crashing Halo and Remnant 2
# while passing Time Spy; r/AMDHelp: Warframe capped at 144 fps needed 1125 mV, driver timeouts in menus / Alt-Tab.
# Applied on top of every other reserve, after the AI edge probe. Provisional: recalibrate from owner logs.
RDNA3_GAME_RESERVE_MV = {"rock_solid": 10, "balanced": 15, "aggressive": 5}


def game_reserve_mv(mode, gpu_name=None):
    """Extra core-voltage reserve in mV for light / variable game loads, per preset (gpu_name is accepted and ignored)."""
    return RDNA3_GAME_RESERVE_MV.get(mode, 15)


class SmartEngine:
    def __init__(self, platform, work_dir, safety_mode, vram_oc=True, use_clock_cap=True,
                 base_vram=2500, vram_max_offset=300, uv_floor=-125, gpu_name="GPU",
                 power_mode="off", goal_cfg=None, manual_power=0, pci_bus=None):
        missing = [m for m in REQUIRED_PLATFORM_METHODS if not hasattr(platform, m)]
        if missing:
            raise RuntimeError("platform lacks " + ", ".join(missing))
        self.p = platform
        self.work_dir = work_dir
        self.tool = tool_path(work_dir)
        self.cfg = dict(PRESETS.get(safety_mode, PRESETS["balanced"]))
        self.mode = safety_mode
        self.vram_oc = vram_oc
        self.use_clock_cap = use_clock_cap
        self.base_vram = int(base_vram)
        self.vram_max = int(base_vram) + int(vram_max_offset)
        self.uv_floor = int(uv_floor)
        self.gpu_name = gpu_name
        raw_bus = pci_bus if pci_bus is not None else getattr(platform, "pci_bus", None)
        try:
            self.pci_bus = int(raw_bus) if raw_bus is not None and int(raw_bus) >= 0 else None
        except Exception:
            self.pci_bus = None
        self.rt_ok = True
        self.mat_args = []           # [] = matrix cores if available, ["--mat-f16"] or ["--no-mat"] after a factory failure
        self.mat_mode = "?"
        self.diag_left = 2           # AI-soak failures that get a native cross-check (is rdna3_stress blind there?)
        self.uv = 0
        self.vram = int(base_vram)
        self.cap = None              # value passed to the bridge (offset or absolute), None = driver default
        self.cap_mhz = 0             # cap expressed as offset for the log
        self.stop = getattr(platform, "stop_event", None)
        self.profile_file = os.path.join(work_dir, "card_profile.json")
        self.result = {}
        self.power_mode = power_mode
        self.goal = goal_cfg or {"label": "Balanced", "pl_mode": "down", "pl_max_pct": 0, "pl_floor_pct": -10, "pl_max_loss": 0.01}
        self.power = int(manual_power) if power_mode == "manual" else 0
        self.pl_result = None
        self._pl_now = self.power    # power limit (%) currently applied by the engine (for the restart marker)
        self.pl_ceiling = 999        # highest power limit (%) the grid may use (lowered by hang_guard after a restart)
        self.clk_ceiling = 9999      # highest max-clock offset (MHz) the grid may use (lowered by hang_guard)

    # ------------------------------------------------------------------------------------------ progress
    # The bar must run smoothly and end exactly at the end. The engine therefore keeps a time plan: every stage has
    # an estimate (from the preset durations + measured tool overhead); remaining = future stages + what is left of
    # the current one. The UI interpolates elapsed / (elapsed + remaining) every 100 ms and never moves backwards.
    def plan(self):
        est = stage_estimates(self.cfg, self.vram_oc, self.power_mode)
        self.stages = ["selfcheck", "clock_cap", "voltage", "vram", "power", "refine", "harden"]
        self.est = est
        self.stage = None
        self.stage_t0 = time.time()

    def enter(self, stage, extra_s=0.0):
        self.stage = stage
        self.stage_t0 = time.time()
        if extra_s:
            self.est[stage] = self.est.get(stage, 0) + extra_s
        self.report()

    def remaining(self):
        if not getattr(self, "stages", None):
            return 0.0
        rem, after = 0.0, self.stage is None
        for s in self.stages:
            if after:
                rem += self.est.get(s, 0)
            elif s == self.stage:
                spent = time.time() - self.stage_t0
                est = self.est.get(s, 0)
                # v3.5.9: a stage that overruns its estimate (retries, back-off) keeps a moving rest instead of 0
                rem += max(est - spent, 0.25 * spent)      # continuous: from 80 % of the estimate on, +25 % of the time spent
                after = True
        return rem

    def report(self):
        try:
            self.p.smart_progress(self.remaining(), self.stage or "")
        except Exception:
            pass

    # ------------------------------------------------------------------------------------------ helpers
    def stopped(self):
        return bool(self.stop is not None and self.stop.is_set())

    def log(self, msg):
        self.p.log(msg)

    def _probe_marker(self, test):
        return {"uv": int(self.uv or 0), "vram": int(self.vram or 0) if self.vram_oc else 0,
                "ft": int(getattr(self.p, "ft", 0) or 0) if self.vram_oc else 0,
                "pl": int(self._pl_now or 0), "clk": int(self.cap_mhz or 0), "stage": getattr(self, "stage", None) or "",
                "auto": self.power_mode == "auto",
                "test": test, "t": time.strftime("%Y-%m-%d %H:%M"), "ts": int(time.time())}

    def _needs_marker(self):
        return bool((self.vram_oc and self.vram and self.vram > self.base_vram) or (self.uv or 0) < 0
                    or int(self._pl_now or 0) > 0 or int(self.cap_mhz or 0) > 0)

    def apply(self, uv=None, vram=None):
        if uv is not None:
            self.uv = int(uv)
        if vram is not None:
            self.vram = int(vram)
        # v3.5.20: the crash in AriGrandeisQT's log came AFTER a test had ended (its marker already removed) – mark the
        # values from the moment they are applied, run() replaces / removes the marker, search() removes a leftover one.
        if self._needs_marker():
            self.save_profile(probe=self._probe_marker("applied (between tests)"))
        return self.p.smart_apply(self.uv, self.vram if self.vram_oc else None, self.cap)

    def run(self, test, seconds, extra=None, label=None, hot=True):
        """v3.5.12 (Reddit, Fphreaky: "screen goes blank and only a restart salvages things" at the first memory step past
        the edge): some cards do not report wrong results past their memory / voltage edge – the driver dies and Windows
        cannot recover (black screen, reboot). Then the next run hung at exactly the same step again. A marker with the
        values under test is written to the card profile before every test and removed after it; a marker left over at
        the next start = that test killed the system (see hang_guard()). The marker also carries the power limit, max clock
        and stage, so a restart at a raised power limit / clock is not blamed on the voltage or the memory."""
        mark = self._needs_marker()
        if mark:
            self.save_profile(probe=self._probe_marker(test))
        try:
            return self._run(test, seconds, extra, label, hot)
        finally:
            if mark:
                self.save_profile(probe=None)

    def hang_guard(self):
        """Previous run ended INSIDE a test (black screen / hard hang / power-off): stay clear of that value for good –
        unless the value was so close to factory that it cannot be the undervolt (v3.5.21, see HANG_UV_MIN_MV)."""
        prof = self.load_profile()
        pr = prof.get("probe")
        hang = dict(prof.get("hang") or {})
        if pr:
            v, u = int(pr.get("vram") or 0), int(pr.get("uv") or 0)
            auto = bool(pr.get("auto"))  # old markers without the key count as not auto
            pl, clk, stg = (int(pr.get("pl") or 0), int(pr.get("clk") or 0), str(pr.get("stage") or "")) if auto else (0, 0, "")
            self.log(f"[!] The last tuning run ended in the middle of a test ({pr.get('test')} at {u} mV | {v or 'factory'} MHz, "
                     f"{pr.get('t')}) – the PC restarted, hung or went black.")
            why = ""
            info = getattr(self.p, "smart_crash_info", None)
            if info and pr.get("ts"):
                try:
                    why = info(int(pr["ts"])) or ""
                except Exception:
                    why = ""
            if why:
                self.log(f"    -> Windows event log: {why}")
            restarts = int(prof.get("restarts") or 0) + 1
            why_l = why.lower()
            action = ""
            if "cpu machine-check" in why_l and "watchdog timeout" not in why_l:
                action = "not stored as a GPU limit (CPU fault)"
                self.log("    -> NOT stored as a GPU limit: Windows logged a CPU machine-check error – the processor crashed, not "
                         "the graphics card. Check the BIOS (PBO / Curve Optimizer, memory overclock DOCP / EXPO) and CPU "
                         "temperatures, and test the CPU alone (OCCT, y-cruncher); GPU results are unreliable until it is stable.")
            elif (pl > 0 or clk > 0) and "hardware error" not in why_l and (stg == "power" or "sudden power-off" in why_l):
                if pl > 0:
                    hang["pl"] = min(int(hang.get("pl") or 999), pl)
                if clk > 0:
                    hang["clk"] = min(int(hang.get("clk") or 9999), clk)
                action = f"stored as power-limit / clock ceiling (+{pl} % / +{clk} MHz)"
                self.log(f"    -> restart at +{pl} % power limit / +{clk} MHz max clock: stored as a power-limit / clock ceiling "
                         "(load-jump power peaks or PSU protection), not as a voltage or memory limit.")
            elif v and v > self.base_vram:
                if stg == "vram" and str(pr.get("test") or "").startswith("applied"):
                    # v4 (owner's RX 7800 XT, 4 runs): the system hung WHILE switching to 2638-2713 MHz (memory training),
                    # never in a pattern test, and the same clocks passed in other runs – the switch into the top range is
                    # what fails, at random. One extra step below keeps the search out of that range.
                    v -= VRAM_STEP_MHZ
                    self.log(f"    -> the hang came while switching the memory clock (memory training), not during a test: "
                             f"memory clocks from {v} MHz up are now treated as unsafe on this card.")
                else:
                    self.log("    -> this memory clock is now treated as unsafe on this card.")
                hang["vram"] = min(int(hang.get("vram") or 99999), v)
                action = f"memory clocks from {v} MHz up treated as unsafe"
            elif u <= HANG_UV_MIN_MV:
                hang["uv"] = max(int(hang.get("uv") or -999), u)
                action = f"{u} mV treated as unsafe"
                self.log("    -> this voltage is now treated as unsafe on this card.")
            else:
                action = f"not stored as a voltage limit ({u} mV is too close to factory)"
                self.log(f"    -> NOT stored as a voltage limit: {u} mV is too close to the factory voltage to be the undervolt "
                         "(a too-deep undervolt shows up as wrong results, not as a restart at a mild offset). A sudden "
                         "restart here usually means the power supply switched off on the test's fast load jumps (its "
                         "over-current protection), or the system itself is not stable. Check: More options -> Stability "
                         "check -> Factory; if the PC restarts there too, it is not the tuning.")
            if restarts >= 2 and "watchdog timeout" not in why_l:    # a watchdog hang names its own cause (the GPU step)
                self.log(f"[!] This PC has restarted {restarts}x during tuning runs. Repeated restarts at different steps point to "
                         "the power supply (wattage / quality, one cable per 8-pin / 12V-2x6 connector, no daisy chain) or a "
                         "system problem, not to the GPU values.")
            self.save_profile(probe=None, hang=hang, restarts=restarts)
            self._append_crash_log(pr, why, action)
        if hang.get("uv") and int(hang["uv"]) > HANG_UV_MIN_MV:
            # v3.5.21: older versions stored every restart as a voltage limit – a mild one is dropped again
            self.log(f"    -> dropped the stored voltage limit {hang['uv']} mV from an earlier restart (too close to the factory "
                     "voltage to be the undervolt – it would hold the result near 0 mV).")
            hang.pop("uv", None)
            self.save_profile(hang=hang)
        if hang.get("vram"):
            cap = int(hang["vram"]) - 25
            if cap < self.vram_max:
                self.vram_max = max(self.base_vram, cap)
                self.log(f"    -> memory search stops at {self.vram_max} MHz ({hang['vram']} MHz hung or collapsed on this card before; "
                         "delete card_profile.json to forget it).")
        if hang.get("uv"):
            floor = min(0, int(hang["uv"]) + 10)
            if floor > self.uv_floor:
                self.uv_floor = floor
                self.log(f"    -> voltage search stops at {self.uv_floor} mV ({hang['uv']} mV hung this system before; "
                         "delete card_profile.json to forget it).")
        if hang.get("pl"):
            self.pl_ceiling = int(hang["pl"]) - 5
            self.log(f"    -> power-limit search stays at or below {self.pl_ceiling:+d} % (delete card_profile.json to forget it).")
        if hang.get("clk"):
            self.clk_ceiling = int(hang["clk"]) - 100
            self.log(f"    -> max-clock search stays at or below {self.clk_ceiling:+d} MHz (delete card_profile.json to forget it).")

    def _append_crash_log(self, pr, why, action):
        """v4.1: every restart found by hang_guard becomes a row in docs/CRASH_LOG.md (newest first), so the cause of each
        crash stays on record for people and for coding agents (see AGENTS.md). Never fails the run."""
        why_l = why.lower()
        if "watchdog timeout" in why_l:
            cause = "GPU hang (CPU core watchdog timeout)"
        elif "cpu machine-check" in why_l:
            cause = "CPU machine-check fault"
        elif "blue screen" in why_l:
            cause = "blue screen"
        elif "sudden power-off" in why_l:
            cause = "hard reset without blue screen (system hang or power supply)"
        else:
            cause = "unknown"
        mv = int(pr.get("vram") or 0)
        ran = (f"{pr.get('test') or '?'} (stage {pr.get('stage') or '?'}) at {int(pr.get('uv') or 0)} mV, VRAM "
               f"{f'{mv} MHz' if mv else 'factory'}{', Fast Timing' if pr.get('ft') else ''}, power limit "
               f"{int(pr.get('pl') or 0):+d} %, max clock {int(pr.get('clk') or 0):+d} MHz")
        cells = [f"after {pr.get('t') or '?'} (tuner entry; exact time: the shutdown time in the next column)",
                 why or "no event found", ran, cause,
                 action or "–"]
        row = "| " + " | ".join(c.replace("|", "/").replace("\n", " ") for c in cells) + " |\n"
        path = os.path.join(self.work_dir, "docs", "CRASH_LOG.md")
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            lines = open(path, encoding="utf-8").readlines() if os.path.isfile(path) else []
            sep = next((i for i, l in enumerate(lines) if l.startswith("|---")), None)
            if sep is None:
                lines += ["# Crash log\n", "\n",
                          "One row per unexpected reboot, black screen or driver reset. Rows marked \"tuner entry\" were added "
                          "by the tuner when it found that its previous run had ended in the middle of a test.\n", "\n",
                          "| Crash time | Decoded events | What ran at that moment | Cause | Fix / rule |\n",
                          "|---|---|---|---|---|\n"]
                sep = len(lines) - 1
            lines.insert(sep + 1, row)
            with open(path, "w", encoding="utf-8", newline="\n") as f:
                f.writelines(lines)
            self.log(f"    -> recorded in {path}")
        except OSError as e:
            self.log(f"    -> could not write the crash log ({e}).")

    def _run(self, test, seconds, extra=None, label=None, hot=True, tail_s=None):
        """Run rdna3_stress and watch the GPU meanwhile. Returns a dict with 'verdict':
        pass | fail (wrong results) | crash (device lost / hang / driver reset) | thermal | unusable.
        tail_s: also average power and clock over only the last tail_s seconds before the tool ended ('pwr_tail',
        'clk_tail') – the measuring windows of --test perf, without start-up and warm-up."""
        args = [self.tool, "--test", test, "--seconds", f"{seconds:g}", "--quiet"]
        if self.pci_bus is not None:
            args += ["--pci-bus", str(self.pci_bus)]
            if self.gpu_name and self.gpu_name not in ("GPU", "SIM"):
                args += ["--gpu-name", str(self.gpu_name)]
        if not self.rt_ok:
            args.append("--no-rt")
        args += self.mat_args
        if hot and test not in ("boost", "info"):        # v3.5.8: heat DURING the test, not only before (rdna3_stress --hot)
            args.append("--hot")
        args += [str(a) for a in (extra or [])]
        flags = 0x08000000 if os.name == "nt" else 0      # CREATE_NO_WINDOW
        t0 = time.time()
        tele = {"pwr": [], "clk": [], "hot": 0.0, "hots": [], "tp": []}
        # perf test: board power every 100 ms from one long-running bridge process (optional platform method); the
        # status polling below gives ~1 reading per second – too few for close goal-grid points (±5 W, 2026-12-08)
        trace = self.p.smart_power_trace(seconds + 30, 100) if tail_s and hasattr(self.p, "smart_power_trace") else None
        try:
            proc = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, creationflags=flags)
        except Exception as e:
            if trace:
                trace()
            return {"verdict": "unusable", "note": f"cannot start rdna3_stress: {e}"}
        out = {"text": "", "eof": None}

        def read_out():
            out["text"] = proc.stdout.read()
            out["eof"] = time.time()               # the tool's stdout closed = it ended (the poll loop is up to ~1.5 s late)
        reader = threading.Thread(target=read_out, daemon=True)
        reader.start()
        thermal = False
        hot_hits = 0
        limit = seconds + 90
        while proc.poll() is None:
            if self.stopped():
                proc.kill()
                if trace:
                    trace()
                return {"verdict": "aborted"}
            if time.time() - t0 > limit:
                proc.kill()
                break
            s = self.p.smart_status() or {}
            if s.get("power_w"):
                tele["pwr"].append(float(s["power_w"]))
            if s.get("gpu_mhz"):
                tele["clk"].append(int(s["gpu_mhz"]))
            if s.get("power_w") and s.get("gpu_mhz"):
                tele["tp"].append((time.time(), float(s["power_w"]), int(s["gpu_mhz"])))
            hot = float(s.get("hotspot_c") or 0)
            tele["hot"] = max(tele["hot"], hot)
            if hot:
                tele["hots"].append(hot)
            self.report()
            # v3.5.14: two readings in a row (~0.6 s apart) – one bogus sensor spike must not stop a test
            hot_hits = hot_hits + 1 if hot >= MAX_HOTSPOT_C else 0
            if hot_hits >= 2:
                thermal = True
                proc.kill()
                break
            time.sleep(0.6)
        reader.join(timeout=5)
        t_end = out["eof"] or time.time()
        res = {}
        for line in (out["text"] or "").splitlines():
            line = line.strip()
            if line.startswith("{"):
                try:
                    res = json.loads(line)
                except ValueError:
                    pass
        rc = proc.returncode
        res["rc"] = rc
        res["pwr_avg"] = round(sum(tele["pwr"]) / len(tele["pwr"]), 1) if tele["pwr"] else 0
        res["clk_max"] = max(tele["clk"]) if tele["clk"] else 0
        res["clk_avg"] = round(sum(tele["clk"]) / len(tele["clk"])) if tele["clk"] else 0
        res["hot_max"] = tele["hot"]
        res["hot_avg"] = round(sum(tele["hots"]) / len(tele["hots"])) if tele["hots"] else 0
        if tail_s:
            samples = trace() if trace else []
            if len(samples) < 20:                     # no / broken trace: the status readings
                samples = tele["tp"]
            tail = [(p, c) for t, p, c in samples if t_end - float(tail_s) <= t <= t_end]
            if tail:
                res["pwr_tail"] = round(sum(p for p, _ in tail) / len(tail), 1)
                res["clk_tail"] = round(sum(c for _, c in tail) / len(tail))
                res["tail_n"] = len(tail)
        reset_seen = self.p.smart_driver_reset_since(t0 - 2)
        res["elapsed"] = round(time.time() - t0, 1)
        if thermal:
            res["verdict"] = "thermal"
            res["note"] = f"hotspot {tele['hot']:.0f} °C, limit {MAX_HOTSPOT_C:.0f} °C"
        elif rc == 0 and res.get("ok") and not reset_seen:
            res["verdict"] = "pass"
        elif rc == 2:
            res["verdict"] = "fail"
        elif rc == 3:
            res["verdict"] = "unusable"
        else:
            res["verdict"] = "crash"
            res.setdefault("note", "driver reset" if reset_seen else (
                "no JSON output (exit 0)" if rc == 0 else f"tool ended unexpectedly (exit {rc})"
            ))
        if res["verdict"] == "fail" and reset_seen:
            # v3.5.20: wrong results AND a driver reset – before, this stayed "fail" and the card was not reset
            res["verdict"] = "crash"
            res["note"] = f"{res.get('errors', '?')} wrong results + driver reset"
        if res["verdict"] == "fail":
            stalled = res["elapsed"] > seconds * STALL_FACTOR + 20
            if int(res.get("errors") or 0) >= COLLAPSE_ERRORS or stalled:
                res["collapse"] = True
                res["note"] = (f"collapse: {res.get('errors', '?')} wrong results"
                               + (f", the {seconds:g} s test took {res['elapsed']:.0f} s" if stalled else ""))
        if res["verdict"] == "crash" or res.get("collapse"):
            self.p.smart_reset()
            time.sleep(3.0)
            if res.get("collapse") and self.vram_oc and self.vram and self.vram > self.base_vram:
                self.apply(self.uv, self.base_vram)   # never sit on a collapsed memory clock – the caller applies the next value
            else:
                self.apply()
        return res

    def short(self, r):
        v = r.get("verdict")
        if v == "pass":
            extra = f" | {r['vram_gbps']:.1f} GB/s" if r.get("vram_gbps") else ""
            hot = f" | hotspot {r['hot_avg']}-{r.get('hot_max', 0):.0f} °C" if r.get("hot_avg") else ""
            return f"0 errors{extra} | peak {r.get('clk_max', 0)} MHz | {r.get('pwr_avg', 0)} W{hot}"
        if v == "fail":
            bad = ", ".join(f"{k} {n}" for k, n in (r.get("parts") or {}).items() if n)
            return (f"{r.get('errors', '?')} wrong results ({bad or r.get('first_error', '')})"
                    + (f" – {r['note']}" if r.get("collapse") else ""))
        return f"{v}: {r.get('note', '')}"

    def _perf_run(self):
        """One perf test (rdna3_stress --test perf) at the values applied right now -> (result or None, raw run result).
        The result is the tool's "perf" object plus board power and clock averaged over its measuring windows only
        (start-up and warm-up excluded: whole-run averages read 255 W at a 246 W limit on the owner's RX 7800 XT)."""
        r = self._run("perf", PERF_S, extra=["--warmup", PERF_WARMUP_S], hot=False, tail_s=PERF_S - PERF_WARMUP_S)
        pf = r.get("perf") or {}
        if r.get("verdict") != "pass" or not pf.get("score"):
            self.log(f"    -> perf test not usable here: {self.short(r)}")
            return None, r
        return dict(pf, power_w=float(r.get("pwr_tail") or r.get("pwr_avg") or 0),
                    clock_mhz=int(r.get("clk_tail") or r.get("clk_avg") or 0), hot_avg=r.get("hot_avg", 0)), r

    def perf_bench(self):
        """Perf test result at the values applied right now, or None (not available, wrong results, crash, hotspot)."""
        return self._perf_run()[0]

    @staticmethod
    def perf_line(pf):
        return (f"{pf['score']:.2f} fps (render {pf.get('render_ms', 0):.2f} ms, random reads {pf.get('chase_mreads', 0):.0f} M/s, "
                f"stream {pf.get('stream_gbps', 0):.0f} GB/s) | {pf['clock_mhz']} MHz at {pf['power_w']:.0f} W")

    @staticmethod
    def goal_score(m, obj):
        s, w = m["speed"], max(1.0, m["power_w"])
        return s if obj == "perf" else (s * s / w if obj == "edp" else s / w)

    @staticmethod
    def goal_pick(cands, ref_speed, obj, max_loss):
        """The goal's choice among measured points {(pct, off): {"speed", "power_w"}}: inside the allowed loss, Pareto
        filter (drop a point when another is >= 0.2 % faster AND >= 3 W lower), goal metric, noise-aware tie-break.
        Returns (pick, feasible points, Pareto front)."""
        sc = SmartEngine.goal_score
        feas = {k: m for k, m in cands.items() if obj == "perf" or 1 - m["speed"] / ref_speed <= max_loss + 0.003}
        front = {k: m for k, m in feas.items() if not any(o is not m and o["speed"] >= m["speed"] * 1.002
                                                         and o["power_w"] <= m["power_w"] - 3 for o in feas.values())}
        top = max(sc(m, obj) for m in front.values())
        tol = 0.004 if obj == "perf" else 0.01
        near = [k for k, m in front.items() if sc(m, obj) >= top * (1 - tol)]
        if obj == "edp":
            pick = max(near, key=lambda k: front[k]["speed"])
        elif obj == "perf":
            # v4 (owner's RX 7800 XT, Max FPS 2026-12-06 and v3.5.24): +5 % power limit measured 0.3 % SLOWER at 204 vs 206 W
            # and was picked because "less power" won the tie – a 2 W gap is noise. Within the noise band Max FPS takes
            # the least aggressive setting (lowest power limit, then lowest max clock): no extra load-jump peaks for nothing.
            pick = min(near, key=lambda k: (k[0], k[1], front[k]["power_w"]))
        else:
            pick = min(near, key=lambda k: front[k]["power_w"])  # Quiet: equal speed -> less power
        return pick, feas, front

    def _log_probe_compare(self, pts, ref_key, pick, obj, max_loss, by_perf):
        """Goal grid, GFLOPS probe vs perf test side by side, and the point the probe that did NOT decide would have
        picked with the same goal rules (Pareto filter, refinement steps not repeated)."""
        ref = pts.get(ref_key) or {}
        if not ref.get("perf"):
            self.log("    Probe comparison: no perf test reading at the reference point – nothing to compare.")
            return
        gf = {k: {"speed": m["gflops"], "power_w": m["gf_power_w"]} for k, m in pts.items()}
        pf = {k: {"speed": m["perf"]["score"], "power_w": m["perf"]["power_w"]} for k, m in pts.items() if m.get("perf")}
        r_gf, r_pf = gf[ref_key]["speed"], pf[ref_key]["speed"]
        self.log(f"    Probe comparison (change vs reference 0 % | factory max clock; decisions by {'the perf test' if by_perf else 'GFLOPS'}):")
        self.log("      power limit | max clock |  GFLOPS        W  |  perf fps        W")
        for k in sorted(pts, key=lambda k: (k[1], k[0])):
            g = f"{(gf[k]['speed'] / r_gf - 1) * 100:+6.1f} % {gf[k]['power_w']:5.0f} W"
            p = f"{(pf[k]['speed'] / r_pf - 1) * 100:+6.1f} % {pf[k]['power_w']:5.0f} W" if k in pf else "  (no reading)"
            self.log(f"      {k[0]:+9d} % | {k[1]:+6d} MHz | {g} | {p}" + ("   <- picked" if k == pick else ""))
        other, r_o, name = (gf, r_gf, "GFLOPS") if by_perf else (pf, r_pf, "the perf test")
        alt = self.goal_pick(other, r_o, obj, max_loss)[0]
        if pick in other:
            self.log(f"    -> by {name} the goal would pick {alt[0]:+d} % | {alt[1]:+d} MHz – "
                     + ("the same point" if alt == pick else "a DIFFERENT point")
                     + f" ({name}: {(other[alt]['speed'] / r_o - 1) * 100:+.1f} % there vs {(other[pick]['speed'] / r_o - 1) * 100:+.1f} % "
                     "at the chosen point).")
        else:
            self.log(f"    -> by {name} the goal would pick {alt[0]:+d} % | {alt[1]:+d} MHz (no {name} reading at the chosen point).")

    # ------------------------------------------------------------------------------------------ card profile
    def load_profile(self):
        try:
            with open(self.profile_file, encoding="utf-8") as f:
                d = json.load(f)
            if not isinstance(d, dict) or d.get("gpu") != self.gpu_name:
                return {}
            # Multi-GPU safety: if two identical cards exist, never mix card profiles from different PCI slots
            if self.pci_bus is not None and d.get("pci_bus") is not None:
                if int(d["pci_bus"]) != int(self.pci_bus):
                    return {}
            return d
        except Exception:
            return {}

    def save_profile(self, **kw):
        """Atomic write + fsync so a hard reboot / black screen right after writing a probe marker never corrupts card_profile.json."""
        d = self.load_profile()
        d.update(kw, gpu=self.gpu_name, updated=time.strftime("%Y-%m-%d %H:%M"))
        if self.pci_bus is not None:
            d["pci_bus"] = int(self.pci_bus)
        tmp = self.profile_file + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(d, f, indent=2)
                f.flush()
                try:
                    os.fsync(f.fileno())
                except OSError:
                    pass
            os.replace(tmp, self.profile_file)
        except Exception:
            try:
                if os.path.exists(tmp):
                    os.remove(tmp)
            except OSError:
                pass

    # ------------------------------------------------------------------------------------------ phases
    def selfcheck(self):
        self.log(f"Smart engine {ENGINE_VERSION}: self-check of the stress tool at factory settings (20 s)...")
        self.apply(0, self.base_vram)
        if "--no-gemm" not in self.mat_args and "--no-mat" not in self.mat_args and not getattr(self, "_gemm_checked", False):
            # the GEMM-from-VRAM path runs alone first: a driver that cannot run it must never cost the whole self-check
            self._gemm_checked = True
            g = self.run("gemm", 6)
            if g.get("gemm") != "ok" or g["verdict"] != "pass":
                self.mat_args.append("--no-gemm")
                why = "not supported" if g.get("gemm") in ("unsupported", None) or g["verdict"] == "unusable" else self.short(g)
                self.log(f"    -> FP16 GEMM test (matrix multiply from VRAM): off ({why}).")
            else:
                self.log(f"    -> FP16 GEMM test (matrix multiply from VRAM, like PyTorch): ok ({self.short(g)})")
        r = self.run("selfcheck", 20)
        info = r.get("info") or {}
        if info:
            self.log(f"    -> {info.get('gpu')} | {info.get('cus')} CUs | VRAM {info.get('vram_total_gb')} GB "
                     f"(free {round(info.get('vram_budget_gb', 0) - info.get('vram_used_gb', 0), 1)} GB) | "
                     f"hardware ray tracing: {'yes' if info.get('ray_query') else 'no'}")
        if info:
            self.log(f"    -> FP16 matrix test: {self.mat_label(r.get('mat'), info)}")
            self.log("    -> graphics-pipeline test (rasterizer, blending, textures – game load): "
                     + {"ok": "on", "disabled": "off", "unsupported": "not available on this driver"}.get(r.get("gfx", ""), str(r.get("gfx"))))
        if r["verdict"] == "pass":
            self.rt_ok = r.get("rt") == "ok"
            self.mat_mode = r.get("mat", "?")
            self.log(f"[OK] Self-check clean ({self.short(r)}).")
            self.ai_precheck()
            return True
        if r["verdict"] == "fail":
            parts = r.get("parts") or {}
            gfxbad = (parts.get("gfx") or 0) + (parts.get("gfxburst") or 0)
            if gfxbad and sum(v for k, v in parts.items() if k not in ("gfx", "gfxburst")) == 0 and "--no-gfx" not in self.mat_args:
                # same rule as for the optional matrix paths: a test that is not reproducible at factory never judges the card
                self.mat_args.append("--no-gfx")
                self.log("[!] Graphics test not reproducible on this driver at factory settings -> graphics test off, self-check repeated.")
                return self.selfcheck()
            gemmbad = (parts.get("gemm") or 0) + (parts.get("gemmfull") or 0) + (parts.get("gemmsmall") or 0)
            if gemmbad and sum(v for k, v in parts.items() if k not in ("gemm", "gemmfull")) == 0 and "--no-gemm" not in self.mat_args:
                self.mat_args.append("--no-gemm")
                self.log("[!] FP16 GEMM results not reproducible at factory settings -> GEMM test off, self-check repeated.")
                return self.selfcheck()
            matbad = (parts.get("mat") or 0) + (parts.get("matjump") or 0) + (parts.get("matfull") or 0)
            if matbad and sum(v for k, v in parts.items() if k not in ("mat", "matjump", "matfull")) == 0 and "--no-mat" not in self.mat_args:
                # a driver whose matrix path is not reproducible at factory settings: never judge the card with it
                self.mat_args = (["--mat-f16"] if r.get("mat") == "wmma" else ["--no-mat"]) + ["--no-gemm"]
                self.log(f"[!] FP16 matrix results ({r.get('mat')}) not reproducible on this driver at factory settings -> "
                         f"retrying the self-check with {self.mat_args[0]}.")
                return self.selfcheck()
            if parts.get("rt") and sum(v for k, v in parts.items() if k != "rt") == 0:
                self.rt_ok = False
                self.log("[!] Ray tracing results are not reproducible on this driver even at factory settings -> "
                         "RT test disabled, all other tests stay active.")
                self.ai_precheck()
                return True
            self.log(f"[ERROR] Wrong results already at FACTORY settings ({self.short(r)}). Something else is unstable "
                     "(other overclock tool, faulty card, driver). Tuning stopped – nothing was changed.")
            return False
        if r["verdict"] == "thermal":
            # v3.5.14 (Reddit, staticm00nlight: "thermal" in the self-check -> classic search without error counting ->
            # -87 mV, Stellar Blade failed): heat is never a reason to fall back to the blind classic search.
            if not getattr(self, "_sc_hot_retry", False) and hasattr(self.p, "smart_fan_boost") and self.p.smart_fan_boost(True):
                self._sc_hot_retry = True
                self.log(f"[!] Hotspot reached the tuner's limit in the self-check ({self.short(r)}) – cooling down and "
                         "repeating it with the fans at full speed...")
                try:
                    self.p.smart_cooldown(60.0, 90)
                    return self.selfcheck()
                finally:
                    self.p.smart_fan_boost(False)
            self.log(f"[!] Hotspot reached the tuner's limit already at FACTORY settings ({self.short(r)})"
                     + (" even with the fans at full speed" if getattr(self, "_sc_hot_retry", False) else "")
                     + ". The card cannot be tested safely – improve airflow / fan curve, then re-run.")
            return "too_hot"
        if r.get("rc") == 0 and r["verdict"] == "crash" and not getattr(self, "_sc_empty_retry", False):
            self._sc_empty_retry = True
            self.log("[!] Self-check ended with exit 0 and no JSON output – retrying once after 1.5 s...")
            time.sleep(1.5)
            return self.selfcheck()
        self.log(f"[!] Stress tool not usable ({self.short(r)}) -> falling back to the classic search.")
        return None

    @staticmethod
    def mat_label(mode, info):
        return {"wmma": "matrix cores (WMMA, VK_KHR_cooperative_matrix)", "fp16": "packed FP16 FMA (driver offers no matrix cores)",
                "disabled": "off", "unsupported": "not available on this driver", "no-fp16": "not available (no FP16 shaders)"}.get(
                    mode or "", f"{mode} (matrix cores: {'yes' if info.get('matrix_cores') else 'no'})")

    def ai_precheck(self):
        """Optional AI soak (ROCm/PyTorch): only used if it is clean at factory settings."""
        if not self.cfg["ai_s"]:
            return
        v, text = self.p.smart_ai_soak(25)
        if v == "pass":
            self.log(f"[OK] Optional AI soak available and clean at factory settings ({text}) – used as an extra judge.")
        else:
            self.cfg["ai_s"] = 0
            why = ("ROCm/PyTorch not installed" if not text else text) if v == "skip" else f"{v}: {text}"
            self.log("Optional AI soak not used (" + why + ").")
            if v == "skip" and "busy" in (text or ""):   # v3.5.11 (Reddit, tsoltan): only when a port is really busy
                # v3.5.6 log 18:03: the AI Studio / ComfyUI was running -> soak skipped, but the log said "not installed"
                self.log("[!] An AI app is using the GPU – close the AI Studio / ComfyUI and re-run: without the AI soak "
                         "the result is NOT verified for AI work (in testing on an RX 9070 XT the AI edge was ~25 mV higher).")

    def limit_boost_to_stock(self, uv, vram):
        """Option "never boost above stock" (Reddit: an undervolt raised the boost 3231 -> 3354 MHz and a game that
        already needed a downclock at stock crashed faster). Measures the tuned clock under the same load as at
        factory and lowers the max-frequency offset by the difference. Saves power and heat without extra clock risk."""
        stock = int(getattr(self, "stock_clk", 0) or 0)
        if not stock:
            return
        info = self.p.smart_clock_cap_info() or {}
        if not info.get("supported"):
            self.log("Boost limit = stock: the driver offers no max-frequency control – skipped.")
            return
        for _ in range(3):
            self.apply(uv, vram)
            m = self.p.smart_measure(6)
            clk = int(m.get("clock_mhz") or 0)
            over = clk - stock
            if not clk or over <= 15:
                self.log(f"Boost limit = stock: tuned clock {clk} MHz vs stock {stock} MHz – OK (cap {self.cap_mhz:+d} MHz).")
                return
            want = int(self.cap_mhz or 0) - int(round(over / 10.0) * 10)
            val = int(info.get("default", 0)) + want
            val = max(int(info.get("min", val)), min(int(info.get("max", val)), val))
            self.cap, self.cap_mhz = val, want
            self.log(f"Boost limit = stock: tuned clock {clk} MHz is {over} MHz above stock -> max-frequency offset {want:+d} MHz.")
        self.apply(uv, vram)

    def setup_clock_cap(self):
        want = int(self.cfg["clock_cap"])
        if not self.use_clock_cap or want == 0:
            self.log("Boost-clock cap: off (driver default).")
            return
        info = self.p.smart_clock_cap_info() or {}
        if not info.get("supported"):
            self.log("Boost-clock cap: not available on this GPU/driver – skipped.")
            return
        val = int(info.get("default", 0)) + want
        val = max(int(info.get("min", val)), min(int(info.get("max", val)), val))
        self.cap, self.cap_mhz = val, want
        self.apply()
        self.log(f"Boost-clock cap: {want:+d} MHz on the highest boost bin – light-load spikes (menus, cutscenes) are "
                 "where undervolts crash; this costs typically < 1 % fps.")

    def screen(self, uv, mult=1.0, cool_retry=True):
        if not self.apply(uv):
            return {"verdict": "rejected", "note": "voltage rejected by the driver (below its minimum)"}
        time.sleep(0.4)
        r = self.run("screen", self.cfg["screen_s"] * mult)
        if r["verdict"] == "thermal" and cool_retry and not self.stopped():
            # v3.5.19: a hotspot stop in the staircase / bisection is a cooling limit, not a wrong result. Before, it ended
            # the staircase (edge = last value, no bisection) or counted as "bad" in the bisection (edge too shallow).
            self.log(f"    -> {uv} mV: hotspot limit reached ({self.short(r)}) – cooling down and repeating this step once...")
            self.p.smart_cooldown(65.0, 60)
            self.apply(uv)
            time.sleep(0.4)
            r = self.run("screen", self.cfg["screen_s"] * mult)
        return r

    def search_uv(self, start=0, refine=False):
        """Staircase down until the first error, then bisection. Returns the deepest error-free offset."""
        cfg = self.cfg
        good = start
        bad = None
        step = cfg["refine_step"] if refine else STAIR_MV
        budget = 12 if refine else 40            # refine walks at most 24 mV further
        prof = self.load_profile()
        if not refine and prof.get("uv_limit") and prof["uv_limit"] < -30 and prof.get("uv_engine") == ENGINE_VERSION:
            hint = min(-10, int(prof["uv_limit"]) + 20)
            self.log(f"Card profile: last limit {prof['uv_limit']} mV -> starting the search at {hint} mV.")
            r = self.screen(hint)
            if r["verdict"] == "pass":
                good, step = hint, 10
            else:
                self.log(f"    -> {hint} mV: {self.short(r)} – profile outdated, searching from 0 mV.")
        while not self.stopped() and budget > 0:
            budget -= 1
            nxt = max(self.uv_floor, good - step)
            if nxt >= good:
                break
            r = self.screen(nxt)
            self.log(f"Voltage {nxt} mV: {'[OK] ' if r['verdict'] == 'pass' else '[X] '}{self.short(r)}")
            if r["verdict"] == "pass":
                good = nxt
                if nxt <= self.uv_floor:
                    self.log(f"    -> preset floor {self.uv_floor} mV reached without errors.")
                    break
                continue
            if r["verdict"] == "rejected":
                self.log(f"    -> driver minimum reached - {good} mV is the deepest value it accepts.")
                self.apply(good)
                break
            if r["verdict"] in ("unusable", "aborted"):
                return None
            if r["verdict"] == "thermal":
                self.log("[!] Hotspot limit reached – improve cooling / fan curve. Keeping the last good value.")
                break
            bad = nxt
            break
        # bisection between good and bad to 2 mV
        while bad is not None and good - bad > 2 and not self.stopped():
            mid = (good + bad) // 2
            if mid >= good:
                mid = good - 1
            r = self.screen(mid, mult=2.0)        # near the edge errors need longer (AI soak: −93 mV failed after ~35 s)
            self.log(f"Voltage {mid} mV: {'[OK] ' if r['verdict'] == 'pass' else '[X] '}{self.short(r)}")
            if r["verdict"] == "pass":
                good = mid
            elif r["verdict"] in ("aborted", "unusable"):
                break
            elif r["verdict"] == "thermal":
                self.log(f"[!] Hotspot limit reached again at {mid} mV – keeping {good} mV (cooling limit, not a voltage error).")
                break
            else:
                bad = mid
        # confirmation: a marginal value can pass once by luck
        hot_confirm_retried = False
        for _ in range(6):
            if self.stopped() or good >= 0:
                break
            r = self.screen(good, mult=3.0, cool_retry=False)      # the confirmation has its own cool-down retry below
            if r["verdict"] == "pass":
                self.log(f"[OK] {good} mV confirmed with a 3x longer screen ({self.short(r)}).")
                break
            if r["verdict"] == "thermal":
                if not hot_confirm_retried:
                    hot_confirm_retried = True
                    self.log(f"    -> {good} mV hit hotspot limit during confirmation ({self.short(r)}) – cooling down and retrying once...")
                    self.p.smart_cooldown(65.0, 60)
                    continue
                self.log(f"[!] Hotspot limit reached again during confirmation ({self.short(r)}) – keeping {good} mV (cooling limit, not a voltage error).")
                break
            self.log(f"    -> {good} mV failed the confirmation ({self.short(r)}) -> {good + 2} mV")
            good = min(0, good + 2)
        # v3.5.8: focused FP16 matrix pack at the edge (hot). Protects every user, also without ROCm/PyTorch.
        if refine and getattr(self, "matrix_edge", None) is not None and good < self.matrix_edge - 4:
            self.log(f"    -> FP16 matrix edge of the first pass was {self.matrix_edge} mV – checking from {self.matrix_edge - 4} mV.")
            good = self.matrix_edge - 4                  # saves 3-4 steps (~2 min); still tested, not assumed
        for _ in range(10):
            if self.stopped() or good >= 0:
                break
            hit = self.matrix_pack(good)
            if not hit:
                self.log(f"[OK] {good} mV clean in the focused FP16 matrix tests (AI cycles, matrix cores, GEMM).")
                break
            self.log(f"    -> FP16 matrix tests found wrong results at {good} mV ({', '.join(hit)}) -> {min(0, good + 5)} mV")
            good = min(0, good + 5)
        self.matrix_edge = good
        return good

    def validate(self, uv=0, vram=None, power=None, cap=None, minutes=10, label="factory settings"):
        """Stability check of FIXED values – nothing is searched (v3.5.8, features suggested by Kad-ffs: stock validation
        and manual validation). The values are applied, the card is preheated, then every load pattern runs hot in a loop
        (mixed screen, full suite, near-full VRAM, game load with spikes, AI probe if hipBLASLt/ROCm is there) until the
        time is up or the first wrong result; at the end a cold-boost test. Returns {"ok": True|False|None, "why", "rounds"}."""
        if not self.tool:
            return {"ok": None, "why": "test engine rdna3_stress missing", "rounds": 0}
        self.hang_guard()
        try:
            return self._validate_body(uv=uv, vram=vram, power=power, cap=cap, minutes=minutes, label=label)
        finally:
            if self.load_profile().get("probe"):
                self.save_profile(probe=None)

    def _validate_body(self, uv=0, vram=None, power=None, cap=None, minutes=10, label="factory settings"):
        minutes = max(2, min(240, int(minutes)))
        self.stages = ["selfcheck", "check"]
        self.est = {"selfcheck": 60, "check": minutes * 60 + self.cfg["preheat_s"] * 0.6 + self.cfg["cold_boost_s"] + 60}
        self.stage, self.stage_t0 = None, time.time()
        self.enter("selfcheck")
        ok = self.selfcheck()
        if ok == "too_hot":
            return {"ok": None, "why": f"the hotspot reached {MAX_HOTSPOT_C:.0f} °C already at factory settings – improve cooling", "rounds": 0}
        if ok is None:
            return {"ok": None, "why": "the stress tool is not usable on this driver", "rounds": 0}
        if not ok:
            return {"ok": False, "why": "wrong results already at FACTORY settings (self-check)", "rounds": 0, "factory": True}
        self.enter("check")
        self.vram_oc = vram is not None
        self.cap = cap
        self.apply(int(uv or 0), int(vram) if vram is not None else self.base_vram)
        if power is not None:
            self.p.smart_set_power(int(power))
        self.log(f"Stability check of {label}: {int(uv or 0):+d} mV | VRAM {vram or self.base_vram} MHz | power limit "
                 f"{int(power or 0):+d} %{' | clock cap ' + str(cap) if cap is not None else ''} – {minutes} min, every load hot ...")
        pr = self.preheat("stability check")
        if pr["verdict"] not in ("pass", "aborted", "thermal"):
            return self._check_fail("preheat (game load)", pr, 0)
        plan = [("screen", "mixed screen (boost, load jumps, AI cycles, RT)", max(20, self.cfg["screen_s"] * 3), []),
                ("suite", "full suite (all engines)", 120, []),
                ("vram", "graphics memory (near-full)", 60, ["--fill", self.cfg["vram_fill"]]),
                ("gfxburst", "game load with frame-time spikes", 30, []),
                ("ai", "AI probe (hipBLASLt FP16/FP8/INT8 / PyTorch)", 30, None)]
        t_end, rounds, hot, ai = time.time() + minutes * 60, 0, [], None
        while time.time() < t_end and not self.stopped():
            rounds += 1
            for test, name, sec, extra in plan:
                if time.time() >= t_end or self.stopped():
                    break
                sec = int(min(sec, max(10, t_end - time.time())))
                if test == "ai":
                    if ai is False:
                        continue
                    v, text = self.ai_probe(sec)
                    if v == "skip":
                        ai = False
                        self.log(f"    AI probe not used ({text or 'no ROCm/PyTorch'}).")
                        continue
                    ai = True
                    self.log(f"    round {rounds} · {name}: {v.upper()} – {text}")
                    if v == "fail":
                        return self._check_fail(name, {"verdict": "fail"}, rounds, text)
                    continue
                r = self.run(test, sec, extra)
                if r.get("hot_max"):
                    hot.append(r["hot_max"])
                self.log(f"    round {rounds} · {name}: {self.short(r)}")
                if r["verdict"] == "thermal":
                    self.log("[!] Hotspot limit reached – short cooling pause (improve the airflow or the fan curve).")
                    self.p.smart_cooldown(70, 60)
                    continue
                if r["verdict"] != "pass":
                    return self._check_fail(name, r, rounds)
        if self.stopped():
            return {"ok": None, "why": "stopped", "rounds": rounds}
        self.p.smart_cooldown(55, 90)
        r = self.run("boost", self.cfg["cold_boost_s"])
        self.log(f"    cold boost (idle -> light load, highest clock): {self.short(r)}")
        if r["verdict"] not in ("pass", "thermal"):
            return self._check_fail("cold boost", r, rounds)
        return {"ok": True, "why": "", "rounds": rounds, "hot_max": round(max(hot or [0]))}

    def _check_fail(self, name, r, rounds, text=""):
        if r.get("verdict") == "crash":
            self.p.smart_reset()
        return {"ok": False, "why": f"{name}: {text or self.short(r)}", "rounds": rounds, "verdict": r.get("verdict")}

    def vram_only(self):
        """Toggle "VRAM only": core voltage, clock and power limit stay at factory. Searches the VRAM edge (pattern test +
        GPU-timed bandwidth, 25 -> 5 MHz), then runs the long VRAM test for the chosen minutes at the result; on a
        failure it steps 25 MHz down and tests again (2 min) until clean."""
        mins = int(self.vram_only_min)
        self.log(f"VRAM only: voltage, clock and power limit stay at factory – VRAM edge search, then {mins} min VRAM test.")
        self.uv, self.cap, self.cap_mhz = 0, None, 0
        for k in ("clock_cap", "voltage", "power", "refine"):      # time plan: only VRAM search + the long test remain
            self.est[k] = 0
        self.est["harden"] = mins * 62 + 30
        self.enter("vram")
        vram = self.search_vram() if self.vram_oc else self.base_vram
        stop = type("S", (), {"is_set": lambda _s: self.stopped()})()
        self.enter("harden")
        self.apply(0, vram)
        self.preheat("VRAM test")
        ok = manual_vram_test(self.work_dir, mins, self.log, self.p.smart_driver_reset_since, stop, strict_bw=True)
        while not ok and not self.stopped() and vram > self.base_vram:
            vram = max(self.base_vram, vram - 25)
            self.log(f"    -> VRAM test failed – trying {vram} MHz (2 min).")
            self.p.smart_reset()
            self.apply(0, vram)
            self.preheat("VRAM test")
            ok = manual_vram_test(self.work_dir, 2, self.log, self.p.smart_driver_reset_since, stop, strict_bw=True)
        if self.stopped():
            self.result = {"reason": "stopped"}
            return None
        self.result = {"uv": 0, "vram": vram, "cap": None, "cap_mhz": 0, "edge_uv": 0, "rt": self.rt_ok, "power": 0,
                       "pl_result": None, "vram_only": True}
        self.log(f"[OK] VRAM only: {vram} MHz {'clean' if ok else '(factory clock)'} – core stays at factory.")
        return self.result

    def vram_reference_retry(self, r):
        """Log 2026-11-23 14:08: the HOT VRAM test failed already at the factory memory clock (core held at -115 mV,
        Fast Timing on) and the tuner silently kept factory clock + Fast Timing. Find out which setting is to blame:
        1. core back at factory voltage (the heater between the memory patterns is the graphics test – an undervolted
           core can fail there), 2. Fast Timing off. Returns (passing reference run, core mV for the search) or None."""
        parts = r.get("parts") or {}
        self.log(f"[!] VRAM test at the FACTORY memory clock failed ({self.short(r)}) – finding out why ...")
        held = int(self.uv or 0)
        if self.gfx_only(r) and held < 0:
            # v3.5.12 (owner log 17:40: gfx 2 at -57 mV -> whole search at core 0 mV -> the final -75 mV needed 25 mV more
            # in the soak anyway): graphics-only errors = the core is a bit too low; try +10 / +20 mV before 0 mV
            for add in (10, 20):
                c = min(0, held + add)
                self.apply(c, self.base_vram)
                r0 = self.run("vram", VRAM_STEP_S, ["--fill", 50])
                self.log(f"    -> core at {c} mV: {self.short(r0)}")
                if r0["verdict"] == "pass":
                    self.log(f"    -> clean with {add} mV more core voltage: the undervolt was at its edge, not the memory. "
                             f"VRAM search continues with the core at {c} mV (the final voltage will not go below it if the "
                             "memory ends overclocked).")
                    self.vram_core_min = max(getattr(self, "vram_core_min", -999), c)
                    return r0, c
                if c == 0:
                    break
        self.apply(0, self.base_vram)
        r1 = self.run("vram", VRAM_STEP_S, ["--fill", 50])
        self.log(f"    -> core at factory voltage: {self.short(r1)}")
        if r1["verdict"] == "pass":
            what = "graphics load between the memory patterns" if parts.get("gfx") and not parts.get("vram") else "memory test"
            self.log(f"    -> clean with the core at factory voltage: the UNDERVOLT failed in the {what}, not the memory. "
                     "VRAM search continues with the core at 0 mV; the final combination gets its own hot VRAM soak.")
            self.vram_core_fallback = True        # v3.5.9: soak again at the FINAL core voltage (combo_soak)
            return r1, 0
        if int(getattr(self.p, "ft", 0) or 0) and hasattr(self.p, "smart_set_fast_timing"):
            # v4.1 (owner's RX 7800 XT, 2026-12-07 17:25: hard reboot, WHEA 18 core watchdog timeout = GPU hang): switching
            # the memory timing on a hot, just-loaded card with live tuning values hung the GPU. The perf-test scripts
            # since then go to factory first (reset -> pause -> power -> voltage -> VRAM) and switched clean every time.
            # Same here: the driver reset drops Fast Timing together with every other value, the card settles, and
            # apply() then finds factory memory clock + default timing already in place (no second memory retrain).
            self.p.smart_set_fast_timing(False)
            self.p.smart_reset()
            time.sleep(FT_RESET_SETTLE_S)
            self.apply(0, self.base_vram)
            r2 = self.run("vram", VRAM_STEP_S, ["--fill", 50])
            self.log(f"    -> Fast Timing off: {self.short(r2)}")
            if r2["verdict"] == "pass":
                self.log("[!] Fast Timing is NOT stable on this card when the memory is hot -> switched OFF for the result "
                         "(it would cause crashes in long games / AI renders).")
                self.ft_disabled = True
                return r2, 0
        self.log("[X] Wrong results at factory memory clock, factory voltage and default timing: the graphics memory itself "
                 "is not stable when hot (check cooling / airflow; if it stays, it is a case for warranty). Keeping factory VRAM clock.")
        self.vram_factory_bad = True
        return None

    def matrix_pack(self, uv):
        """Focused FP16 matrix tests (log 2026-11-23: the 3x screen passed at -125 mV, these found errors at -113 mV
        right after an AI error). Returns the failing tests ([] = clean)."""
        if "--no-mat" in self.mat_args:
            return []
        if not self.apply(uv):
            return []
        tests = [("aicycle", 20), ("mat", 4), ("matjump", 4)]
        if "--no-gemm" not in self.mat_args:
            tests += [("gemm", 4), ("gemmfull", 4)]
        bad = []
        for test, sec in tests:
            if self.stopped():
                break
            r = self.run(test, sec)
            if r["verdict"] in ("fail", "crash"):
                bad.append(test)
                break                                   # one hit is enough – next step
        return bad

    def core_floor(self, vram):
        """Lowest allowed final core voltage. vram_core_min (graphics-only errors during the memory search) only binds
        when the memory is actually overclocked – at the factory memory clock that combination never runs."""
        f = getattr(self, "core_soak_min", None)
        g = getattr(self, "vram_core_min", None)
        if g is not None and vram and vram > self.base_vram:
            f = g if f is None else max(f, g)
        return f

    def max_core_raises(self):
        """+10 mV steps the memory search may add to the core hold for graphics-only errors. Every step raises the floor
        of the final voltage (more memory clock, less undervolt): Performance goal 2 steps, Balanced / Efficiency 1 –
        there the undervolt is worth more than the last memory megahertz."""
        return 2 if (self.goal or {}).get("pl_mode") == "up" else 1

    @staticmethod
    def gfx_only(r):
        parts = r.get("parts") or {}
        # v3.5.20: a collapse (huge count / stalled test) is never "the core is a bit low"
        return r.get("verdict") == "fail" and bool(parts.get("gfx")) and not parts.get("vram") and not r.get("collapse")

    def gfx_core_retry(self, r, core, vram, secs, fill):
        """v3.5.12 (Reddit, tsoltan): wrong results ONLY in the graphics load between the memory patterns (memory patterns
        clean) come from the undervolted core, not from the memory – at ANY memory clock, also in the bisection, the
        full-fill confirmation and the hot soak. Same memory clock with 10 mV more core voltage (Performance at most twice, Balanced / Efficiency once per run):
        clean -> keep the higher core hold; the final voltage never goes below it. Returns (result, core)."""
        if not (self.gfx_only(r) and core < 0 and getattr(self, "_core_raises", 0) < self.max_core_raises()) or self.stopped():
            return r, core
        self._core_raises = getattr(self, "_core_raises", 0) + 1
        core = min(0, core + 10)
        self.apply(core, vram)
        r = self.run("vram", secs, ["--fill", fill])
        self.log(f"VRAM {vram} MHz with the core at {core} mV: {'[OK] ' if r['verdict'] == 'pass' else '[X] '}{self.short(r)}"
                 + (" -> the undervolt was to blame, not the memory: core held at this voltage from now on, the final "
                    "voltage will not go below it." if r["verdict"] == "pass" else ""))
        if r["verdict"] == "pass":
            self.vram_core_min = max(getattr(self, "vram_core_min", -999), core)
        return r, core

    def vram_hard_edge(self, f, r, good):
        """v3.5.20: a driver reset or a collapse (huge error count / stalled test) at a memory clock = the hard memory edge.
        Logs it, remembers it in card_profile.json (future runs stop 25 MHz below) and returns True – the caller stops the
        search at the last clean clock instead of probing next to it (that rebooted AriGrandeisQT's PC)."""
        if not (r.get("verdict") == "crash" or r.get("collapse")):
            return False
        self.log(f"    -> {f} MHz: the memory collapsed ({r.get('note') or self.short(r)}). That is the hard memory edge of this "
                 f"card, not the undervolt. No more tests next to it (that can hang or reboot Windows): the search stops at the "
                 f"last clean clock {good} MHz, and {f} MHz is remembered as unsafe in card_profile.json.")
        hang = dict(self.load_profile().get("hang") or {})
        hang["vram"] = min(int(hang.get("vram") or 99999), int(f))
        self.save_profile(hang=hang)
        self.vram_max = min(self.vram_max, max(self.base_vram, int(f) - 25))
        return True

    def search_vram(self, core_override=None):
        if not self.vram_oc:
            self.log("VRAM search skipped (VRAM overclock off).")
            return self.base_vram
        # Logs 2026-11-23: the VRAM edge moved with the core voltage held during the search (core -70 mV -> 2723 MHz,
        # core -80 mV -> 2553 MHz); the errors came from the graphics load at the higher memory clock ("gfx"), i.e. the
        # undervolted core x memory clock combination. Hold the core where the RESULT will roughly be (edge + preset
        # reserve + 8 mV) – the final combination is verified in the hardening anyway.
        # v3.5.12 (Reddit, tsoltan, 3 runs): the first-pass edge overshot the refined edge by 16 / 6 / 11 mV, so "+8" left
        # the core only 4 mV above its real edge (-95 -> -79, held at -75) – the graphics load between the memory patterns
        # failed and the memory was blamed. +16 covers the measured overshoot; gfx_core_retry() handles the rest.
        core = min(0, self.uv + int(self.cfg["uv_guard"]) + 16) if core_override is None else int(core_override)
        self._bw_steps = 0
        self.log(f"VRAM search: 25 MHz steps with on-GPU pattern test + bandwidth (core held at {core} mV – near the "
                 "final value + headroom)...")
        self.apply(core, self.base_vram)
        self.preheat("VRAM search")                       # reference and every step measured on a HOT card (v3.5.8)
        r = self.run("vram", VRAM_STEP_S, ["--fill", 50])
        if r["verdict"] != "pass":
            fix = self.vram_reference_retry(r)
            if fix is None:
                return self.base_vram
            r, core = fix
        r2 = self.run("vram", VRAM_STEP_S, ["--fill", 50])          # second reference: the bandwidth must be reproducible
        best_bw, good, bad = max(r.get("vram_gbps", 0), r2.get("vram_gbps", 0) if r2["verdict"] == "pass" else 0), self.base_vram, None
        spread = abs(r.get("vram_gbps", 0) - r2.get("vram_gbps", 0)) if r2["verdict"] == "pass" else 0
        self.log(f"    -> reference {self.base_vram} MHz: {best_bw:.1f} GB/s (GPU-timed read pass, spread {spread:.1f} GB/s)")
        bw_at = {good: best_bw}
        # knee threshold: 1 % or 2x the measured spread – a single noisy sample must never end the search (v3.5.0 bug)
        tol = max(2.0, best_bw * 0.01, spread * 2)
        drops = 0
        f = self.base_vram
        while not self.stopped():
            f += 25
            if f > self.vram_max:
                break
            if not self.apply(core, f):
                # the driver rejected the clock (above its maximum): never "test" a value that is not set
                self.log(f"    -> {f} MHz rejected by the driver - its VRAM maximum is reached.")
                self.apply(core, good)
                break
            r = self.run("vram", VRAM_STEP_S, ["--fill", 50])
            bw = r.get("vram_gbps", 0)
            gfx_only = self.gfx_only(r)
            self.log(f"VRAM {f} MHz: {'[OK] ' if r['verdict'] == 'pass' else '[X] '}{self.short(r)}"
                     + (" – in the graphics load at this memory clock (core voltage x memory clock)" if gfx_only else ""))
            if gfx_only:
                r, core = self.gfx_core_retry(r, core, f, VRAM_STEP_S, 50)
                bw = r.get("vram_gbps", 0)
            if self.vram_hard_edge(f, r, good):
                self.apply(core, good)
                bad = None                       # no bisection next to a collapse – the last clean step is the edge
                break
            if r["verdict"] != "pass":
                bad = f
                break
            if bw < best_bw - tol:                   # below the best: measure once more before believing it
                r2 = self.run("vram", VRAM_STEP_S, ["--fill", 50])
                if r2["verdict"] != "pass":
                    self.log(f"VRAM {f} MHz (repeat): [X] {self.short(r2)}")
                    bad = f
                    break
                bw = max(bw, r2.get("vram_gbps", 0))
            bw_at[f] = bw
            if bw >= best_bw - tol:
                best_bw, good, drops = max(best_bw, bw), f, 0
            else:
                drops += 1
                if drops >= 2:                   # two steps below the best = error correction is eating bandwidth
                    self.log(f"    -> bandwidth knee: {bw:.1f} GB/s < best {best_bw:.1f} GB/s (GDDR error correction).")
                    bad = f - 25
                    break
        if bad is not None:
            lo, hi = good, bad
            while hi - lo > 5 and not self.stopped():
                mid = lo + max(5, ((hi - lo) // 2) // 5 * 5)
                if mid >= hi:
                    break
                if not self.apply(core, mid):
                    hi = mid
                    continue
                r = self.run("vram", VRAM_STEP_S, ["--fill", 50])
                bw = r.get("vram_gbps", 0)
                self.log(f"VRAM {mid} MHz: {'[OK] ' if r['verdict'] == 'pass' else '[X] '}{self.short(r)}"
                         + (" – in the graphics load (core voltage x memory clock)" if self.gfx_only(r) else ""))
                if self.gfx_only(r):
                    r, core = self.gfx_core_retry(r, core, mid, VRAM_STEP_S, 50)
                    bw = r.get("vram_gbps", 0)
                if self.vram_hard_edge(mid, r, lo):
                    self.apply(core, lo)
                    break
                if r["verdict"] == "pass" and bw >= best_bw - tol:
                    lo = mid
                    best_bw = max(best_bw, bw)
                else:
                    hi = mid
            good = lo
        final = max(self.base_vram, good - int(self.cfg["vram_guard"]))
        self.log(f"[OK] VRAM edge {good} MHz ({best_bw:.1f} GB/s) -> minus {self.cfg['vram_guard']} MHz preset reserve = {final} MHz.")
        # confirm at near-full VRAM
        confirmed = False
        for _ in range(4):
            self.apply(core, final)
            r = self.run("vram", 20, ["--fill", self.cfg["vram_fill"]])
            if self.gfx_only(r):
                r, core = self.gfx_core_retry(r, core, final, 20, self.cfg["vram_fill"])
            if r["verdict"] == "pass":
                self.log(f"[OK] {final} MHz confirmed at {r.get('vram_gb', 0):.1f} GB filled ({self.short(r)}).")
                confirmed = True
                break
            self.log(f"    -> {final} MHz failed at {self.cfg['vram_fill']} % fill ({self.short(r)}) -> {final - 10} MHz")
            final = max(self.base_vram, final - 10)
        if not confirmed:
            self.log("[!] VRAM overclock could not be confirmed at full fill -> factory memory clock.")
            final = self.base_vram
        elif final > self.base_vram:
            self._soak_base_fail = False
            self._soak_core = core
            final = self.vram_hot_soak(core, final)
            core = self._soak_core                     # v3.5.12: the soak may have raised the core (gfx-only errors)
            if self._soak_base_fail and core < 0:
                new_core = self.core_guard_soak(core)
                if core_override is None and not self.stopped():
                    # v3.5.11 (owner: Maximum must not end worse than Standard): the memory edge found with the failing
                    # core is no memory edge – search the memory again with the core voltage that passed the soak
                    self.est["vram"] = self.est.get("vram", 0) + (time.time() - self.stage_t0)
                    self.log(f"Repeating the VRAM search with the core at {new_core} mV (the errors came from the undervolt, "
                             "not from the memory)...")
                    return self.search_vram(core_override=new_core)
        self.save_profile(vram_edge=good, vram_bw=round(best_bw, 1))
        return final

    def vram_hot_soak(self, core, vram):
        """Hot VRAM soak (v3.5.8): N x 1 min at near-full fill on the hot card (the tool heats between the pattern passes).
        Any wrong word, driver reset or a bandwidth drop > VRAM_SOAK_DROP_PCT against the first minute (GDDR6 error-
        correction retries when the memory is hot) -> 25 MHz lower and the soak starts again. Goal: zero errors."""
        n = int(self.cfg.get("vram_soak_min", 1))
        while not self.stopped():
            self.apply(core, vram)
            self.log(f"Hot VRAM soak: {n} x 1 min at {vram} MHz, {self.cfg['vram_fill']} % fill, card kept hot...")
            bws, why, collapsed = [], "", False
            for k in range(n + 1 if n == 1 else n):     # at least 2 blocks so a drop is measurable
                r = self.run("vram", 60, ["--fill", self.cfg["vram_fill"]])
                bw = float(r.get("vram_gbps") or 0)
                self.log(f"    -> minute {k + 1}: {self.short(r)}")
                if r["verdict"] == "thermal":
                    self.log("[!] Hotspot limit reached – keeping this VRAM clock, improve cooling.")
                    return vram
                if r["verdict"] != "pass":
                    why = self.short(r)
                    if (r.get("collapse") or r["verdict"] == "crash") and vram > self.base_vram:
                        collapsed = True
                        self.vram_hard_edge(vram, r, max(self.base_vram, vram - 50))
                    # v3.5.12 (Reddit, tsoltan: minute 2 "gfx 32" only at 2563 MHz -> memory lowered to 2538 MHz although
                    # the memory patterns were clean): graphics-only errors -> 10 mV more core, same memory clock, soak
                    # again (Performance at most twice, Balanced / Efficiency once per run). Not in combo_soak (one verdict at fixed values) and not at the factory
                    # memory clock (core_guard_soak handles that case).
                    if self.gfx_only(r) and core < 0 and vram > self.base_vram and getattr(self, "_core_raises", 0) < self.max_core_raises() \
                            and not getattr(self, "_soak_no_step", False):
                        self._core_raises = getattr(self, "_core_raises", 0) + 1
                        core = min(0, core + 10)
                        self._soak_core = core
                        self.vram_core_min = max(getattr(self, "vram_core_min", -999), core)
                        self.log(f"    -> wrong results only in the graphics load (memory patterns clean) – the undervolt, "
                                 f"not the memory: core {core - 10} -> {core} mV, same {vram} MHz, soak again.")
                        why = "retry"
                    break
                if bw:
                    bws.append(bw)
                if len(bws) >= 2 and (bws[0] - bw) / bws[0] * 100 > VRAM_SOAK_DROP_PCT:
                    why = f"bandwidth fell {bws[0]:.1f} -> {bw:.1f} GB/s while hot (GDDR6 error-correction retries)"
                    # v3.5.12 (Reddit, The_Divine_One: Stable preset walked from ~2750 MHz all the way back to stock "from
                    # the moment ECC hit"): real error-correction retries stop 25-50 MHz lower. A drop that keeps coming
                    # back is heat / clock drift, not memory errors – and no wrong result was seen at all. At most 2 steps.
                    self._bw_steps = getattr(self, "_bw_steps", 0) + 1
                    if self._bw_steps > 2:
                        self.log(f"    -> {why} – but already 2 steps lower for bandwidth alone with zero wrong results: "
                                 "this is heat / clock drift, not memory errors. Keeping this clock.")
                        why = ""
                        bws = bws[:1]
                    break
            if why == "retry":
                continue
            if not why:
                self.log(f"[OK] {vram} MHz clean and stable while hot ({min(bws or [0]):.1f}–{max(bws or [0]):.1f} GB/s).")
                # v3.5.11: remember the deepest core voltage this combined load has passed with (see search(): a final
                # voltage below it gets its own soak)
                self.soaked_core = min(getattr(self, "soaked_core", 0), int(core))
                return vram
            if getattr(self, "_soak_no_step", False):  # combo_soak: one verdict at exactly these values
                self._soak_fail = True
                return vram
            if vram <= self.base_vram:
                self._soak_base_fail = True           # errors even at the factory memory clock (see combo_soak)
                return self.base_vram
            step = 50 if collapsed else 25
            vram = max(self.base_vram, vram - step)
            self.log(f"    -> {why} -> VRAM back to {vram} MHz")
            if collapsed or "crash" in why or "reset" in why:
                self.p.smart_reset()
        return vram

    def core_guard_soak(self, core):
        """v3.5.11 (owner log 2026-11-24 11:52, Aggressive): the hot VRAM soak failed at 2543 MHz AND at the factory
        memory clock (gfx errors, core held at -77 mV) – the search simply went on, and the result became -74 mV. Errors at
        the factory memory clock mean the UNDERVOLT fails under this combined load (memory traffic + graphics at the power
        limit), not the memory. Raise the core in 5 mV steps until the soak at the factory memory clock is clean; the final
        voltage will never be lower than that."""
        self.log("[!] Wrong results in the hot VRAM soak even at the factory memory clock – the undervolt fails under this "
                 "combined load, not the memory. Raising the core voltage until it is clean...")
        while core < 0 and not self.stopped():
            core = min(0, core + 5)
            self._soak_base_fail = False
            self.vram_hot_soak(core, self.base_vram)
            if not self._soak_base_fail:
                break
        self.core_soak_min = core
        self.log(f"    -> clean at {core} mV: the final voltage will not go below {core} mV.")
        return core

    def combo_soak(self, uv, vram):
        """v3.5.9 (owner log 2026-11-24 10:52): the VRAM test failed at the FACTORY memory clock with the core held at
        -70 mV (errors in the graphics load between the memory patterns), so the VRAM search and its hot soak ran with
        the core at 0 mV and found 2793 MHz. The final -67 mV + 2793 MHz then only got the 120 s hardening suite – the
        day before exactly this kind of combination (core -65 mV, 2793/2768 MHz) failed the hot soak in minute 2. Now the
        final combination gets the same hot VRAM soak: wrong results -> 25 MHz lower; wrong results even at the factory
        memory clock -> the core voltage is too low under this load -> +5 mV and the soak starts again."""
        self.log(f"Hot VRAM soak at the FINAL values ({uv} mV | {vram} MHz)...")
        # v3.5.11: gfx errors under this combined load come from the core (they persist at the factory memory clock),
        # so first raise the core (up to 3 x 5 mV) at the SAME memory clock before giving up memory speed.
        for _ in range(3):
            if self.stopped():
                return uv, vram
            self._soak_no_step, self._soak_fail = True, False
            try:
                self.vram_hot_soak(uv, vram)
            finally:
                self._soak_no_step = False
            if not self._soak_fail:
                return uv, vram
            uv = min(0, uv + 5)
            self.log(f"    -> wrong results at the final values: core voltage +5 mV -> {uv} mV (memory stays at {vram} MHz)")
            if uv == 0:
                break
        # still failing: the old path – memory steps down; errors even at the factory clock raise the core further
        for _ in range(8):
            if self.stopped():
                return uv, vram
            self._soak_base_fail = False
            v = self.vram_hot_soak(uv, vram)
            if not self._soak_base_fail:
                return uv, v
            uv = min(0, uv + 5)
            self.log(f"    -> wrong results even at the factory memory clock: core voltage too low under this load -> {uv} mV")
            if uv == 0:
                break
        return uv, self.vram_hot_soak(uv, self.base_vram) if uv == 0 else self.base_vram

    def preheat(self, label, settings_apply=False):
        """Bring the card to its thermal plateau BEFORE a phase is judged (v3.5.8): graphics load at the board power limit
        in 10 s chunks until the hotspot rises < PREHEAT_PLATEAU_C per chunk or reaches PREHEAT_HOT_C (max preheat_s).
        Hot silicon needs more voltage and hot GDDR6 fails first – a value found cold is not stable in a long game.
        Returns the last run result (a wrong result while preheating is a real failure of the current values)."""
        limit = float(self.cfg.get("preheat_s", 90))
        t0, last, r, temps = time.time(), None, {"verdict": "pass"}, []
        while not self.stopped() and time.time() - t0 < limit:
            heater = "alu" if ("--no-gfx" in self.mat_args or getattr(self, "_no_gfx_heat", False)) else "gfx"
            r = self.run(heater, 10)
            if r["verdict"] == "unusable" and heater == "gfx":   # no graphics queue/pipeline -> full ALU load instead
                self._no_gfx_heat = True
                r = self.run("alu", 10)
            hot = float(r.get("hot_max") or 0)
            if r["verdict"] != "pass":
                self.log(f"Preheat ({label}): {self.short(r)}")
                return r
            temps.append(hot)
            if not hot:                       # no hotspot sensor: fixed 40 s
                if time.time() - t0 >= 40:
                    break
                continue
            if hot >= PREHEAT_HOT_C or (last is not None and hot - last < PREHEAT_PLATEAU_C):
                break
            last = hot
        if temps and temps[-1]:
            self.log(f"Preheat ({label}): hotspot {temps[0]:.0f} -> {temps[-1]:.0f} °C in {time.time() - t0:.0f} s – card at its "
                     f"thermal plateau, the test starts hot.")
        else:
            self.log(f"Preheat ({label}): {time.time() - t0:.0f} s full load (no hotspot sensor).")
        return r

    def harden(self, uv, vram):
        """Order per round (fail-fast): AI soak (optional, the most sensitive judge in real runs) -> full suite x N ->
        cold boost. Early rounds back off twice as far: a failure right after the reserve means the edge was misjudged."""
        cfg = self.cfg
        self.too_hot = False
        try:
            return self._harden_rounds(uv, vram, cfg)
        finally:
            if getattr(self, "_fans_boosted", False) and hasattr(self.p, "smart_fan_boost"):
                self.p.smart_fan_boost(False)
                self._fans_boosted = False
                self.log("    -> fan curve back to normal.")

    def _harden_rounds(self, uv, vram, cfg):
        rnd, extra = 0, 0
        while rnd < cfg["rounds"] + extra:
            rnd += 1
            if self.stopped():
                return None
            self.apply(uv, vram)
            time.sleep(1.0)
            self.log(f"Hardening round {rnd}: {uv} mV | {vram if self.vram_oc else 'factory'} MHz"
                     f"{' | cap %+d MHz' % self.cap_mhz if self.cap is not None else ''} -> "
                     f"{cfg['confirm_runs']}x {cfg['confirm_s']} s full suite, cold boost"
                     f"{', AI soak' if cfg['ai_s'] else ''}...")
            verdict, why, mem, light = "pass", "", False, False
            pr = self.preheat(f"hardening round {rnd}")      # every judge of the round runs on the hot card (v3.5.8)
            if pr["verdict"] not in ("pass", "aborted"):
                verdict, why = pr["verdict"], "preheat: " + self.short(pr)
            if pr["verdict"] == "aborted":
                return None
            if cfg["ai_s"] and verdict == "pass":
                ps = {"rock_solid": 60, "balanced": 30, "aggressive": 15}.get(self.mode, 30)
                v, text = self.ai_probe(ps)
                self.log(f"    -> AI probe (768 FP16 matmul, {ps} s): {v.upper()} – {text}")
                if v in ("fail", "thermal"):
                    verdict, why = v, text
            if cfg["ai_s"] and verdict == "pass":
                v, text = self.p.smart_ai_soak(cfg["ai_s"])
                if v == "skip":
                    self.log("    -> AI soak: not available (optional ROCm/PyTorch) – skipped.")
                else:
                    self.log(f"    -> AI soak: {v.upper()} – {text}")
                    if v in ("fail", "thermal"):
                        verdict, why = v, text
                    if v == "fail":
                        self.diag_native(uv)
            for k in range(cfg["confirm_runs"] if verdict == "pass" else 0):
                r = self.run("suite", cfg["confirm_s"], ["--fill", cfg["vram_fill"]])
                self.log(f"    -> suite {k + 1}: {self.short(r)}")
                if r["verdict"] != "pass":
                    verdict, why = r["verdict"], self.short(r)
                    parts = r.get("parts") or {}
                    mem = bool(parts.get("vram") or r.get("pcie_errors"))
                    break
            if verdict == "pass":
                self.p.smart_cooldown(50.0, 25)
                r = self.run("boost", cfg["cold_boost_s"])
                self.log(f"    -> cold boost: {self.short(r)}")
                if r["verdict"] != "pass":
                    verdict, why = r["verdict"], self.short(r)
            if verdict == "pass":
                r = self.run("desktop", cfg["desktop_s"], hot=False)
                self.log(f"    -> desktop / idle: {self.short(r)}")
                if r["verdict"] != "pass":
                    verdict, why = r["verdict"], self.short(r)
                    light = True      # light-load failure = the voltage curve (core voltage), never VRAM / power limit / clock
            if verdict == "pass":
                self.log(f"[OK] Hardening round {rnd} passed – zero errors under every load pattern.")
                return uv, vram
            if verdict == "thermal":
                # v3.5.12 (Reddit, scottieboy44: Balanced/Standard ended "NOT STABLE" only because the hotspot reached the
                # limit in the hardening; Quiet & cool / Safest then passed): heat is a cooling limit, not an instability.
                # Cool down, fans to full speed for this check, repeat the SAME round once (no back-off).
                if not extra and hasattr(self.p, "smart_fan_boost") and self.p.smart_fan_boost(True):
                    self._fans_boosted = self._fans_boosted_used = self._harden_fans = True
                    extra = 1
                    self.log(f"[!] Hotspot reached the tuner's limit ({MAX_HOTSPOT_C:.0f} °C) during hardening – a cooling limit, "
                             "not an instability. Cooling down and repeating this round with the fans at full speed...")
                    self.p.smart_cooldown(60.0, 90)
                    continue
                self.too_hot = True
                self.log(f"[!] Hotspot reached the tuner's limit ({MAX_HOTSPOT_C:.0f} °C) during hardening"
                         + (" even with the fans at full speed" if extra else "") + " – the values could not be verified. "
                         "This is a cooling limit, not an instability: improve airflow, or pick Quiet & cool (less power, "
                         "less heat), then re-run.")
                return None
            if verdict == "aborted":
                return None
            self.log(f" [!] Round {rnd} failed: {why}")
            c = self.cfg
            # v3.5.9: a repeated round also preheats again and runs the AI probe/soak – count it, otherwise the
            # remaining time hits 0 and the app showed "wrapping up" for 20+ minutes (Reddit, jamexman)
            self.est["harden"] += (c["confirm_runs"] * (c["confirm_s"] + 5) + c["cold_boost_s"] + c["desktop_s"] + 45 + c["preheat_s"] * 0.6
                                   + ((c["ai_s"] + 60) if c["ai_s"] else 0))
            if verdict == "crash" and not light and self.power_mode == "auto" and (int(self.power or 0) > 0 or int(self.cap_mhz or 0) > 0):
                if int(self.power or 0) > 0:
                    new = max(0, int(self.power) - 5)
                    if self.p.smart_set_power(new):
                        self.power = self._pl_now = new
                        if self.pl_result:
                            self.pl_result["pct"] = new
                if int(self.cap_mhz or 0) > 0:
                    off = max(0, int(self.cap_mhz) - 100)
                    self.cap, self.cap_mhz = self.clock_value(off), off
                    if self.pl_result:
                        self.pl_result["clock_off"] = off
                if self.pl_result:      # the measured power / loss belong to the point that crashed – not reported any more
                    for k in ("pwr0", "pwr", "loss", "perf_loss", "perf_pwr0", "perf_pwr"):
                        self.pl_result.pop(k, None)
                self.log(f" -> crash at a raised power limit / clock: back to {int(self.power or 0):+d} % | {int(self.cap_mhz or 0):+d} MHz (voltage unchanged this round)")
                continue
            if mem and self.vram_oc and vram > self.base_vram:
                vram = max(self.base_vram, vram - 15)
                self.log(f" -> memory errors: VRAM back to {vram} MHz")
            else:
                mult = 2 if (verdict == "crash" or rnd <= 2) else 1
                uv = min(0, uv + cfg["backoff_mv"] * mult)
                if verdict == "crash" and self.vram_oc and vram > self.base_vram:
                    vram = max(self.base_vram, vram - 10)
                self.log(f" -> back-off to {uv} mV | {vram if self.vram_oc else 'factory'} MHz")
            if uv == 0 and (not self.vram_oc or vram == self.base_vram):
                break
        return None

    def ai_probe(self, seconds):
        """Targeted ROCm probe: only PyTorch's 768x768 FP16 matmul (the one kernel that failed under undervolt in the
        2026-11-22 diagnosis), ~400 runs/s with sync + 2 ms. Same platform call as the AI soak, switched by env var."""
        os.environ["RDNA3_AI_PROBE"] = "1"
        try:
            return self.p.smart_ai_soak(seconds)
        finally:
            os.environ.pop("RDNA3_AI_PROBE", None)

    def ai_edge_probe(self, uv):
        """With ROCm + PyTorch: short AI checks (15 s) in 10 mV steps up from the reserve value before hardening, so the
        hardening starts close to the AI edge instead of failing round after round (real runs: 3-4 failed rounds).
        Without the AI soak nothing changes. The log says clearly that the AI test set this value."""
        if not self.cfg.get("ai_s") or uv >= 0:
            return uv
        start = uv
        for _ in range(5):
            if self.stopped():
                return uv
            self.apply(uv)
            v, text = self.ai_probe(25)
            self.log(f"AI probe (768 FP16 matmul, 25 s) at {uv} mV: {v.upper()} – {text}")
            if v != "fail":
                break
            if self.diag_left > 1:
                self.diag_native(uv)
            uv = min(0, uv + 10)
        if uv != start and uv - 5 > start and not self.stopped():     # half step back: 5 mV finer
            self.apply(uv - 5)
            v, text = self.ai_probe(25)
            self.log(f"AI probe (768 FP16 matmul, 25 s) at {uv - 5} mV: {v.upper()} – {text}")
            if v == "pass":
                uv -= 5
            self.apply(uv)
        if uv != start:
            res_mv = AI_EDGE_RESERVE_MV.get(self.mode, 5)
            if res_mv:
                uv = min(0, uv + res_mv)
                self.log(f"    -> measured AI edge + {res_mv} mV reserve ({self.cfg['label']}) = {uv} mV")
            self.log(f"    -> AI edge: hardening starts at {uv} mV (the native tests passed down to {start} mV – "
                     "the optional AI soak is the stricter judge here).")
            self.est["harden"] = self.est.get("harden", 0) + 25
        return uv

    def diag_native(self, uv):
        """The AI soak found an error the voltage search did not see. Re-run the native FP16 matrix tests at exactly this
        voltage and log whether they detect it, so every log shows if rdna3_stress is still blind somewhere."""
        if self.diag_left <= 0 or "--no-mat" in self.mat_args:
            return
        self.diag_left -= 1
        if getattr(self, "est", None):
            self.est["harden"] = self.est.get("harden", 0) + 50       # 3 short runs + tool start-up, keeps the bar honest
        hits = []
        tests = [("aicycle", 20), ("mat", 4), ("matjump", 4)]
        if "--no-gemm" not in self.mat_args:
            tests += [("gemm", 4), ("gemmfull", 4)]
        for test, sec in tests:
            r = self.run(test, sec)
            if r["verdict"] in ("fail", "crash"):
                hits.append(test)
        self.log(f"    [diag] native FP16 matrix tests at {uv} mV after the AI-soak error: "
                 + (f"DETECTED ({', '.join(hits)})" if hits else "not detected (rdna3_stress blind here - please share this log)"))
        prof = self.load_profile()
        self.save_profile(diag_seen=int(prof.get("diag_seen", 0)) + 1, diag_hit=int(prof.get("diag_hit", 0)) + (1 if hits else 0))

    # ------------------------------------------------------------------------------------------ goal optimizer
    def goal_plan(self):
        """v3.5.12 (owner: "Max FPS, Balanced und Quiet & cool sollen sich spürbar unterscheiden, Core-Takt mit einbinden").
        Each goal optimizes its own metric over a measured grid of power limit x max-clock offset:
          Max FPS     – maximum speed (objective "perf"): power limit up, + clock offset if the preset allows it
          Balanced    – best energy-delay product (objective "edp": speed² per watt), at most 3 % slower
          Quiet & cool – best speed per watt = least energy per frame (objective "eff"), at most 10 % slower
        EDP / ED²P are the standard metrics for DVFS tuning: they weigh speed against power instead of a fixed loss budget."""
        g = dict(self.goal or {})
        up = g.get("pl_mode") == "up"
        g.setdefault("objective", "perf" if up else ("eff" if float(g.get("pl_max_loss", 0.01)) >= 0.02 else "edp"))
        g.setdefault("pl_grid", [0, 5, 10] if up else [0, -5, -10, int(g.get("pl_floor_pct", -10))])
        f = getattr(self.p, "smart_power_range", None)
        lo, hi = rdna3_pl_range(*(f() if f else RDNA3_PL_RANGE))
        grid = []
        for p in g["pl_grid"]:                                   # e.g. +15 % -> +12 % on a card whose driver stops there
            p = max(lo, min(hi, int(p)))
            if p not in grid:
                grid.append(p)
        g["pl_grid"] = grid
        g.setdefault("clock_grid", [0])
        g.setdefault("pl_max_loss", 0.0 if up else 0.03)
        return g

    def clock_value(self, off):
        """Driver value for a max-frequency offset in MHz (absolute max clock: stock default + offset, clamped to the driver range)."""
        info = self._clk_info
        val = int(info.get("default", 0)) + off
        return max(int(info.get("min", val)), min(int(info.get("max", val)), val))

    def search_power(self):
        """Wrapper (v3.5.17): a fan boost started for a hot goal-grid reading is undone before step 4 and the hardening."""
        self._goal_hot_retry = False
        try:
            return self._search_power()
        finally:
            if getattr(self, "_goal_hot_retry", False) and getattr(self, "_fans_boosted", False) and hasattr(self.p, "smart_fan_boost"):
                self.p.smart_fan_boost(False)
                self._fans_boosted = False
                self.log("    -> fan curve back to normal.")

    def _search_power(self):
        """Goal optimizer (v3.5.12): measures speed and power over a small grid of power limit x max-clock offset, keeps the
        Pareto-optimal points (nothing else is faster AND uses less power) and picks the best one for the goal's metric.
        Near-ties (inside the measurement noise) go to the quieter point (less power) – or, for Balanced, the faster one.
        v4.1: speed and power come from the perf test (game-like frame on the power limit) when it has a reading at the
        reference point; the GFLOPS cross load (2 x 6 s) still runs first at every point – it heats the card for the perf
        test and is logged next to it. All final values are re-checked afterwards: voltage edge at the final clock /
        power limit (step 4, may only move up) and the hardening incl. cold boost."""
        g = self.goal_plan()
        pl_grid = [p for p in g["pl_grid"] if int(p) <= self.pl_ceiling] or [0]
        if self.power_mode != "auto":
            self.log("Power limit: " + ("driver default (off)." if self.power_mode == "off" else f"{self.power:+d} % (manual)."))
            return
        obj = g["objective"]
        max_loss = float(g["pl_max_loss"])
        # clock offsets: the preset's spike-protection cap is an upper bound; positive offsets (more clock) only when the
        # preset has no cap and "boost limit = stock" is off – a higher clock is re-verified by step 4 and the hardening
        self._clk_info = self.p.smart_clock_cap_info() or {}
        base_off = int(self.cap_mhz or 0) if self.cap is not None else 0
        offs = [base_off]
        if self._clk_info.get("supported"):
            allow_up = base_off == 0 and not getattr(self, "boost_limit_stock", False)
            hi = max(0, min(300, int(self._clk_info.get("max", 0)) - int(self._clk_info.get("default", 0))))
            for o in g["clock_grid"]:
                o = int(o)
                if o > 0 and (not allow_up or o > hi or o > self.clk_ceiling):
                    continue
                o = min(o, base_off) if o <= 0 else o
                if o not in offs:
                    offs.append(o)
        offs = [offs[0]] + sorted(offs[1:], key=lambda o: abs(o - base_off))
        names = {"perf": "maximum speed", "edp": "best speed² per watt (energy-delay product)", "eff": "best speed per watt"}
        self.log(f"Goal optimizer ({g['label']}): {names.get(obj, obj)}"
                 + (f", at most {max_loss * 100:.0f} % slower" if max_loss else "")
                 + f" – power limit {', '.join('%+d %%' % p for p in pl_grid)} x max clock "
                 + ", ".join("%+d MHz" % o for o in offs) + "...")

        def setp(pct, off):
            if not self.p.smart_set_power(pct):
                return None
            self._pl_now = pct
            if self._clk_info.get("supported") and (off != base_off or self.cap is not None):
                self.cap, self.cap_mhz = self.clock_value(off), off
            self.apply()
            time.sleep(1.0)
            return True

        def cool_for_retry():
            """v3.5.17 (Reddit staticm00nlight, log 2026-11-25 21:09: hotspot 94 °C in the reference reading -> the goal
            optimizer silently stayed at 0 % / factory clock, Quiet & cool did nothing): heat is a cooling limit, not a
            failed reading. Fans to full speed (restored after the hardening), cool down, measure again."""
            if getattr(self, "_goal_hot_retry", False):
                return False
            self._goal_hot_retry = True
            boosted = hasattr(self.p, "smart_fan_boost") and self.p.smart_fan_boost(True)
            if boosted:
                self._fans_boosted = self._fans_boosted_used = True
            self.log("    [!] Hotspot limit reached while measuring the goal grid – a cooling limit, not instability. "
                     + ("Fans to full speed, " if boosted else "") + "cooling down and measuring again...")
            self.p.smart_reset()
            self.p.smart_cooldown(65.0, 90)
            self.apply()
            time.sleep(1.0)
            return True

        # v4.1 (owner's RX 7800 XT, 2026-12-08 grid): the GFLOPS probe runs at the clock cap – -10 % power limit cost it
        # 0.4 % (perf test 1.8 %, Cyberpunk 2.4 %, Steel Nomad 3.5 %) and -100 MHz max clock 7.2 % (perf test 1.3 %:
        # in a game-like load the power limit holds the clock below the cap anyway). Decisions follow the perf test.
        by = {"perf": None}          # None until the reference point: True = perf test decides, False = GFLOPS (fallback)

        def measure(_again=True):
            ms = []
            for _ in range(2):           # v3.5.11: the 6 s cross-load reading scatters by about ±15 W -> average two
                m = self.p.smart_measure(6)
                if m.get("thermal") and _again and cool_for_retry():
                    return measure(False)
                if m.get("thermal") and not m.get("hung"):
                    # v3.5.19 (Reddit staticm00nlight, v3.5.18 Quiet & cool: card >94 °C, result PL 0 %): a hotspot stop is
                    # no driver failure – report it, so a lower power limit (= less heat) can still be measured and chosen
                    self.apply()
                    return "hot"
                if not m.get("ok") or m.get("hung") or self.p.smart_driver_reset_since(time.time() - 20):
                    self.p.smart_reset()
                    time.sleep(2.0)
                    return False
                if m.get("gflops"):
                    ms.append(m)
            if not ms:
                return False
            res = {"gflops": sum(m["gflops"] for m in ms) / len(ms), "gf_power_w": sum(m["power_w"] for m in ms) / len(ms),
                   "gf_clock_mhz": max(m.get("clock_mhz", 0) for m in ms)}
            if PERF_GOAL and by["perf"] is not False:
                pf, r = self._perf_run()             # same values, card hot from the cross load
                if r.get("verdict") == "thermal":
                    if _again and cool_for_retry():
                        return measure(False)
                    self.apply()
                    return "hot"
                if not pf and (by["perf"] or r.get("verdict") == "crash"):
                    return False                     # deciding reading missing / driver reset (_run reset the card)
                res["perf"] = pf
            if res.get("perf"):
                res.update(speed=res["perf"]["score"], power_w=res["perf"]["power_w"], clock_mhz=res["perf"]["clock_mhz"])
            else:
                res.update(speed=res["gflops"], power_w=res["gf_power_w"], clock_mhz=res["gf_clock_mhz"])
            return res

        def show(m, ref_m=None):
            """One point as logged: the deciding reading first, the other one after it."""
            def ch(a, b):
                return f" ({(a / b - 1) * 100:+.1f} %)"
            gfl = (f"GFLOPS {m['gflops']:.1f}{ch(m['gflops'], ref_m['gflops']) if ref_m else ''} | "
                   f"{m['gf_clock_mhz']} MHz at {m['gf_power_w']:.0f} W")
            if not m.get("perf"):
                return gfl
            pf = m["perf"]
            ptxt = (f"perf test {pf['score']:.2f} fps{ch(pf['score'], ref_m['perf']['score']) if ref_m and ref_m.get('perf') else ''} | "
                    f"{pf['clock_mhz']} MHz at {pf['power_w']:.0f} W")
            return f"{ptxt} || {gfl}" if by["perf"] else f"{gfl} || {ptxt}"

        def score(m):
            return self.goal_score(m, obj)

        setp(0, base_off)
        self.p.smart_measure(8)                                   # warm-up: clocks and temperature settle
        ref = measure()
        if ref == "hot":
            if obj != "perf":
                self._hot_power_fallback(g, base_off, measure, setp)
                return
            ref = False
        if not ref:
            self.log("[!] Goal optimizer: reference measurement failed"
                     + (" (card too hot even with the fans at full speed)" if getattr(self, "_goal_hot_retry", False) else "")
                     + " – staying at 0 % / factory clock limit.")
            self.p.smart_set_power(0)
            self._pl_now = 0
            self.apply()
            return
        by["perf"] = bool(ref.get("perf"))
        if PERF_GOAL and not by["perf"]:
            self.log("    [!] no perf test reading at the reference point – the goal grid is decided by the GFLOPS probe.")
        self.log(f"    -> reference 0 % | {base_off:+d} MHz: {show(ref)}")
        pts = {(0, base_off): ref}

        for off in offs:
            best_here = None
            for pct in pl_grid:
                if self.stopped():
                    break
                if (pct, off) in pts:
                    best_here = pts[(pct, off)]
                    continue
                if setp(pct, off) is None:
                    continue                                      # power limit outside the driver's range
                m = measure()
                if m == "hot":
                    self.log(f"    -> {pct:+d} % | {off:+d} MHz: hotspot limit reached – too hot at this point")
                    if obj == "perf":
                        break                                     # more power limit / clock only adds heat
                    continue                                      # a lower limit runs cooler – keep measuring
                if not m:
                    self.log(f"    -> {pct:+d} % | {off:+d} MHz: driver reset / no reading – not usable")
                    self.apply()
                    break
                pts[(pct, off)] = m
                loss = 1 - m["speed"] / ref["speed"]
                self.log(f"    -> {pct:+d} % | {off:+d} MHz: {show(m, ref)}")
                if obj == "perf":
                    if best_here and m["speed"] < best_here["speed"] * 1.003:
                        break                                     # more power limit adds nothing at this clock
                elif loss > max_loss + 0.02:
                    break                                         # any lower limit is only slower
                if not best_here or score(m) > score(best_here):
                    best_here = m
            if obj == "perf" and off > base_off and best_here and \
                    max(m["speed"] for k, m in pts.items() if k[1] != off) >= best_here["speed"] * 0.999:
                break                                             # a higher clock gave nothing – do not go further up

        pick, feas, front = self.goal_pick(pts, ref["speed"], obj, max_loss)
        # Refinement along the clock axis (owner logs 2026-11-24 18:42 / 19:09): the coarse grid left gains on the table –
        # Quiet & cool: -200 MHz -5.7 % at 216 W, -400 MHz -11.7 % at 167 W (just over the 10 % limit, 44 vs 37 GF/W);
        # Max FPS: +200 MHz still gave +1.7 % over +100 MHz. Speed-per-watt goals have their optimum AT the speed limit,
        # so bisect the offset towards it (2 extra points); Max FPS tries one more +100 MHz step while it still pays.
        if self._clk_info.get("supported") and not self.stopped():
            pct0, off0 = pick
            hi = max(0, min(300, int(self._clk_info.get("max", 0)) - int(self._clk_info.get("default", 0))))
            if obj in ("eff", "edp"):
                better = [k for k, m in pts.items() if k[1] < off0 and k not in feas and score(m) > score(pts[pick])]
                if better:
                    lo_off, hi_off = off0, max(k[1] for k in better)          # lo_off feasible, hi_off too slow
                    for _ in range(2):
                        mid = int(round((lo_off + hi_off) / 2 / 25.0) * 25)
                        if mid in (lo_off, hi_off) or self.stopped():
                            break
                        if (pct0, mid) in pts:
                            m = pts[(pct0, mid)]                 # already measured in the grid
                        else:
                            if setp(pct0, mid) is None:
                                break
                            m = measure()
                            if not m or m == "hot":
                                self.apply()
                                break
                            pts[(pct0, mid)] = m
                        ok = 1 - m["speed"] / ref["speed"] <= max_loss + 0.003
                        self.log(f"    -> refine {pct0:+d} % | {mid:+d} MHz: {show(m, ref)}" + (" [OK]" if ok else " – too slow"))
                        if ok:
                            lo_off = mid
                            if score(m) > score(pts[pick]):
                                pick = (pct0, mid)
                        else:
                            hi_off = mid
            elif obj == "perf" and off0 > 0 and off0 == max(k[1] for k in pts) and off0 + 100 <= min(hi, self.clk_ceiling):
                prev = [m["speed"] for k, m in pts.items() if k[1] < off0]
                if prev and pts[pick]["speed"] >= max(prev) * 1.01:
                    nxt = off0 + 100
                    if setp(pct0, nxt) is not None:
                        m = measure()
                        if m and m != "hot":
                            pts[(pct0, nxt)] = m
                            gain = m["speed"] >= pts[pick]["speed"] * 1.004
                            self.log(f"    -> extend {pct0:+d} % | {nxt:+d} MHz: {show(m, ref)}" + (" [GAIN]" if gain else " – no extra speed"))
                            if gain:
                                pick = (pct0, nxt)
                        else:
                            self.apply()
        pct, off = pick
        best_m = pts[pick]
        if self.p.smart_set_power(pct):
            self._pl_now = pct
        if self._clk_info.get("supported") and (off != base_off or self.cap is not None):
            self.cap, self.cap_mhz = self.clock_value(off), off
        self.apply()
        self.power = pct
        loss = (best_m["speed"] / ref["speed"] - 1) * 100
        self.pl_result = {"pct": pct, "pwr0": int(ref["power_w"]), "pwr": int(best_m["power_w"]), "loss": round(loss, 1),
                          "clock_off": off, "objective": obj, "points": len(pts), "uv": int(self.uv or 0)}
        # the result summary reports the perf test's loss and power whenever both points have a reading
        rp, bp = ref.get("perf"), best_m.get("perf")
        if rp and bp:
            self.pl_result.update(perf_loss=round((bp["score"] / rp["score"] - 1) * 100, 1),
                                  perf_pwr0=int(rp["power_w"]), perf_pwr=int(bp["power_w"]))
        unit = "fps" if by["perf"] else "GFLOPS"
        self.log(f"[OK] {g['label']}: power limit {pct:+d} %, max clock {off:+d} MHz – {ref['power_w']:.0f} W -> "
                 f"{best_m['power_w']:.0f} W, {'perf test' if by['perf'] else 'GFLOPS'} {loss:+.1f} %, "
                 f"{best_m['speed'] / max(1.0, best_m['power_w']):.3g} {unit}/W "
                 f"(was {ref['speed'] / max(1.0, ref['power_w']):.3g}; {len(pts)} points measured, {len(front)} Pareto-optimal).")
        if PERF_GOAL:
            self._log_probe_compare(pts, (0, base_off), pick, obj, max_loss, by["perf"])

    def _hot_power_fallback(self, g, base_off, measure, setp):
        """Finding (v3.5.19): the reference
        reading at 0 % hit the hotspot limit even with the fans at full speed, so the goal optimizer kept 0 % – the one
        goal that exists to make the card cooler did nothing. A card that reaches the limit at the factory power limit
        is exactly the case a lower limit fixes: walk down the goal's power-limit grid (at the current max clock) and take
        the FIRST point that measures below the hotspot limit (= the fastest cool point). If none does, take the lowest
        limit the driver accepts; the hardening still verifies everything (and reports a cooling limit if it stays hot)."""
        self.log("    [!] The card reaches the hotspot limit already at the factory power limit (even with the fans at full speed) – "
                 "a lower power limit is the fix: measuring the lower limits of the goal, the first one that stays cool is used...")
        pick, pick_m = None, None
        for pct in sorted((int(p) for p in g["pl_grid"] if int(p) < 0), reverse=True):
            if self.stopped():
                break
            if setp(pct, base_off) is None:
                continue                                          # outside the driver's range
            pick = pct                                            # lowest accepted so far (fallback if all stay hot)
            m = measure(False)
            if m == "hot":
                self.log(f"    -> {pct:+d} % | {base_off:+d} MHz: still at the hotspot limit")
                continue
            if not m:
                self.log(f"    -> {pct:+d} % | {base_off:+d} MHz: driver reset / no reading – not usable")
                continue
            pick_m = m
            spd = f"{m['perf']['score']:.2f} fps" if m.get("perf") else f"{m['gflops']:.1f} GFLOPS"
            self.log(f"    -> {pct:+d} % | {base_off:+d} MHz: {spd} | {m['clock_mhz']} MHz at {m['power_w']:.0f} W – "
                     "below the hotspot limit")
            break
        if pick is None:
            self.log("[!] Goal optimizer: the driver accepts no lower power limit – staying at 0 %. Improve airflow / fan curve.")
            self.p.smart_set_power(0)
            self._pl_now = 0
            self.apply()
            return
        self.p.smart_set_power(pick)
        self.apply()
        self.power = self._pl_now = pick
        self.pl_result = {"pct": pick, "pwr0": 0, "pwr": int(pick_m["power_w"]) if pick_m else 0, "loss": 0.0,
                          "clock_off": base_off, "objective": g.get("objective"), "points": 0, "thermal": True}
        self.log(f"[OK] {g['label']}: power limit {pick:+d} % – chosen because the card is too hot at 0 %"
                 + (f" ({pick_m['power_w']:.0f} W, below the hotspot limit)." if pick_m
                    else " (the lowest limit the driver accepts; still hot – the hardening decides).")
                 + " Less power = less heat and fan noise; the undervolt alone does not make the card cooler.")

    # ------------------------------------------------------------------------------------------ main entry
    def search(self):
        """Returns {"uv", "vram", "cap", "cap_mhz"} or None (not stable / stopped / unusable -> 'reason')."""
        try:
            return self._search()
        finally:
            # v3.5.20: apply() marks values from the moment they are set – the run reached its end, so no leftover marker
            if self.load_profile().get("probe"):
                self.save_profile(probe=None)

    def _search(self):
        if not self.tool:
            self.result = {"reason": "no_tool"}
            return None
        self.hang_guard()
        self.plan()
        self.enter("selfcheck")
        ok = self.selfcheck()
        if ok == "too_hot":
            self.result = {"reason": "too_hot"}
            return None
        if ok is None:
            self.result = {"reason": "unusable"}
            return None
        if not ok:
            self.result = {"reason": "factory_unstable"}
            return None
        if int(getattr(self, "vram_only_min", 0) or 0) > 0:
            return self.vram_only()
        cfg = self.cfg
        self.log(f"Smart search ({cfg['label']}): screen {cfg['screen_s']} s per step | reserve +{cfg['uv_guard']} mV / "
                 f"-{cfg['vram_guard']} MHz | hardening {cfg['confirm_runs']}x{cfg['confirm_s']} s"
                 f"{' + AI soak %d s' % cfg['ai_s'] if cfg['ai_s'] else ''}")
        self.enter("clock_cap")
        if getattr(self, "boost_limit_stock", False):
            m = self.p.smart_measure(6)               # stock clock under the same load as later (factory values applied)
            self.stock_clk = int(m.get("clock_mhz") or 0)
            self.log(f"Boost limit = stock: stock clock under load {self.stock_clk} MHz – the tuned card will not boost higher.")
        self.setup_clock_cap()
        # 2. voltage
        self.enter("voltage")
        self.log("Step 1/4: core voltage – staircase until the first wrong result, then bisection...")
        self.apply(0, self.base_vram)
        self.preheat("voltage search")
        b = self.search_uv(0)
        if b is None or self.stopped():
            self.result = {"reason": "stopped" if self.stopped() else "unusable"}
            return None
        self.log(f"[OK] Error-free voltage edge: {b} mV.")
        self.uv = b
        # 3. VRAM
        self.enter("vram")
        self.log("Step 2/4: VRAM clock...")
        vram = self.search_vram()
        self.vram = vram
        if self.stopped():
            self.result = {"reason": "stopped"}
            return None
        # v3.5.11 (owner log 12:22-12:27): the memory search ran with the core at 0 mV (fallback) and found 2858 MHz;
        # the power step then applied -75 mV + 2858 MHz and the measurement hung the driver. Check that combination with
        # the protected hot soak FIRST (subprocess with timeout), before any in-process measurement runs on it.
        if getattr(self, "vram_core_fallback", False) and self.vram_oc and vram > self.base_vram:
            hold, vram = self.combo_soak(min(0, b + 10), vram)
            if hold > min(0, b + 10):
                self.core_soak_min = max(getattr(self, "core_soak_min", -999), hold)
            self.vram = vram
        # 4. power limit (goal-aware) at the current values (+10 mV core headroom)
        self.apply(max(min(0, b + GRID_MARGIN_MV), self.core_floor(vram) or -999), vram)
        self.enter("power")
        self.log("Step 3/4: power limit + max clock for the goal...")
        self.search_power()
        if self.stopped():
            self.result = {"reason": "stopped"}
            return None
        # 5. refine the voltage at the final memory clock and power limit
        self.enter("refine")
        self.log("Step 4/4: re-checking the voltage edge at the final VRAM clock, power limit and max clock (2 mV steps)...")
        start = min(0, b + 8)
        b2 = self.search_uv(start, refine=True)
        if b2 is None:
            b2 = b
        if b2 < b:
            # v3.5.9 (Reddit, staticm00nlight: -108 mV with -17 % PL crashed the Stellar Blade demo): with a lower power
            # limit the test load runs at lower clocks, so the edge LOOKS deeper. In a game the card still boosts to full
            # clock in light scenes at that voltage. The re-check may only move the edge UP (safer), never down.
            self.log(f"    -> re-check reached {b2} mV with the final memory clock / power limit – keeping the first edge ({b} mV): "
                     + ("a lower power limit must not buy a deeper undervolt (games boost higher)." if (self.power or 0) < 0
                        else "the re-check may only make the result safer, never deeper."))
            b2 = b
        elif b2 != b:
            self.log(f"    -> edge moved {b} -> {b2} mV with the final memory clock / power limit.")
        self.save_profile(uv_limit=b2, uv_engine=ENGINE_VERSION)
        final_uv = min(0, b2 + int(cfg["uv_guard"]))
        self.log(f"Preset reserve: {b2} mV + {cfg['uv_guard']} mV = {final_uv} mV | VRAM {vram} MHz.")
        # card profile: if hardening had to add extra millivolts last time (same engine + preset), start closer to it
        prof = self.load_profile()
        # own version key per learned value: v3.5.2 stamped "engine" before reading it and reused a 1.1 value (bug)
        learned = prof.get("harden_extra") if prof.get("harden_engine") == ENGINE_VERSION and prof.get("preset") == self.mode else None
        # Log 2026-11-23 14:39: the +30 mV learned in the run BEFORE the FP16 matrix pack existed was added on top of
        # the new, already corrected edge (-76 -> -64 -> -38 mV, +1.3 % efficiency only). With the AI soak the AI edge
        # probe measures the real edge anyway – the shortcut is only used without an AI judge.
        pre_used, pack_add = 0, 0
        if not self.cfg.get("ai_s") and b2 > self.uv_floor + 2:
            add = pack_add = NO_AI_PACK_EXTRA_MV.get(self.mode, 12)
            final_uv = min(0, final_uv + add)
            self.log(f"No AI soak available: +{add} mV extra over the FP16 matrix edge = {final_uv} mV (in testing on an RX 9070 XT "
                     "PyTorch found errors 12 mV above that edge, and a user's game crashed 24 mV above it; with the AI test "
                     "set up, the edge is measured instead).")
            pre = min(30, max(0, int(learned or 0) - 4))   # v3.5.9: first run without card profile -> learned is None (Reddit crash)
            pre_used = pre
            if pre:
                final_uv = min(0, final_uv + pre)
                self.log(f"Card profile: hardening needed +{learned} mV last time -> starting it at {final_uv} mV "
                         f"(+{pre} mV, 4 mV deeper than last time's result).")
        # Safety net (v3.5.7): the native tests found NO error down to the preset floor and there is no AI judge. Real logs
        # (finding: native tests clean to the floor while the AI soak already returned wrong results). A floor reached without
        # any error is no edge – keep a calibrated extra reserve until the native tests see the AI edge themselves.
        if not self.cfg.get("ai_s") and b2 <= self.uv_floor + 2 and not pre_used:
            extra = NO_AI_EXTRA_MV.get(self.mode, 30)
            final_uv = min(0, final_uv + extra)
            self.log(f"[!] No wrong result down to the preset floor ({self.uv_floor} mV) and no AI soak available -> "
                     f"+{extra} mV extra reserve = {final_uv} mV. In testing on an RX 9070 XT AI apps produced wrong results "
                     "~35 mV above the floor. With the optional ROCm + PyTorch probe the edge is measured and only a small reserve is needed.")
        floor_core = self.core_floor(vram)
        if floor_core is not None and final_uv < floor_core:
            self.log(f"Combined memory + graphics load needed at least {floor_core} mV -> final voltage {final_uv} -> {floor_core} mV.")
            final_uv = floor_core
        final_uv = self.ai_edge_probe(final_uv)
        game_add = game_reserve_mv(self.mode) if final_uv < 0 else 0
        if game_add:
            before = final_uv
            final_uv = min(0, final_uv + game_add)
            self.log(f"Game reserve (RX 7000: the voltage setting shifts the whole curve – light loads / menus): "
                     f"{before} mV + {game_add} mV = {final_uv} mV.")
        self.limit_boost_to_stock(final_uv, vram)
        # v3.5.11 (owner logs 11:12 Standard vs 12:45 Maximum): Standard ended at -67 mV although its hot VRAM soak only
        # ran with the core at -65 mV; Maximum then showed that this card fails the same combined load at -67 mV. Any final
        # voltage deeper than the deepest soaked core gets the soak at the final values too (also at the factory clock).
        soaked = getattr(self, "soaked_core", None)
        combo = (bool(getattr(self, "vram_core_fallback", False)) and self.vram_oc and vram > self.base_vram) or \
            (soaked is not None and final_uv < soaked)
        self.enter("harden", extra_s=(int(self.cfg.get("vram_soak_min", 1)) + 1) * 64 if combo else 0)
        if combo:
            final_uv, vram = self.combo_soak(final_uv, vram)
        start_hard = final_uv
        res = self.harden(final_uv, vram)
        if res is None:
            self.result = {"reason": "stopped" if self.stopped() else ("too_hot" if getattr(self, "too_hot", False) else "not_stable")}
            return None
        if getattr(self, "_harden_fans", False):      # v3.5.19: only when the HARDENING needed the boost (not the goal grid)
            self.log("[i] The hardening passed with the fans at full speed (the normal fan curve reached the hotspot limit). "
                     "In long, heavy games keep an eye on the hotspot; better airflow or Quiet & cool gives more margin.")
        self.result = {"uv": res[0], "vram": res[1], "cap": self.cap, "cap_mhz": self.cap_mhz,
                       "edge_uv": b2, "rt": self.rt_ok, "power": self.power, "pl_result": self.pl_result}
        # learned extra = how far above "edge + reserve" the result had to be. If the hardening passed right away at a
        # value that was already shifted up, the real need may be smaller -> 4 mV less next time (no ratchet upwards;
        # the old formula stored the shift itself and grew with every run).
        base = min(0, b2 + int(cfg["uv_guard"]) + pack_add + game_add)
        need = res[0] - start_hard
        learned_new = (start_hard - base) + need if need > 0 else max(0, (start_hard - base) - 4)
        self.save_profile(final_uv=res[0], final_vram=res[1], harden_engine=ENGINE_VERSION, preset=self.mode,
                          harden_extra=max(0, int(learned_new)))
        self.stage = None
        self.stages = []
        self.report()
        return self.result
