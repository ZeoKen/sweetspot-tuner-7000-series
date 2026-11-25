## [v3.5.15] - 2026-11-25 (verified on the owner's PC, not built yet)
**New: the precise AI test for everybody – one click, no Python, no PyTorch, no ROCm install** (owner: "the AI test must be accessible to everyone"). The only kernel that computed wrong under undervolt in the 2026-11-22 diagnosis is PyTorch's 768×768 FP16 matmul on AMD's **hipBLASLt** – Vulkan copies of the same math never failed, so the test needs AMD's library itself.
- `ai_pack.py`: downloads only the needed members of AMD's official ROCm **10.2.0** wheels from `https://stable.repo.amd.com/rocm/whl-next/` (rocm-sdk-core: `amdhip64_7.dll`, `rocm_kpack.dll`, `amd_comgr.dll`; rocm-sdk-libraries: `libhipblaslt.dll`, `libtensilelite-host.dll`; rocm-sdk-device-<arch>: `hipblaslt/library/<arch>/` index + helper files + `TensileLibrary_HH_*` (FP16), `.kpack/blas_lib_<arch>.kpack`, license texts) via **HTTP range requests** into the wheel zips: 50 files, ~74 MB download (instead of ~1.3 GB), 175 MB on disk, ~30 s; zipfile CRC-checks every file. Same layout as a pip install under `<tuner>\ai_pack\`, `pack.json` manifest; download into `ai_pack.download`, then rename. GPU → arch: RX 9070 = gfx1201, RX 9060 = gfx1200, RX 7900 = gfx1100, RX 7800/7700 = gfx1101, RX 7600 = gfx1102.
- `rdna4_aiprobe.cpp` (new, MIT): loads amdhip64 + hipBLASLt at run time (LoadLibrary / dlopen – no ROCm SDK needed to build), 768×768 FP16, compute 32F, scale 32F, op N/N, heuristic with 32 MB workspace, reference = first result, then ~400 runs/s with sync + copy back + bit compare + 2 ms pause, same JSON/exit-code contract as ai_stress.py (0 clean / 2 wrong result / 3 unusable); `--info` = self-test. Built by Build_Windows.bat (`/MT`, step 2b) and build_linux.sh.
- Tuner: `ai_engine()` – a ROCm PyTorch on the PC is still preferred (more complete: + VAE convolution, VRAM patterns); otherwise the AI test pack runs natively for the AI pre-check, the AI edge probe and the AI soak of every run (Windows `autotuner.py`; Linux `smart_ai_soak` + `--ai-pack-install [GPU]` / `--ai-pack-remove`, experimental). Without either: built-in tests + reserve as before; the log says why.
- App: **AI test card** right under question 2 – LED + plain status + a large orange "⬇ Set up the precise AI test (75 MB)" button with consent dialog, progress bar, automatic self-test (`--info`) after the download (removed again if it does not run), then "Test it (10 s)" / "Remove". Disabled while a run is active.
- **Mouse-over help for every function** (owner): `Tooltip` class (450 ms, wraps at 330 px, stays on screen) + `TIPS` texts for goals, presets, Start, Undo, log, share/copy, More options, every option toggle, power-limit modes, clock options, fan editor, stability-check modes/fields/start, AI card, status line, phase steps, live tiles, progress bar, footer links.
- **Rounded corners on every button** (owner): new `RoundButton` (canvas, smooth polygon, hover colour, click on release, understands config/cget of text, command, state, bg, fg, activebackground, activeforeground, font). Used by `self.button()` (radius 12 primary / 10 secondary), the +/− power buttons and all segmented choices (goals, presets, power limit, stability check – now separate rounded chips, selected = accent-soft). "Test it (10 s)" / "Remove" are small rounded buttons instead of text links (disabled while the test runs). The AI button is calm (accent-soft, no arrow – owner: "too pushy").
- Owner test 1 (16:35): `libhipblaslt.dll not loadable (error 126)` – `libtensilelite-host.dll` imports **`origami.dll`**, which was not in the pack. Added (pack format 2 → old packs count as not installed and are fetched again); the whole import chain was checked with objdump: only Windows system DLLs + the Microsoft C++ runtime remain outside the pack. The probe now names a missing C++ runtime (vc_redist link) instead of a bare error 126 and adds the libraries folder to the DLL search path.
- **Owner test 2 (16:43) – works:** self-test ok (0.9 s), 20 s at factory: 1239 runs, every result bit-identical; **−113 mV: wrong result after 0.9 s / 14 runs (1377 of 589,824 values)** – the native test catches the AI undervolt error at least as reliably as the PyTorch probe did (−113 mV: 26 wrong in 4889 runs).
- **UI clean-up – simple first** (owner: "less technical blah"): the AI test is one line in the main window (LED · "AI test" · Ready / Recommended for AI apps · small "Set up …" / "Options …" button); explanation, download with progress, self-test, "Test now (10 s)" and "Remove" live in their own small popup, results shown there instead of message boxes. Goal / preset hints shortened to one short line (details in the mouse-over), start hint one line (flicker note moved to the mouse-over), "How it works" two sentences, "More options …" next to "Undo" (one row less), "Open log" moved to the technical-details line as "Open log file". Rounded buttons are keyboard-usable (Tab, Enter/Space, accent focus ring).
- **10 languages** (owner: top 10, Russian replaced by Ukrainian): English, Deutsch, Español, Français, Português, Українська, 中文 (简体), 日本語, हिन्दी, العربية. `i18n.py` (`_()`, language list, Windows display language as default, choice stored in `ui_settings.json`, `RDNA4_LANG` override) + `i18n_<code>.py` (282 texts each, generated and checked: same placeholders and line breaks as English). Globe button in the header opens a language popup; choosing restarts the app in the new language (admin rights are kept). The technical log stays English on purpose (shared when asking for help). Arabic is laid out left-to-right (Tk has no RTL layout); Hindi / Arabic shaping depends on Windows' font rendering – check on Windows.
- **Stability check is its own window** (main-window button "Stability check …" next to "Back to factory" and "More options …", equal-width grid so long translations fit); no longer hidden under More options.
- **"Really stop?" confirmation** before Stop. **Smaller window** (1120×680, min 1000×640). **"Copy log"** link next to "Open log file" (last 300 lines as a code block for Reddit / GitLab). **Result card**: one summary line + "tested error-free", all details in the mouse-over.
- New `KI_Test_pruefen.bat` (owner test before the release): builds the probe, downloads the pack, test at factory + 60 s at −113 mV (where PyTorch computed wrong), back to factory.

## [v3.5.14] - 2026-11-25 (release built: zip 47da8468…fd59, publishing)
**Fixed: hot self-check → blind classic search → far too deep undervolt** (Reddit, staticm00nlight, log 2026-11-24 18:37, Efficiency / Stable, VRAM OC off): the 20 s self-check at factory ended with `Stress tool not usable (thermal: )` – the hotspot hit `MAX_HOTSPOT_C` (94 °C) – and the tuner fell back to the classic funnel, which only notices crashes. It passed every step to the −115 mV floor, +24 mV guard → −91, built-in soak → −87 mV, −20 % PL; the Stellar Blade demo failed.
- `smart_engine._run`: thermal only after **two readings in a row** ≥ 94 °C (~0.6 s apart); `note` = "hotspot X °C, limit 94 °C" (was empty).
- `selfcheck`: verdict `thermal` → `smart_fan_boost(True)` + `smart_cooldown(60, 90)` + self-check repeated once, fans restored afterwards; still thermal → returns `"too_hot"` → `search()` reason `too_hot` ("TOO HOT TO VERIFY … even with the fans at full speed"), stability check returns ok None with the reason. Heat never selects the classic search any more.
- **Logon task without a console window on Windows 11** (owner: a PowerShell window stayed open after every start): `-WindowStyle Hidden` often fails at logon before the desktop is ready; the task now runs `conhost.exe --headless powershell.exe …` when the Windows build is ≥ 22000 (Windows 10 unchanged). Takes effect when the task is created again (next tuning / apply).
- Classic fallback (tool missing/unusable) now has a depth limit `classic_uv_floor_mv`: Stable −55 / Standard −65 / Aggressive −75 mV (Windows + Linux), reserve on top.

