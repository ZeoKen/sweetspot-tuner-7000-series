## v3.5.9 – hotfix

**Please update if you use v3.5.8.**

**Fixed**
- **Crash on the first run without ROCm/PyTorch** (`TypeError: int() argument must be ... 'NoneType'`). On the very first run the card profile is empty – the tuner crashed instead of starting without it. This affected almost every new user. Thanks to demanufacture79 for the report.
- **"NOT STABLE" on some PCs even at factory settings:** the tuner counted harmless Windows events as driver crashes – corrected hardware errors (WHEA warnings, e.g. PCIe link corrections that some boards log constantly) and display messages (monitors switched off). Now only real driver resets and fatal hardware errors count, and the log names the event. The logon task's self-healing and the Linux check use the same rule. Thanks to kaiserdx for the log.
- The "High VRAM usage" warning now starts at 2.5 GB – 1.5–2 GB is normal for the Windows desktop.
- **A lower power limit no longer leads to a deeper undervolt.** With a reduced power limit the tests run at lower clocks, so the voltage edge looked deeper than it is – games still boost to full clock in light scenes. The edge found at full power is now the limit.
- **No more "wrapping up…" for many minutes:** extra checks after an error are counted in the remaining time; the app says "still testing – extra checks take longer".

**Download & antivirus**
- The app is now a folder (`RX9070XT_SweetSpot_Tuner.exe` + `_internal`) instead of a single self-extracting exe – **extract the whole ZIP**. This avoids a common false-positive trigger (one antivirus flagged v3.5.8). Checksums: SHA256SUMS.txt. VirusTotal scan: see the link in the release description.

Everything else is unchanged from v3.5.8 (hot testing, FP16 matrix edge, hot VRAM soak, stability check, fan curve editor).
