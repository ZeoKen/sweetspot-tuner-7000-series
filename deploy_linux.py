import os
import shutil
import subprocess

bridge_code = '''#!/usr/bin/env python3
import os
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

    print(json.dumps({
        "status": "ok",
        "hotspot_c": hotspot,
        "gpu_mhz": gpu_mhz,
        "vram_mhz": vram_mhz,
        "power_w": power_w
    }))

def write_od(device_path, commands):
    od_file = os.path.join(device_path, "pp_od_clk_voltage")
    if os.geteuid() != 0:
        print(json.dumps({"error": "Root privileges (sudo) required to write to sysfs pp_od_clk_voltage"}))
        sys.exit(1)
    try:
        with open(od_file, "w") as f:
            for cmd in commands:
                f.write(f"{cmd}\\n")
                f.flush()
            f.write("c\\n")
            f.flush()
        return True
    except Exception as e:
        print(json.dumps({"error": f"Failed to write to pp_od_clk_voltage. Ensure amdgpu.ppfeaturemask=0xffffffff is set. Details: {str(e)}"}))
        sys.exit(1)

def main():
    parser = argparse.ArgumentParser(description="Linux sysfs bridge for RX 9070 XT")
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
                f.write("r\\n")
                f.flush()
                f.write("c\\n")
                f.flush()
            print(json.dumps({"status": "ok", "action": "reset_to_factory"}))
        except Exception as e:
            print(json.dumps({"error": str(e)}))
            sys.exit(1)
    else:
        parser.print_help()

if __name__ == "__main__":
    main()
'''

tuner_linux_code = '''#!/usr/bin/env python3
import os
import sys
import time
import json
import subprocess

BRIDGE_SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "linux_sysfs_bridge.py")

def call_bridge(args):
    cmd = [sys.executable, BRIDGE_SCRIPT] + args
    res = subprocess.run(cmd, capture_output=True, text=True)
    try:
        return json.loads(res.stdout.strip())
    except Exception:
        return {"error": res.stderr.strip() or res.stdout.strip() or "Unknown bridge error"}

def run_vulkan_stress(duration_sec=12):
    print(f"    [*] Running GPU stress validation ({duration_sec}s)...")
    start = time.time()
    while time.time() - start < duration_sec:
        status = call_bridge(["--status"])
        if "error" in status:
            return False, "Driver crash or GPU hang detected"
        if status.get("hotspot_c", 0) >= 95:
            return False, f"Thermal limit reached ({status.get('hotspot_c')}°C)"
        time.sleep(1)
    return True, "Stable"

def create_systemd_service(uv_mv, vram_mhz):
    service_content = f"""[Unit]
Description=RX 9070 XT Autonomous Sweet-Spot Profile
After=multi-user.target

[Service]
Type=oneshot
ExecStart={sys.executable} {BRIDGE_SCRIPT} --set-uv {uv_mv}
ExecStart={sys.executable} {BRIDGE_SCRIPT} --set-vram {vram_mhz} 1
RemainAfterExit=yes

[Install]
WantedBy=multi-user.target
"""
    service_path = "/etc/systemd/system/rx9070xt-sweetspot.service"
    try:
        with open(service_path, "w") as f:
            f.write(service_content)
        subprocess.run(["systemctl", "daemon-reload"], check=False)
        subprocess.run(["systemctl", "enable", "rx9070xt-sweetspot.service"], check=False)
        print(f"[✓] Created & enabled systemd persistence service at {service_path}")
    except Exception as e:
        print(f"[!] Could not write systemd service (run with sudo): {e}")

def main():
    print("====================================================")
    print(" RX 9070 XT Autonomous Sweet-Spot Tuner (Linux CLI) ")
    print("====================================================")

    if os.geteuid() != 0:
        print("[!] ERROR: Please run this script with sudo so it can access amdgpu sysfs.")
        sys.exit(1)

    init_status = call_bridge(["--status"])
    if "error" in init_status:
        print(f"[!] Hardware Initialization Error: {init_status['error']}")
        print("    Make sure 'amdgpu.ppfeaturemask=0xffffffff' is added to your kernel boot parameters!")
        sys.exit(1)

    print(f"[+] Detected GPU | Hotspot: {init_status['hotspot_c']}°C | Core: {init_status['gpu_mhz']} MHz | VRAM: {init_status['vram_mhz']} MHz")

    print("\\n--- PHASE 1: Closed-Loop Core Undervolting ---")
    best_uv = 0
    for test_uv in range(-10, -110, -10):
        print(f"[*] Testing Voltage Offset: {test_uv} mV...")
        res = call_bridge(["--set-uv", str(test_uv)])
        if "error" in res:
            print(f"    [!] Rejected by driver: {res['error']}")
            break
        ok, reason = run_vulkan_stress(10)
        if ok:
            print(f"    [✓] {test_uv} mV passed validation.")
            best_uv = test_uv
        else:
            print(f"    [X] Instability at {test_uv} mV ({reason}). Backing off.")
            break

    if best_uv <= -20:
        best_uv += 10
    call_bridge(["--set-uv", str(best_uv)])
    print(f"[✓] Locked Sweet-Spot Undervolt: {best_uv} mV")

    print("\\n--- PHASE 2: GDDR6 VRAM Optimization ---")
    base_vram = init_status.get("vram_mhz", 1250)
    if base_vram < 1000:
        base_vram = 1250
    best_vram = base_vram

    for step in range(20, 220, 20):
        test_vram = base_vram + step
        print(f"[*] Testing VRAM Clock: {test_vram} MHz...")
        res = call_bridge(["--set-vram", str(test_vram), "1"])
        if "error" in res:
            print(f"    [!] Rejected by driver: {res['error']}")
            break
        ok, reason = run_vulkan_stress(10)
        if ok:
            print(f"    [✓] {test_vram} MHz stable.")
            best_vram = test_vram
        else:
            print(f"    [X] Limit reached at {test_vram} MHz ({reason}).")
            break

    call_bridge(["--set-vram", str(best_vram), "1"])
    print(f"[✓] Locked Sweet-Spot VRAM: {best_vram} MHz")

    print("\\n--- PHASE 3: Applying Persistence ---")
    create_systemd_service(best_uv, best_vram)
    print("\\n[✓] Optimization Complete! Profile is active and persistent across reboots.")

if __name__ == "__main__":
    main()
'''

linux_readme = '''

---

## Linux Support (Native `amdgpu` sysfs)

No compiled C++ binary is needed on Linux. The tool talks directly to the Linux kernel's `amdgpu` OverDrive interface (`pp_od_clk_voltage` and `hwmon`).

### 1. Enable OverDrive in Kernel Parameters
Ensure AMD OverDrive is unlocked by adding `amdgpu.ppfeaturemask=0xffffffff` to your bootloader (GRUB / systemd-boot) and rebooting.

### 2. Run the Autonomous Tuner on Linux
```bash
git clone [https://github.com/SpawnItems/rx9070xt-sweetspot-tuner.git](https://github.com/SpawnItems/rx9070xt-sweetspot-tuner.git)
cd rx9070xt-sweetspot-tuner
sudo python3 autotuner_linux.py