# RDNA 4 Sweet-Spot Tuner v3.5.23

### Fixes & Improvements
- **Honest power-limit line:** the power savings shown next to the power limit were measured during the search, at a deeper undervolt than the final value. When the safety reserves raise the final voltage by 10 mV or more, the result now says so and points to the same-temperature comparison, which is the real result (thanks to `u/GreenManStrolling`).
- **RX 9060 XT:** the extra game reserve stays – a user confirmed that his card crashes in Unreal Engine 5 menus / on Alt-Tab already at −20 mV, also with a much lower max clock, and runs fine at −10 mV. Some cards simply have very little undervolt headroom in games.
- Includes v3.5.22 (message after an interrupted run), v3.5.21 (restarts at mild offsets no longer stored as a voltage limit) and v3.5.20 (memory-collapse fix).

### Checksums & VirusTotal
- **VirusTotal:** `<add VirusTotal link>`
- **SHA-256:** `<paste release/SHA256SUMS.txt>`