## [v3.5.13] - 2026-11-24 (release built: zip b50e0e00…8c58, publishing)
**Fixed: a hot card ended as "NOT STABLE"** (Reddit, scottieboy44: Balanced / Standard stopped with "Hotspot limit reached during hardening" → "RESULT: NOT STABLE"; Quiet & cool / Safest then passed). The hotspot limit of the tuner (94 °C) is a cooling limit, not an instability. Now the card cools down, the fans go to full speed for this one check (temperature points of your curve kept, zero-RPM off) and the **same** round is repeated without lowering the values; afterwards your fan curve is restored. If it is still too hot, the result says **"TOO HOT TO VERIFY"** with the hint to improve airflow or pick Quiet & cool – no longer "NOT STABLE". A pass with full fans is noted in the log. Linux: same wording, no fan boost yet. Checked with a direct test of the hardening (thermal once → pass with full fans; no fan control → "too hot"; thermal twice → "too hot", fan curve restored).

## [v3.5.12] - 2026-11-24 (release built: zip 045e89f2…a2d2, publishing)
**Fixed: the memory search still blamed the memory for errors of the undervolted core** (Reddit, tsoltan – v3.5.11 log, thanks again). The first-pass voltage edge was −95 mV, the re-check found −79 mV; the core was held at −75 mV during the memory search – only 4 mV above its real edge. 2593 MHz failed with graphics-only errors (memory patterns clean) and became the memory edge; the hot soak at 2563 MHz failed in minute 2 with graphics-only errors and the memory went down to 2538 MHz. The same card ran 2793 MHz clean in v3.5.8 with more core headroom.
- **Graphics-only errors count as a core problem at every memory clock**: in the 25 MHz steps, the 5 MHz bisection, the full-fill confirmation and the hot soak. The same memory clock is tested again with 10 mV more core voltage; if it is clean, the memory search continues and the final voltage never goes below that core voltage – **but only if the memory really ends above the factory clock** (otherwise the combination never runs and the undervolt is kept).
- **How many +10 mV steps depends on the goal:** Performance up to 2 (memory clock is worth more), Balanced / Efficiency 1 (the undervolt is worth more).
- **The core is held 16 mV instead of 8 mV above "first-pass edge + reserve"** during the memory search: in tsoltan's three runs the first pass overshot the re-checked edge by 16 / 6 / 11 mV. The final combination is checked in the hot soak at the final values as before.

**New: goal optimizer – the three goals now really differ, and the max clock is part of it** (owner: "between Balanced and Quiet & cool there is only 1 %"; Reddit wish: include the core clock). Step 3 measures speed and power on a grid of power limit × max-clock offset (2 × 6 s per point under the cross load), keeps the Pareto-optimal points and picks by the goal's own metric:
- **Max FPS** – maximum speed: power limit 0 / +5 / +10 %, max clock 0 / +100 / +200 MHz. A higher clock is only tried when no preset clock cap and no "boost limit = stock" is active; the voltage re-check (step 4, may only move the edge up) and the hardening incl. cold boost then run at that clock.
- **Balanced** – best energy-delay product (speed² per watt), at most 3 % slower: power limit 0 … −15 %, max clock 0 / −100 MHz.
- **Quiet & cool** – best speed per watt (least energy per frame), at most 10 % slower: power limit 0 … −30 %, max clock 0 / −200 / −400 MHz.
Near-ties inside the measurement noise go to the lower-power point (Balanced: the faster one). The preset's spike-protection cap stays an upper limit. Offline simulation with a DVFS model: Max FPS +4.1 % speed / +11 % power, Balanced −1.8 % / −5 %, Quiet & cool −8.3 % / −19 %. Result log line "Max Clock" instead of "Boost Clock". Linux uses the same engine and goal table.

**Goal optimizer – first real runs on the owner's RX 9070 XT (Standard, AI soak on, same card, same day):**
- **Max FPS** (18:42): power limit +5 % gave nothing (the card is not power-limited in the cross load), **+200 MHz max clock gave +2.4 %** (3414 → 3505 MHz). Result −58 mV, 2793 MHz FT, +200 MHz; cold boost peaked at 3597 MHz with zero errors, AI soak passed. Same-temperature compute test (ALU-heavy, does not reach the clock limit): 273 → 254 W, +0.9 %.
- **Quiet & cool** (19:09): the driver accepts −30 %. **Picked −30 % / −200 MHz: 294 → 216 W at −5.7 % speed** (36.7 vs 28.6 GF/W). Same-temperature compute test: **259 → 196 W (−24 %), −1.7 % compute, +30 % efficiency**, 0 errors, AI soak passed.
- **Refinement added after these runs:** Quiet & cool / Balanced now bisect the max-clock offset towards the speed limit (−400 MHz was −11.7 % at 167 W – just outside 10 %, so the optimum lies around −300 MHz; 2 extra points). Max FPS tries one more +100 MHz step (max +300) when the last step still added ≥ 1 %. Both are verified by step 4 and the hardening like every other value.

- **Quiet & cool with the refinement** (owner run 19:48–20:13): grid as before, then `refine −30 % | −300 MHz`: 7691 GFLOPS at 193 W (−8.6 %) → picked. Final −62 mV, 2793 MHz FT, −30 %, −300 MHz; AI soak passed. Same temperature: **266 → 177 W (−33 %), 8258 → 7851 GFLOPS (−4.9 %), 31.1 → 44.4 GF/W (+43 %)**; fan at 301 RPM after the run.

**New: a black screen during tuning is remembered** (Reddit, Fphreaky: "screen goes blank and only a restart salvages things" at the first memory step past the edge – and the next run hung at the same step again). Before every test the values under test are written to the card profile and removed afterwards. A marker left over at the next start means that test killed the system: the memory search then stops 25 MHz below that clock (preset reserve on top), a voltage hang keeps the voltage search 10 mV above it. Delete `card_profile.json` to forget it.

**Fixed: memory walked back to stock on "bandwidth drops" alone** (Reddit, The_Divine_One, Stable preset: from ~2750 MHz all the way down to stock "from the moment ECC hit"). Real GDDR6 error-correction retries disappear 25–50 MHz lower; a drop that keeps coming back with zero wrong results is heat / clock drift. Bandwidth-only verdicts now cost at most 2 steps (50 MHz); wrong results still lower the clock as before.

**Improved: the memory reference no longer falls back to the core at 0 mV right away** (owner log 17:40: `gfx 2` at the factory memory clock with the core at −57 mV → the whole memory search ran at 0 mV, and the final −75 mV then needed 25 mV more in the soak anyway). Graphics-only errors there first try +10 / +20 mV; 0 mV is the last resort.

Owner's Performance / Standard run with the first v3.5.12 build (17:35, AI Studio was running – no AI soak): pass-1 edge −85, core held at −57, memory 2793 MHz, the final soak raised the core −75 → −60 (+5 steps) → −50 mV (new graphics-only rule), power limit +5 % gave no extra speed. Result −50 mV, 2793 MHz Fast Timing; same temperature: factory 8287 GFLOPS at 267 W → tuned 8390 GFLOPS at 253 W (−14 W, +1.2 % compute, +6.8 % efficiency), memory 607 → 657 GB/s (+8.2 %).

Checked in the offline simulation with a new switch in `tests/fake_stress.py` (`SIM_GFX_SOAK_CORE`: graphics-only errors in the hot soak) and `SIM_GOAL=performance` in `tests/run_sim.py`: Efficiency + Performance with graphics-only errors in steps and soak, tsoltan's case (soak only), Safest, Maximum, `SIM_VRAM_CORE_EDGE`, `SIM_REF_CORE`. Windows and Linux use the same engine.

## [v3.5.11] - 2026-11-24 (published 2026-11-24)
**Fixed: an error in the hot VRAM soak at the factory memory clock was ignored** (owner log 2026-11-24 11:43, preset Maximum / Aggressive, no AI soak). The memory soak failed at 2543 MHz and then **also at the factory 2518 MHz** (graphics-load errors, core held at −77 mV) – the search simply went on and the result became −74 mV, only 3 mV above the voltage that had just failed under this combined load. Wrong results at the factory memory clock mean the undervolt fails, not the memory: the core voltage now goes up in 5 mV steps until the soak at the factory memory clock is clean, and the final voltage never goes below that value. **The memory is then searched again with that core voltage** (owner: "Maximum" must not end worse than "Standard" – before, the memory stayed at the factory clock). The log says so.

