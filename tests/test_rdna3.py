"""RDNA 3 (RX 7000) behaviour: gate, absolute clock, restart attribution, hardening back-off, desktop reserve. No hardware."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
for _p in (ROOT, HERE):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import autotuner
import smart_engine
from test_gpu_selection import _DummyPlatform

TMP = tempfile.gettempdir()
SIM_WORK = os.path.join(TMP, "sweetspot_sim_work")
SIM_FLAG = os.path.join(TMP, "sweetspot_sim_restarted")
WHY_PSU = "Kernel-Power 41 without a blue screen = sudden power-off / hard reset"


class TestRdna3Units(unittest.TestCase):
    def test_is_rdna3(self):
        self.assertTrue(autotuner.is_rdna3("AMD Radeon RX 7800 XT", {"volt_min": 600}))
        self.assertFalse(autotuner.is_rdna3("AMD Radeon RX 9070 XT", {"volt_min": 0}))
        self.assertFalse(autotuner.is_rdna3("AMD Radeon RX 6800 XT", {"volt_min": 700}))

    def test_clock_value_absolute(self):
        with tempfile.TemporaryDirectory() as td:
            e = smart_engine.SmartEngine(_DummyPlatform(), td, "balanced", base_vram=2425, gpu_name="SIM")
            e._clk_info = {"mode": "absolute", "min": 500, "max": 5000, "default": 2565}
            self.assertEqual(e.clock_value(200), 2765)
            self.assertEqual(e.clock_value(-5000), 500)

    def test_game_reserve(self):
        self.assertEqual(smart_engine.game_reserve_mv("balanced"), 15)

    def _guard(self, why, probe):
        class P(_DummyPlatform):
            def smart_crash_info(self, _ts): return why
        with tempfile.TemporaryDirectory() as td:
            with open(os.path.join(td, "card_profile.json"), "w", encoding="utf-8") as f:
                json.dump({"gpu": "SIM", "probe": probe}, f)
            e = smart_engine.SmartEngine(P(), td, "balanced", base_vram=2425, gpu_name="SIM", pci_bus=None)
            e.hang_guard()
            return e, e.load_profile().get("hang") or {}

    def test_restart_attributed_to_power_limit(self):
        probe = {"uv": -80, "vram": 0, "pl": 10, "clk": 100, "stage": "power", "auto": True, "test": "x", "t": "", "ts": 1}
        e, hang = self._guard(WHY_PSU, probe)
        self.assertEqual(e.pl_ceiling, 5)
        self.assertEqual(e.clk_ceiling, 0)
        self.assertEqual(hang.get("pl"), 10)
        self.assertNotIn("uv", hang)

    def test_manual_power_marker_not_blamed_on_power_limit(self):
        probe = {"uv": -80, "vram": 0, "pl": 10, "clk": 0, "stage": "power", "auto": False, "test": "x", "t": "", "ts": 1}
        e, hang = self._guard(WHY_PSU, probe)
        self.assertNotIn("pl", hang)
        self.assertEqual(e.pl_ceiling, 999)
        self.assertEqual(hang.get("uv"), -80)

    def test_whea_restart_attributed_to_vram(self):
        probe = {"uv": -80, "vram": 2600, "pl": 10, "clk": 100, "stage": "vram", "test": "x", "t": "", "ts": 1}
        e, hang = self._guard("hardware error reported (WHEA 18)", probe)
        self.assertEqual(hang.get("vram"), 2600)
        self.assertNotIn("pl", hang)
        self.assertEqual(e.pl_ceiling, 999)

    def test_cpu_machine_check_not_stored_as_gpu_limit(self):
        probe = {"uv": -102, "vram": 2663, "pl": 0, "clk": 0, "stage": "vram", "auto": True, "test": "x", "t": "", "ts": 1}
        why = ("CPU machine-check error (WHEA 18, processor core) – the CPU crashed, not the graphics card; " + WHY_PSU)
        e, hang = self._guard(why, probe)
        self.assertEqual(hang, {})
        self.assertEqual(e.pl_ceiling, 999)

    def test_watchdog_timeout_in_vram_step_stored_as_vram_limit(self):
        probe = {"uv": -102, "vram": 2663, "pl": 0, "clk": 0, "stage": "vram", "auto": True,
                 "test": "applied (between tests)", "t": "", "ts": 1}
        why = ("CPU core watchdog timeout (WHEA 18, MCA bank 5) – a core waited too long on a device, typically the graphics "
               "card hanging = system hang; " + WHY_PSU)
        e, hang = self._guard(why, probe)
        self.assertEqual(hang.get("vram"), 2638)      # hung while SWITCHING to 2663 -> one step below is unsafe too
        self.assertEqual(e.vram_max, 2613)
        probe["test"] = "vram"                         # hung DURING a test at 2663 -> 2663 itself is the limit
        e, hang = self._guard(why, probe)
        self.assertEqual(hang.get("vram"), 2663)

    def _tuner_calls(self, applied):
        t = autotuner.RDNA3AutoTuner.__new__(autotuner.RDNA3AutoTuner)
        t.ft = 0
        t.emit_telemetry = lambda **k: None
        calls = []

        def bridge(args, quiet=False):
            calls.append([str(a) for a in args])
            return dict(applied) if args[0] == "--get-applied" else {"status": "ok"}
        t.call_bridge = bridge
        return t, calls

    def test_vram_switch_at_stock_voltage(self):
        orig = autotuner.VRAM_SWITCH_SETTLE_S
        autotuner.VRAM_SWITCH_SETTLE_S = 0
        try:
            t, calls = self._tuner_calls({"status": "ok", "vram_mhz": 2613, "fast_timing": 0})
            self.assertTrue(t.smart_apply(-102, 2638, None))
            self.assertEqual(calls, [["--get-applied"], ["--set-uv", "0"], ["--set-vram", "2638", "0"], ["--set-uv", "-102"]])
            t, calls = self._tuner_calls({"status": "ok", "vram_mhz": 2638, "fast_timing": 0})
            self.assertTrue(t.smart_apply(-110, 2638, None))
            self.assertEqual(calls, [["--get-applied"], ["--set-uv", "-110"]])
        finally:
            autotuner.VRAM_SWITCH_SETTLE_S = orig

    def test_slow_bridge_commands_get_long_timeout(self):
        t = autotuner.RDNA3AutoTuner.__new__(autotuner.RDNA3AutoTuner)
        t.gpu_id, t.pci_bus = 3072, 12
        seen = {}

        class R:
            stdout, stderr, returncode = '{"status": "ok"}', "", 0

        def run(argv, **k):
            seen[argv[3]] = k["timeout"]
            return R()
        orig_run, orig_exists = autotuner.subprocess.run, autotuner.os.path.exists
        autotuner.subprocess.run, autotuner.os.path.exists = run, (lambda p: True)
        try:
            for c in (["--reset"], ["--set-vram", 2588, 0], ["--status"], ["--set-uv", -78]):
                t._call_bridge(c, quiet=True)
        finally:
            autotuner.subprocess.run, autotuner.os.path.exists = orig_run, orig_exists
        self.assertEqual(seen, {"--reset": autotuner.BRIDGE_SLOW_TIMEOUT_S, "--set-vram": autotuner.BRIDGE_SLOW_TIMEOUT_S,
                                "--status": 10, "--set-uv": 10})

    def test_at_factory_reads_back(self):
        lim = {"status": "ok", "volt_default": 1150, "vram_default": 2438}
        t, _ = self._tuner_calls({"status": "ok", "volt_mv": 1150, "vram_mhz": 2438, "fast_timing": 0, "power_pct": 0})
        t.call_bridge = (lambda orig: lambda a, quiet=False: dict(lim) if a[0] == "--get-limits" else orig(a, quiet))(t.call_bridge)
        self.assertTrue(t.at_factory())
        t, _ = self._tuner_calls({"status": "ok", "volt_mv": 1072, "vram_mhz": 2578, "fast_timing": 1, "power_pct": -10})
        t.call_bridge = (lambda orig: lambda a, quiet=False: dict(lim) if a[0] == "--get-limits" else orig(a, quiet))(t.call_bridge)
        self.assertFalse(t.at_factory())

    def test_power_limit_range_from_driver_or_fallback(self):
        class R:
            stdout = '{"status": "ok", "volt_min": 700, "power_min": -10, "power_max": 15, "power_cur": 0}'
        orig = autotuner.subprocess.run
        try:
            autotuner.subprocess.run = lambda *a, **k: R()
            self.assertEqual(autotuner.power_limit_range(3072), (-10, 15))
            R.stdout = '{"status": "ok", "volt_min": 700}'                     # old bridge without power keys
            self.assertEqual(autotuner.power_limit_range(3072), autotuner.RDNA3_PL_RANGE)
            R.stdout = '{"status": "ok", "power_min": -20, "power_max": 25}'   # wider than any RX 7000: RX 7000 range only
            self.assertEqual(autotuner.power_limit_range(), (-10, 20))
            R.stdout = '{"status": "ok", "power_min": -10, "power_max": 12}'   # RX 7600
            self.assertEqual(autotuner.power_limit_range(), (-10, 12))
        finally:
            autotuner.subprocess.run = orig

    def test_goal_grid_stays_in_card_power_range(self):
        class P(_DummyPlatform):
            def smart_power_range(self): return (-10, 12)                      # RX 7600 driver range
        with tempfile.TemporaryDirectory() as td:
            up = autotuner.GOAL_PROFILES["gamer"]
            e = smart_engine.SmartEngine(P(), td, "balanced", base_vram=2425, gpu_name="SIM", goal_cfg=up)
            self.assertEqual(e.goal_plan()["pl_grid"], [0, 5, 10, 12])
            e = smart_engine.SmartEngine(P(), td, "balanced", base_vram=2425, gpu_name="SIM",
                                         goal_cfg={"label": "x", "pl_mode": "down", "pl_grid": [0, -10, -20, -30]})
            self.assertEqual(e.goal_plan()["pl_grid"], [0, -10])
        class P20(_DummyPlatform):
            def smart_power_range(self): return (-10, 20)                      # RX 7600 XT
        with tempfile.TemporaryDirectory() as td:
            e = smart_engine.SmartEngine(P20(), td, "balanced", base_vram=2425, gpu_name="SIM", goal_cfg=autotuner.GOAL_PROFILES["gamer"])
            self.assertEqual(e.goal_plan()["pl_grid"], [0, 5, 10, 15, 20])

    def test_crash_info_classifies_cpu_whea(self):
        class R:
            stdout = "KP41 0\nWHEA-WDT 18\nWHEA-CPU 18\nMicrosoft-Windows-WHEA-Logger 18\nSHUT 12/7/2026 5:24:56 PM\n"
        t = autotuner.RDNA3AutoTuner.__new__(autotuner.RDNA3AutoTuner)
        orig = autotuner.subprocess.run
        autotuner.subprocess.run = lambda *a, **k: R()
        try:
            why = t.smart_crash_info(1)
        finally:
            autotuner.subprocess.run = orig
        self.assertTrue(why.startswith("CPU machine-check error (WHEA 18"), why)
        self.assertIn("hardware error reported (Microsoft-Windows-WHEA-Logger 18)", why)
        self.assertIn("CPU core watchdog timeout (WHEA 18, MCA bank 5)", why)
        self.assertIn("unexpected shutdown at 12/7/2026 5:24:56 PM", why)


@unittest.skipIf(os.environ.get("SKIP_SIM") == "1", "SKIP_SIM=1")
class TestRdna3Sim(unittest.TestCase):
    def setUp(self):
        self._clean()

    def tearDown(self):
        self._clean()

    @staticmethod
    def _clean():
        shutil.rmtree(SIM_WORK, ignore_errors=True)
        if os.path.exists(SIM_FLAG):
            os.remove(SIM_FLAG)

    def _sim(self, preset, **env):
        e = dict(os.environ)
        for k in ("SIM_GOAL", "SIM_RESTART_PL", "SIM_HARDEN_CRASH_PL", "SIM_DESKTOP_EDGE", "SIM_CRASH_WHY"):
            e.pop(k, None)
        e.update(env)
        return subprocess.run([sys.executable, os.path.join(HERE, "run_sim.py"), preset, "1"],
                              capture_output=True, text=True, env=e, timeout=300, encoding="utf-8", errors="replace")

    @staticmethod
    def _result(out):
        for line in out.splitlines():
            if line.startswith("RESULT_JSON "):
                return json.loads(line[len("RESULT_JSON "):])
        return None

    def test_max_fps_restart_limits_power_limit(self):
        r1 = self._sim("aggressive", SIM_GOAL="performance", SIM_RESTART_PL="10")
        self.assertEqual(r1.returncode, 3, r1.stdout[-1500:] + r1.stderr[-800:])
        r2 = self._sim("aggressive", SIM_GOAL="performance", SIM_RESTART_PL="10")
        self.assertEqual(r2.returncode, 0, r2.stdout[-1500:] + r2.stderr[-800:])
        self.assertIn("power-limit search stays at or below +5 %", r2.stdout)
        res = self._result(r2.stdout)
        self.assertIsNotNone(res)
        self.assertLessEqual(int((res.get("pl_result") or {}).get("pct", 0)), 5)
        self.assertIn("perf_loss", res["pl_result"])        # the result summary reports the perf test, not GFLOPS

    def test_hardening_backs_off_power_limit(self):
        r = self._sim("aggressive", SIM_GOAL="performance", SIM_HARDEN_CRASH_PL="5")
        self.assertEqual(r.returncode, 0, r.stdout[-1500:] + r.stderr[-800:])
        self.assertIn("crash at a raised power limit / clock", r.stdout)
        res = self._result(r.stdout)
        self.assertIsNotNone(res)
        self.assertLess(int(res.get("power", 0)), 5)

    def test_desktop_check_limits_voltage(self):
        edge = -40  # without the edge the aggressive run ends at -49 mV
        r = self._sim("aggressive", SIM_DESKTOP_EDGE=str(edge))
        self.assertEqual(r.returncode, 0, r.stdout[-1500:] + r.stderr[-800:])
        self.assertIn("desktop / idle:", r.stdout)
        res = self._result(r.stdout)
        self.assertIsNotNone(res)
        self.assertGreaterEqual(int(res["uv"]), edge)


if __name__ == "__main__":
    unittest.main()
