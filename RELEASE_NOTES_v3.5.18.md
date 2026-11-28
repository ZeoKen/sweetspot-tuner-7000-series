# RDNA 4 Sweet-Spot Tuner v3.5.18

### Fixes & Improvements
- **Thermal confirmation fix:** Hitting the `94 °C` hotspot limit during the 3× voltage confirmation now triggers a cooldown and retry instead of stepping voltage up as an instability (thanks to `u/Fphreaky`).
- **Self-check retry:** If `rdna4_stress` exits with code 0 without JSON output during self-check, the tuner retries once after 1.5 s before falling back to the classic search (thanks to `u/Empty-Molasses-1819`).
- **Cleaner VRAM baseline:** `vram_ecc` now runs 6 trials and discards the first 2 warm-up trials to avoid false `[WARM LINK-RETRAINING SPIKE!]` warnings at stock clocks (Windows + Linux).
- **Fixed Reddit Diagnostic Digest:** Restored the `<details>` log digest in "Copy result".
- **Clearer Windows App Control hint:** `WinError 4551` now explains how to allow the folder under Windows Smart App Control / WDAC / AppLocker (thanks to `u/staticm00nlight`).
- **Linux parity:** Added `Ctrl+C` / `SIGTERM` stop handling inside active Linux tests, fixed native AI pack log details, and aligned classic VRAM steps to 25 MHz.
- **UX polish:** Added a direct "Edit fan curve … (Quiet / Balanced / Cool)" link on the result card, clarified the AI test popup (stability for AI/ML workloads), and added a `history/` hint on aborted runs (thanks to `u/Technical_Mammoth270`).

### Checksums & VirusTotal
- **VirusTotal:** `<add VirusTotal link>`
- **SHA-256:** `<paste release/SHA256SUMS.txt>`
