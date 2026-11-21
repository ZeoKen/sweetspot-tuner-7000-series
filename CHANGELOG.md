# Changelog

## [3.3] - 2026-11-20

## [v3.4.2] - 2026-11-21
### Fixed
- **Efficiency Auto-PL (GF/W Optimization):** Added peak efficiency (GF/W) guard and stabilized the 0% reference measurement (8s warm-up + averaged baseline) so Efficiency mode reliably finds optimal negative power limits without dropping below Balanced efficiency.
- **VRAM ECC Crash Recovery:** Added driver-reset recovery during Phase 2 VRAM tuning and immediate lock-in on severe ECC spread spikes (> 10 GB/s) instead of pushing further into a driver crash.
- **Cutscene Transient Spike Check:** Extended Phase 3 transient check to 20s with alternating light-load boost snipes and heavy compute bursts, plus clean log output.
- **GitLab Share URL:** Fixed the *Share on GitLab* issue link in pp_ui.py.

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
