## v3.5.14

**Fixed: a hot card could end up with a far too deep undervolt** (thanks **staticm00nlight** for the log)
- If the hotspot hit the tuner's limit (94 °C) during the 20-second **self-check at factory settings**, the tuner fell back to the old "classic" search. That search only notices crashes, not wrong results. It ran down to −115 mV and ended at **−87 mV, which then failed in the Stellar Blade demo**.
- Now heat in the self-check is handled like in the final check: the card cools down, the fans run at full speed and the self-check is repeated (your fan curve is restored afterwards). If the card still hits 94 °C at factory settings, the tuner stops with **"TOO HOT TO VERIFY"** instead of guessing.
- One single hotspot reading over the limit no longer stops a test – it needs two readings in a row (one bogus sensor spike was enough before). The log now shows the hotspot that was reached.
- **If the classic search is ever used** (stress tool unavailable), it can no longer go deep: at most −55 mV (Safest) / −65 mV (Standard) / −75 mV (Maximum) before the reserve is added.

**Also fixed**
- On Windows 11 the logon task now starts without any console window (before, a PowerShell window could stay open after sign-in). Takes effect after the next tuning run.

If your result says "classic search" in the log and you see crashes, re-tune with v3.5.14.

Everything from v3.5.13 / v3.5.12 included (goal optimizer with max clock, too hot ≠ unstable, memory-search fixes).

**Download:** `SweetSpot-Tuner-v3.5.14-windows.zip` (app folder: `RX9070XT_SweetSpot_Tuner.exe` + `_internal`).
**SHA-256 (zip):** `<SHA-256 aus Publish_GitLab.bat einsetzen>`
**VirusTotal:** `<VirusTotal-Link einsetzen>`
