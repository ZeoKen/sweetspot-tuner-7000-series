<div align="center">

# RDNA 4 Sweet-Spot Tuner

**Automatic undervolt, VRAM and power-limit tuning for AMD Radeon RX 9070 XT · RX 9070 · RX 9060 XT**

Cooler, quieter and more efficient – found automatically and proven stable under real RT and AI workloads.

[![Download for Windows](https://img.shields.io/badge/Download-Windows%20(ZIP)-0A7570?style=for-the-badge&logo=windows&logoColor=white)](https://gitlab.com/spawnitems-group/sweetspot-tuner/-/releases/permalink/latest)
&nbsp;
[![Website](https://img.shields.io/badge/Website-spawnitems--group.gitlab.io-15181C?style=for-the-badge)](https://spawnitems-group.gitlab.io)

![Screenshot of the tuner](docs/screenshot.png)

</div>

## Quick start (Windows)

1. **Download** – click the green button above, then on the release page click the **`SweetSpot-Tuner-…-windows.zip`** file.
2. **Unzip** – right-click the ZIP → *Extract All…* into its own folder (e.g. `C:\Tools\SweetSpot-Tuner`).
3. **Run** – right-click `RX9070XT_SweetSpot_Tuner.exe` → *Run as administrator*. Close games and other AI apps,
   keep the defaults and press **Start tuning**. A full run usually takes 15–30 minutes (Rock-Solid takes longest); the screen may flicker
   once, that is expected.

That's it – the result is applied and re-applied at every Windows sign-in. *Reset to factory* undoes everything.

> Windows SmartScreen / Smart App Control may flag the tool because it is new and unsigned. Click
> *More info → Run anyway*, or remove the download flag in PowerShell inside the extracted folder with
> `Get-ChildItem "." -Recurse | Unblock-File`. You can also verify the SHA-256 checksum listed on the release page:
> `Get-FileHash .\RX9070XT_SweetSpot_Tuner.exe`.

## What's new in v3.2

* **Zero-dependency Divergent RT Stress (`rt_stress`)** – native OpenGL 4.6 compute raytracer with multi-bounce divergent rays and deterministic cross-sector bit-flip verification. Runs as a mandatory 30 s check in Phase 3a before the soak, and cycles inside the built-in fallback soak alongside cross-load and transient passes.
* **Pre-Flight VRAM check (`vram_preflight.py`)** – reads dedicated GPU memory usage and warns about background GPU/AI processes (ComfyUI, Ollama, Blender, etc.) before Phase 0 starts.
* **Cooldown-Gate & Noise Guard** – waits briefly for the hotspot to settle before A/B measurements, and marks efficiency deltas under ±0.8 % honestly as `(within noise)`.
* **Build & state fixes** – `Build_Windows.bat` uses an active Developer Command Prompt (`cl.exe` in `PATH`) directly before falling back to `vswhere.exe`; `tuner_state.json` now records all `final_*` telemetry values and keeps `current_vram_mhz` in sync after hot-VRAM back-offs.

## What's new in v3

* **VRAM overclock is optional** – switch it off to tune the voltage only.
* **Power limit: Off / Manual / Auto** – *Auto* finds the lowest limit that costs at most 2 % performance.
* **New light interface** with status lights for GPU, admin rights, driver bridge and AI soak.
* Fix: a manual power limit is re-applied after a driver reset during the search.
* **Important fix:** two steps of the VRAM search switched *Fast Timing* on even when it was disabled. Together with a
  high memory clock this could hard-crash the PC. The search now always uses the timing you selected.
* VRAM ceiling per preset: Rock-Solid +250 MHz, Balanced +300 MHz, Max Silicon Limit +350 MHz above stock.
* **Stronger hardening:** new video-interpolation stage in the AI soak, and +6 mV extra reserve whenever the
  hardening only passed after backing off (the value then sits close to the edge).

**Linux:** clone this repository and see [Linux](#linux). For building the exe yourself see [Windows](#windows).

## What it does

1. **Pre-Flight & Baseline** – checks dedicated VRAM usage and background GPU apps, resets the card to factory values, and measures compute throughput and memory bandwidth.
2. **Undervolt search** – lowers the voltage offset in 15 → 5 → 2 → 1 mV steps. Every step runs sustained load,
   load chopping and partial-load boost, with bit-exact result checks.
3. **GDDR6 search** – raises the memory clock in 50 → 25 → 10 → 5 MHz steps and stops where bandwidth stops scaling
   (the point where error correction starts eating the gain).
4. **Hardening soak** – the candidate must survive a cross-load burn-in, a mandatory **30 s Divergent RT Stress** pass, and a long soak before anything is applied. With no extra software
   this is the **built-in soak** (divergent RT stress, core + VRAM cross-load, load chopping and partial-load boost, alternating for the
   full soak time, zero dependencies). If a Python with ROCm PyTorch is found, the tuner uses a real AI workload
   instead (`ai_stress.py`):
   * about 70 % of free VRAM filled with test patterns that are re-verified bit by bit
   * FP16 matrix and attention chains, as in diffusion and language models
   * load steps between idle and full load, a partial-load phase, and RAM ↔ VRAM transfers
   * **video-interpolation load** (FILM/RIFE-like: 720p feature pyramid, optical-flow warp with `grid_sample`,
     hundreds of short synchronized jobs with small pauses) – the pattern that crashed values which passed every
     sustained-load test
   * the Windows event log / kernel log is checked for driver resets after every round

   If a round fails, voltage is given back (+6 mV per round; VRAM clock −15 MHz from the second failure or on
   memory faults) until one complete soak passes. Then the preset reserve is added.
5. **Apply** – writes the values to the driver and, if enabled, re-applies them at logon / boot.

## Presets

| Preset | Reserve on raw limit | Deepest offset tried | AI soak per round | Extra reserve after pass |
|---|---|---|---|---|
| Rock-Solid (games + AI) | +24 mV | −90 mV | 300 s | +4 mV |
| Balanced (AI-verified) | +14 mV | −100 mV | 180 s | +3 mV |
| Max Silicon Limit (benchmark) | +6 mV | −112 mV | 90 s | 0 mV |

A passed soak makes long-run stability likely, not certain. If a game still crashes, re-run with Rock-Solid or
add 10–15 mV by hand.

## Options

**What to tune**

* **Core voltage (undervolt)** – always on.
* **VRAM overclock** (toggle, default on) – the GDDR6 search in step 3. Switch it off to tune the voltage only:
  phase 2 is skipped, the memory stays at the factory clock and the logon task does not touch it.
* **Fast VRAM timing** (toggle, default off, only with VRAM overclock) – Adrenalin's "Fast Timing". Several cards
  crash in games with it even at stock clocks, so the tuner uses default timing unless you switch it on.
* **Power limit** – three modes:
  * **Off** – driver default, not changed.
  * **Manual** (−30 … +10 %, the driver may allow less) – applied *before* tuning, so every test runs at that limit.
  * **Auto** (default) – efficiency search after the undervolt and VRAM phases: the tuner measures compute at 0 %,
    then lowers the limit in 5 % and 1 % steps and keeps the **lowest limit that costs at most 2 % compute**,
    confirmed by a second run. The hardening soak then runs at that limit. Adds about 1–2 minutes.

  Power limit modes need the v2 bridge (`rdna4_adlx_bridge.exe` rebuilt from this repo).

**After tuning**

* **Keep my fan curve** (default on) – the tuner resets the card to factory values while it works, which also
  wipes a custom fan curve. Your Adrenalin fan curve and Zero-RPM setting are read first, restored at the end and
  re-applied by the logon task.
* **Apply at Windows logon** (default on) – scheduled task with crash-reboot protection: if the previous boot did
  not survive 15 s with the profile, the task resets to factory values instead.
* **Log fan speed** – appends fan RPM to the log and writes one row per second to `telemetry_log.csv`.

The status lights in the header show whether the GPU was found, administrator rights are present, the ADLX bridge
exists and whether the real AI soak (ROCm PyTorch) or the built-in soak will be used.

## Windows

```
Start_Tuner.bat          run from source or exe with administrator rights
Build_Windows.bat        build rdna4_adlx_bridge.exe (uses active VS Dev Prompt or vswhere + ADLX SDK in .\ADLX) and RX9070XT_SweetSpot_Tuner.exe
```

Keep `RX9070XT_SweetSpot_Tuner.exe`, `rdna4_adlx_bridge.exe` and `ai_stress.py` in one folder and run the exe as
administrator. Close games and other AI programs first.

**No dependencies:** the exe and the bridge are all you need. The optional AI soak needs `ai_stress.py` next to the exe and a Python with ROCm PyTorch. The tuner looks at `..\06_ComfyUI_Studio\venv_rocm\Scripts\python.exe`
and at the `RDNA4_AI_PYTHON` environment variable, e.g.

```
set RDNA4_AI_PYTHON=C:\ComfyUI\venv\Scripts\python.exe
```

This is optional. Without it the tuner runs the built-in soak for the same duration; the log states which of the
two verified the result.

## Linux

Requires kernel 6.12+ with amdgpu OverDrive enabled (`amdgpu.ppfeaturemask=0xffffffff`).

```bash
sudo python3 autotuner_linux.py --preset rock_solid \
     --ai-python ~/ComfyUI/venv/bin/python   # Python with ROCm PyTorch for the AI soak
     # optional: --power-limit -5  --log-fan  --no-persist
```

Values are written to `pp_od_clk_voltage` (and `power1_cap` for the power limit) and persisted with the systemd
service `rdna4-sweetspot.service` unless `--no-persist` is given. `linux_sysfs_bridge.py` can also be used on its
own: `--status`, `--set-uv`, `--set-vram`, `--set-power`, `--reset`.

The Linux command line does not have the v3 options yet (VRAM overclock off, automatic power limit); it uses a
manual `--power-limit`.

**Status:** the Linux path was rewritten for v2 (the previous release imported a bridge class that did not exist)
and has not been run on hardware yet. Please report results.

## Fixes in v2

* **False "Thermal cutoff (94 °C) reached" at start** – a single bogus sensor sample aborted the run. The limit
  now has to be exceeded on four consecutive samples.
* **Results not stable in games / AI** – larger reserves, AI hardening phase, partial-load test.
* **Fast timing instability** – default timing unless enabled.
* **Stale auto-apply task** – both task names (`RDNA4_SweetSpot_AutoApply`, `RX9070XT_SweetSpot_AutoApply`) are
  removed before tuning and by *Reset to factory*, so a crash-reboot during tuning boots with factory values.
* **Linux** – working sysfs bridge class, fan and power-cap support.

## Example (RX 9070 XT, Balanced, v2 pre-release reserves)

```
Phase 3 pre-check (stock settings, 25 s AI load): PASS – 14 cycles | 11.2 GB VRAM held | 14.3 GB re-verified
Phase 3 round 1: -97 mV | 2815 MHz -> 30s cross-load burn-in + 180s AI soak
[OK] Round 1 passed (137 cycles | 11.2 GB VRAM held | 137.6 GB re-verified | 181.2 s)
VRAM BW: 609.17 -> 674.48 GB/s | Compute: 8260.3 -> 8415.4 GFLOPS | Efficiency: 31.05 -> 36.27 GF/W (+16.8%) | Power: 266 -> 232 W
```

## Transparency – what this tool does to your system

* **Why administrator rights:** AMD's ADLX interface only accepts tuning changes from an elevated process.
* **What it changes:** GPU voltage offset, maximum VRAM clock and timing, power limit and – if you keep it – your
  own fan curve. All through AMD's official ADLX SDK (`rdna4_adlx_bridge.cpp`, source included). No driver files,
  no registry tweaks, no BIOS flashing.
* **What it installs:** with *Apply at Windows logon* on, one scheduled task (`RDNA4_SweetSpot_AutoApply`) that runs
  `apply_sweetspot.bat` at sign-in. *Reset to factory* removes it and restores driver defaults.
* **Network:** no internet access. The tuner does not download anything, has no telemetry and sends no data
  anywhere. The only connection is a local check on your own PC (127.0.0.1, ports 8188 and 11435) to see whether
  an AI application such as ComfyUI is running, because that would distort the AI soak.
* **Antivirus warnings:** PyInstaller executables that request administrator rights are sometimes flagged by
  heuristics. Compare the SHA-256 checksum from the release page or build the exe yourself from source.
* **How it was made:** developed with the help of AI coding assistants and tested by the author on an RX 9070 XT.

## Safety

Undervolting and memory overclocking can crash the driver or the system and are done at your own risk. The search
deliberately walks until something fails; a black screen for a moment is expected. *Reset to factory* (or
`--reset`) restores driver defaults. Files written: `tuner_debug.log`, `tuner_state.json`, `telemetry_log.csv`,
`RDNA4_SweetSpot_Adrenalin.xml`, `Adrenalin_Manuelle_Werte.txt`, `apply_sweetspot.bat`.

## License

MIT – see `LICENSE`.
