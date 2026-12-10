# RX 7000 Sweet-Spot Tuner

Automatic undervolt, VRAM clock and power-limit tuning for **AMD Radeon RX 7000 (RDNA 3)** on **Windows** – tested on an **RX 7800 XT**. Forked from the RDNA 4 Sweet-Spot Tuner. On RDNA 3 the voltage setting is an absolute maximum (stock + offset) that shifts the whole voltage curve, idle clocks included, so the tuner also checks a light desktop load.

**No dependencies.** Everything the tuner needs ships in the download or comes with Windows and the AMD driver. No games, no extra tools, no installers. ROCm + PyTorch are an *optional* extra test.

---

## How it finds stable values

Most tuners wait for a crash. This one **counts wrong results**. Its own test engine `rdna3_stress` (Vulkan, ships with the tuner) computes things whose result is known bit for bit and checks every result on a different part of the GPU. The first wrong bit marks the edge – usually seconds after a value becomes unstable, long before a game would crash.

The tests cover what crashes games and AI apps:

| Test | What it catches |
|---|---|
| **Boost trap** | light load lets the GPU jump to its highest clock – menus and cutscenes crash exactly there |
| **Load jumps + shader-compile stutter** | idle → full load in < 1 ms, many tiny jobs with micro pauses (Unreal Engine style) |
| **Resonance sweep** | load switched on/off 5–500 times per second; the power delivery droops most at its resonance |
| **Graphics pipeline (games)** | an "explosion" of textured, blended particles rendered twice and compared bit by bit – light frames at high clock, then sudden heavy frames, like a game scene |
| **FP16 GEMM from VRAM** | a real matrix multiply like PyTorch (768² with sync + 2 ms pauses, 4096² after load jumps) – the exact pattern of AI apps |
| **FP16 matrix (AI load)** | FP16 matrix chains like PyTorch / ComfyUI / LLMs, on the matrix cores (WMMA) when the driver offers them – at partial load with 2 ms gaps and after load jumps; this is where AI and video work fail first |
| **Hardware ray tracing** | real ray queries through a 300 000-triangle scene, results checked bit for bit |
| **VRAM pattern test** | up to 90 % of the graphics memory filled with test patterns while the chips are hot, plus PCIe round trips |
| **Desktop / idle** | idle gaps, light 60 Hz-style frames and short spikes, so the GPU keeps dropping to its idle state and boosting again – where an undervolted RDNA 3 curve fails at low load |
| **Steady full load** | classic heat soak |

### Stability check and fan curve (no tuning)
Under **More options**: *Stability check* tests the **factory settings**, your **tuned values** or **your own values** (mV / MHz / %) with every load pattern, hot, for as long as you want – nothing is searched, afterwards everything is as before (passing own values can be kept with one click). Answers questions like "does my card crash even at stock?" or "are my values still stable after the driver update?". *Edit fan curve* changes the Adrenalin fan curve (5 points, Zero RPM, presets).

### The search
Every phase is tested **hot** – before *and during* the tests: before the voltage search, the VRAM search, each hardening round and the VRAM-only test the card is preheated with graphics load at the power limit until its hotspot stops rising (the log shows the temperatures), and during the tests every light load (boost trap, load jumps, AI cycles …) is interleaved with full graphics load, so the chip stays hot while it is checked. Silicon and GDDR6 fail first when hot – a value found on a cold card is not stable after an hour of gaming.

