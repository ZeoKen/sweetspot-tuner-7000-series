# RDNA 4 Sweet-Spot Tuner v3.5.20

### Fixes & Improvements
- **No more reboot in the memory search:** when the graphics memory collapses at a clock (millions of wrong results or a test that stalls), the tuner now resets the card at once, ends the memory search at the last clean clock and remembers that clock as unsafe – instead of blaming the core voltage and testing right next to the edge, which could reboot Windows (thanks to `u/AriGrandeisQT`).
- **Driver reset + wrong results = crash:** a test that found wrong results *and* caused a driver reset now resets the card before the next test.
- **Black-screen memory covers more:** the "this value killed the system" marker is now set as soon as a value is applied, not only while a test runs.
- **Summary file:** the VRAM line of smart runs describes the real test (pattern test + hot VRAM soak).

### Checksums & VirusTotal
- **VirusTotal:** `<add VirusTotal link>`
- **SHA-256:** `<paste release/SHA256SUMS.txt>`