**Fixed: the memory search could get stuck at the factory clock** (Reddit, tsoltan – thanks for the excellent report and patches). The core is held at "first-pass edge + reserve + 8 mV" during the memory search; when the first pass overshot, the core sat right at its real edge, the graphics load between the memory patterns failed at the first step above the factory clock (gfx-only errors, memory patterns clean) and the memory was blamed. Now a gfx-only failure within 50 MHz of the factory clock is repeated with 10 mV more core voltage (at most twice): clean → the undervolt was to blame, the higher core hold is kept and the final voltage never goes below it. A gfx error after several clean steps still marks a real memory × core edge.

**Fixed: after a crash the last test value stayed applied** (tsoltan): the error handler only logged. The card is now reset to factory values (bridge reset, not the engine reset that re-applies the power limit); if that fails, the log tells you to press "Undo – back to factory" or Reset in Adrenalin. Same on Linux.

**Fixed: false "An AI app is using the GPU" warning** (tsoltan): it was shown for every skipped AI soak, also when simply no ROCm/PyTorch is installed. Now only when the AI port is really busy.

**Fixed: the tuner could hang forever at "Step 3/4: power limit"** (owner log 12:17, Maximum / Balanced): the memory search had fallen back to the core at factory voltage and found 2858 MHz; the power step then applied −75 mV + 2858 MHz and started the in-process graphics measurement, which hung in the driver – card idle at 55 W, no timeout, progress at 99 %. Now (1) with that fallback the voltage + memory combination gets the protected hot VRAM soak (separate process with a time limit) **before** the power step, and (2) every power measurement runs with a deadline: a hang counts as "not stable", the card is reset and the search continues. Windows and Linux.

**Every final voltage gets the combined memory + graphics soak** (owner logs 11:12 Standard vs 12:45 Maximum on the same card): Standard ended at −67 mV although its hot VRAM soak only ran with the core at −65 mV; Maximum then showed that this card fails the same combined load at −67 mV (clean at −62 mV). Now any final voltage deeper than the deepest core voltage that passed the hot soak gets the soak at the final values. Wrong results there first raise the core in 5 mV steps (up to 15 mV) at the same memory clock – these errors come from the core – and only then cost memory clock.

**Honest before/after numbers: factory and tuned are measured back to back at the same temperature.** The factory value was measured at the start on a cool card (48–55 °C), the tuned value at the end on a hot one – a hot chip draws more power, so the result could show "265 → 270 W" right after the power-limit step had measured 296 → 269 W. Now the final step measures factory and tuned directly after each other at the same temperature (about 20 s longer). Windows and Linux.

**The app shows your last result again after a restart** (the result card disappeared when the window was closed). "Undo – back to factory" removes it. The result is stored in `tuner_state.json`.

**Power-limit steps are measured twice and averaged** – the 6 s cross-load reading scatters by about ±15 W (owner log 14:24: −5 % read 297 W, −10 % 265 W, −1 % 278 W, −2 % 287 W), so a single reading could pick a meaningless limit.

Owner's Standard / Balanced run with v3.5.11 incl. the same-temperature comparison (14:09): −53 mV, 2713 MHz Fast Timing, power limit −1 %. The final soak raised the core −68 → −63 → −58 → −53 mV (gfx errors under the combined memory + graphics load at 2713 MHz), then AI soak, suite and cold boost were clean. Same temperature: factory 8330 GFLOPS at 267 W → tuned 8401 GFLOPS at 250 W (−17 W, +0.9 % compute, +7.7 % efficiency), memory bandwidth 602 → 647 GB/s (+7.4 %).

Owner's Standard / Balanced run with v3.5.11 (13:38): −62 mV, 2743 MHz Fast Timing, power limit −5 %; the new final soak at −62 mV / 2743 MHz was clean – the same −62 mV / 2743 MHz as the v3.5.8 run the day before.

Owner's Maximum / Balanced run with v3.5.11 (12:45): core raised −72 → −62 mV, memory searched again → 2628 MHz, power limit −6 %, final −62 mV; 271 → 266 W, compute +3.1 %, efficiency +5.1 %, 0 errors.

Checked in the offline simulation with new switches in `tests/fake_stress.py` (`SIM_VRAM_CORE_EDGE`, `SIM_GFX_CORE`, `SIM_REF_CORE`): Safest/Efficiency, Standard/Balanced, Maximum/Balanced and Maximum/Max FPS, with and without AI judge.

## [v3.5.10] - 2026-11-24 (published 2026-11-24)
From the owner's first v3.5.9 run (log 2026-11-24 10:46, Standard / Balanced, RX 9070 XT): −67 mV, 2793 MHz Fast Timing, power limit 0 %, compute +3.6 %, memory bandwidth +9.9 %, efficiency +0.6 % (8 W more).
- **Hot VRAM soak at the FINAL values.** In that run the VRAM test failed at the factory memory clock with the core held at −70 mV (errors in the graphics load between the memory patterns), so the VRAM search and its hot soak ran with the core at 0 mV. The final −67 mV + 2793 MHz then only got the 120 s hardening suite – the day before, the same kind of combination (core −65 mV, 2793 / 2768 MHz) failed the hot soak in minute 2. Now the final combination gets the full hot VRAM soak: wrong results → 25 MHz lower; wrong results even at the factory memory clock → +5 mV core and the soak starts again.
- **Power limit search no longer gives up after −5 %.** "−5 %: only 3 W less – keeping 0 %" – but the run before, −10 % saved 15 W at −0.8 % speed. −5 % can sit just above what the undervolted card draws; the search now checks −10 % before deciding.
- **Progress shows 100 % when the run is done** (it stayed at "99 %" next to "Done").

## [v3.5.9] - 2026-11-24 (hotfix, published 2026-11-24)
**Fixed: crash on the first run without ROCm/PyTorch** (Reddit, demanufacture79: `TypeError: int() argument must be ... not 'NoneType'` in `smart_engine.py` line 1187). Without an AI judge the engine reads the extra millivolts that the hardening needed last time from the card profile – on the very first run there is no profile yet, so the value was `None` and the tuning stopped with a fatal crash. This hit practically every new user without ROCm. Now a missing value counts as 0. Checked with the offline simulation (no AI soak, no card profile): runs through to the result.

**Fixed: the power limit could buy a deeper undervolt** (Reddit, staticm00nlight: −108 mV with −17 % power limit crashed the Stellar Blade demo). The last voltage re-check runs with the final power limit; with −17 % the test load runs at lower clocks, so the edge looks deeper – in a game the card still boosts to full clock in light scenes at that voltage. The re-check may now only move the edge up (safer), never below the edge found at full power. The log says when this happens.

**Fixed: "wrapping up…" for 20+ minutes** (Reddit, jamexman, "stuck at 99 %"). When a hardening round failed, the extra round (preheat, AI probe/soak, suite, cold boost) was only partly added to the remaining time, so the time ran out while the tuner was still testing. The extra round is now counted completely, an overrunning stage keeps a moving remaining time, and the app says "still testing – extra checks take longer" instead of "wrapping up…".

**Antivirus false positive (Malwarebytes "Malware.AI" on v3.5.8):** the build is changed to avoid typical heuristic triggers – PyInstaller is no longer upgraded on every build (a new bootloader = a new, unknown file), the app is a **folder** (`RX9070XT_SweetSpot_Tuner.exe` + `_internal`) instead of a self-extracting one-file exe, never UPX-packed, and carries version information (company, product, version, source URL). `Build_Windows.bat` can sign all three exes when a local `sign_config.bat` sets `SIGN_CMD` (prepared for a code-signing certificate). `Publish_GitLab.bat` reminds to upload the zip to VirusTotal and report false positives. The ZIP layout changed: extract the whole folder. When signed, the Windows admin prompt shows "RDNA 4 Sweet-Spot Tuner (SpawnItems)" as the program name.

