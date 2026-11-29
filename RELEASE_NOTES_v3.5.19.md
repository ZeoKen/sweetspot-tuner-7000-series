# RDNA 4 Sweet-Spot Tuner v3.5.19

### Fixes & Improvements
- **Quiet & cool now cools hot cards:** if the card reaches the `94 °C` hotspot limit already at the factory power limit (even with full fans), the goal optimizer measures the lower power limits and takes the first one that stays below the limit, instead of silently keeping `0 %`. A hot reading at one grid point no longer ends the grid (thanks to `u/staticm00nlight`).
- **RX 9060 XT game reserve:** Unreal Engine 5 games needed 20 mV more than the tuned value on an RX 9060 XT – results on the 9060 XT now keep +20 mV more on Standard (+10 Maximum, +5 Safest) (thanks to `u/GreenManStrolling`).
- **Hot voltage steps are repeated:** a hotspot stop during the voltage search cools down and repeats the step once instead of ending the search early or counting heat as an error.
- **Clearer summary:** the summary file explains that a negative voltage offset is an undervolt (not an overclock) and that heat/noise only drop with a lower power limit.
- **Linux:** GPU driver resets are now detected on every distribution (no `dmesg --since` needed) and over the whole test duration.
- **App:** an unexpected error no longer leaves the window locked on "Stop".

### Checksums & VirusTotal
- **VirusTotal:** `<add VirusTotal link>`
- **SHA-256:** `<paste release/SHA256SUMS.txt>`
