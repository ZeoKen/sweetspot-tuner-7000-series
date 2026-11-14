#!/usr/bin/env python3
import os
import re
import sys
import glob
import json
import argparse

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
        m_vo = re.search(r"VO:\s*(-?\d+)mV\s*(-?\d+)mV", content)
        if m_vo:
            ranges["vo_min"] = int(m_vo.group(1))
            ranges["vo_max"] = int(m_vo.group(2))
    except Exception:
        pass
    return ranges

def get_status(device_path):
    hwmon = get_hwmon_path(device_path)
    if not hwmon:
        print(json.dumps({"error": "No hwmon interface found"}))
        sys.exit(1)

    hotspot = read_int(os.path.join(hwmon, "temp2_input"), 1000)
    if hotspot == 0:
        hotspot = read_int(os.path.join(hwmon, "temp1_input"), 1000)

    gpu_mhz = read_int(os.path.join(hwmon, "freq1_input"), 1000000)
    vram_mhz = read_int(os.path.join(hwmon, "freq2_input"), 1000000)
    power_w = read_int(os.path.join(hwmon, "power1_average"), 1000000)
    if power_w == 0:
        power_w = read_int(os.path.join(hwmon, "power1_input"), 1000000)

    ranges = get_od_ranges(device_path)

    print(json.dumps({
        "status": "ok",
        "hotspot_c": hotspot,
        "gpu_mhz": gpu_mhz,
        "vram_mhz": vram_mhz,
        "power_w": power_w,
        "limits": ranges
    }))

def write_od(device_path, commands):
    od_file = os.path.join(device_path, "pp_od_clk_voltage")
    if os.geteuid() != 0:
        print(json.dumps({"error": "Root privileges (sudo) required to write to sysfs pp_od_clk_voltage"}))
        sys.exit(1)
    try:
        with open(od_file, "w") as f:
            for cmd in commands:
                f.write(f"{cmd}\n")
                f.flush()
            f.write("c\n")
            f.flush()
        return True
    except Exception as e:
        print(json.dumps({"error": f"Failed to write to pp_od_clk_voltage. Ensure amdgpu.ppfeaturemask=0xffffffff is set. Details: {str(e)}"}))
        sys.exit(1)

def main():
    parser = argparse.ArgumentParser(description="Universal RDNA 4 Linux sysfs bridge")
    parser.add_argument("--status", action="store_true")
    parser.add_argument("--set-uv", type=int, help="Voltage offset in mV (e.g. -30)")
    parser.add_argument("--set-vram", nargs=2, type=int, metavar=('FREQ_MHZ', 'FAST_TIMING'), help="VRAM clock MHz and timing flag")
    parser.add_argument("--reset", action="store_true")
    args = parser.parse_args()

    device = find_amd_gpu()
    if not device:
        print(json.dumps({"error": "No compatible AMD GPU with enabled OverDrive (pp_od_clk_voltage) found."}))
        sys.exit(1)

    if args.status:
        get_status(device)
    elif args.set_uv is not None:
        write_od(device, [f"vo {args.set_uv}"])
        print(json.dumps({"status": "ok", "applied_uv_mv": args.set_uv}))
    elif args.set_vram is not None:
        freq_mhz = args.set_vram[0]
        write_od(device, [f"m 1 {freq_mhz}"])
        print(json.dumps({"status": "ok", "vram_mhz": freq_mhz, "fast_timing": args.set_vram[1]}))
    elif args.reset:
        od_file = os.path.join(device, "pp_od_clk_voltage")
        try:
            with open(od_file, "w") as f:
                f.write("r\n")
                f.flush()
                f.write("c\n")
                f.flush()
            print(json.dumps({"status": "ok", "action": "reset_to_factory"}))
        except Exception as e:
            print(json.dumps({"error": str(e)}))
            sys.exit(1)
    else:
        parser.print_help()

if __name__ == "__main__":
    main()
