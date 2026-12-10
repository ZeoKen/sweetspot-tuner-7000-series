"""Offline test of smart_engine.py with a simulated GPU (no hardware needed).
Usage: python tests/run_sim.py <rock_solid|balanced|aggressive> [seed]   (Windows)"""
import json, os, sys, threading, random, tempfile
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import smart_engine as se
d = os.path.join(tempfile.gettempdir(), "sweetspot_sim_work"); os.makedirs(d, exist_ok=True)
w = os.path.join(d, "rdna3_stress.bat")
with open(w, "w", encoding="utf-8") as _f:
    _f.write(f'@echo off\r\n"{sys.executable}" "{os.path.join(HERE, "fake_stress.py")}" %*\r\n')
st = {"uv":0,"vram":2425,"pl":0,"cap":None,"cap_off":0}
def save(): json.dump(st, open(os.path.join(tempfile.gettempdir(), "sweetspot_sim_hw.json"),"w"))
save()
class P:
    stop_event = threading.Event()
    def log(self, m): print(m)
    def smart_apply(self, uv, vram, cap):
        vmax = int(os.environ.get("SIM_VMAX", "99999"))      # driver VRAM maximum (the RX 7000 driver maximum is much lower)
        if vram and vram > vmax:
            return False
        st.update(uv=uv, vram=vram, cap=cap, cap_off=((cap - 2565) if cap is not None else 0)); save(); return True
    def smart_reset(self): pass
    def smart_status(self):
        # board telemetry under the test loads: game-like load on the power limit (same model as the perf test in
        # fake_stress.py) – the perf test's power must follow the power limit / clock cap, or every goal picks 0 %
        clk = min(2430 + 120 + st.get("cap_off", 0), 2430 * (1 + st["pl"] / 100.0) ** (1 / 2.6))
        return {"power_w": round(263 * (clk / 2430) ** 2.6, 1), "gpu_mhz": int(clk), "hotspot_c": 70}
    def smart_driver_reset_since(self, t): return False
    def smart_clock_cap_info(self): return {"supported": True, "mode": "absolute", "min": 500, "max": 5000, "default": 2565}
    def smart_power_range(self): return (-10, int(os.environ.get("SIM_PL_MAX", "15")))   # RX 7600: 12, RX 7600 XT: 20
    def smart_set_power(self, pct):
        if not (-10 <= pct <= int(os.environ.get("SIM_PL_MAX", "15"))): return False
        st["pl"] = pct; save(); return True
    def smart_crash_info(self, ts):
        return os.environ.get("SIM_CRASH_WHY", "Kernel-Power 41 without a blue screen = sudden power-off / hard reset")
    def smart_measure(self, s):
        # DVFS model of an RX 7800 XT: clock limited by the max-clock cap AND by the power limit (P ~ f^2.6),
        # +-0.3 % / +-1.3 % reading noise. Factory: 2430 MHz, 263 W budget, card slightly above its PL knee.
        pl, off = st["pl"], st.get("cap_off", 0)
        restart_pl = os.environ.get("SIM_RESTART_PL")
        flag = os.path.join(tempfile.gettempdir(), "sweetspot_sim_restarted")
        if restart_pl is not None and pl >= int(restart_pl) and not os.path.exists(flag):
            open(flag, "w").write("1"); sys.stdout.flush(); os._exit(3)   # leaves the probe marker = simulated reboot
        f_pl = 2430 * ((263 * (1 + pl / 100.0)) / 263) ** (1 / 2.6)
        clk = min(2430 + 120 + off, f_pl * 1.04)
        pw = 263 * (clk / 2430) ** 2.6 * (1 + random.uniform(-0.013, 0.013))
        gf = 7400 * clk / 2430 * (1 + random.uniform(-0.003, 0.003))
        # SIM_HOT_PL (v3.5.19): the card reaches the hotspot limit at power limits above this value (Reddit staticm00nlight)
        hot_pl = os.environ.get("SIM_HOT_PL")
        if hot_pl is not None and pl > int(hot_pl):
            return {"ok": False, "gflops": 0, "power_w": 0, "clock_mhz": 0, "thermal": True}
        return {"ok": True, "gflops": gf, "power_w": pw, "clock_mhz": int(clk)}
    def smart_ai_soak(self, s):
        if os.environ.get("SIM_AI") != "1": return ("skip", "")
        return ("fail", "Rechenfehler unter Teillast (sim)") if st["uv"] < int(os.environ.get("SIM_AI_EDGE", "-66")) else ("pass", "sim clean")
    def smart_cooldown(self, t, m): pass
    def smart_fan_boost(self, on): return True
    def smart_progress(self, rem, stage): print(f"   [progress] stage={stage} remaining={rem:.0f}s")
random.seed(int(sys.argv[2]) if len(sys.argv) > 2 else 1)
e = se.SmartEngine(P(), d, sys.argv[1], vram_oc=True, base_vram=2425, vram_max_offset=250, uv_floor=-130, gpu_name=os.environ.get("SIM_GPU", "AMD Radeon RX 7800 XT"), power_mode="auto", goal_cfg=({"label":"Performance","pl_mode":"up","pl_max_pct":20,"pl_floor_pct":0,"pl_max_loss":0.0,"objective":"perf",
                      "pl_grid":[0,5,10,15,20],"clock_grid":[0,100,200]}
                     if os.environ.get("SIM_GOAL") == "performance" else
                     {"label":"Balanced","pl_mode":"down","pl_max_pct":0,"pl_floor_pct":-10,"pl_max_loss":0.03,"objective":"edp",
                      "pl_grid":[0,-5,-10],"clock_grid":[0,-100]}
                     if os.environ.get("SIM_GOAL") == "balanced" else
                     {"label":"Efficiency","pl_mode":"down","pl_max_pct":0,"pl_floor_pct":-10,"pl_max_loss":0.10,"objective":"eff",
                      "pl_grid":[0,-10],"clock_grid":[0,-200,-400]}))
e.tool = w
for k in e.cfg: 
    if k.endswith("_s") and k != "ai_s": e.cfg[k] = 1
res = e.search()
print("RESULT", res)
print("RESULT_JSON", json.dumps(e.result or {}, default=str))
