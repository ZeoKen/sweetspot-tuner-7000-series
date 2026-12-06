"""Unit & integration tests for iGPU auto-skip and Multi-GPU PCI-bus synchronization."""
import json
import os
import sys
import tempfile
import threading
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import ai_stress
import autotuner
import i18n
import linux_sysfs_bridge
import smart_engine


class _DummyPlatform:
    stop_event = threading.Event()
    def log(self, _m): pass
    def smart_apply(self, _u, _v, _c): return True
    def smart_reset(self): pass
    def smart_status(self): return {"power_w": 200, "gpu_mhz": 3100, "hotspot_c": 70}
    def smart_driver_reset_since(self, _t): return False
    def smart_clock_cap_info(self): return {"supported": False}
    def smart_set_power(self, _p): return True
    def smart_measure(self, _s): return {"ok": True, "gflops": 8000, "power_w": 220, "clock_mhz": 3100}
    def smart_ai_soak(self, _s): return ("skip", "")
    def smart_cooldown(self, _t, _m): pass
    def smart_progress(self, _r, _s): pass


class TestGpuSelection(unittest.TestCase):
    def test_igpu_classification(self):
        self.assertTrue(autotuner._is_integrated_radeon("AMD Radeon(TM) Graphics", 512))
        self.assertTrue(autotuner._is_integrated_radeon("AMD Radeon Graphics", 2048))
        self.assertTrue(autotuner._is_integrated_radeon("AMD Radeon 780M Graphics", 512))
        self.assertFalse(autotuner._is_integrated_radeon("AMD Radeon RX 7800 XT", 16304))
        self.assertFalse(autotuner._is_integrated_radeon("AMD Radeon RX 7600 XT", 16384))
        self.assertFalse(autotuner._is_integrated_radeon("AMD Radeon RX 7900 XTX", 24576))
        self.assertFalse(autotuner._is_integrated_radeon("AMD Radeon PRO W7900", 49152))

    def test_pick_default_skips_igpu(self):
        gpus = [
            {"index": 0, "unique_id": 256, "pci_bus": 1, "name": "AMD Radeon(TM) Graphics", "type": "integrated", "vram_mb": 512},
            {"index": 1, "unique_id": 12032, "pci_bus": 47, "name": "AMD Radeon RX 7800 XT", "type": "discrete", "vram_mb": 16304},
        ]
        sel = autotuner.pick_default_gpu(gpus)
        self.assertEqual(sel["name"], "AMD Radeon RX 7800 XT")
        self.assertEqual(sel["pci_bus"], 47)

    def test_pick_preferred_in_dual_gpu(self):
        gpus = [
            {"index": 0, "unique_id": 3072, "pci_bus": 12, "name": "AMD Radeon RX 7800 XT", "type": "discrete", "vram_mb": 16304},
            {"index": 1, "unique_id": 12032, "pci_bus": 47, "name": "AMD Radeon RX 7800 XT", "type": "discrete", "vram_mb": 16304},
        ]
        sel = autotuner.pick_default_gpu(gpus, preferred_uid=12032)
        self.assertEqual(sel["pci_bus"], 47)
        sel_bus = autotuner.pick_default_gpu(gpus, preferred_uid="bus:12")
        self.assertEqual(sel_bus["unique_id"], 3072)
        # Missing preferred UID falls back cleanly to first discrete GPU
        sel_fallback = autotuner.pick_default_gpu(gpus, preferred_uid=99999)
        self.assertEqual(sel_fallback["unique_id"], 3072)

    def test_live_list_radeon_gpus(self):
        if os.name != "nt" or not os.path.exists(autotuner.BRIDGE_EXE):
            self.skipTest("Windows ADLX bridge not present")
        gpus = autotuner.list_radeon_gpus()
        self.assertTrue(len(gpus) >= 1)
        sel = autotuner.pick_default_gpu(gpus)
        self.assertEqual(sel["type"], "discrete")
        self.assertIsNotNone(sel["pci_bus"])
        self.assertGreaterEqual(sel["pci_bus"], 0)

    def test_smart_engine_profile_pci_bus_isolation(self):
        with tempfile.TemporaryDirectory() as td:
            e1 = smart_engine.SmartEngine(_DummyPlatform(), td, "balanced", gpu_name="AMD Radeon RX 7800 XT", pci_bus=47)
            e1.save_profile(uv_limit=-80)
            self.assertEqual(e1.load_profile().get("uv_limit"), -80)
            # Identical card name on a different PCI slot must NOT inherit bus 47's profile
            e2 = smart_engine.SmartEngine(_DummyPlatform(), td, "balanced", gpu_name="AMD Radeon RX 7800 XT", pci_bus=12)
            self.assertEqual(e2.load_profile(), {})
            # Legacy profile without pci_bus still loads cleanly
            with open(os.path.join(td, "card_profile.json"), "w", encoding="utf-8") as f:
                json.dump({"gpu": "AMD Radeon RX 7800 XT", "uv_limit": -70}, f)
            self.assertEqual(e2.load_profile().get("uv_limit"), -70)

    def test_ai_stress_torch_device_picker(self):
        class _Props:
            def __init__(self, name, bus, mem):
                self.name, self.pci_bus_id, self.total_memory = name, bus, mem

        class _FakeCuda:
            def __init__(self, devs):
                self._devs = devs
            def device_count(self):
                return len(self._devs)
            def get_device_properties(self, idx):
                return self._devs[idx]

        class _FakeTorch:
            def __init__(self, devs):
                self.cuda = _FakeCuda(devs)

        ft = _FakeTorch([
            _Props("AMD Radeon(TM) Graphics", 1, 512 * 1024**2),
            _Props("AMD Radeon RX 7800 XT", 47, 16 * 1024**3),
        ])
        # Default must skip iGPU at index 0 and pick discrete RX 7800 XT at index 1
        idx, err = ai_stress._select_torch_device(ft, -1, "")
        self.assertIsNone(err)
        self.assertEqual(idx, 1)
        # Explicit PCI bus match
        idx, err = ai_stress._select_torch_device(ft, 47, "")
        self.assertIsNone(err)
        self.assertEqual(idx, 1)
        # Explicit PCI bus mismatch must fail cleanly (never silently run on wrong GPU)
        idx, err = ai_stress._select_torch_device(ft, 99, "")
        self.assertIsNone(idx)
        self.assertIn("99", err)

    def test_linux_igpu_classification(self):
        self.assertTrue(linux_sysfs_bridge._is_integrated_name("AMD Radeon(TM) Graphics", 512))
        self.assertTrue(linux_sysfs_bridge._is_integrated_name("AMD Raphael", 512))
        self.assertFalse(linux_sysfs_bridge._is_integrated_name("AMD Radeon RX 9070 XT", 16384))

    def test_all_i18n_new_keys_present(self):
        keys = [
            "Switch between detected AMD graphics cards. Integrated GPUs are skipped automatically when a discrete card is present.",
            "Switch GPU ▾",
            "Graphics card",
            "Choose which AMD graphics card to tune, check or reset.",
            "Choose GPU …",
            "Ignored integrated GPU: {names}",
            "Detected: {name} (integrated GPU ignored automatically)",
        ]
        for code in i18n.CODES:
            if code == "en":
                continue
            mod = i18n._module(code)
            for k in keys:
                self.assertIn(k, mod.T, f"Missing key in i18n_{code}: {k}")


if __name__ == "__main__":
    unittest.main()
