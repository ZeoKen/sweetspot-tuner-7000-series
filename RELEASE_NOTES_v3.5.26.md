# RDNA 4 Sweet-Spot Tuner v3.5.26

### Automatic iGPU Skip & Multi-GPU Selector (Windows + Linux)
- **Automatic iGPU Skip (thanks `u/yaagocruuz1`):** Enabled CPU integrated GPUs (e.g. AM5 Ryzen `AMD Radeon(TM) Graphics`) are now automatically ignored whenever a discrete Radeon GPU is present — fixing startup GPU detection, AI-pack setup (`ai_pack`), Windows driver-version checks, and HIP/PyTorch device selection (`rdna4_aiprobe` / `ai_stress.py`).
- **Multi-GPU Selector (PCI-Bus Synchronized):** On systems with **2+ discrete AMD GPUs**, a `Switch GPU ▾` button appears in the header (plus *More options → Graphics card*, persisted in `ui_settings.json`; Linux CLI: `--list-gpus` and `--gpu <card|bus:N|slot>`).
- **Full Backend Sync:** Selecting a GPU locks **ADLX** (`rdna4_adlx_bridge --list-gpus` / `--gpu`), **Vulkan** (`rdna4_stress 1.8.3 --pci-bus`, supporting both `VK_EXT_pci_bus_info` on Linux/RADV and AMD's `deviceUUID` on Windows), **HIP** (`rdna4_aiprobe --pci-bus`), **PyTorch** (`ai_stress.py --pci-bus`), `card_profile.json` (isolated by `pci_bus` for identical dual cards), and the Windows/Linux boot-apply scripts (`sweetspot_values*.json`, `apply_sweetspot.*`) to the exact same physical card.
- **Zero clutter on single-GPU systems:** When only one discrete AMD GPU is present (with or without an iGPU), the main window stays completely unchanged and simply picks the discrete card automatically.
- Updated all 9 language translations (`i18n_*.py`) and added unit tests (`tests/test_gpu_selection.py`).

### Checksums & VirusTotal
- **VirusTotal:** `<add VirusTotal link>`
- **SHA-256:** `<paste release/SHA256SUMS.txt>`
