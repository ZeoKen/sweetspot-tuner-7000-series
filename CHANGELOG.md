# Changelog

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
