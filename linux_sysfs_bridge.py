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


def _pci_slot_and_bus(device_path):
    """Extract PCI slot (e.g. '0000:03:00.0') and decimal bus number (e.g. 3) from a DRM device symlink."""
    try:
        slot = os.path.basename(os.path.realpath(device_path))
        m = re.match(r"^[0-9a-fA-F]{4}:([0-9a-fA-F]{2}):[0-9a-fA-F]{2}\.[0-9a-fA-F]$", slot)
        if m:
            return slot, int(m.group(1), 16)
    except Exception:
        pass
    return "", -1


def _is_integrated_name(name, vram_mb=0):
    lc = str(name or "").lower()
    if re.search(r"\brx\s*\d{3,4}\b", lc) or "pro " in lc or "instinct" in lc or re.search(r"\bw[67]\d{3}\b", lc):
        return False
    if any(k in lc for k in ("radeon(tm) graphics", "radeon graphics", "raphael", "granite ridge",
                             "phoenix", "rembrandt", "cezanne", "renoir", "barcelo", "vega ", "780m", "890m", "680m")):
        return True
    return 0 < int(vram_mb or 0) <= 2048


def _gpu_name_for_device(device_path, pci_slot=""):
    if device_path:
        try:
            pn = os.path.join(device_path, "product_name")
            if os.path.exists(pn):
                txt = open(pn, "r", encoding="utf-8", errors="ignore").read().strip()
                if txt:
                    return txt
        except Exception:
            pass
    try:
        cmd = f"lspci -s {pci_slot} 2>/dev/null" if pci_slot else "lspci -d 1002: 2>/dev/null | grep -iE 'vga|display' | head -1"
        out = os.popen(cmd).read().strip()
        m = re.search(r"\[(Radeon[^\]]+)\]", out)
        if m:
            return "AMD " + m.group(1)
        m2 = re.search(r":\s*(.+)$", out)
        if m2 and "amd" in m2.group(1).lower():
            return m2.group(1).strip()
    except Exception:
        pass
    return "AMD Radeon RDNA 4 GPU"


def list_amd_gpus():
    """Enumerate all AMD DRM GPUs, sorted with OverDrive-capable discrete GPUs first (iGPUs last)."""
    gpus = []
    for idx, card in enumerate(sorted(glob.glob("/sys/class/drm/card[0-9]*/device"))):
        vendor_path = os.path.join(card, "vendor")
        if not os.path.exists(vendor_path):
            continue
        try:
            if "0x1002" not in open(vendor_path, "r").read().strip().lower():
                continue
        except Exception:
            continue
        card_name = os.path.basename(os.path.dirname(card))
        pci_slot, pci_bus = _pci_slot_and_bus(card)
        vram_mb = read_int(os.path.join(card, "mem_info_vram_total"), 1024 * 1024)
        overdrive = os.path.exists(os.path.join(card, "pp_od_clk_voltage"))
        name = _gpu_name_for_device(card, pci_slot)
        gtype = "integrated" if _is_integrated_name(name, vram_mb) else "discrete"
        gpus.append({
            "index": idx,
            "card": card_name,
            "device_path": card,
            "pci_slot": pci_slot,
            "pci_bus": pci_bus,
            "name": name,
            "type": gtype,
            "vram_mb": vram_mb,
            "overdrive": overdrive,
        })
    gpus.sort(key=lambda g: (0 if g["overdrive"] else 1, 0 if g["type"] == "discrete" else 1, -int(g["vram_mb"] or 0), g["card"]))
    return gpus


def find_amd_gpu(gpu_spec=None):
    gpus = list_amd_gpus()
    if gpu_spec is not None and str(gpu_spec).strip() != "":
        s = str(gpu_spec).strip()
        sl = s.lower()
        bus_req = None
        if sl.startswith("bus:"):
            try:
                bus_req = int(sl[4:])
            except ValueError:
                bus_req = -999
        elif sl.isdigit():
            bus_req = int(sl)
        for g in gpus:
            if g["card"].lower() == sl or g["device_path"] == s or (g["pci_slot"] and g["pci_slot"].lower() == sl):
                return g["device_path"] if g["overdrive"] else None
            if bus_req is not None and g["pci_bus"] == bus_req:
                return g["device_path"] if g["overdrive"] else None
        if sl.isdigit():
            i = int(sl)
            if 0 <= i < len(gpus) and gpus[i]["overdrive"]:
                return gpus[i]["device_path"]
        return None
    for g in gpus:
        if g["overdrive"]:
            return g["device_path"]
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

    def __init__(self, gpu=None):
        self.gpu_spec = gpu
        self.device = find_amd_gpu(gpu)
        self.hwmon = get_hwmon_path(self.device) if self.device else None
        self.pci_slot, self.pci_bus = _pci_slot_and_bus(self.device) if self.device else ("", -1)
        self.card_name = os.path.basename(os.path.dirname(self.device)) if self.device else ""

    def _check(self, need_root=False):
        if not self.device:
            if self.gpu_spec:
                return {"error": f"Requested AMD GPU '{self.gpu_spec}' not found or OverDrive not enabled."}
            return {"error": "No AMD GPU with enabled OverDrive found. Set amdgpu.ppfeaturemask=0xffffffff and reboot."}
        if need_root and os.geteuid() != 0:
            return {"error": "Root privileges (sudo) required to write to sysfs"}
        return None

    def gpu_name(self):
        return _gpu_name_for_device(self.device, self.pci_slot)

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
        return {"status": "ok", "gpu_name": self.gpu_name(), "card": self.card_name, "pci_bus": self.pci_bus,
                "hotspot_c": hotspot, "gpu_mhz": gpu_mhz, "gfx_mhz": gpu_mhz,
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
    parser.add_argument("--list-gpus", action="store_true", help="List detected AMD GPUs with card name, PCI bus and type")
    parser.add_argument("--gpu", default=None, help="Select GPU by card (card1), PCI slot (0000:03:00.0) or bus (bus:3)")
    parser.add_argument("--status", action="store_true")
    parser.add_argument("--set-uv", type=int, help="Voltage offset in mV (e.g. -30)")
    parser.add_argument("--set-vram", nargs="+", type=int, metavar="FREQ_MHZ", help="VRAM clock in MHz (a second value is accepted and ignored)")
    parser.add_argument("--set-power", type=int, help="Power limit in percent relative to default (e.g. -5)")
    parser.add_argument("--get-clock", action="store_true", help="Boost-clock cap support and range")
    parser.add_argument("--set-clock", type=int, help="Boost-clock cap (offset on RDNA 4, absolute MHz on RDNA 2/3)")
    parser.add_argument("--reset", action="store_true")
    args = parser.parse_args()
    if args.list_gpus:
        print(json.dumps({"status": "ok", "gpus": list_amd_gpus()}))
        sys.exit(0)
    b = RDNA4LinuxSysfsBridge(gpu=args.gpu)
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