1. **Pre-flight:** lists programs that falsify the results (overlays, recorders, browsers, other tuning tools, AI apps) and closes them after you confirm.
2. **Self-check at factory settings:** the tests must be error-free before anything is changed.
3. **Boost-clock cap** (optional, off by default – More options → "Trim the top boost clock"): trims the highest light-load boost bin for the rare game that crashes in menus/cutscenes.
4. **Voltage:** 20 mV steps until the first wrong result, then bisection to 2 mV, a 3× longer confirmation, then the **focused FP16 matrix tests** (AI cycles, matrix cores, GEMM – hot) in 5 mV steps until clean. In testing on an RX 9070 XT these found the real edge ~30 mV above the point where the general screen still passed. The voltage floor is −100 / −130 / −160 mV (Stable / Standard / Aggressive; provisional for RX 7000).
5. **VRAM clock (on the hot card, core held near its final value – the memory edge depends on the core voltage):** 25 MHz steps with pattern errors + bandwidth knee (bandwidth timed on the GPU, every drop measured twice), then 5 MHz, preset reserve (Stable −50 / Standard −25 / Aggressive −10 MHz), confirmed at near-full memory, then a **hot VRAM soak** (1-minute blocks): any wrong word or a bandwidth drop > 1 % (error-correction retries) → 25 MHz lower until clean. If the memory had to be searched with the core at factory voltage (the undervolted core failed the graphics load between the memory patterns), the **final voltage + memory combination gets its own hot soak** before the hardening. If the soak shows wrong results **even at the factory memory clock**, the undervolt is to blame: the core voltage goes up in 5 mV steps until the soak is clean, and the final voltage never goes below that; the memory is then searched again with that voltage. Wrong results only in the graphics load (memory patterns clean) come from the undervolted core, not the memory – at any memory clock, in the bisection, the full-fill check and the hot soak: the same clock is re-tested with 10 mV more core voltage (Performance up to 2×, Balanced / Efficiency 1×), and the final voltage only keeps that floor if the memory ends overclocked. The core is held 16 mV above the first-pass edge + reserve during the memory search.
6. **Goal optimizer – power limit + max clock** (Auto): the tuner measures speed and power on a small grid of power limit × max-clock offset under a realistic cross load (core + VRAM, 2 × 6 s per point). It keeps only the Pareto-optimal points (nothing else is faster *and* uses less power) and picks the best one for your **Goal**. Each goal uses its own metric: *Max FPS* = maximum speed (ties inside the 0.4 % noise band go to the lower power limit, then the lower max clock), *Balanced* = best energy-delay product (speed² per watt, the standard metric for DVFS tuning), *Quiet & cool* = best speed per watt (least energy per frame). Points within the measurement noise go to the lower-power option (Balanced: the faster one). A changed max clock is re-checked by step 7 (voltage edge, may only move up) and by the hardening incl. cold boost.
7. **Voltage re-check** at the final memory clock and power limit – all three values are tuned together.
8. **AI probe** (only with optional ROCm + PyTorch): PyTorch's small FP16 matrix multiply – the one AI kernel that fails first under undervolt – runs ~400×/s near the edge and in every hardening round. A measured AI edge gets a small reserve (Stable +10 / Standard +5 / Aggressive +0 mV). **Without ROCm** the result gets +36 / +24 / +12 mV more over the FP16 matrix edge (provisional for RX 7000), and if no error was found down to the preset floor at all, +35 / +25 / +10 mV.
9. **Preset reserve + hardening:** optional AI soak first (fail-fast), full test suite hot (Stable: 2 × 4 min), **desktop / idle check** (Stable 120 s / Standard 60 s / Aggressive 30 s), cold boost test. One wrong result → back off and repeat (twice as far in the first two rounds); the card profile remembers how much extra margin your card needed. If nothing stays error-free: **NOT STABLE**, factory values, nothing is saved.

### Presets

| Stability (app name) | Reserve | Hardening | Meant for |
|---|---|---|---|
| **Safest** (Stable) | +20 mV, −50 MHz VRAM, 3 min hot VRAM soak | 2 × 4 min + desktop 120 s + cold boost (+ AI) | daily gaming and AI – zero errors in every test |
| **Standard** | +12 mV, −25 MHz VRAM, 2 min hot VRAM soak | 2 min + desktop 60 s + cold boost (+ AI) | recommended sweet spot |
| **Maximum** (Aggressive) | +5 mV, −10 MHz VRAM, 1 min hot VRAM soak | 1 min + desktop 30 s + cold boost | benchmarks – rare instability is possible |

