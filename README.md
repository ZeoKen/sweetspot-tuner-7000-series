# AMD RDNA 4 Autonomous Sweet-Spot Studio (Windows & Linux)

**State-of-the-Art closed-loop undervolting & GDDR6 VRAM tuning for all AMD Radeon RDNA 4 GPUs (RX 9070 XT, RX 9070, RX 9060 XT, etc.).**
Features a **GLSL 4.30 LDS Matrix Compute Shader**, **128 MB GDDR6 multi-sector bit-flip verification**, **Hardware Nanosecond GPU Timers (`GL_TIME_ELAPSED`)**, **dI/dt Transient Voltage-Droop Spikes**, and **Coarse-to-Fine Binary Search (`5 mV` / `10 MHz` precision)** — with zero external dependencies and 100% open-source code.

---

## Key Technical Features
1. **GLSL 4.30 Dual-Issue FMA + LDS Cross-Lane Compute Engine:** Dynamically compiles a native `#version 430` compute shader utilizing `shared` Local Data Share (LDS) memory tiles, `fma()`, `inversesqrt()`, and transcendental ALU loops across 131,072 workgroups per dispatch.
2. **128 MB GDDR6 SSBO & Multi-Sector Bit-Flip Guard:** Initializes a full 128 MB VRAM buffer on the GPU and verifies 8 distributed memory sectors across the entire 128 MB address space against deterministic reference lanes to catch silent ALU/VRAM bit-flips.
3. **Hardware Nanosecond GPU Timing (`GL_TIME_ELAPSED`) & dI/dt Transients:** Measures pure silicon execution time in nanoseconds (GFLOPS & GFLOPS/W efficiency) and injects rapid load-drop spikes to expose transient Vdroop instability.
4. **Coarse-to-Fine Binary Search:** Scans in `-10 mV` / `+20 MHz` coarse steps and automatically probes the `5 mV` / `10 MHz` binary midpoint when the stability or GDDR6 ECC boundary is reached.
5. **2027 Dark-Glass Telemetry GUI & Boot-Canary Protection:** Live 6-card telemetry dashboard (Core, VRAM, Hotspot, Power, GFLOPS, GFLOPS/W) plus automatic logon crash-recovery (`boot_canary.lock`).

---

## Windows Guide

### Requirements & Required Files
* **Prerequisites:** Any AMD Radeon RDNA 4 GPU (RX 9000 Series), **AMD Software: Adrenalin Edition**, and Windows Administrator rights *(100% standalone — zero dependencies)*.
* **Required Files (keep together in the same folder):** `RX9070XT_SweetSpot_Tuner.exe` and `rdna4_adlx_bridge.exe`.

### Step-by-Step Usage
1. Click **`<> Code`** -> **`Download ZIP`** and **extract the entire folder**.
2. Right-click **`RX9070XT_SweetSpot_Tuner.exe`** -> **`Run as Administrator`**.
3. Click **`START AUTONOMOUS SWEET-SPOT TUNING`** and watch live telemetry cards update across all 4 phases.
4. Upon completion, Notepad opens `Adrenalin_Manuelle_Werte.txt` with your verified settings and measured **GFLOPS/W efficiency gain**.

---

## Linux Guide (Headless EGL + sysfs)

### Step 1: Unlock Kernel OverDrive (One-Time Setup)
Add `amdgpu.ppfeaturemask=0xffffffff` to your kernel boot parameters and reboot:
* **Ubuntu / Debian / Mint / Arch (GRUB):** Add to `GRUB_CMDLINE_LINUX_DEFAULT` in `/etc/default/grub`, then run `sudo update-grub && sudo reboot`.
* **Fedora / Nobara (`grubby`):** Run `sudo grubby --update-kernel=ALL --args=amdgpu.ppfeaturemask=0xffffffff && sudo reboot`.

### Step 2: Clone & Run

```bash
git clone https://github.com/SpawnItems/rx9070xt-sweetspot-tuner.git
cd rx9070xt-sweetspot-tuner
sudo python3 autotuner_linux.py
```

* **Reset to Defaults:** Run `sudo systemctl disable --now rdna4-sweetspot.service && sudo python3 linux_sysfs_bridge.py --reset`.

---

## Architecture & Source Code (100% Auditable)

| File | OS | Role |
| :--- | :--- | :--- |
| `app_ui.py` | Windows | 2027 Dark-Glass Telemetry GUI (Win11 Dark Titlebar, Live Metric Cards, Color Console) |
| `autotuner.py` | Windows | GLSL 4.30 LDS Matrix Shader, 128 MB SSBO Bit-Flip Verifier, HW Timer & Binary Search |
| `rdna4_adlx_bridge.cpp` | Windows | Statically linked C++ AMD ADLX SDK bridge with discrete GPU selection |
| `autotuner_linux.py` | Linux | Headless EGL OpenGL 4.3 LDS Matrix Compute Engine + Binary Search + `systemd` service |
| `linux_sysfs_bridge.py` | Linux | Direct `sysfs` (`pp_od_clk_voltage`) & `hwmon` telemetry bridge |

---

## Disclaimer
Includes a `94C-95C` hotspot thermal cutoff, `+5 mV` / `-10 MHz` fine safety guards, 128 MB GDDR6 bit-flip verification, and boot-canary recovery. Hardware tuning is at your own risk.
