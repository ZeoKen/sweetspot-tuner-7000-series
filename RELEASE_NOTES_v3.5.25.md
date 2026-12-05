# RDNA 4 Sweet-Spot Tuner v3.5.25

### Design Upgrade, Multi-GPU & Reliability Fixes
- **Automatic iGPU Skip & Multi-GPU Selector (Windows + Linux, thanks `u/yaagocruuz1`):** Enabled CPU integrated GPUs (e.g. AM5 Ryzen `AMD Radeon(TM) Graphics`) are now skipped automatically whenever a discrete Radeon GPU is present — fixing startup GPU detection, AI-pack setup, driver-version checks, and HIP/PyTorch device selection. Systems with **2+ discrete AMD GPUs** get a GPU switcher (header button + *More options*, Linux `--list-gpus` / `--gpu`) synchronized via PCI bus ID across ADLX, Vulkan (`rdna4_stress` 1.8.3), HIP (`rdna4_aiprobe`), PyTorch (`ai_stress.py`), logon scripts, and `card_profile.json`.
- **Precision Dark Mode (Default) + Light Mode Toggle:** Redesigned desktop UI matching `spawnitems-group.gitlab.io` (`#090B0E` base, `#12161D` cards, `#22D3EE` cyan accents), synced Windows 10/11 dark/light titlebars across the main window and all popups, plus an instant header sun/moon toggle saved in `ui_settings.json`.
- **Clear Hardware Focus:** Primary target is **AMD Radeon RX 9070 XT** (with RX 9070 and RX 9060 XT supported); **RDNA 2/3 (RX 6000 / 7000)** and the **Linux CLI** are clearly marked **experimental** across the app, CLI banners, and docs.
- **Crash-Atomic `card_profile.json` Writes (`smart_engine.py`):** Crash markers (`probe`) and learned card limits are now written atomically via temp file + `fsync` + `os.replace`, preventing 0-byte or corrupt profiles if a hard reboot or power-off occurs right after applying test values (Windows + Linux).
- **Stability Check Probe Cleanup & UI Polish:** `SmartEngine.validate()` now always clears any leftover `probe` marker in a `finally:` block on normal finish or stop, preventing false "Last run interrupted" popups on next launch. Fixed `vram_test()` exception handling/button state, stale option text in `autotuner.py`, and cross-platform Windows support in `tests/run_sim.py`.
- Includes all **v3.5.24** fixes (hot VRAM soak collapse hard-edge + 50 MHz back-off; Stability Check preserving unsaved crash markers – thanks `u/AriGrandeisQT`).

### Checksums & VirusTotal
- **VirusTotal:** `<add VirusTotal link>`
- **SHA-256:** `<paste release/SHA256SUMS.txt>`
