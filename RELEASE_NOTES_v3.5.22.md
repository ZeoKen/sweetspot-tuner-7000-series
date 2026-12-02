# RDNA 4 Sweet-Spot Tuner v3.5.22

### Fixes & Improvements
- **Interrupted run? The app tells you.** Some cards don't report errors past their memory edge – the screen just stays black and only the power button helps. The tuner already remembered that value and stays 25 MHz below it in the next run, but the app didn't say so. Now it shows a message on the next start: what was being tested, that the card runs at factory values, and that you can simply press Start again (thanks to `u/Big_Soil_1760`).
- Includes v3.5.21 (random restarts at mild offsets no longer stored as a voltage limit, Windows crash reason in the log) and v3.5.20 (memory-collapse fix).

### Checksums & VirusTotal
- **VirusTotal:** `<add VirusTotal link>`
- **SHA-256:** `<paste release/SHA256SUMS.txt>`
