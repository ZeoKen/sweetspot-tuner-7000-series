# AMD RDNA 4 Autonomous Sweet-Spot Tuner (Windows & Linux)

**Automated closed-loop undervolting & GDDR6 VRAM tuning for all AMD Radeon RDNA 4 GPUs (RX 9070 XT, RX 9070, RX 9060 XT, etc.).**
Lowers hotspot temperatures, reduces board power, and maximizes sustained boost clocks using a built-in **OpenGL 4.3 GLSL Compute Shader & 128 MB GDDR6 SSBO stress engine** — with zero external dependencies, no telemetry, and 100% open-source code.

---

## ⚙️ How It Works
1. **Discrete GPU Auto-Detection:** Automatically selects your dedicated RDNA 4 GPU (ignoring integrated Ryzen iGPUs) and reads stock baseline clocks, board power, and driver OverDrive limits.
2. **GLSL 4.30 Compute & 128 MB VRAM Stress Engine:** Dynamically compiles a native `#version 430` compute shader (512x FP32 FMA + transcendental ALU loops per thread across 131,072 workgroups) and allocates a **128 MB GDDR6 Shader Storage Buffer (`SSBO`)** to load both the RDNA 4 compute units and memory controller.
3. **Closed-Loop Core Undervolt:** Drops voltage in `-10 mV` steps under real compute load while monitoring Windows TDR/WHEA hardware events (`Event ID 4101`), then applies a `+10 mV` safety buffer once the stability limit is found.
4. **VRAM Tuning & ECC Regression Check:** Increases GDDR6 clocks with Fast-Timings enabled while checking read-back memory buffers (`glGetBufferSubData`) for `NaN`/`Inf` corruption and stopping automatically if GDDR6 error-correction causes a GFLOPS throughput regression.
5. **Boot Persistence:** Configures Windows Task Scheduler (`RDNA4_SweetSpot_AutoApply`) or a Linux `systemd` service (`rdna4-sweetspot.service`) so your verified profile loads on every boot.

---

## 🪟 Windows Guide

### Requirements & Required Files
* **Prerequisites:** Any AMD Radeon RDNA 4 GPU (RX 9000 Series), official **AMD Software: Adrenalin Edition** installed, and Windows Administrator rights *(100% standalone — no Python, MinGW, or C++ runtime installation needed)*.
* **Required Files (keep together in the same extracted folder):** `RX9070XT_SweetSpot_Tuner.exe` and `rdna4_adlx_bridge.exe`.

### Step-by-Step Usage
1. Click the green **`<> Code`** button (top right) -> **`Download ZIP`** and **extract the entire folder**.
2. Right-click **`RX9070XT_SweetSpot_Tuner.exe`** -> **`Run as Administrator`** *(click "More info" -> "Run anyway" if Windows SmartScreen appears)*.
3. Click **`START AUTOMATIC TUNING`** and wait ~3–5 minutes while the compute shader validates each step.
4. Upon completion, Notepad opens `Adrenalin_Manuelle_Werte.txt` showing your exact voltage offset, VRAM clock, and measured **GFLOPS / Clock / Wattage delta**.
5. **Diagnostics & Logs:** Every run writes a detailed `tuner_debug.log` in the application folder (and opens it automatically if an error occurs).
6. **Reset to Defaults:** Click Reset inside AMD Adrenalin, or run `rdna4_adlx_bridge.exe --reset` in Command Prompt as Administrator.

---

## 🐧 Linux Guide

### Requirements & Required Files
* **Prerequisites:** Any AMD Radeon RDNA 4 GPU (RX 9000 Series), `python3`, `git`, and unlocked kernel OverDrive (`amdgpu.ppfeaturemask=0xffffffff`).
* **Required Files (keep together in the same folder):** `autotuner_linux.py` and `linux_sysfs_bridge.py` *(do not use the `.exe` files on Linux)*.

### Step 1: Unlock Kernel OverDrive (One-Time Setup)
Add `amdgpu.ppfeaturemask=0xffffffff` to your bootloader and reboot:
* **Ubuntu / Debian / Mint / Arch (GRUB):** Open `/etc/default/grub` (`sudo nano /etc/default/grub`), add `amdgpu.ppfeaturemask=0xffffffff` inside `GRUB_CMDLINE_LINUX_DEFAULT="..."`, save (`Ctrl+O`, `Enter`, `Ctrl+X`), then run `sudo update-grub && sudo reboot` *(on Arch: `sudo grub-mkconfig -o /boot/grub/grub.cfg`)*.
* **Fedora / Nobara (`grubby`):** Run `sudo grubby --update-kernel=ALL --args="amdgpu.ppfeaturemask=0xffffffff" && sudo reboot`.

### Step 2: Download & Run
Open your terminal and run:
```bash
git clone [https://github.com/SpawnItems/rx9070xt-sweetspot-tuner.git](https://github.com/SpawnItems/rx9070xt-sweetspot-tuner.git)
cd rx9070xt-sweetspot-tuner
sudo python3 autotuner_linux.py

Auto-Start: Automatically creates and enables /etc/systemd/system/rdna4-sweetspot.service upon completion.Reset to Defaults: Run sudo systemctl disable --now rdna4-sweetspot.service && sudo python3 linux_sysfs_bridge.py --reset.🔧 Architecture & Source Code (100% Auditable)FileOSRoleapp_ui.pyWindowsStandalone Tkinter GUI source for the Windows executableautotuner.pyWindowsGLSL 4.30 Compute Shader + 128 MB SSBO stress engine, TDR monitor & tuning state machinerdna4_adlx_bridge.cppWindowsStatically linked C++ bridge using the official AMD ADLX SDK (with discrete GPU filtering)build_bridge.batWindowsBuild script (MSVC /MT or MinGW -static) to compile rdna4_adlx_bridge.exeautotuner_linux.pyLinuxAutomated CLI tuning loop & systemd generatorlinux_sysfs_bridge.pyLinuxDirect sysfs (pp_od_clk_voltage) & hwmon Python bridgeDirect Bridge CLI Flags (JSON Output)Both rdna4_adlx_bridge.exe (Windows) and sudo python3 linux_sysfs_bridge.py (Linux) use identical CLI flags and return structured JSON:--status -> Returns gpu_name, temp_c, hotspot_c, power_w, gfx_mhz, vram_mhz--set-uv <offset_mv> -> Applies core voltage offset (e.g. -30)--set-vram <freq_mhz> <fast_timing_0_or_1> -> Applies VRAM clock and timing mode--reset -> Resets GPU tuning parameters to factory defaultsBuilding the Windows Bridge from SourcePlace the official AMD ADLX SDK inside .\ADLX\SDK\ and run build_bridge.bat (supports both Visual Studio cl.exe and MinGW g++ with static linking).⚠️ DisclaimerIncludes a 94°C–95°C hotspot thermal cutoff, +10 mV / -20 MHz safety backoffs, GDDR6 memory corruption checks, and automatic driver recovery. Hardware tuning is always at your own risk. Designed for the AMD Radeon RX 9000 Series (RDNA 4).