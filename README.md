# RDNA 4 Sweet-Spot Tuner

**SpawnItems** · [spawnitems-group.gitlab.io](https://spawnitems-group.gitlab.io) · MIT License

Automated core undervolt, GDDR6 memory tuning, and power-limit tuning for **AMD Radeon RDNA 4** GPUs (RX 9070 XT, RX 9070, RX 9060 XT) — plus **experimental RDNA 2 / RDNA 3 (RX 6000 / RX 7000)** support via *Advanced settings* (`--legacy-abs` / `sysfs` OverDrive) — verified against transient loads, thermal GDDR6 ECC shifts, and optional AI workloads.

---

## Highlights (v3.4)

* **Three Goal Profiles (`Gamer`, `Balanced`, `Efficiency`):** Choose your performance vs. efficiency target upfront—from testing `0 %` to `+10 %` power limit for maximum 3D/benchmark scores to capping efficiency power-limit reductions at `-20 %` under combined cross-load so heavy 3D benchmarks stay within ~2 % of stock performance.
* **Three Stability Tiers (`Safe`, `Standard`, `Push`):** Pick your voltage/VRAM guard margin and soak duration (`5 min` / `3 min` / `90 s`) without overlapping names.
* **Focused UI & Collapsible *Advanced*:** Main view highlights **Goal**, **Stability**, **Start tuning**, live telemetry, and a smooth progress bar with estimated time remaining; extra toggles and manual overrides sit inside **Advanced settings**.
* **Windowless Execution & SpawnItems Banner:** Background subprocess calls use `CREATE_NO_WINDOW` to prevent pop-up console windows, paired with a compact SpawnItems startup banner.

---

## How It Works

1. **Baseline & Pre-Flight:** Checks administrator privileges, GPU telemetry, and VRAM usage, then measures stock compute and GDDR6 bandwidth baselines.
2. **Core Undervolt Funnel (`15 -> 5 -> 2 -> 1 mV`):** Probes stability across sustained load, load chopping, and boost spikes, then applies the selected stability guard.
3. **GDDR6 Memory Funnel (`50 -> 25 -> 10 -> 5 MHz`):** Raises memory clock while bandwidth and spread stay clean, stopping before ECC retries or link retraining reduce real throughput.
4. **Goal Auto Power Limit & Hardening:** Tunes power limit under combined cross-load for your chosen **Goal**, runs a multi-stage soak (built-in soak by default, or **AI soak** when PyTorch + ROCm is available), and performs a final hot-VRAM ECC check.
5. **Adrenalin Export & Logon Task:** Writes `Adrenalin_Manuelle_Werte.txt` and `RDNA4_SweetSpot_Adrenalin.xml`, restores your fan curve if enabled, and sets up a crash-safe logon task (`Reset to factory` removes it and resets the GPU).

---

## Quick Start (Windows)

1. Download the prebuilt Windows release ZIP from **Releases** (not the raw source archive unless building from source).
2. Extract it and run the tuner **as Administrator**.
3. Choose **Goal** and **Stability**, close heavy games or AI apps for clean baselines, and click **Start tuning**.

*(Linux CLI support is available via `autotuner_linux.py` and `linux_sysfs_bridge.py` with `amdgpu.ppfeaturemask=0xffffffff`, including `--experimental-legacy` for RDNA 2/3 OverDrive setups.)*

## What's New in v3.4
- **Linux CLI Parity (`autotuner_linux.py`):** Added clean signal/abort reset handling and `--experimental-legacy` flag for RDNA 2/3 OverDrive setups.
- **Experimental RX 6000 / RX 7000 (RDNA 2/3) Support:** Opt-in toggle under *Advanced settings* (`Experimental: RX 6000 / 7000`) using isolated `--legacy-abs` voltage scaling and percentage-based VRAM ECC spread guards while keeping RDNA 4 logic untouched.
- **Clean Stop / Abort:** Switch **Start tuning** to **Stop tuning** during a run to abort cleanly and reset the GPU to factory settings.
- **Opt-in Result Sharing:** Share results via a pre-filled GitLab issue or copy a formatted summary for Reddit after a successful run.
- **Support / Ko-fi:** Optional coffee tip link (`https://ko-fi.com/spawnitems`) in the UI footer and README.
- **Changelog:** Full release notes are tracked in [CHANGELOG.md](CHANGELOG.md).
