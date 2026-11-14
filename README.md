# RX 9070 XT Autonomous Sweet-Spot Tuner (Windows & Linux)

**Automatically find the maximum efficiency, lower temperatures, and higher sustained boost clocks for your AMD Radeon RX 9070 XT (RDNA 4) — with zero manual trial-and-error.**

No bloated installers, no telemetry, and 100% open-source.

---

## 🎯 What Does This Tool Do? (For Beginners)

Out of the box, modern GPUs run with extra voltage safety margins that create unnecessary heat and fan noise. Finding the optimal settings manually in AMD Adrenalin usually takes hours of tweaking, benchmarking, and driver crashes.

**This tool automates the entire process safely in the background:**
1. **Lowers GPU Voltage (Undervolting):** Gradually reduces core voltage in safe `-10 mV` steps until it finds your card's exact stability limit—giving you lower hotspot temperatures, quieter fans, and higher sustained boost clocks.
2. **Optimizes VRAM Speed:** Safely pushes your GDDR6 memory clock with Fast-Timings enabled until the error-correction wall is reached.
3. **Tests Stability Automatically:** Runs real GPU compute stress validations after every single step so you don't have to sit in front of benchmarks.
4. **Saves Your Profile Automatically:** Once finished, it locks in a safe buffer and configures your system (Windows Task Scheduler or Linux `systemd`) so your tuned profile loads automatically on every boot.

---

## 🚀 Quick Start Guide

### Option A: Windows (GUI — No Coding Required)
1. Download the repository (click the green **Code** button at the top right -> **Download ZIP**) and extract it to a folder.
2. Right-click **`RX9070XT_SweetSpot_Tuner.exe`** and select **Run as Administrator** *(required so the tool can communicate with the AMD Adrenalin driver)*.
3. Click **Start Optimization** and let it run for a few minutes until it locks in your sweet-spot.
4. *(Optional)* To reset your GPU back to factory defaults at any time, simply click Reset in AMD Adrenalin or run `rdna4_adlx_bridge.exe --reset`.

### Option B: Linux (CLI — Native `amdgpu` Kernel Support)
1. Ensure AMD OverDrive is enabled in your kernel boot parameters (GRUB / systemd-boot) by adding:
   ```text
   amdgpu.ppfeaturemask=0xffffffff
