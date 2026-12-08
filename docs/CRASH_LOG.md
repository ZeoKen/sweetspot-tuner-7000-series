# Crash log

One row per unexpected reboot, black screen or driver reset on the development PC (Ryzen 7 5800X3D at stock, RX 7800 XT). The CPU has passed OCCT CPU + RAM, a memory test, CoreCycler and y-cruncher (1 h+ each); do not blame it without a decoded event that says so.

Rows are newest first. When the tuner finds that its previous run ended in the middle of a test, it adds a row itself ("tuner entry"): the values under test, the decoded Windows events and what it now treats as unsafe. Check those rows and add context the tuner can't know.

How to add an entry by hand (crashes outside the tuner, e.g. test scripts):
1. Run `python tools/crash_events.py 24` (increase the hours if needed). Take the crash time from the "unexpected shutdown – the system went down at …" line; Kernel-Power 41 and WHEA are written at the next boot.
2. Find what the GPU was doing at that time: tuner log (`tuner_debug.log`, `history/`), test-script output, the last settings change.
3. Add a row at the top. Cause = the decoded verdict + the GPU step. Unknown context = write "unknown", never guess.

| Crash time | Decoded events | What ran at that moment | Cause | Fix / rule |
|---|---|---|---|---|
| 2026-12-07 17:24:56 | KP41 code 0, WHEA 18 bank 5 ext 0 (MciStat 0xbea0000001000108, APIC 13) = core watchdog timeout | Perf-test tuning script: a 12 s `rdna3_stress --test perf` run ended at 17:24:59 at −103 mV / 2588 MHz / Fast Timing on; next command was `--set-vram 2588 0` (Fast Timing off) on the hot card with the undervolt still applied | GPU hang while the memory timing was switched on a live, undervolted, just-loaded card | Change memory clock / timing only from factory: `--reset` → pause → power → voltage → VRAM. The tuner's Fast Timing diagnosis (`smart_engine.vram_reference_retry`) does the same since v4.1 |
| 2026-12-06 ~02:00 | KP41 code 0, WHEA 18 bank 5 ext 0 (APIC 10) | unknown (no tuner log covers it) | GPU / device hang, step unknown | – |
| 2026-12-05 16:54, 17:32, 18:28 | KP41 code 0, WHEA 18 bank 5 ext 0 each | Tuner VRAM search: a new memory clock applied with the core at −102 mV (see `autotuner.smart_apply` comment) | GPU hang during memory retraining under an undervolt | `smart_apply` switches the memory clock only at stock core voltage, with settle pauses (v4) |
| 2026-11-22 … 2026-12-02 (8 crashes) | All WHEA 18 bank 5 ext 0 | not recorded | GPU / device hang, step not recorded | – |
