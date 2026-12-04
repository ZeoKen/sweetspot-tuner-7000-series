"""Offline test of smart_engine.py with a simulated GPU (no hardware needed).
Usage: python tests/run_sim.py <rock_solid|balanced|aggressive> [seed]   (Windows + Linux/macOS)"""
import json, os, sys, threading, random, tempfile
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import smart_engine as se
d = os.path.join(tempfile.gettempdir(), "sweetspot_sim_work"); os.makedirs(d, exist_ok=True)
if os.name == "nt":
    w = os.path.join(d, "rdna4_stress.bat")
    with open(w, "w", encoding="utf-8") as _f:
        _f.write(f'@echo off\r\n"{sys.executable}" "{os.path.join(HERE, "fake_stress.py")}" %*\r\n')
else:
    w = os.path.join(d, "rdna4_stress")
    with open(w, "w", encoding="utf-8") as _f:
        _f.write("#!/bin/sh\nexec python3 " + os.path.join(HERE, "fake_stress.py") + " \"$@\"\n")
    os.chmod(w, 0o755)
st = {"uv":0,"vram":2500,"pl":0,"cap":None}
def save(): json.dump(st, open(os.path.join(tempfile.gettempdir(), "sweetspot_sim_hw.json"),"w"))
save()
class P:
    stop_event = threading.Event()
    def log(self, m): print(m)
    def smart_apply(self, uv, vram, cap):
        vmax = int(os.environ.get("SIM_VMAX", "99999"))      # driver VRAM maximum (RX 6000/7000 are much lower)
        if vram and vram > vmax:
            return False
        st.update(uv=uv, vram=vram, cap=cap); save(); return True
    def smart_reset(self): pass
    def smart_status(self): return {"power_w": 230, "gpu_mhz": 3300, "hotspot_c": 70}
    def smart_driver_reset_since(self, t): return False
    def smart_clock_cap_info(self): return {"supported": True, "mode": "offset", "min": -500, "max": 500, "default": 0}
    def smart_set_power(self, pct): st["pl"] = pct; save(); return pct >= -20
    def smart_measure(self, s):
        # v3.5.12: simple DVFS model – clock limited by the max-clock offset AND by the power limit (P ~ f^2.6),
        # +-0.3 % / +-4 W reading noise. Factory: 3300 MHz, 300 W budget, card at 1.0 % above its PL knee.
        pl, off = st["pl"], (st["cap"] or 0)
        f_pl = 3300 * ((300 * (1 + pl / 100.0)) / 300) ** (1 / 2.6)
        clk = min(3300 + 120 + off, f_pl * 1.04)
        pw = 300 * (clk / 3300) ** 2.6 * (1 + random.uniform(-0.013, 0.013))
        gf = 8400 * clk / 3300 * (1 + random.uniform(-0.003, 0.003))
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
e = se.SmartEngine(P(), d, sys.argv[1], vram_oc=True, base_vram=2500, vram_max_offset=300, uv_floor=-135, gpu_name=os.environ.get("SIM_GPU", "SIM"), power_mode="auto", goal_cfg=({"label":"Performance","pl_mode":"up","pl_max_pct":10,"pl_floor_pct":0,"pl_max_loss":0.0,"objective":"perf",
                      "pl_grid":[0,5,10],"clock_grid":[0,100,200]}
                     if os.environ.get("SIM_GOAL") == "performance" else
                     {"label":"Balanced","pl_mode":"down","pl_max_pct":0,"pl_floor_pct":-10,"pl_max_loss":0.03,"objective":"edp",
                      "pl_grid":[0,-5,-10,-15],"clock_grid":[0,-100]}
                     if os.environ.get("SIM_GOAL") == "balanced" else
                     {"label":"Efficiency","pl_mode":"down","pl_max_pct":0,"pl_floor_pct":-20,"pl_max_loss":0.10,"objective":"eff",
                      "pl_grid":[0,-10,-20,-30],"clock_grid":[0,-200,-400]}))
e.tool = w
for k in e.cfg: 
    if k.endswith("_s") and k != "ai_s": e.cfg[k] = 1
print("RESULT", e.search())