**Fixed: everything "failed" on some PCs, even at factory settings** (Reddit, kaiserdx, log 2026-11-24 00:12): the stress tool's self-check at factory settings reported "crash: driver reset", the classic search then failed at −15, −2 and −1 mV although every step said "Core Verified", the first +25 MHz memory step and the soak failed too → "NOT STABLE". Cause: the Windows event-log check counted **every** event of the providers "Display" and "WHEA" as a driver reset – including **corrected** hardware errors (WHEA 17/19/47, level "Warning", e.g. PCIe link corrections, harmless and frequent on some boards/risers) and display messages (monitors switched off). Now only real failures count: Display 4101 (TDR), errors of the AMD kernel driver (amdkmdag/amduw, level Critical/Error) and fatal WHEA errors. The log names the event that was counted. Same rule for the logon task's self-healing (it could lower good values after harmless events) and on Linux (dmesg lines with "corrected" are ignored).
- **New pre-flight line:** real driver resets in the 30 min before tuning are reported ("card already unstable at factory? → Stability check → Factory"), harmless events are counted and listed as ignored.
- **VRAM pre-flight:** the "High VRAM usage" warning now starts at 2500 MB (was 1500 MB). 1.5–2 GB is normal for the Windows desktop with high-resolution / high-refresh monitors and does not affect the results.

