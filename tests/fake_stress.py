#!/usr/bin/env python3
# Simulated rdna3_stress for engine tests: errors depend on the simulated voltage / VRAM clock written by run_sim.py.
import json, os, sys, random, time, tempfile
st = json.load(open(os.path.join(tempfile.gettempdir(), "sweetspot_sim_hw.json")))
a = sys.argv; t = a[a.index("--test")+1]; sec = float(a[a.index("--seconds")+1])
uv, vram, pl = st["uv"], st["vram"], st["pl"]
edge = -95 + (4 if pl < 0 else 0) + st.get("cap_off", 0) * -0.08   # cap +100 -> edge 8 mV shallower
vedge = 2720
p_fail = 0.0
if uv < edge: p_fail = min(1.0, 0.25 + (edge - uv) * 0.2)
elif uv < edge + 3: p_fail = 0.08
if t in ("vram","suite","selfcheck") and vram and vram > vedge: p_fail = max(p_fail, 0.9)
# SIM_VRAM_CORE_EDGE (v3.5.11): the long hot VRAM soak fails with the core below this voltage – even at the factory clock
core_edge = os.environ.get("SIM_VRAM_CORE_EDGE")
if core_edge and t == "vram" and sec >= 60 and uv < int(core_edge): p_fail = 1.0
hc = os.environ.get("SIM_HARDEN_CRASH_PL")
if hc is not None and t == "suite" and pl >= int(hc): sys.exit(4)   # no JSON: simulated crash of the hardening suite
if t == "perf" and os.environ.get("SIM_NO_PERF") == "1":          # old tool / no graphics queue: the goal grid falls back to GFLOPS
    print(json.dumps({"ok": False, "errors": 0, "test": "perf", "note": "performance test needs the graphics pipeline (sim)"}))
    sys.exit(3)
if t == "perf":
    # game-like frame on the power limit: the same DVFS model as run_sim.smart_measure (clock limited by the max-clock cap
    # AND the power limit, P ~ f^2.6), but the card sits below the cap (3 % less headroom), plus a memory part (VRAM clock)
    clk = min(2430 + 120 + st.get("cap_off", 0), 2430 * (1 + pl / 100.0) ** (1 / 2.6))
    score = 45.0 * clk / 2430 * (1 + 0.15 * ((min(vram or 2500, vedge) - 2500) / 2500.0)) * (1 + random.uniform(-0.002, 0.002))
    print(json.dumps({"ok": True, "errors": 0, "test": "perf", "parts": {"perf": 0}, "vram_gbps": 0, "vram_gb": 0,
                      "perf": {"version": 1, "score": score, "spread_pct": 0.2, "render_ms": 15.0, "chase_mreads": 4100.0, "stream_gbps": 615.0},
                      "info": {"gpu": "SIM", "cus": 64, "vram_total_gb": 16, "vram_budget_gb": 15, "vram_used_gb": 1, "ray_query": True}}))
    sys.exit(0)
if t == "desktop":
    de = os.environ.get("SIM_DESKTOP_EDGE")
    dfail = bool(de) and uv < int(de)
    print(json.dumps({"ok": not dfail, "errors": 3 if dfail else 0, "rt": "ok", "test": "desktop", "parts": {"desktop": 3 if dfail else 0},
                      "vram_gbps": 0, "vram_gb": 0, "info": {"gpu":"SIM","cus":64,"vram_total_gb":16,"vram_budget_gb":15,"vram_used_gb":1,"ray_query":True}}))
    sys.exit(2 if dfail else 0)
