## v3.5.15

**New: the precise AI test for everybody – one click, no Python, no PyTorch**

The test that finds the real AI limit of an undervolt is AMD's own FP16 matrix math (hipBLASLt – what ComfyUI, Stable Diffusion and other PyTorch apps run). Until now it only worked if you had a ROCm PyTorch installed. Now the app has a big **"Set up the precise AI test"** button: it downloads exactly the parts of **AMD's official ROCm library** it needs (~75 MB, directly from AMD's server, one time) into the tuner folder and runs the test natively.

- Nothing is installed in Windows – no Python, no PyTorch, no ROCm setup. "Remove" deletes it again.
- After the download the app checks that the test runs on your PC; "Test it (10 s)" is there any time.
- Every tuning run and stability check then also tests the exact FP16 matrix kernel that failed under undervolt on the author's card (wrong results at −113 / −100 / −88 mV while games were fine).
- If you already have a ROCm PyTorch (e.g. ComfyUI), that is still used – it additionally tests the VAE convolution.
- Supported: RX 9070 XT / 9070 / 9060 XT, experimental RX 7000. Linux: `--ai-pack-install` (experimental).

**New: 10 languages** – English, Deutsch, Español, Français, Português, Українська, 中文, 日本語, हिन्दी, العربية. The app starts in your Windows language; the globe button at the top switches it.

**Simpler app:** rounded buttons, short texts with details on mouse-over, the AI test and the stability check in their own small windows, a "Copy log" link for support, a confirmation before Stop and a smaller window.

**New: mouse-over help for every function** – hover over any button, option or value to see what it does and when to use it.

Everything from v3.5.14 included (hot self-check handled safely, classic search limited, no PowerShell window after sign-in).

**Download:** `SweetSpot-Tuner-v3.5.15-windows.zip` (app folder: `RX9070XT_SweetSpot_Tuner.exe` + `_internal` + `rdna4_aiprobe.exe`).
**SHA-256 (zip):** `<SHA-256 aus Publish_GitLab.bat einsetzen>`
**VirusTotal:** `<VirusTotal-Link einsetzen>`
