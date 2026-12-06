"""Logon apply PowerShell script, run against a fake bridge / stress tool (Windows only, no hardware)."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import autotuner

FAKE_BRIDGE_PY = r'''import json, os, sys
here = os.path.dirname(os.path.abspath(__file__))
a = sys.argv[1:]
with open(os.path.join(here, "calls.txt"), "a", encoding="utf-8") as f:
    f.write(" ".join(a) + "\n")
cmd = a[0] if a else ""
if os.environ.get("FAKE_FAIL") == cmd:
    print(json.dumps({"error": "x"}))
elif cmd == "--status":
    print(json.dumps({"gpu_name": "x"}))
elif cmd == "--set-uv":
    print(json.dumps({"status": "ok", "readback_mv": 1090}))
elif cmd == "--get-applied":
    print(json.dumps({"status": "ok", "volt_mv": 1090, "max_freq": 2665, "vram_mhz": 2600, "fast_timing": 0, "power_pct": 10}))
else:
    print(json.dumps({"status": "ok"}))
'''


@unittest.skipUnless(os.name == "nt", "PowerShell logon script is Windows only")
class TestLogonScript(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="sweetspot_logon_")
        self.vals_path = os.path.join(self.d, "sweetspot_values.json")
        self.canary = os.path.join(self.d, "boot_canary.lock")
        self.calls = os.path.join(self.d, "calls.txt")
        vals = {"uv_mv": -60, "vram_oc": True, "vram_mhz": 2600, "fast_timing": 0, "power_pct": 10, "clock_cap": 2665,
                "fan": None, "gpu_id": None, "pci_bus": None, "bad_logons": 0, "disabled": False, "driver": None,
                "last_apply": "2026-01-01T00:00:00", "base_vram_mhz": 2425, "heal_mv": 10, "heal_vram_mhz": 15, "heals": 0}
        self.write_vals(vals)
        with open(os.path.join(self.d, "fake_bridge.py"), "w", encoding="utf-8") as f:
            f.write(FAKE_BRIDGE_PY)
        with open(os.path.join(self.d, "fake_bridge.cmd"), "w", encoding="ascii") as f:
            f.write(f'@echo off\r\n"{sys.executable}" "%~dp0fake_bridge.py" %*\r\n')
        with open(os.path.join(self.d, "fake_stress.cmd"), "w", encoding="ascii") as f:
            f.write("@echo off\r\nif \"%FAKE_STRESS_RC%\"==\"\" exit /b 0\r\nexit /b %FAKE_STRESS_RC%\r\n")
        with open(os.path.join(self.d, "apply_sweetspot.ps1"), "w", encoding="utf-8-sig") as f:
            f.write(autotuner.render_logon_script(self.d, "SweetSpotTest_DoesNotExist"))

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def write_vals(self, vals):
        with open(self.vals_path, "w", encoding="utf-8") as f:
            json.dump(vals, f)

    def vals(self):
        with open(self.vals_path, encoding="utf-8-sig") as f:
            return json.load(f)

    def update_vals(self, **kw):
        v = self.vals()
        v.update(kw)
        self.write_vals(v)

    def run_script(self, probe=None, **env):
        e = dict(os.environ)
        e.pop("FAKE_FAIL", None)
        e.pop("FAKE_STRESS_RC", None)
        e.update(env)
        return subprocess.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", os.path.join(self.d, "apply_sweetspot.ps1"),
             "-Dir", self.d, "-Bridge", os.path.join(self.d, "fake_bridge.cmd"), "-Stress", os.path.join(self.d, "fake_stress.cmd"),
             "-TaskName", "SweetSpotTest_DoesNotExist", "-Fast"] + (["-ShutdownProbe", probe] if probe else []),
            capture_output=True, text=True, env=e, timeout=120, encoding="utf-8", errors="replace")

    def call_cmds(self):
        if not os.path.exists(self.calls):
            return []
        with open(self.calls, encoding="utf-8") as f:
            return [ln.split()[0] for ln in f.read().splitlines() if ln.strip()]

    def log_text(self):
        p = os.path.join(self.d, "watchdog.log")
        if not os.path.exists(p):
            return ""
        with open(p, encoding="utf-8", errors="replace") as f:
            return f.read()

    def set_canary(self, stage):
        with open(self.canary, "w", encoding="ascii") as f:
            f.write(stage)

    def test_clean_logon(self):
        r = self.run_script()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr + self.log_text())
        cmds = self.call_cmds()
        order = ["--status", "--reset", "--set-power", "--set-uv", "--set-vram", "--set-clock", "--get-applied"]
        pos = []
        for c in order:
            self.assertIn(c, cmds)
            pos.append(cmds.index(c))
        self.assertEqual(pos, sorted(pos), cmds)
        self.assertFalse(os.path.exists(self.canary))
        self.assertEqual(self.vals()["bad_logons"], 0)
        self.assertIn("logon apply verified", self.log_text())

    def test_canary_vram_degrades_to_factory(self):
        self.set_canary("vram")
        r = self.run_script(probe="crash")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr + self.log_text())
        self.assertEqual(self.call_cmds(), ["--reset"])
        v = self.vals()
        self.assertFalse(v["vram_oc"])
        self.assertIsNone(v["clock_cap"])
        self.assertEqual(v["bad_logons"], 1)
        self.assertFalse(v["disabled"])
        self.assertFalse(os.path.exists(self.canary))

    def test_second_failed_logon_disables(self):
        self.update_vals(bad_logons=1)
        self.set_canary("power_uv")
        r = self.run_script(probe="crash")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr + self.log_text())
        v = self.vals()
        self.assertTrue(v["disabled"])
        self.assertEqual(v["uv_mv"], -50)
        self.assertFalse(os.path.exists(self.canary))

    def test_canary_after_cpu_crash_not_counted(self):
        self.set_canary("vram")
        r = self.run_script(probe="cpu")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr + self.log_text())
        v = self.vals()
        self.assertEqual(v["bad_logons"], 0)
        self.assertTrue(v["vram_oc"])
        self.assertFalse(v["disabled"])
        self.assertIn("CPU machine-check", self.log_text())
        self.assertIn("logon apply verified", self.log_text())

    def test_disabled_does_nothing(self):
        self.update_vals(disabled=True)
        r = self.run_script()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr + self.log_text())
        self.assertFalse(os.path.exists(self.calls))

    def test_desktop_check_failure(self):
        r = self.run_script(FAKE_STRESS_RC="2")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr + self.log_text())
        v = self.vals()
        self.assertEqual(v["bad_logons"], 1)
        self.assertFalse(v["vram_oc"])
        self.assertEqual(self.call_cmds()[-1], "--reset")
        self.assertFalse(os.path.exists(self.canary))

    def test_bridge_rejects_voltage(self):
        r = self.run_script(FAKE_FAIL="--set-uv")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr + self.log_text())
        self.assertEqual(self.vals()["bad_logons"], 1)
        self.assertFalse(os.path.exists(self.canary))

    def test_clean_shutdown_canary_ignored(self):
        self.set_canary("verify")
        r = self.run_script(probe="clean")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr + self.log_text())
        self.assertIn("--set-uv", self.call_cmds())
        v = self.vals()
        self.assertEqual(v["bad_logons"], 0)
        self.assertTrue(v["vram_oc"])
        self.assertFalse(os.path.exists(self.canary))

    def test_desktop_check_not_run_is_skipped(self):
        r = self.run_script(FAKE_STRESS_RC="3")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr + self.log_text())
        self.assertEqual(self.vals()["bad_logons"], 0)
        self.assertIn("logon apply verified", self.log_text())

    def test_vram_rejection_second_time_disables(self):
        self.update_vals(bad_logons=1)
        r = self.run_script(FAKE_FAIL="--set-vram")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr + self.log_text())
        v = self.vals()
        self.assertTrue(v["disabled"])
        self.assertFalse(v["vram_oc"])
        self.assertFalse(os.path.exists(self.canary))


if __name__ == "__main__":
    unittest.main()
