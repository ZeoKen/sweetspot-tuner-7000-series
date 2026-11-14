# RDNA 4 Autonomous GPU Sweet-Spot Tuner (RX 9070 XT)

A lightweight, standalone Windows 11 tool designed to automatically find the optimal undervolting and VRAM fast-timing sweet-spot for the **AMD Radeon RX 9070 XT** graphics card.

## 🚀 Features
- **Direct ADLX Integration**: Communicates straight with the AMD Adrenalin driver via a custom C++ bridge (`rdna4_adlx_bridge.exe`).
- **Closed-Loop Undervolting**: Incrementally tests core voltage offsets (-10 mV steps across the entire voltage/frequency curve) in a safe closed loop. *Note: The tool does not force manual core frequency offsets; stock boost behavior remains intact, benefiting indirectly from increased thermal headroom.*
- **GDDR6 VRAM Tuning**: Pushes memory clocks (+20 MHz steps) with fast-timings enabled until the internal error-correction (ECC) wall is detected.
- **Native Vulkan Compute Validator**: Validates stability under real GPU compute workloads without external bloatware.
- **Driver Persistence**: Automatically exports the stable configuration into an AMD Adrenalin XML profile and registers a Windows logon task for seamless application.

---

## 📂 Project Structure
- `RX9070XT_SweetSpot_Tuner.exe` – Graphical user interface (GUI) with safety warnings and live status monitoring.
- `autotuner.py` – Core closed-loop automation logic.
- `rdna4_adlx_bridge.exe` – Low-level hardware communication bridge.

---

## 🛠️ Usage & Safety
1. Download the latest release package from the repository.
2. Ensure you are running **Windows 11** with official AMD Adrenalin drivers installed.
3. Run `RX9070XT_SweetSpot_Tuner.exe` with a double-click and follow the on-screen instructions.
4. Do not run heavy 3D games or benchmarks while the automated loop is active.

## ⚠️ Disclaimer
This tool modifies GPU hardware states (voltage and memory clocks). Use at your own risk. Excessive undervolting or memory overclocking may lead to system instability or driver timeouts (TDR).