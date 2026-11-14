# AMD RDNA 4 Autonomous Sweet-Spot Tuner (Windows & Linux)

**Automated undervolting & VRAM tuning for all AMD Radeon RDNA 4 GPUs (RX 9070 XT, RX 9070, RX 9060 XT, etc.).**
Lowers hotspot temperatures, reduces fan noise, and boosts sustained clocks automatically—with zero manual trial-and-error, no telemetry, and 100% open-source code.

---

## ⚙️ How It Works
1. **Auto-Detection:** Identifies your exact RDNA 4 GPU model, baseline clocks, and driver OverDrive limits.
2. **Core Undervolt:** Drops voltage in `-10 mV` steps under load until the stability limit is found, then applies a `+10 mV` safety buffer.
3. **VRAM Tuning:** Increases GDDR6 clocks with Fast-Timings enabled until the error-correction limit is reached.
4. **Boot Persistence:** Automatically configures Windows Task Scheduler or a Linux `systemd` service (`rdna4-sweetspot.service`) so your profile loads on every boot.

---

## 🪟 Windows Guide

### Requirements & Required Files
* **Prerequisites:** Any AMD Radeon RDNA 4 GPU (RX 9000 Series), official **AMD Software: Adrenalin Edition** installed, and Windows Administrator rights *(no Python or C++ installation needed)*.
* **Required Files (keep together in the same folder):** `RX9070XT_SweetSpot_Tuner.exe` and `rdna4_adlx_bridge.exe`.

### Step-by-Step Usage
1. Click the green **`<> Code`** button (top right) -> **`Download ZIP`** and extract the folder.
2. Right-click **`RX9070XT_SweetSpot_Tuner.exe`** -> **`Run as Administrator`** *(click "More info" -> "Run anyway" if SmartScreen appears)*.
3. Click **`START AUTOMATIC TUNING`** and wait ~3–5 minutes *(brief screen flickers during stability testing are normal)*.
4. **Reset to Defaults:** Click Reset inside AMD Adrenalin, or run `rdna4_adlx_bridge.exe --reset` in Command Prompt as Administrator.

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
```
* **Auto-Start:** Automatically creates and enables `/etc/systemd/system/rdna4-sweetspot.service` upon completion.
* **Reset to Defaults:** Run `sudo systemctl disable --now rdna4-sweetspot.service && sudo python3 linux_sysfs_bridge.py --reset`.

---

## 🔧 Architecture & Source Code (Advanced)

| File | OS | Role |
| :--- | :--- | :--- |
| `app_ui.py` | Windows | Standalone Tkinter GUI source for the Windows executable |
| `autotuner.py` | Windows | Closed-loop RDNA 4 tuning state machine & telemetry validator |
| `rdna4_adlx_bridge.cpp` | Windows | Native C++ bridge using the official **AMD ADLX SDK** |
| `build_bridge.bat` | Windows | MSVC build script to compile `rdna4_adlx_bridge.exe` |
| `autotuner_linux.py` | Linux | Automated CLI tuning loop & `systemd` generator |
| `linux_sysfs_bridge.py` | Linux | Direct `sysfs` (`pp_od_clk_voltage`) & `hwmon` Python bridge |

### Direct Bridge CLI Flags (JSON Output)
Both `rdna4_adlx_bridge.exe` (Windows) and `sudo python3 linux_sysfs_bridge.py` (Linux) support direct scripting:
* **Windows:** `rdna4_adlx_bridge.exe status` | `apply <uv_mv> <vram_mhz> <fast_timing> <power_limit>` | `reset`
* **Linux:** `sudo python3 linux_sysfs_bridge.py --status` | `--set-uv -35` | `--set-vram 2750 1` | `--reset`

### Building the Windows Bridge from Source
Place the official **AMD ADLX SDK** inside `.\ADLX\SDK\` and run `build_bridge.bat` from a Visual Studio Developer Command Prompt.

---

## ⚠️ Disclaimer
Includes a `94°C–95°C` hotspot thermal cutoff, `+10 mV` safety backoff, and automatic driver recovery. Hardware tuning is always at your own risk. Designed for the **AMD Radeon RX 9000 Series (RDNA 4)**.
