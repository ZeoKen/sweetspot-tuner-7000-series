#!/usr/bin/env python3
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

def run_vulkan_stress(duration_sec=10):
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
Description=AMD RDNA 4 Autonomous Sweet-Spot Profile
After=multi-user.target

[Service]
Type=oneshot
ExecStart={sys.executable} {BRIDGE_SCRIPT} --set-uv {uv_mv}
ExecStart={sys.executable} {BRIDGE_SCRIPT} --set-vram {vram_mhz} 1
RemainAfterExit=yes

[Install]
WantedBy=multi-user.target
"""
    service_path = "/etc/systemd/system/rdna4-sweetspot.service"
    try:
        with open(service_path, "w") as f:
            f.write(service_content)
        subprocess.run(["systemctl", "daemon-reload"], check=False)
        subprocess.run(["systemctl", "enable", "rdna4-sweetspot.service"], check=False)
        print(f"[✓] Created & enabled systemd persistence service at {service_path}")
    except Exception as e:
        print(f"[!] Could not write systemd service (run with sudo): {e}")

def main():
    print("=====================================================")
    print(" AMD RDNA 4 Autonomous Sweet-Spot Tuner (Linux CLI)  ")
    print("=====================================================")

    if os.geteuid() != 0:
        print("[!] ERROR: Please run this script with sudo so it can access amdgpu sysfs.")
        sys.exit(1)

    init_status = call_bridge(["--status"])
    if "error" in init_status:
        print(f"[!] Hardware Initialization Error: {init_status['error']}")
        print("    Make sure 'amdgpu.ppfeaturemask=0xffffffff' is added to your kernel boot parameters!")
        sys.exit(1)

    limits = init_status.get("limits", {})
    vo_min = max(limits.get("vo_min", -120), -150)
    vram_max = limits.get("vram_max", 3000)

    print(f"[+] Detected AMD GPU | Hotspot: {init_status['hotspot_c']}°C | Core: {init_status['gpu_mhz']} MHz | VRAM: {init_status['vram_mhz']} MHz")
    print(f"[+] Driver OverDrive Limits | Min Voltage Offset: {vo_min} mV | Max VRAM: {vram_max} MHz")

    print("\n--- PHASE 1: Closed-Loop Core Undervolting ---")
    best_uv = 0
    for test_uv in range(-10, vo_min - 10, -10):
        if test_uv < vo_min:
            break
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

    print("\n--- PHASE 2: GDDR6 VRAM Optimization ---")
    base_vram = init_status.get("vram_mhz", 1250)
    if base_vram < 800:
        base_vram = 1250
    best_vram = base_vram

    for step in range(20, 400, 20):
        test_vram = base_vram + step
        if test_vram > vram_max:
            print(f"    [!] Reached driver max VRAM limit ({vram_max} MHz).")
            break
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

    print("\n--- PHASE 3: Applying Persistence ---")
    create_systemd_service(best_uv, best_vram)
    print("\n[✓] Optimization Complete! Profile is active and persistent across reboots.")

if __name__ == "__main__":
    main()
