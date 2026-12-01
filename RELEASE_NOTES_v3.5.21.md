# RDNA 4 Sweet-Spot Tuner v3.5.21

### Fixes & Improvements
- **Random PC restarts no longer push the result to 0 mV:** a restart during a test at a mild offset (−44 mV or less) is no longer stored as a permanent voltage limit – the log explains that this usually means the power supply switched off on fast load jumps or the system is unstable, and suggests *Stability check → Factory*. Old stored limits of this kind are removed (thanks to `u/AriGrandeisQT`).
- **Why did the PC go down?** After a restart during tuning, the log now shows what Windows recorded: sudden power-off without a blue screen, a blue-screen code (e.g. GPU driver timeout), hardware errors (WHEA) or driver resets.
- **Repeated restarts are pointed out:** from the second restart the log points to the power supply / system instead of the GPU values.
- Includes v3.5.20: a collapsing memory clock resets the card at once, ends the memory search at the last clean clock and is remembered as unsafe.

### Checksums & VirusTotal
- **VirusTotal:** `<add VirusTotal link>`
- **SHA-256:** `<paste release/SHA256SUMS.txt>`
