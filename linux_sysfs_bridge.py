#!/usr/bin/env python3
"""RDNA 4 Linux bridge: amdgpu OverDrive (pp_od_clk_voltage) + hwmon telemetry.

Used as a module by autotuner_linux.py (class RDNA4LinuxSysfsBridge) and as a CLI by the systemd service:
    linux_sysfs_bridge.py --status | --set-uv <mV> | --set-vram <MHz> <flag> | --set-power <percent> | --reset"""
import argparse
import glob
import json
import os
import re
import sys


def find_amd_gpu():
    for card in sorted(glob.glob("/sys/class/drm/card[0-9]*/device")):
        vendor_path = os.path.join(card, "vendor")
        if os.path.exists(vendor_path):
            with open(vendor_path, "r") as f:
                if "0x1002" in f.read().strip():
                    if os.path.exists(os.path.join(card, "pp_od_clk_voltage")):
                        return card
    return None


def get_hwmon_path(device_path):
    hwmons = glob.glob(os.path.join(device_path, "hwmon", "hwmon*"))
    return hwmons[0] if hwmons else None


def read_int(path, scale=1):
    try:
        with open(path, "r") as f:
            return int(f.read().strip()) // scale
    except Exception:
        return 0


def get_od_ranges(device_path):
    od_file = os.path.join(device_path, "pp_od_clk_voltage")
    ranges = {"vram_min": 500, "vram_max": 3000, "vo_min": -200, "vo_max": 0}
    try:
        with open(od_file, "r") as f:
            content = f.read()
        m_vram = re.search(r"MCLK:\s*(\d+)Mhz\s*(\d+)Mhz", content)
        if m_vram:
            ranges["vram_min"] = int(m_vram.group(1))
            ranges["vram_max"] = int(m_vram.group(2))
        # voltage-offset range: "VO:" (RDNA 4 kernels) or "VDDGFX_OFFSET:" (RDNA 3), units mV/mv
        m_vo = re.search(r"(?:\bVO|VDDGFX_OFFSET):\s*(-?\d+)\s*mV\s*(-?\d+)\s*mV", content.split("OD_RANGE:")[-1], re.I)
        if m_vo:
            ranges["vo_min"] = int(m_vo.group(1))
            ranges["vo_max"] = int(m_vo.group(2))
        # current max memory clock (= stock right after a reset). Linux reports the real memory clock, which is half
        # the "effective" value Adrenalin shows on Windows for GDDR6 (e.g. 1250 here = 2500 there).
        m_mc = re.search(r"OD_MCLK:\s*\n\s*0:\s*\d+\s*Mhz\s*\n\s*1:\s*(\d+)\s*Mhz", content, re.I)
        if m_mc:
            ranges["mclk_cur"] = int(m_mc.group(1))
    except Exception:
        pass
    return ranges


