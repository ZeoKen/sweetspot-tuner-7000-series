# Changelog

## Unreleased

### Performance test (alongside the GFLOPS probe)
- New `rdna3_stress --test perf`: a fixed game-like frame scored in frames per second. Each frame first runs the memory-bound parts – a 720p graphics pass whose pixels make dependent reads from 1 GB of VRAM, random reads over the same 1 GB and a streaming read – with FP16 matrix work on the async compute queue running alongside, then a 720p graphics pass with a long ALU loop on its own. The matrix work keeps the memory parts at high power, so the whole frame reaches the board power limit the way games do. Unlike the GFLOPS probe it follows the power limit and the memory timings. On an RX 7800 XT at −103 mV / 2583 MHz with Fast Timing it measured +5 % power limit +1.0 %, +10 % +1.1 %, −10 % −2.9 % and Fast Timing +1.6 % (Steel Nomad +1.2 / +1.5 / −3.5 % and +4.4 %; Cyberpunk 2077 −10 % −2.4 %, Fast Timing +2.6 %). An earlier version ran the ALU pass first, stayed about 12 W under the limit, and +5 % power limit measured +0.1 %.
- The goal optimizer picks the power limit and max clock by the perf test (fps and board power) instead of the GFLOPS probe. On an RX 7800 XT the GFLOPS probe put −10 % power limit at −0.4 % (perf test −1.8 %, games −2.4 to −3.5 %) and −100 MHz max clock at −7.2 % (perf test −1.3 %). The GFLOPS reading still runs first at every point, warms the card for the perf test and is logged next to it, with the point it would have picked. Without a perf test reading at the 0 % reference the grid falls back to GFLOPS.
- The perf test's board power and clock are averaged over its measuring windows only, without start-up and warm-up, from a reading every 100 ms (one `rdna3_adlx_bridge --monitor` process) instead of about one reading per second. On an RX 7800 XT at factory settings, 5 runs each: spread 239–264 W (σ 9.5 W) before, 243.8–245.9 W (σ 0.8 W) now.
- The final factory-vs-tuned comparison also runs it; the result line shows "Perf test: X -> Y fps".
- Adds about 15 s per measured point to the power-limit step.
- The result summary's power-limit line reports the perf test's change and board power (for example "244 W -> 215 W, perf test -1.8 %") instead of the GFLOPS probe's "compute" number. Runs without a perf test reading keep the GFLOPS number. After a crash forced a lower power limit or clock, the line no longer shows numbers measured at the setting that crashed.

### Stability tests
- The graphics engine renders at 1280×720 instead of 2560×1440. The graphics tests still size their work by time, so their load stays the same.
- When the VRAM test fails at the factory memory clock and the tuner checks whether Fast Timing is to blame, it now resets the card to factory and waits 4 s before switching Fast Timing off. Switching the memory timing on a hot, undervolted card hung the GPU and rebooted the PC.

### Crash diagnosis
- New `tools/crash_events.py`: lists the crash, hang and driver-reset events of the last hours with a verdict, using the tuner's own rule (WHEA bank 5 / extended code 0 = the GPU hung the system, not a CPU fault). Incidents are recorded in `docs/CRASH_LOG.md`.
- When a reboot interrupted the previous tuning run, the tuner adds a row to `docs/CRASH_LOG.md`: the values under test (including Fast Timing), the decoded Windows events, the cause and what it now treats as unsafe. The run log's event summary now includes the time Windows went down.

### Interface
- The Max FPS tooltip said the max clock is raised "only with Maximum". It is raised with any stability preset unless "Trim the top boost clock" or "Never boost higher than stock" is on; the tooltip now says so. The new text is shown in English in every language until it is translated.

## 4.0.1

### Interface
- Removed the "Share result (GitLab)" button; "Copy result" now spans the row.
- Removed the footer links "Check for updates ↗" and "☕ Buy me a coffee"; the app no longer opens any web page.
- Removed the upstream branding: the logo in the header and startup banner, the "SpawnItems" name, the author's name and copyright line, and the website address. The footer reads "Built for AMD Radeon RX 7000"; the startup banner is shorter.
- The "Copy log" tooltip and confirmation say "paste it wherever you ask for help" instead of naming Reddit or GitLab.
- Tooltips and run-log messages no longer refer to "the author's card"; measurements from upstream testing are labelled "in testing on an RX 9070 XT".
- Fixed two tooltips opening at once when hovering the "Edit fan curve …" link.
- Exe file properties and the optional code-signing description no longer name a company or link to the upstream project.
- Changed or new texts are shown in English in every language until they are translated.

## 4.0.0 (RX 7000 fork)

Forked from upstream v3.5.26. The tuner now targets AMD Radeon RX 7000 (RDNA 3) on Windows only.

### Scope
- Support for other GPU generations and other operating systems removed, including the experimental toggle, the classic fallback search and the Adrenalin XML export.
- Cards that are not RX 7000 are rejected at start.
- App renamed to `RX7000_SweetSpot_Tuner.exe`; helpers renamed to `rdna3_*`; logon task renamed to `RX7000_SweetSpot_AutoApply` (old task names are still cleaned up).
- RX 7000 defaults: voltage floors −100 / −130 / −160 mV (Stable / Standard / Aggressive), game reserves +10 / +15 / +5 mV, 2400 MHz clock fallback. These values are provisional.

### Logon auto-apply
- Starts 60 s after logon, waits for the driver, then applies reset → power limit + voltage → VRAM → max clock → fan in stages.
- Every value is read back and re-issued once on a mismatch; a 30 s desktop check follows.
- A failed logon drops the VRAM overclock and clock cap, or raises the voltage by 10 mV; two failed logons switch auto-apply off and the app tells you.
- Clean shutdowns and CPU machine-check crashes are not counted as failures; the event-log self-heal also reacts to Kernel-Power 41 and GPU WHEA errors.

### Tuning
- New "desktop / idle" light-load test (`rdna3_stress` 1.9.0), part of the suite and of every hardening round.
- Max FPS tries power limits up to +15 % (as far as the driver allows).
- Max FPS prefers the lower power limit, then the lower max clock, inside the 0.4 % noise band.
- A restart at a raised power limit or max clock is stored as a power-limit / clock ceiling, not as a voltage or memory limit; hardening backs both off after a crash.
- Hangs while switching the memory clock are stored one 25 MHz step lower.
- VRAM clocks are switched at stock core voltage with a settle time; the start reset waits for memory retraining (60 s timeout).
- CPU machine-check errors are never blamed on the GPU settings; WHEA core watchdog timeouts count as a hang caused by the step. Pre-flight lists both.
- The manual power limit follows the range the driver reports (RX 7800 XT: −10 … +15 %).
- The bridge reports readback values (`--set-uv`), rejects a refused Fast Timing (`--set-vram`) and has a new `--get-applied` command.

### AI test
- The AI test pack takes the whole hipBLASLt kernel folder (about 66 MB download); FP16 and INT8 run on RDNA 3. Older partial packs are downloaded again.

### Tested RX 7800 XT result
- Balanced / Standard, default timing: −78 mV, 2588 MHz, −10 % power limit; 233 → 205 W at the same compute (5948 → 5976 GFLOPS); memory bandwidth 554 → 585 GB/s.
