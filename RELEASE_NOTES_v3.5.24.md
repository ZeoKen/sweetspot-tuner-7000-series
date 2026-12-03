# RDNA 4 Sweet-Spot Tuner v3.5.24

### Fixes & Improvements
- **Crash marker preserved across Stability Checks:** running *Stability check* after an interrupted tuning run no longer clears the leftover crash marker before it is saved into `card_profile.json` – the next tuning run reliably stays 25 MHz below the memory clock that hung (thanks to `u/AriGrandeisQT`).
- **Hard-edge handling for collapses in the hot VRAM soak:** if a massive memory collapse (millions of wrong results or a stalled test) happens during the 1-minute hot VRAM soak, the tuner now marks that clock as an unsafe hard edge in `card_profile.json`, resets the GPU cleanly and steps down **50 MHz** instead of 25 MHz so the next soak minute does not run on a degraded memory controller (thanks to `u/AriGrandeisQT`).
- Includes v3.5.23 (honest power-limit line, RX 9060 XT reserve confirmed), v3.5.22 (interrupted-run message) and v3.5.21 (mild-offset restarts not stored as a voltage limit).

### Checksums & VirusTotal
- **VirusTotal:** `<add VirusTotal link>`
- **SHA-256:** `<paste release/SHA256SUMS.txt>`