class RDNA4LinuxSysfsBridge:
    """All methods return a dict; failures are reported as {"error": "..."} instead of raising."""

    def __init__(self):
        self.device = find_amd_gpu()
        self.hwmon = get_hwmon_path(self.device) if self.device else None

    def _check(self, need_root=False):
        if not self.device:
            return {"error": "No AMD GPU with enabled OverDrive found. Set amdgpu.ppfeaturemask=0xffffffff and reboot."}
        if need_root and os.geteuid() != 0:
            return {"error": "Root privileges (sudo) required to write to sysfs"}
        return None

    def gpu_name(self):
        try:
            out = os.popen("lspci -d 1002: 2>/dev/null | grep -iE 'vga|display' | head -1").read().strip()
            m = re.search(r"\[(Radeon[^\]]+)\]", out)
            return ("AMD " + m.group(1)) if m else "AMD Radeon RDNA 4 GPU"
        except Exception:
            return "AMD Radeon RDNA 4 GPU"

    def get_telemetry(self):
        err = self._check()
        if err:
            return err
        if not self.hwmon:
            return {"error": "No hwmon interface found"}
        h = self.hwmon
        hotspot = read_int(os.path.join(h, "temp2_input"), 1000) or read_int(os.path.join(h, "temp1_input"), 1000)
        gpu_mhz = read_int(os.path.join(h, "freq1_input"), 1000000)
        power_w = read_int(os.path.join(h, "power1_average"), 1000000) or read_int(os.path.join(h, "power1_input"), 1000000)
        return {"status": "ok", "gpu_name": self.gpu_name(), "hotspot_c": hotspot, "gpu_mhz": gpu_mhz, "gfx_mhz": gpu_mhz,
                "vram_mhz": read_int(os.path.join(h, "freq2_input"), 1000000), "power_w": power_w,
                "fan_rpm": read_int(os.path.join(h, "fan1_input")), "limits": get_od_ranges(self.device)}

    def _write_od(self, commands):
        err = self._check(need_root=True)
        if err:
            return err
        try:
            with open(os.path.join(self.device, "pp_od_clk_voltage"), "w") as f:
                for cmd in commands:
                    f.write(f"{cmd}\n")
                    f.flush()
                f.write("c\n")
                f.flush()
            return {"status": "ok"}
        except Exception as e:
            return {"error": f"Failed to write pp_od_clk_voltage ({e}). Is amdgpu.ppfeaturemask=0xffffffff set?"}

    def set_uv(self, uv_mv):
        r = get_od_ranges(self.device) if self.device else {}
        if r and uv_mv < r["vo_min"]:
            return {"error": f"Voltage offset below driver minimum ({r['vo_min']} mV)"}
        return self._write_od([f"vo {int(uv_mv)}"])

    def set_vram(self, vram_mhz):
        r = get_od_ranges(self.device) if self.device else {}
        if r and vram_mhz > r["vram_max"]:
            return {"error": f"VRAM clock exceeds driver maximum ({r['vram_max']} MHz)"}
        return self._write_od([f"m 1 {int(vram_mhz)}"])

    def clock_cap_info(self):
        """Boost-clock cap support. RDNA 4 kernels expose an SCLK offset ("OD_SCLK_OFFSET", written as "s <offset>"),
        RDNA 2/3 an absolute max SCLK ("OD_SCLK: 1: <MHz>", written as "s 1 <MHz>")."""
        err = self._check()
        if err:
            return {"supported": False, **err}
        try:
            content = open(os.path.join(self.device, "pp_od_clk_voltage")).read()
        except Exception as e:
            return {"supported": False, "error": str(e)}
        m = re.search(r"OD_SCLK_OFFSET:\s*\n?\s*(-?\d+)\s*Mhz", content, re.I)
        if m:
            rng = re.search(r"SCLK_OFFSET:\s*(-?\d+)\s*Mhz\s*(-?\d+)\s*Mhz", content.split("OD_RANGE:")[-1], re.I)
            lo, hi = (int(rng.group(1)), int(rng.group(2))) if rng else (-500, 1000)
            return {"supported": True, "mode": "offset", "min": lo, "max": hi, "default": 0, "current": int(m.group(1))}
        m = re.search(r"OD_SCLK:\s*\n\s*0:\s*(\d+)Mhz\s*\n\s*1:\s*(\d+)Mhz", content, re.I)
        if m:
            rng = re.search(r"SCLK:\s*(\d+)Mhz\s*(\d+)Mhz", content.split("OD_RANGE:")[-1], re.I)
            lo, hi = (int(rng.group(1)), int(rng.group(2))) if rng else (500, int(m.group(2)))
            return {"supported": True, "mode": "absolute", "min": lo, "max": hi, "default": int(m.group(2)), "current": int(m.group(2))}
        return {"supported": False}

    def set_clock_cap(self, value):
        info = self.clock_cap_info()
        if not info.get("supported"):
            return {"error": "Boost-clock cap not supported by this kernel/GPU"}
        v = max(info["min"], min(info["max"], int(value)))
        return self._write_od([f"s {v}"] if info["mode"] == "offset" else [f"s 1 {v}"])

    def apply_tuning(self, uv_mv, vram_mhz):
        res = self.set_uv(uv_mv)
        return res if "error" in res else self.set_vram(vram_mhz)

    def set_power_limit(self, percent):
        """Power cap relative to the board default (hwmon power1_cap), e.g. -5 or +10."""
        err = self._check(need_root=True)
        if err:
            return err
        if not self.hwmon:
            return {"error": "No hwmon interface found"}
        default = read_int(os.path.join(self.hwmon, "power1_cap_default"))
        cap_max = read_int(os.path.join(self.hwmon, "power1_cap_max"))
        cap_min = read_int(os.path.join(self.hwmon, "power1_cap_min"))
        if default <= 0:
            return {"error": "power1_cap_default not available"}
        target = int(default * (100 + int(percent)) / 100)
        if cap_max:
            target = min(target, cap_max)
        if cap_min:
            target = max(target, cap_min)
        try:
            with open(os.path.join(self.hwmon, "power1_cap"), "w") as f:
                f.write(str(target))
            return {"status": "ok", "power_cap_w": target // 1000000}
        except Exception as e:
            return {"error": f"Failed to write power1_cap ({e})"}

    def reset(self):
        err = self._check(need_root=True)
        if err:
            return err
        try:
            with open(os.path.join(self.device, "pp_od_clk_voltage"), "w") as f:
                f.write("r\n")
                f.flush()
                f.write("c\n")
                f.flush()
            if self.hwmon:
                default = read_int(os.path.join(self.hwmon, "power1_cap_default"))
                if default > 0:
                    try:
                        with open(os.path.join(self.hwmon, "power1_cap"), "w") as f:
                            f.write(str(default))
                    except Exception:
                        pass
            return {"status": "ok", "action": "reset_to_factory"}
        except Exception as e:
            return {"error": str(e)}


def main():
    parser = argparse.ArgumentParser(description="Universal RDNA 4 Linux sysfs bridge")
    parser.add_argument("--status", action="store_true")
    parser.add_argument("--set-uv", type=int, help="Voltage offset in mV (e.g. -30)")
    parser.add_argument("--set-vram", nargs="+", type=int, metavar="FREQ_MHZ", help="VRAM clock in MHz (a second value is accepted and ignored)")
    parser.add_argument("--set-power", type=int, help="Power limit in percent relative to default (e.g. -5)")
    parser.add_argument("--get-clock", action="store_true", help="Boost-clock cap support and range")
    parser.add_argument("--set-clock", type=int, help="Boost-clock cap (offset on RDNA 4, absolute MHz on RDNA 2/3)")
    parser.add_argument("--reset", action="store_true")
    args = parser.parse_args()
    b = RDNA4LinuxSysfsBridge()
    if args.status:
        res = b.get_telemetry()
    elif args.set_uv is not None:
        res = b.set_uv(args.set_uv)
    elif args.set_vram is not None:
        res = b.set_vram(args.set_vram[0])
    elif args.set_power is not None:
        res = b.set_power_limit(args.set_power)
    elif args.get_clock:
        res = b.clock_cap_info()
    elif args.set_clock is not None:
        res = b.set_clock_cap(args.set_clock)
    elif args.reset:
        res = b.reset()
    else:
        parser.print_help()
        return
    print(json.dumps(res))
    sys.exit(1 if "error" in res else 0)


if __name__ == "__main__":
    main()