| Goal | Picks the point with … | Power limit tried | Max clock tried | Speed |
|---|---|---|---|---|
| **Max FPS** (Performance) | maximum speed | 0, +5, +10, +15, +20 % (only as far as the card allows: +15 % on most, +12 % on an RX 7600, +20 % on RX 7600 XT boards) | 0, +100, +200 MHz (only without the preset's clock cap / "boost limit = stock") | faster, more power |
| **Balanced** | best speed² per watt | 0, −5, −10 % | 0, −100 MHz | max 3 % slower |
| **Quiet & cool** (Efficiency) | best speed per watt | 0, −10 % | 0, −200, −400 MHz | max 10 % slower, much less power/heat/noise |

The power limit always stays inside the RX 7000 range (−10 … +20 %; most cards allow −10 … +15 %, the RX 7600 XT up to +20 %) and inside the range the driver reports for your card.

Tested **RX 7800 XT** (Balanced goal, Standard stability, default memory timing): **−78 mV, 2588 MHz, −10 % power limit**. At the same compute (5948 → 5976 GFLOPS) the card draws **233 → 205 W**, and memory bandwidth rises **554 → 585 GB/s** (same temperature, back to back). Real numbers depend on the card and the game.

### After tuning – safety nets
* **Logon auto-apply** (optional, *Apply when Windows starts*): the Windows task `RX7000_SweetSpot_AutoApply` waits 60 s after logon, waits until the driver answers, lets Adrenalin finish its own startup restore, then applies reset → power limit + voltage → VRAM → max clock → fan step by step. Every value is read back (`--get-applied`) and re-issued once on a mismatch, then a 30 s desktop check (`rdna3_stress.exe --test desktop`) runs. Everything is logged in `watchdog.log`.
* **Crash canary and automatic switch-off:** a stage marker stays in place until the apply is verified. If the previous logon ended inside a stage (black screen, hang, power-off), VRAM overclock and clock cap are dropped, or the voltage goes +10 mV up; this logon stays at factory settings. After **two failed logons** the task is disabled, factory settings stay active and the app tells you on the next start. A new tuning run re-enables it. Clean shutdowns and CPU machine-check crashes are not counted.
* **Self-healing:** if Windows reports a driver reset (event 4101), a Kernel-Power 41 or a GPU-related WHEA error, the next start applies safer values (+10 mV, −15 MHz VRAM) and tells you. Logged in `watchdog.log`.
* **Reset to factory** removes everything with one click (the start reset also goes to stock voltage first and waits for the memory retraining).
* **Your last result** is shown again when you reopen the app (until you press "Undo – back to factory"). The before/after numbers are measured back to back at the same temperature.
* A **card profile** (`card_profile.json`) remembers your GPU's edge, so the next run (e.g. after a driver update) starts closer and finishes faster. Crash markers are written atomically.
* **Black-screen memory:** before every test the values under test are noted in the card profile and removed afterwards. If a run ends *inside* a test (black screen, hard hang, restart), the next run treats those values as unsafe. Delete `card_profile.json` to forget it.
* **Hangs while switching the memory clock are stored as a memory limit:** if the PC hangs or restarts while a new VRAM clock is being applied, that clock is stored one 25 MHz step lower, so the next search stops two steps below the clock that hung. Memory clocks are switched at stock core voltage with a settle time before and after.
* **Restarts at a raised power limit / clock (Max FPS):** a power-off without blue screen during the power-limit search is stored as a power-limit / clock ceiling (load-jump power peaks or PSU protection), not as a voltage or memory limit. Hardening backs the power limit and max clock off after a crash instead of raising voltage.
* **CPU faults and watchdog timeouts:** WHEA errors from the processor core (machine-check) are never blamed on the GPU settings. A core watchdog timeout (WHEA 18, extended code 0) during a step counts as a system hang caused by that step and is stored as a limit. Pre-flight lists CPU faults and watchdog-timeout restarts separately and warns about repeated restarts (power supply).
* **Random restarts don't ruin the result:** a PC restart at a mild offset (−44 mV or less) is not stored as a voltage limit. The log shows what Windows recorded (power-off without blue screen, blue-screen code, WHEA, driver reset).
* **Too hot is not unstable:** reaching the 94 °C hotspot limit cools the card down and repeats the round with full fans; still too hot → "TOO HOT TO VERIFY" instead of "NOT STABLE". Hot steps in the voltage search are repeated once instead of counted as wrong results.
* **Multi-GPU selector:** enabled integrated GPUs are ignored when a discrete Radeon card is present; with 2+ discrete AMD GPUs a GPU switcher (header chip + *More options*) selects the card for ADLX, Vulkan, HIP, PyTorch, the logon script and `card_profile.json`.
* **Manual power limit** follows the range the driver reports, inside the RX 7000 range −10 … +20 % (RX 7800 XT: −10 … +15 %).
* **Precise AI test for everybody:** the "Set up the precise AI test" button downloads the whole hipBLASLt kernel folder for your GPU plus the HIP runtime from AMD's official ROCm wheels (about 66 MB, from `stable.repo.amd.com`) into `ai_pack\`; `rdna3_aiprobe` runs PyTorch's 768×768 FP16 matmul kernel and an INT8 (→ INT32) matrix natively on RDNA 3 and compares every result bit for bit. No Python / PyTorch / ROCm install; a ROCm PyTorch on the PC is still preferred. Tuned values are outside AMD's factory settings – AMD's warranty does not cover damage caused by that.
* **10 languages:** English, German, Spanish, French, Portuguese, Ukrainian, Chinese (Simplified), Japanese, Hindi, Arabic – globe button in the header; default = Windows display language. The technical log stays English. Dark and light mode toggle in the header.
* **Mouse-over help:** every button, option and value explains itself on hover.

---

## Quick start (Windows)
1. Download `RX7000_SweetSpot_Tuner_v<version>.zip` from the [latest release](https://github.com/ZeoKen/sweetspot-tuner-7000-series/releases/latest) and extract the whole folder. Keep `_internal`, `rdna3_stress.exe`, `rdna3_adlx_bridge.exe` and `rdna3_aiprobe.exe` next to the tuner. To check the download, compare its SHA-256 (PowerShell: `Get-FileHash <file>.zip`) with `SHA256SUMS.txt` from the same release; the file also lists the four exes inside the ZIP. The exes are not code-signed.
2. Run `RX7000_SweetSpot_Tuner.exe` **as administrator**.
3. Choose **Goal** and **Stability**, click **Start tuning**. With the default options (memory overclock on, power limit picked automatically) **Safest** takes about 36 minutes, **Standard** about 25 and **Maximum** about 18; a Standard run on an RX 7800 XT took 24 minutes. Without the memory overclock a run is 5–8 minutes shorter; with a manual power limit about 6 minutes shorter. The progress bar is time-planned and runs smoothly to 100 %.

## Building from source
* **Windows:** `Build_Windows.bat` (Visual Studio Build Tools for the C++ helpers, ADLX SDK in `.\ADLX`, Python + PyInstaller for the app). Without MSVC the prebuilt helpers are kept. The app is built as a folder (`RX7000_SweetSpot_Tuner.exe` + `_internal`), never UPX-packed, with version information – self-extracting one-file exes are a common false-positive trigger for antivirus heuristics. Optional code signing: a local `sign_config.bat` (not in git) that sets `SIGN_CMD`.
* **Antivirus warning?** Some scanners (e.g. Malwarebytes "Malware.AI") flag new, unsigned tools that need admin rights and change GPU settings. The source is public, every release has SHA-256 checksums, and you can run the app straight from source: `python app_ui.py` as administrator (or `Start_Tuner.bat` in the source folder).
* **Shaders** (only when you change `shaders/*.comp`): `python shaders/compile_shaders.py` (needs `glslangValidator`) regenerates `rdna3_stress_spirv.h`.
* **Offline engine test** (no GPU needed): `python tests/run_sim.py balanced 1` simulates an RX 7800 XT and runs the full search (`SIM_GOAL=performance|balanced` selects the goal). Unit tests: `python -m unittest discover -s tests -p "test_*.py"`.

## Files
| File | Purpose |
|---|---|
| `app_ui.py` | Windows app (tkinter) |
| `autotuner.py` | hardware access, goal / preset profiles, logon auto-apply script |
| `smart_engine.py` | the search algorithm |
| `rdna3_stress.cpp`, `rdna3_stress_spirv.h`, `shaders/` | the test engine (Vulkan compute + ray queries) |
| `rdna3_adlx_bridge.cpp` | driver access (AMD ADLX) |
| `rdna3_aiprobe.cpp`, `ai_pack.py` | native AI test and its download pack |
| `preflight.py`, `vram_preflight.py` | finds and closes interfering programs, checks the event log |
| `ai_stress.py`, `ai_python_finder.py` | optional AI soak (ROCm + PyTorch) |
| `i18n*.py` | translations |

Release notes: [CHANGELOG.md](CHANGELOG.md).
