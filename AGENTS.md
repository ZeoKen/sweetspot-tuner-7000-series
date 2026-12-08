# Notes for coding agents

RX 7000 (RDNA 3) undervolt tuner for Windows. Python app (`app_ui.py`, `autotuner.py`, `smart_engine.py`), native helpers `rdna3_adlx_bridge.exe` (driver settings via ADLX) and `rdna3_stress.exe` (Vulkan test engine, `rdna3_stress.cpp` + `shaders/`).

## Crashes and reboots: read before naming a cause
- After any reboot, black screen or driver reset, run `python tools/crash_events.py 24` first and log the incident in `docs/CRASH_LOG.md` (newest first). The tuner adds its own row when a reboot interrupts one of its tests; read those rows before changing safety logic.
- A WHEA 18 "Processor Core / Cache Hierarchy Error" with **MCA bank 5, extended error code 0** is a CPU core **watchdog timeout**: the GPU stopped answering and hung the system. It is a GPU problem, not a CPU fault. Only other banks / codes are real CPU faults. Never judge by the event text.
- The owner's CPU is at stock and has passed OCCT, CoreCycler, y-cruncher and memory tests. Every fatal WHEA on this PC so far was bank 5 / ext 0.

## Running GPU tests on the owner's card
- One GPU job at a time. Before starting another, make sure the previous `rdna3_stress` / bridge script has really stopped (`pgrep -fl rdna3_stress`); killing a bash script does not stop the job, cancel it through the job system.
- Change memory clock or Fast Timing only from factory: `rdna3_adlx_bridge.exe --reset`, pause ~4 s, then `--set-power`, `--set-uv`, `--set-vram`, pause ~4 s. Never switch the memory timing on a hot, undervolted card right after a load (2026-12-07 reboot).
- Leave the card at factory (`--reset`, check with `--get-applied`) when done, and say so.

## Build and checks
- `Build_Windows.bat` builds the bridge, `rdna3_stress.exe` and the tuner exe (MSVC + PyInstaller).
- Shaders: `shaders/compile_shaders.py` regenerates ALL of `rdna3_stress_spirv.h`; a newer glslang changes every shader's SPIR-V. Replace only the arrays of the shaders you changed.
- Python tests: `cd tests && python -m unittest test_rdna3 test_gpu_selection` (offline simulator, no GPU needed).
