# RDNA 4 Sweet-Spot Tuner v3.5.16

**The AI test now checks FP8 and INT8 too.** ComfyUI's newer kernels run FP8 and INT8 on RDNA 4's matrix cores, and many current image and video workflows load FP8 or INT8 checkpoints. Besides the FP16 matrix that caught the undervolt errors so far, the built-in AI test now also runs an FP8 and an INT8 matrix through AMD's hipBLASLt and compares every result bit for bit. Thanks to General_Pool_3859 on r/ROCm for the suggestion.

- **The built-in AI test is much stricter.** In v3.5.15 its short pauses were really ~16 ms on Windows and its small matrix never made the GPU boost, so it ran at ~800 MHz and could miss errors. It now uses real 2 ms pauses and short full-load bursts with large FP16 matrices, so the partial-load checks run at high clock. On the author's card it now finds wrong results at least as reliably as the PyTorch-based test.
- AI test pack: ~90 MB (was ~75 MB). An existing pack is downloaded again once.
- With a ROCm PyTorch on the PC, both run: a third of the AI soak uses the test pack (FP16 + FP8 + INT8), the rest PyTorch.
- New line under Start: tuned values run outside AMD's factory settings, and AMD's warranty does not cover damage caused by that.

SHA-256 (zip): `<fill in>`
VirusTotal: `<fill in>`