time.sleep(0.02)
fail = random.random() < p_fail
mat = "disabled" if "--no-mat" in a else ("fp16" if "--mat-f16" in a else "wmma")
mat_broken = os.environ.get("SIM_MAT_BROKEN") == "1" and mat == "wmma" and t in ("selfcheck", "screen", "suite")
bw = 600 + ((min(vram or 2500, vedge) - 2500) * 0.25) - (max(0,(vram or 0) - vedge) * 0.6)
bw *= 1 + random.uniform(-0.006, 0.006)
# hot memory (long soak): GDDR6 retries start below the cold edge -> bandwidth falls (SIM_HOT_EDGE_MHZ below vedge)
hot_edge = vedge - int(os.environ.get("SIM_HOT_EDGE_MHZ", "0"))
if t == "vram" and sec >= 60 and vram and vram > hot_edge:
    hs = os.path.join(tempfile.gettempdir(), "sweetspot_sim_hot.txt")
    n = int(open(hs).read()) if os.path.exists(hs) else 0
    open(hs, "w").write(str(n + 1))
    if n >= 1: bw *= 0.98          # GPU-timed read pass: well below 1 % noise
# SIM_GFX_CORE (v3.5.11): short VRAM steps above the factory clock fail in the graphics load while the core is below this voltage
gfx_core = os.environ.get("SIM_GFX_CORE")
gfx_hit = bool(gfx_core and t == "vram" and sec < 60 and vram and vram > 2500 and uv < int(gfx_core))
ref_core = os.environ.get("SIM_REF_CORE")   # the VRAM reference at the factory clock fails while the core is below this
if ref_core and t == "vram" and sec < 60 and (vram or 2500) <= 2500 and uv < int(ref_core): gfx_hit = True
# SIM_GFX_SOAK_CORE (v3.5.12): the long hot VRAM soak above the factory clock fails ONLY in the graphics load while the
# core is below this voltage (tsoltan's v3.5.11 log: minute 2 "gfx 32" at 2563 MHz, memory patterns clean)
gfx_soak = os.environ.get("SIM_GFX_SOAK_CORE")
if gfx_soak and t == "vram" and sec >= 60 and vram and 2500 < vram <= vedge and uv < int(gfx_soak): gfx_hit = True
if gfx_hit: fail = True
# SIM_VRAM_COLLAPSE (v3.5.20, Reddit AriGrandeisQT): at/above this memory clock the memory collapses – millions of wrong
# results, all counted in the graphics heater (memory patterns "clean"). SIM_COLLAPSE_HANG=1: a test below the collapse
# but above (collapse - 25) would hang the PC -> the sim exits with 99 so run_sim.py can see that the engine probed there.
col = os.environ.get("SIM_VRAM_COLLAPSE")
if col and t == "vram" and vram and vram >= int(col):
    print(json.dumps({"ok": False, "errors": 1812326, "rt": "ok", "parts": {"vram": 0, "gfx": 1812326}, "vram_gbps": 0, "vram_gb": 6.0}))
    sys.exit(2)
if col and os.environ.get("SIM_COLLAPSE_HANG") == "1" and vram and int(col) - 25 < vram < int(col):
    open(os.path.join(tempfile.gettempdir(), "sweetspot_sim_hang.txt"), "w").write(str(vram)); sys.exit(99)
res = {"ok": not fail, "errors": 3 if fail else 0, "rt": "ok", "parts": ({"gfx": 3} if gfx_hit else {"vram" if (vram and vram > vedge) else "boost": 3 if fail else 0}),
       "vram_gbps": bw, "vram_gb": 12.0, "info": {"gpu":"SIM","cus":64,"vram_total_gb":16,"vram_budget_gb":15,"vram_used_gb":1,"ray_query":True}}
res["mat"] = mat
res["gemm"] = "disabled" if "--no-gemm" in a else ("unsupported" if os.environ.get("SIM_NO_GEMM") == "1" else "ok")
if t == "gemm" and res["gemm"] != "ok":
    print(json.dumps(dict(res, ok=False, note="no gemm"))); sys.exit(3)
if mat_broken:
    fail = True; res.update(ok=False, errors=1, parts={"mat": 1})
print(json.dumps(res)); sys.exit(2 if fail else 0)