## [v3.5.8] - 2026-11-23 (published 2026-11-23; includes v3.5.0–v3.5.7)
**Hot testing – the card stays hot for the whole test** (owner: components must be hot during testing, and zero VRAM errors for users). The real log of 23:03 showed the VRAM steps at only ~45 W on a cold card, and the warm bandwidth then fell 665 → 656 GB/s at the edge found cold – a value found on cold memory is not clean on hot memory in a long game.
- **Preheat before every phase:** voltage search, VRAM search, every hardening round and the long VRAM-only test start only when the card is at its thermal plateau – graphics load at the board power limit in 10 s chunks until the hotspot rises less than 1 °C per chunk or reaches 86 °C (max Stable 120 / Standard 90 / Aggressive 60 s; 40 s fixed without a hotspot sensor; ALU load if the graphics test is unavailable). The log shows the temperature (e.g. "hotspot 52 -> 81 °C"). A wrong result while preheating counts as a failure of the current values. Only the deliberate cold-boost test still cools down first.
- **VRAM test heats continuously** (`rdna4_stress` 1.8.0): after every pattern cycle the graphics engine runs at the power limit for as long as the cycle took (~50 % duty at a sub-second period, far below the thermal time constant) – core, board and memory stay hot for the whole test instead of the old light ALU heat (~45 W). Bandwidth is still measured in the separate GPU-timed read pass.
- **VRAM search on the hot card:** 8 s steps (was 5 s), references measured hot.
- **New hot VRAM soak after the edge:** Stable 3 / Standard 2 / Aggressive 2 × 1 min at near-full memory on the hot card. Any wrong word, driver reset **or a bandwidth drop > 1 %** (GDDR6 error-correction retries – the data is repaired, but this is where games stutter and drivers time out) → 25 MHz lower and the soak starts again, until clean.
- **VRAM only** now uses the same strict rule: a bandwidth drop > 1 % during the long test also counts as a failure (−25 MHz, test again).
- **Larger VRAM reserve:** Stable −50 / Standard −25 / Aggressive −10 MHz below the hot edge (was −30 / −15 / −5).
- Engine 1.6 (card-profile hints from 1.5 are not reused).
- **Hot DURING the tests, not only before** (`rdna4_stress` 1.8.1 `--hot`, owner 23:23 / 00:06 – the 23:37 log showed 80 °C after preheating but only ~50–60 °C hotspot in the tests): every light or transient test part (boost trap, load jumps, resonance, AI cycles, 768 GEMM, ray tracing …) is interleaved with full graphics load at the power limit (0.5 s test / 0.5 s heat, cycle tests 2.0 s / 1.2 s). The heat phase is itself the checked graphics test, so no test time is wasted, and the light phase right after heavy load is where a hot chip boosts highest. Only the deliberate cold-boost test runs without it. Screen per voltage step a bit longer to keep the same test time (Stable 12 / Standard 9 / Aggressive 7 s). The log shows the hotspot range of every step.
- **Fixed: the Windows `rdna4_stress.exe` in v3.5.8-pre was still 1.7.1** (built without the VRAM heater) – that is why the VRAM steps in the 23:37 log ran at ~45 W. Rebuilt (1.8.1).
- **Boost-clock cap is now OFF by default** (owner: niche option). Enable it under More options → "Trim the top boost clock" (Linux: `--clock-cap`; `--no-clock-cap` is still accepted and ignored).
- **App redesign for people without technical knowledge:** two questions ("What matters most to you?" Max FPS / Balanced / Quiet & cool; "How careful should it be?" Safest / Standard / Maximum, recommended choices preselected), one Start button with the expected duration, one plain status line instead of five technical lamps (with the fix when something is missing, e.g. "start as administrator"), a headline that says in plain words what is being tested, four live values (temperature, power, voltage offset, memory clock), a result card ("your card now uses 39 W less …"), "Undo – back to factory settings". All expert options are grouped under "More options" (memory, power limit, clock special cases, fan & Windows, experimental), the technical log under "Show technical details".
- **Stability check without tuning** (ideas from Kad-ffs' fork: stock validation + manual validation, rebuilt with the hot smart-engine tests): More options → "Stability check" → *Factory* (is the card itself stable? – answers "it crashes even at stock"), *Tuned values* (still stable after a driver update / in summer?) or *Own values* (voltage mV, memory MHz, power limit %, e.g. from Adrenalin). The values are applied, the card is preheated, then every load pattern runs hot in a loop (mixed screen, full suite, near-full VRAM, game load with spikes, AI probe if ROCm/PyTorch) until the time is up or the first wrong result, plus a cold-boost test at the end. Afterwards the previous state is restored (tuned values if the logon task exists, otherwise factory). Own values that pass can be kept with one click (applied now + at every Windows start). Linux: `sudo python3 autotuner_linux.py --check stock|custom [--uv -60 --vram 2700 --pl 0] [--minutes 10]`.
- **Fan curve editor** (also from Kad-ffs): More options → "Edit fan curve …" – reads the driver's curve, five points with a live graph, Zero RPM, presets Quiet / Balanced / Cool, checks that temperatures rise and speeds never drop, applies it via the bridge and keeps the logon task's curve in sync. Windows only (the Linux sysfs bridge has no fan control yet). Opened with a real button. **More options is now its own window** (two columns, no scrolling, "Done" closes it), opened with the "More options …" button; "Open log" sits as a button next to "Undo" under Start.
- **First hot run (log 2026-11-23 14:04)** – hot testing works (hotspot 70–89 °C, 200–280 W in every step). It showed three things, all handled now:
  - **The AI edge is much higher when hot:** AI probe failed at −113 / −103 mV, passed at −98 / −93 mV; hardening failed at −93 mV and passed at **−83 mV** (night before, cold: −113 mV, which crashed a long ComfyUI video render today with "unspecified launch failure"). The native 3x screen still passed down to −125 mV, but the focused FP16 matrix tests found errors at −113 mV. New: **focused FP16 matrix pack at the edge** (AI cycles 20 s, matrix cores, GEMM, hot) after the screen confirmation – +5 mV until clean. Protects every user, also without ROCm/PyTorch.
  - **VRAM test failed at the FACTORY memory clock** (core held at −115 mV, Fast Timing on) and the old code silently kept factory clock **with Fast Timing still on**. New `vram_reference_retry`: core back to 0 mV → if clean, the undervolt was to blame and the VRAM search continues with the core at 0 mV; otherwise Fast Timing off → if clean, **Fast Timing is switched off for the result** (log + result card); otherwise a clear "memory not stable hot" message. `rdna4_stress` 1.8.2 reports errors of the heater inside the VRAM test as their own `gfx` part, so memory and core errors are told apart.
  - UI: result card says "factory clock" instead of "2518 MHz" when the memory was not overclocked, and that Fast Timing was switched off; share and Undo rows no longer touch.
- **Second hot run (log 14:39)**: the FP16 matrix pack works – errors found from −125 down to −85 mV (aicycle, matjump, gemm), clean at −80 / −76 mV; VRAM search hot found its edge through the graphics load at 2743 MHz, the hot soak stepped 2698 → 2673 → **2648 MHz** clean. **Bug fixed:** the card profile added the +30 mV learned in the run *before* the matrix pack on top of the corrected edge (−64 → −38 mV, only +1.3 % efficiency). The shortcut is now used only without an AI judge (with ROCm the AI edge probe measures the real edge), the learned value no longer ratchets upwards (it stored its own shift; now: real back-off, or 4 mV less if hardening passed at once), and the no-AI safety net is not added on top of it. Engine 1.7 (old card-profile hints are ignored). The second voltage pass starts the matrix pack 4 mV below the first pass's matrix edge (saves ~2 min).
- **Third hot run (log 15:37, engine 1.7):** **−72 mV** (AI-verified: probe FAIL at −82, PASS at −77 / −72, soak 10.3 GB clean), PL −5 %, 266 → 254 W, +7.5 % efficiency. Two lessons: (1) the VRAM edge depends on the core voltage held during the search (core −70 mV → 2723 MHz, core −80 mV → 2553 MHz; the errors came from the graphics load at the higher memory clock) → the core is now held at *edge + preset reserve + 8 mV*, i.e. near the final value, and gfx-only failures are labelled "core voltage × memory clock". (2) The native tests did not see the AI error at −82 mV (= matrix edge + 12) → **without an AI judge** the result gets +20 / +12 / +5 mV (Stable / Standard / Aggressive) over the FP16 matrix edge (would have given −70 mV here, next to the AI-verified −72); not stacked onto the learned card-profile value.
- **App polish after the first Windows builds:** secondary buttons on white cards get a grey fill (Windows draws no border on flat buttons – "Edit fan curve …" and "Start check" looked like plain text); share row and Undo row no longer touch; "More options" closes itself when a tuning or check starts.
- **MSVC build fix:** `rdna4_stress.cpp` used a method named `small()`, which is a macro in the Windows SDK (`rpcndr.h`) – Build_Windows.bat failed with C2059 and kept the previous engine. Renamed to `pick_small()`.
- **Exe back to ~10 MB:** the toggle switches used Pillow only for anti-aliasing; when Pillow was installed in the build Python, PyInstaller bundled it (~20 MB). Toggles are now drawn with tkinter only, and the build excludes Pillow/NumPy/setuptools.

## [v3.5.7] - 2026-11-22 (never released on its own – part of v3.5.8)
- **New graphics-pipeline test** (`rdna4_stress` 1.7.0, `gfx` / `gfxburst`, 2560×1440, particles + many tiny triangles + one ray query per pixel when hardware RT is available): games crash where compute tests stay clean (Reddit, v3.4.8: Stellar Blade intro, R6 Siege, Fortnite) – they use the rasterizer, blending units, texture units and depth test, which no test used before. The engine renders an "explosion" of large, overlapping, textured particles (4 texture taps at different mip levels, additive blending into FP16, depth test), renders the same frame a second time and compares both images bit by bit. `gfxburst` imitates a game: light frames at ~150 fps (high boost clock like menus/cutscenes), then sudden heavy "explosion" frames without gaps. 30 % of every voltage step, 3 of 24 hardening slices. If it is not reproducible at factory settings on a driver, it is switched off automatically.
- **New option "Never boost above stock"** (Linux: `--no-boost-above-stock`): an undervolt raises the boost clock (Reddit: 3231 → 3354 MHz, a game that already needed a downclock crashed faster). The tuner measures the clock at factory and after tuning under the same load and lowers the max-frequency offset by the difference – lower power and heat without extra clock risk.
- Safety net without ROCm raised to Stable +35 / Standard +25 / Aggressive +10 mV until the graphics test is validated on real cards.
- **New toggle "VRAM only"** (Reddit request; owner: a toggle, not a separate button) + "VRAM test duration (min)" in the options (Linux: `--vram-only MIN`): "Start tuning" then tunes and tests ONLY the VRAM – core voltage, clock and power limit stay at factory: VRAM edge search (pattern test + GPU-timed bandwidth), then the long VRAM test for the chosen minutes; on a failure 25 MHz down and test again. Linux also keeps `--vram-test MIN` (test the current settings without tuning).
- (replaced the first draft:) "VRAM test only" button + minutes field (Linux: `--vram-test MIN`). Tests only the VRAM at the current settings, minute by minute: pattern errors, driver resets and GPU-timed bandwidth – a falling bandwidth shows error-correction retries / retraining. Changes no settings.
- **New AMD driver detected at logon:** a new driver can change how far a card undervolts (Reddit reports with 26.11.2). The logon script compares the driver version stored with the values; on a change it applies safer values once (+15 mV, −25 MHz VRAM) and asks you to re-tune.
- **AI probe also checks a VAE-like FP16 convolution** (Reddit: black images after the VAE decode in ComfyUI only with undervolt).
**Finding of 7 diagnosis runs on an RX 9070 XT:** under undervolt only one thing computes wrong – **PyTorch/ROCm's small FP16 matrix multiply (768×768, hipBLASLt kernel)**: −113 mV 26/4889 wrong, −100 mV ~2–6/6000, −88 mV ~1/5000, factory 0. tanh, exp, sigmoid, memory passes and the 4096 matmul stay clean, and so does every Vulkan test (also exact Vulkan re-implementations of the 768 GEMM in 4 variants, 3.5 million checks each). It is not the FP16 accumulation (fails the same with it off) and not the clock/voltage point (power-limit tests). → The weak spot is specific to the HIP/ROCm kernel; graphics/Vulkan loads are fine much lower.
- **Targeted AI probe (with ROCm + PyTorch):** `ai_stress.py` with `RDNA4_AI_PROBE=1` runs only that 768 matmul ~400×/s with sync + 2 ms gaps – far more sensitive than the full soak (its partial-load step ran 1.2 s per cycle and let −88 mV pass). Used at the edge before hardening (25 s per step, 10 mV up, one 5 mV step back) and first in every hardening round (Stable 60 s, Standard 30 s, Aggressive 15 s).
- **Without ROCm:** the result is verified for graphics/Vulkan loads; the safety net below stays.
- `rdna4_stress` 1.5.0: new tests `trans`/`transpart`/`transcycle` (transcendental unit) and `gemmsmall` (768 GEMM, 4 variants incl. FP16 accumulate and column-major B) – kept as extra coverage although they did not reproduce the hipBLASLt errors.
- **Fixed false "bit-flips" on healthy GPUs** (GitLab issue #1, thanks to Kad-ffs): two read/write races in the OpenGL validation shaders (baseline, burn-in, power-limit measurement – Windows, core shader also Linux). The core shader read `data[idx ^ 512]` from another workgroup that rewrites `data[]` in the same dispatch; the RT shader read neighbour elements it rewrites itself. Core now uses `idx ^ 128` (same workgroup, all reads before `barrier()`), RT reads only `.w` (never written there).
- **Fan curve really kept during tuning** (thanks to Kad-ffs): every `--reset` also reset the fan curve and the saved curve was only restored at the end, so "Keep fan curve" did not work during the run. Now it is re-applied after every reset.
- **AI soak found on any PC (Windows + Linux, new `ai_python_finder.py`):** v3.5.6 only looked in one fixed folder, so the soak silently disappeared when the tuner ran from another folder – and other users keep PyTorch+ROCm anywhere. Now: `--ai-python` / `RDNA4_AI_PYTHON`, the last good result (`ai_python.txt`), PATH, the `py` launcher, conda/miniforge envs, user Python installs and venv / `.venv` / `venv_*` / `python_embeded` (ComfyUI portable) folders up to 3 levels below drive roots and home. Pre-filter reads `torch/version.py` (only ROCm builds, `hip = …`), newest ROCm first, then a real check (import torch, ROCm build, GPU visible). The log names the Python used, or why none was usable.
- **Two safety nets (owner decision):** *with* the ROCm probe the AI edge is measured → small reserve on top (Stable +10, Standard +5, Aggressive +0 mV). *Without* it, if the built-in tests find no wrong result down to the preset floor, a larger extra reserve is added (Stable +25, Standard +15, Aggressive +5 mV – without ROCm no HIP kernels run, so this only covers what the native search may miss) and the log says why. Measuring precisely pays off.
- **Diagnosis tool** `Diagnose_KI_Grenze.bat` / `diag_ki_grenze.py` (local, ~5 min): at a known-too-low voltage it runs every AI step (partial load cold, heavy chains, heavy→partial, with full VRAM) and every native test alone and writes `diag_ergebnis.txt` – to find out which load the built-in engine is missing.
- `rdna4_stress` 1.3.2: `--hold` keeps `--fill` % of VRAM allocated during `aicycle` (like the AI soak).

## [v3.5.6] - 2026-11-22
- **Clear message when the AI soak is skipped because an AI app (AI Studio / ComfyUI) holds the GPU** – it said "ROCm/PyTorch not installed" before; now it names the reason and warns that the result is not AI-verified.
- **AI quick check at the edge (only with the optional ROCm/PyTorch soak):** before hardening, 15 s AI checks in 10 mV steps (plus one 5 mV step back) find the AI edge – hardening then starts there instead of failing 3–4 rounds. The log says that the AI test set the value. Without ROCm nothing changes.
- **Longer checks near the edge:** bisection steps run a 2× longer screen.
- **Power limit skipped when it saves < 5 W** at −5 % (undervolted cards usually stay below the limit) – saves ~40 s.
- **Hotter VRAM test** (`rdna4_stress` 1.3.1): ALU heat twice as often and twice as wide; bandwidth is still measured in a separate pure read pass.

## [v3.5.5] - 2026-11-22
Fourth real run (v3.5.3): the GEMM test works (factory check clean), but alone it ran at **384 MHz / 52 W** – the GPU never left its idle clock. The AI soak fails in its *partial-load* step, which comes right after a full-load phase, i.e. at full boost clock. Diagnosis again "not detected" at −113 / −103 mV.
### New – `rdna4_stress` 1.3.0
- **`--test aicycle`:** the AI soak's cycle in its order – (1) 0.6 s heavy FP16 matrix load (4096² GEMM from VRAM), (2) load jumps after 4–600 ms pauses, (3) 1.2 s partial load (768² GEMM, sync, 2 ms gaps) **while the clock is still high**, (4) short matrix bursts. Without matrix cores it uses the in-register FP16 test, without FP16 the ALU test.
- **Screen:** aicycle takes half of every voltage step (was: separate parts at idle clocks). Suite: 3 of 15 slices.
### Changed – smart engine 1.4
- Diagnosis after an AI-soak error starts with 20 s aicycle. Card-profile hints reset (screen changed).

## [v3.5.4] - 2026-11-22
### Fixed – experimental RX 6000 / 7000 (RDNA 2/3), Windows + Linux
- **Undervolt was not re-applied at logon on RX 6000/7000 (Windows):** the logon script sent the offset without `--legacy-abs`, the driver rejected it. Fixed (`legacy_abs` in `sweetspot_values.json`).
- **Wrong stock VRAM clock:** idle telemetry reads ~100 MHz, the fallback was 2500 MHz – on an RX 6800 XT (2000 MHz) that would have been the starting point of the search. Now the driver's default is used (new bridge command `--get-limits`, ADLX `GetMaxVRAMFrequencyDefault`; Linux: `OD_MCLK` from `pp_od_clk_voltage`).
- **VRAM search never goes above the driver maximum:** span = min(preset offset, driver max − stock). A clock the driver rejects is no longer "tested" (it was not set) – the search stops there (both platforms, smart + classic).
- **Voltage the driver rejects** (below its minimum) ends the staircase instead of being "tested".
- **Absolute voltage on RX 6000/7000:** stock voltage now from ADLX `GetGPUVoltageDefault` (range maximum only as fallback); the Adrenalin cheat sheet shows "Max Voltage = stock + offset" instead of an offset.
- **Linux parity:** RX 6000/7000 now need `--experimental-legacy` like the Windows toggle; voltage-offset range also read from `VDDGFX_OFFSET:` (RDNA 3 kernels); detected limits are logged.
- New bridge command `--get-limits` (volt/VRAM range, current and default). **Rebuild the bridge** with `Build_Windows.bat`.

## [v3.5.3] - 2026-11-22
Third real run (v3.5.2): heavier in-register matrix test still blind (`[diag] not detected` at −92 mV, AI soak "Teillast" failed there after ~35 s, −82 mV passed). Also found a card-profile bug.
### New – `rdna4_stress` 1.2.0
- **Real FP16 GEMM from VRAM** (`shaders/gemm.comp`, `--test gemm` / `gemmfull`): A and B live in graphics memory, every 16×16 output tile streams A/B blocks through L2/VRAM into the matrix cores – the same path PyTorch uses for `S @ S`. `gemm` = 768×768 with host sync and ~2 ms sleep after every multiply (literal copy of the AI check that failed), `gemmfull` = 4096×4096 bursts after 4–600 ms pauses. Each result is compared bit for bit with the first result. Biggest share of the screen (24 % + 10 %). Needs matrix cores + 16-bit storage; otherwise off (`"gemm":"unsupported"`), `--no-gemm` to disable.
### Fixed – smart engine 1.3
- **Card profile reused an old hardening margin:** the version stamp was written just before it was read, so the v3.5.1 margin (+25 mV) was applied again (run started hardening at −92 mV). Each learned value now has its own version key (`uv_engine`, `harden_engine`); engine 1.3 resets all hints.
- GEMM test runs alone before the self-check (a driver that cannot run it never costs the self-check); diagnosis after an AI-soak error now includes gemm / gemmfull.

## [v3.5.2] - 2026-11-22
Second real run (v3.5.1, RX 9070 XT, Standard / Balanced, ~10 min): WMMA path works, self-check clean, VRAM now 630 → 700 GB/s GPU-timed and 2785 MHz (was stuck at 2500). But the screen still passed to −125 mV while the AI soak failed in seconds at −113 / −103 / −93 mV (final −88 mV). Fixes:
### Changed – `rdna4_stress` 1.1.1
- **FP16 matrix test much heavier:** 64 WMMA per step on 4 independent accumulators (was 4 – the kernel was limited by tanh/LDS, not by the matrix cores), full occupancy (16 workgroups per CU, was 4).
- **Partial-load test closer to the AI check:** very short jobs (30–200 µs) spread over all CUs, ~2 ms gaps (was few workgroups, 0.3–1.5 ms jobs).
- New `--test matfull` (sustained FP16 matrix full load), now also in `screen` and `suite`.
### Changed – smart engine 1.2
- **Diagnosis in the log:** when the AI soak finds an error, the native matrix tests are re-run at exactly that voltage and the log says `DETECTED` or `not detected`. This shows in every log whether the native test still misses something.
- Card-profile hints are reset (engine 1.2), because the screen changed.
- Log header and summary describe the smart search (no more "1mV Funnel" texts when the smart engine ran) – Windows and Linux.

## [v3.5.1] - 2026-11-22
First real v3.5.0 run (RX 9070 XT, Standard / Balanced): the screen passed down to the −125 mV floor, the optional AI soak then failed at −113, −108, −103 and −98 mV and passed at −93 mV after 5 rounds (~16 min). The VRAM search stopped at 2500 MHz because of a false bandwidth "knee". Fixes:
### New: FP16 matrix test (`rdna4_stress` 1.1, Windows + Linux)
- `--test mat` (partial load: small FP16 matrix jobs with ~2 ms gaps) and `--test matjump` (full-load bursts after 4–600 ms pauses) – the load patterns of AI / video work (`tanh(A @ B)` chains), where too-low voltage fails first.
- Runs on the **matrix cores (WMMA)** via `VK_KHR_cooperative_matrix` when the driver offers them, otherwise on packed FP16 FMA. Mirror-verified bit for bit like every other test. Optional in the driver: if device creation or the shader fails, the tool continues without it.
- Now part of `screen` (about 1/3 of every voltage step) and of `suite` / `selfcheck`. If the matrix path is not reproducible at factory settings, the engine falls back to FP16 FMA, then disables the test – it never judges the card with a broken driver path.
- New flags `--no-mat`, `--mat-f16`; JSON field `"mat"` (`wmma` / `fp16` / `unsupported` / `disabled`); `info` reports `fp16`, `matrix_cores`, `gpu_timestamps`.
### Fixed
- **VRAM bandwidth is now measured on the GPU:** a pure read pass timed with GPU timestamps (median of all samples). Before, bytes were divided by the wall time of the heated passes (ALU heat dispatches + submit latency) → 398–485 GB/s instead of ~600 and noisy.
- **No more false VRAM knee:** two reference runs, threshold = max(1 %, 2 × measured spread), every drop is measured twice before it counts.
- **Steady load really continuous:** three write+verify pairs per submit.
- **Hardening fail-fast:** optional AI soak runs first in every round; failures in rounds 1–2 back off twice as far (Standard: 10 mV instead of 5).
- **Card profile learns the hardening margin:** if hardening had to add millivolts, the next run (same engine + preset) starts hardening 4 mV deeper than last time's result instead of at the bare reserve. Old profiles (engine 1.0) are ignored.
- "Verified by" line names the FP16 matrix test.

## [v3.5.0] - 2026-11-22
### New: error-counting test engine `rdna4_stress` (Windows + Linux, no dependencies)
- Native Vulkan tool (`rdna4_stress.cpp`, shaders in `shaders/`, pre-compiled into `rdna4_stress_spirv.h`). Vulkan is loaded from the driver at run time; headers are vendored in `third_party/vulkan` (Apache-2.0 OR MIT).
- **Mirror verification:** every result is recomputed on a different CU and compared bit for bit – instability is detected as wrong results instead of waiting for a crash.
- Tests: boost trap (light load → highest boost bin + slams), load jumps + shader-compile stutter, **resonance sweep 5–500 Hz**, **hardware ray tracing** (ray queries, 300k triangles, 64 instances, 4 bounces), **VRAM patterns** (address, random, walking ones, checkerboard with moving inversions, up to 90 % fill, hot) + **PCIe round trips**, steady full load. `screen` (short, fail-fast) and `suite` (everything) combine them.
- Self-check at factory settings; non-deterministic RT drivers are detected and RT is then skipped.
### New: smart search (`smart_engine.py`, shared by Windows and Linux)
- Voltage: 20 mV staircase to the first wrong result, bisection to 2 mV, 3× confirmation. VRAM: 25 MHz steps (errors + bandwidth knee), 5 MHz bisection, confirmation at near-full memory.
- **Power limit integrated:** goal-aware search (Performance / Balanced / Efficiency) now also on **Linux**; the voltage edge is re-checked at the final VRAM clock + power limit (coordinate search).
- **Boost-clock cap** (Stable −100 MHz, Standard −50 MHz, Aggressive off) via ADLX `SetGPUMaxFrequency` (`--get-clock` / `--set-clock` in the bridge) and amdgpu `OD_SCLK_OFFSET` / `OD_SCLK` on Linux.
- Hardening per preset: suite hot ×N, cold boost, optional AI soak; back-off on any error, `NOT STABLE` result when nothing survives.
- **Card profile** (`card_profile.json`): the next run starts near the last edge.
### New: safety and usability
- **Pre-flight** (`preflight.py`): lists overlays, recorders, browsers, other tuning tools, AI apps and any program holding > 400 MB VRAM; closes them after confirmation (Windows dialog, Linux prompt / `--yes`).
- **Self-healing logon apply:** Windows task now runs `apply_sweetspot.ps1` silently (values in `sweetspot_values.json`): crash canary + automatic +10 mV / −15 MHz after a logged driver reset (event 4101), with a message and `watchdog.log`. Linux: `apply_sweetspot_linux.py` via systemd with the same rules (kernel log of the previous boot).
- **Smooth progress bar:** the engine keeps a time plan per stage and reports the remaining time; the UI shows elapsed / (elapsed + remaining), interpolated every 50 ms, never backwards, gliding to 100 % at the end.
- **Clear names:** Stability *Stable / Standard / Aggressive*, Goal *Performance / Balanced / Efficiency* (internal keys unchanged). Linux CLI: `--preset stable|standard|aggressive`, `--goal`, `--power`, `--no-clock-cap`, `--classic`, `--yes`.
- UI: "Stress engine" status LED, "Boost-clock cap" toggle.
### Fixed
- `autotuner_linux.py`: the shebang was not the first line.
- Release ZIP now contains `rdna4_stress.exe`; source upload contains the engine, shaders, vendored headers and tests.

## [v3.4.9] - 2026-11-22
### Fixed
- **No more false "SUCCESS" when hardening runs out of rounds:** If no undervolt survives Phase 3, the tuner now resets to factory values, prints `RESULT: NOT STABLE`, archives the run as `*_NOT_STABLE`, opens the log and does **not** create the logon auto-apply task. Before, it printed `SUCCESS!` with `0 mV | 2500 MHz`.
- **Phase 3 round budget 8 -> 12 (Windows + Linux):** With the deeper preset floors (down to -135 mV) Phase 1 usually reaches the floor without failing, so Phase 3 has to walk back much further. 8 rounds were not enough (seen on 2026-11-22: ran out at -81 mV).
- **Hard crashes now also step back GDDR6 (-15 MHz):** AI process crash / hang / runtime error or a driver reset (TDR/WHEA, Linux: amdgpu kernel error) lowers the VRAM clock as well as the core voltage. This was announced in v3.4.7 but not implemented.
- **Linux back-off aligned with Windows:** +14 mV for early failures (first 3 rounds or cycle 0), +10 mV afterwards (was a flat +6 mV).
- **Honest naming:** The "Divergent RT Stress" is a divergent-branch shader workload (RT-style), not hardware ray tracing; log text renamed accordingly.
- **AI-verified line:** No longer claims "no ROCm PyTorch found" when the AI soak was available but unusable.
- **Docs:** Repaired PowerShell escape damage in CHANGELOG, Reddit post and LLM context file (`$newVer`, missing first letters like `uto_power_limit`, `\0 %`).

## v3.4.8 (2026-11-22)
- Phase 3a now runs the AI soak first (fail-fast in ~10s before burn-in/RT/cutscene checks), probes cautiously from the raw passed UV (-4 mV) without double-applying reserve, and always logs concise Fan speed lines.
- Faster Phase 3a convergence (+14 mV early/low-round back-off, +10 mV later back-off) and consistent concise Fan speed lines in the log.
- Fan speed is now logged in concise summary/thermal lines instead of a separate CSV file, and the Windows logon auto-apply task launches silently in the background without popping a window.
- Kept custom Adrenalin fan curve active *during* tuning and hardening when "Keep fan curve" is enabled, preventing avoidable 94 °C thermal cutoffs on multi-round runs.
- Raised automatic preset UV search floors (`Safe: -115 mV`, `Standard: -125 mV`, `Push: -135 mV`) while keeping safety guards and soak reserves intact.
- Switched VRAM funnel to finer `25 -> 10 -> 5 MHz` steps for more consistent ECC boundary detection and added hot-GPU / hot-VRAM verification in Phase 3b.
- Added adaptive Phase 3a back-off (`+10 mV` on early cycle-0 / pass-1 / burn-in failures, `+6 mV` otherwise) and adjusted Phase 0 low-bandwidth overlay warning to `< 100 GB/s`.
- Appended a compact `<details>` LLM Diagnostic Digest to the "Copy for Reddit" output so full run diagnostics fit comfortably inside a single Reddit comment, plus a "Check Releases" link in the footer.
## [v3.4.8] - 2026-11-22
### Improved
- **Calibrated Preset UV Floors:** Raised automatic search depth across all presets (`Safe`: `-115 mV`, `Standard`: `-125 mV`, `Push`: `-135 mV`) while keeping each preset's safety guard and soak reserve intact, so strong silicon is no longer capped artificially at `-62 mV`.
- **Keep Custom Fan Curve During Tuning:** When "Keep fan curve" is enabled, your saved Adrenalin fan curve now stays active *during* the tuning and hardening stress passes instead of temporarily falling back to the factory curve (preventing avoidable 94 °C hotspot cutoffs on long runs).
- **Smoother VRAM Funnel (`25 -> 10 -> 5 MHz`):** Replaced the coarse initial `+50 MHz` GDDR6 jump with `+25 MHz` steps for more consistent ECC boundary detection across runs.
- **Phase 0 Overlay / Frame-Limiter Guard:** Automatically logs a clear warning if measured stock VRAM bandwidth drops below `150 GB/s` (e.g. when RTSS, Radeon Chill, or an overlay throttles OpenGL compute).

## [v3.4.7] - 2026-11-21
### Improved
- **280 ms Peak-Boost Sniper Window:** Extended the 10% CU partial-load sniper in `cutscene_spike` to ~280 ms before the zero-gap 100% heavy compute slam so the GPU reliably reaches its top V/F boost bin (3400+ MHz) and telemetry captures the true peak.
- **Hard-Crash VRAM Back-Off:** During Phase 3a AI hardening, soft partial-load math errors still only step back core UV, while hard AI process crashes (`Exit-Code != 0`) or TDR/WHEA resets now also step back GDDR6 VRAM by `-15 MHz` to prevent consecutive driver crashes under hot VRAM loads.

## [v3.4.6] - 2026-11-21
### Improved
- **True Partial-Load Peak-Boost Sniper + ALU Bit-Flip Guard:** Upgraded `cutscene_spike` to drive a 10% CU partial-load sniper burst into the card's maximum V/F boost bin (3400+ MHz), immediately resync all 7 buffer sectors via `init_prog`, and slam straight into 100% heavy compute with full deterministic ALU bit-flip verification.

## [v3.4.5] - 2026-11-21
### Improved
- **Cutscene Transient & Vdroop Hardening:** Upgraded `cutscene_spike` to ramp into full peak boost (light-load burst) followed immediately by a zero-gap 100% heavy compute slam (`u_iters >= 512`), plus deep C-state idle-to-slam transitions, and added it to the built-in soak rotation to catch UE4/cutscene undervolt instability.

## [v3.4.4] - 2026-11-21
### Fixed
- **Base VRAM Clock Detection:** Raised the minimum valid base VRAM threshold for RDNA 4 cards so an intermediate idle or multi-monitor/media memory P-state (such as ~1600 MHz) is not misread as the stock base clock.

## [v3.4.3] - 2026-11-21
### Added
- **Timestamped Run History (history/):** Automatically archives Adrenalin_Manuelle_Werte.txt, tuner_debug.log, and RDNA4_SweetSpot_Adrenalin.xml with timestamp, GPU name, and preset tag after every completed run so previous results are never overwritten.

### Fixed & Improved
- **Auto Power Limit Coarse Sweep (auto_power_limit):** No longer aborts prematurely at -5 % / -10 % due to 2–4 W measurement noise; probes deeper within the compute budget to find the true efficiency sweet spot (e.g., -19 % PL).
- **No Silent Power-Limit Reset:** Removed the automatic relaxation of negative power limits back toward 0 % after AI-hardening back-offs, keeping the GPU cooler and preventing thermal cutoffs.
- **Decoupled AI-Soak Back-Off:** Core undervolt instability during partial-load AI soak now steps back voltage (+6 mV) without blindly penalizing a verified GDDR6 VRAM clock unless a memory/ECC fault occurs.
- **Hot-VRAM ECC Guard (Phase 3b):** Keeps the higher VRAM clock when it is both faster and steadier (lower spread) than the -15 MHz probe.
- **Soak Progress Display:** Clamped AI soak running (X/Y s) cleanly to the target duration.

# Changelog

## [3.3] - 2026-11-20

## [v3.4.2] - 2026-11-21
### Fixed
- **Efficiency Auto-PL (GF/W Optimization):** Added peak efficiency (GF/W) guard and stabilized the 0% reference measurement (8s warm-up + averaged baseline) so Efficiency mode reliably finds optimal negative power limits without dropping below Balanced efficiency.
- **VRAM ECC Crash Recovery:** Added driver-reset recovery during Phase 2 VRAM tuning and immediate lock-in on severe ECC spread spikes (> 10 GB/s) instead of pushing further into a driver crash.
- **Cutscene Transient Spike Check:** Extended Phase 3 transient check to 20s with alternating light-load boost snipes and heavy compute bursts, plus clean log output.
- **GitLab Share URL:** Fixed the *Share on GitLab* issue link in app_ui.py.

## [v3.4.1] - 2026-11-20
### Added
- **Cutscene Transient Spike Stress (`cutscene_spike`):** Simulates deep idle C-state drops (`35-90 ms`) followed by sudden low-load peak-boost snipes and immediate full-compute + divergent RT bursts to catch scene-transition instabilities (such as the *Stellar Blade* opening cutscene test) during both the 1 mV core funnel and Phase 3 hardening.

## [v3.4] - 2026-11-20
### Added
- **Stop / Abort Button:** The *Start tuning* button now turns into a red **Stop tuning** button during an active run, cleanly aborting the current stress phase/soak and resetting the GPU to factory settings.
- **Opt-in Result Sharing:** After a successful run, two new buttons appear (**Share on GitLab** opens a pre-filled GitLab issue in the browser; **Copy for Reddit** copies the formatted telemetry summary to the clipboard). 100% opt-in, no automatic telemetry or external servers.
- **Experimental RX 6000 / RX 7000 (RDNA 2/3) Support:** Added an opt-in toggle (`Experimental: RX 6000 / 7000`) under *Advanced settings* (off by default; RDNA 4 code path remains completely untouched).
  - Extended `rdna4_adlx_bridge.cpp` with an isolated `--legacy-abs` mode that applies absolute target voltages (`stock_mv + uv_offset_mv`) on RDNA 2/3 GPUs.
  - Added percentage-based VRAM ECC spread limits (`0.65%` of measured baseline bandwidth) for legacy RDNA cards.

## [v3.3] - 2026-11-19
### Added
- **Goal Profiles:** Added selectable tuning goals (**Gamer**, **Balanced**, **Efficiency**) alongside Stability presets (**Safe**, **Standard**, **Push**).
### Changed
- **UI Cleanup:** Refined layout, added start banner, and smoothed progress bar updates.
- **Silent Subprocesses:** Suppressed background console pop-up windows (`CREATE_NO_WINDOW`) during tuning and bridge calls.

### Added
* **Three Goal Profiles (`Gamer`, `Balanced`, `Efficiency`):**
  * **Gamer:** Tests `0 %` to `+10 %` power limit under combined cross-load for maximum 3D and benchmark performance.
  * **Balanced:** Keeps full performance and allows gentle power-limit trims down to `-10 %` (up to `1 %` cross-load compute drop).
  * **Efficiency:** Measures under combined cross-load and caps power-limit reductions at `-20 %` (up to `2 %` cross-load compute drop).
* **SpawnItems Startup Banner & Smooth Progress Bar:** Added a SpawnItems-styled startup banner with version, license, and subtle author/site credit, plus a rounded progress bar with time-based smoothing and remaining-time estimate.

### Changed
* **Stability Tiers Renamed:** Updated labels to **Safe**, **Standard**, and **Push** to avoid overlap with goal names.
* **Collapsible *Advanced* Section:** Moved VRAM overclock/timing toggles, manual power-limit override, fan-curve preservation, logon autostart, and fan CSV logging into an expandable **Advanced settings** panel.
* **Windowless Subprocess Execution:** Added `CREATE_NO_WINDOW` across subprocess calls to prevent pop-up console windows during startup and tuning.

### Fixed
* **Heavy 3D Benchmark Power-Limit Drop:** Switched Auto-PL evaluation to combined cross-load and capped efficiency reductions at `-20 %` (with automatic relaxation if undervolt backs off significantly in hardening).
* **RT Stress Log Output:** Removed misleading compute GFLOPS numbers from Divergent RT Stress log lines.

## [3.2.1] - 2026-11-19

### Fixed
* **RT Stress Buffer Offset:** Fixed the `offset 128` verification mismatch caused by dispatching half of the 256 MB buffer.
* **Power Limit Reset on Full UV Back-Off:** Resets power limit back to `0 %` when hardening backs off all the way to `0 mV`.
