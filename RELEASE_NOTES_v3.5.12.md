## v3.5.12

**New: the three goals really differ now – with the max clock included**

The tuner measures a small grid of **power limit × max-clock offset** under a realistic load (core + memory), keeps only the best trade-offs (nothing else is faster *and* uses less power) and picks the point that fits your goal. Every chosen value is re-checked afterwards with the full voltage, memory and stability tests.

| Goal | Picks | Author's RX 9070 XT (Standard, same card, same day) |
|---|---|---|
| **Max FPS** | maximum speed – power limit up, max clock up to +300 MHz (only without a clock cap) | +200 MHz: **+2.4 %** speed in the mixed load, −58 mV, 2793 MHz |
| **Balanced** | best speed² per watt (energy-delay product), at most 3 % slower | not measured on the author's card yet |
| **Quiet & cool** | least energy per frame, at most 10 % slower | −30 % / −300 MHz: **266 → 177 W (−33 %) at −4.9 % compute**, +43 % efficiency |

Both runs: zero errors, AI soak passed. Before/after measured back to back at the same temperature.

**Fixed**
- **The memory search no longer blames the memory for errors of the undervolted core.** Wrong results only in the graphics load between the memory tests are treated as a core problem at every memory clock: same clock, 10 mV more core voltage (Max FPS up to 2×, Balanced / Quiet & cool 1×). The extra voltage is only kept if the memory really ends overclocked. Thanks to **tsoltan**.
- **A black screen during tuning is remembered.** If a run dies inside a test, the next run stays clear of that memory clock / voltage instead of hanging at the same step again. Thanks to **Fphreaky**.
- **Memory no longer walks back to stock on bandwidth drops alone.** Without any wrong result, a bandwidth drop costs at most 50 MHz. Thanks to **The_Divine_One**.
- More core headroom during the memory search; a failing memory reference first tries +10 / +20 mV instead of jumping to factory voltage.

If you tuned with v3.5.11 and the memory clock ended far below an earlier run, re-tune with v3.5.12. Your goal now matters: try **Quiet & cool** if you want a silent card.

Everything from v3.5.11 / v3.5.10 / v3.5.9 included.

**Download:** `SweetSpot-Tuner-v3.5.12-windows.zip` (app folder: `RX9070XT_SweetSpot_Tuner.exe` + `_internal`).
**SHA-256 (zip):** `<SHA-256 aus Publish_GitLab.bat einsetzen>`
**VirusTotal:** `<Link einsetzen>`
