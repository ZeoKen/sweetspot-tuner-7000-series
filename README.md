# 🚀 AMD RDNA 4 Autonomous Sweet-Spot Studio (RX 9070 XT / RX 9060 XT)

**Zero-Dependency Autonomous Undervolting, GDDR6 ECC Bandwidth Profiler & Cross-Load Torture Suite for AMD RDNA 4 GPUs (Windows & Linux)**

[![Platform](https://img.shields.io/badge/Platform-Windows%2011%20%7C%20Linux-00E5FF?style=for-the-badge)](#)
[![Architecture](https://img.shields.io/badge/GPU-AMD%20RDNA%204%20(GFX12)-ED1C24?style=for-the-badge)](#)
[![License](https://img.shields.io/badge/License-MIT-00E676?style=for-the-badge)](#)

---

## 💡 Why This Tool Exists

Manual GPU tuning in AMD Adrenalin or sysfs has two classic pitfalls on **RDNA 4 (RX 9070 XT / RX 9070 / RX 9060 XT)**:
1. **Silent GDDR6 ECC Bandwidth Regression:** Pushing GDDR6 memory clocks too high rarely crashes the card immediately. Instead, hardware error-correction (**ECC**) silently activates in the background—consuming memory cycles for retransmissions and making your card **slower** at 2830 MHz than at 2770 MHz.
2. **Partial-Load Boost Transients (3.4+ GHz):** A heavy 100% all-core benchmark hits the board power limit around ~2800 MHz, letting overly aggressive undervolts (-120 mV) pass—only for your game to crash hours later during a light scene or loading screen when a few Compute Units boost to **3425+ MHz**.

**RDNA 4 Autonomous Sweet-Spot Studio** solves both problems automatically in **~3 minutes**.

---

## ✨ Key Features & Architecture

* 🔬 **512 MB Coalesced GDDR6 Streamer & Zero-Poll ECC Detector:**
  Allocates a **512 MB** dual-buffer footprint (**8x larger** than RDNA 4's 64 MB Infinity Cache) and streams 7.68 GB per trial timed via hardware GL_TIME_ELAPSED nanosecond queries (with PCIe telemetry polling paused during timing to achieve < 0.5 GB/s measurement spread). Detects the exact **Inflection Knee** and **Trial Spread Anomaly** where GDDR6 ECC retries begin.
* 🎯 **Progressive Multi-Stage Funnel Search (1 mV & 5 MHz Precision):**
  * **Core Undervolt Funnel:** Sweeps in fast -15 mV steps up to -60 mV, switches to -5 mV steps, and upon hitting instability or clock-stretching, narrows the funnel down to **-2 mV and -1 mV precision**.
  * **GDDR6 Frequency Funnel:** Sweeps in +50 MHz steps up to 2650 MHz, then +25 MHz steps, and narrows down to **+10 MHz and +5 MHz precision** right at the ECC boundary.
* ⚡ **3-Stage Core Torture & DFLL Clock-Stretching Guard:**
  Each undervolt step must survive **Sustained Full-Wave32 Matrix Load**, **Multi-Frequency Vdroop Chopping** (3 ms / 7 ms / 14 ms transients), and **Partial-Wave High-Boost Sniping** (forcing 3.42+ GHz peak boost clocks) while monitoring for RDNA 4 adaptive clock-stretching.
* 🔥 **Phase 3 Combined Cross-Load Burn-In & Hot-VRAM ECC Guard:**
  Runs simultaneous Core Matrix + 512 MB GDDR6 streaming torture to heat-soak the silicon, followed by a differential **Hot-VRAM ECC verification** that automatically steps down memory clocks if thermal drift occurs under full gaming heat.
* 🛡️ **3 Stability Presets Built-In:**
  * **🛡️ 1. Rock-Solid Gaming (Recommended):** +12 mV Core / -25 MHz VRAM guard for 99.9% stability across heavy Unreal Engine 5 & Path-Tracing titles.
  * **⚖️ 2. Balanced Sweet-Spot:** +8 mV Core / -15 MHz VRAM guard (typical RX 9070 XT result: **-97 mV | 2770 MHz | +53 GB/s bandwidth | +92 MHz sustained clock**).
  * **🔥 3. Max Silicon Limit:** +4 mV Core / -10 MHz VRAM guard for benchmarking.

---

## 🖥️ Windows Quick Start (Portable Zero-Dependency .exe)

No Python, no SDKs, and no external benchmarks required.

1. Download the repository.
2. Keep **RX9070XT_SweetSpot_Tuner.exe** and **rdna4_adlx_bridge.exe** in the same directory.
3. **Right-click RX9070XT_SweetSpot_Tuner.exe -> Run as Administrator**.
4. Select your **Stability Preset** (Rock-Solid Gaming, Balanced Sweet-Spot, or Max Silicon Limit) and click **START AUTONOMOUS SWEET-SPOT TUNING**.

### What happens after completion on Windows?
* Automatically applies the verified voltage offset and Fast-Timing VRAM frequency directly to the AMD Adrenalin driver via native C++ ADLX.
* Registers a **Canary Boot-Loop Protected** Windows Logon Scheduled Task (RDNA4_SweetSpot_AutoApply) that re-applies your profile at login—and automatically resets to factory defaults if an unexpected reboot occurs within 15 seconds.
* Exports RDNA4_SweetSpot_Adrenalin.xml and opens Adrenalin_Manuelle_Werte.txt with your before/after GFLOPS, GB/s, Wattage, and Efficiency telemetry.

---

## 🐧 Linux Quick Start (Native amdgpu sysfs + Headless EGL Compute)

Supports Ubuntu / Fedora / Arch / CachyOS / Bazzite on Linux Kernel 6.12+ with amdgpu OverDrive enabled.

### 1. Enable amdgpu OverDrive (ppfeaturemask)
Ensure the kernel parameter amdgpu.ppfeaturemask=0xffffffff is enabled so /sys/class/drm/card*/device/pp_od_clk_voltage is writable:
```
bash
# Check if OverDrive interface is active:
ls -l /sys/class/drm/card*/device/pp_od_clk_voltage
```
*(If missing, add amdgpu.ppfeaturemask=0xffffffff to GRUB_CMDLINE_LINUX_DEFAULT in /etc/default/grub, run sudo update-grub, and reboot).*

### 2. Run the Autonomous Linux Tuner
```
bash
git clone https://github.com/SpawnItems/rx9070xt-sweetspot-tuner.git
cd rx9070xt-sweetspot-tuner

# Run with default Rock-Solid Gaming preset:
sudo python3 autotuner_linux.py --preset rock_solid

# Or run with Balanced Sweet-Spot preset:
sudo python3 autotuner_linux.py --preset balanced
```

### What happens after completion on Linux?
* Automatically writes the verified voltage offset (vo) and VRAM clock (m 1) to pp_od_clk_voltage.
* Creates and enables a persistent **systemd service** (/etc/systemd/system/rdna4-sweetspot.service) so your Sweet-Spot survives reboots automatically.
* Saves full telemetry to RDNA4_Linux_SweetSpot_Summary.txt and tuner_debug_linux.log.

---

## 📊 Real-World Telemetry Example (AMD Radeon RX 9070 XT)

```
text
========================================================================
 SUCCESS! Progressive-Funnel & Hot-VRAM Verified Sweet-Spot applied:
   * Safety Preset  : Balanced Sweet-Spot
   * Voltage Offset : -97 mV (1mV Funnel + Cross-Load Verified)
   * VRAM Clock     : 2770 MHz (5MHz Funnel + Hot-Burn-In ECC Verified)
   * Real Telemetry : VRAM BW: 599.01 -> 652.29 GB/s (Hot-ECC-Free)
                      Compute: 8251.8 -> 8504.8 GFLOPS
                      Clock  : 3286 -> 3378 MHz Sustained (3431 MHz Peak)
                      Power  : 267 -> 268 W
========================================================================
```

---

## 🛠️ Building from Source (Optional)

If you want to modify the Python/C++ sources and recompile the standalone binaries on Windows:
```
powershell
# 1. Compile the native C++ ADLX hardware bridge
g++ -O2 -static -static-libgcc -static-libstdc++ -I ".\ADLX" rdna4_adlx_bridge.cpp ".\ADLX\SDK\ADLXHelper\Windows\Cpp\ADLXHelper.cpp" ".\ADLX\SDK\Platform\Windows\WinAPIs.cpp" -o rdna4_adlx_bridge.exe

# 2. Package the standalone Windows GUI executable
pyinstaller --onefile --noconsole --name "RX9070XT_SweetSpot_Tuner" app_ui.py
```

---

## 🤝 Contributing & Feedback
Found an edge case on your specific RX 9070 XT / 9070 / 9060 XT board model? Open an Issue or share your tuner_debug.log telemetry!