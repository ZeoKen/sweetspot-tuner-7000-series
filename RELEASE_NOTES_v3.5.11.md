## v3.5.11

**Fixed**
- **Memory no longer gets stuck at the factory clock because of the undervolt.** When the graphics load between the memory tests failed right above the factory memory clock, the memory was blamed – but the core voltage, held near its edge, was the real cause. The step is now repeated with a little more core voltage; if that is clean, the tuner keeps the safer voltage and continues the memory search. Thanks to tsoltan for the analysis.
- **Errors in the hot memory test at the factory memory clock are no longer ignored.** The core voltage goes up until it is clean, the memory is searched again with that voltage, and the result never goes below it. Most likely with "Maximum", which has the smallest reserve.
- **No more hang at "Step 3/4: power limit".** If the memory had to be searched at factory voltage, the final voltage + memory combination is now checked safely before the power-limit step, and every power measurement has a time limit – a driver hang counts as "not stable" instead of freezing the tuner.
- **Every result gets the combined memory + graphics soak at its final values** when it is deeper than the voltage the memory soak was run with. Errors there raise the voltage first (they come from the core) and only then cost memory clock.
- **Honest before/after numbers:** factory and tuned values are now measured back to back at the same temperature at the end of the run (before, factory was measured on a cool card at the start).
- **Power-limit steps are measured twice** – single readings scattered by about ±15 W.
- **After a crash the card is reset to factory values.** Before, the last test value (the raw edge, without reserve) could stay applied. Thanks to tsoltan.
- **No false "An AI app is using the GPU" warning** when ROCm/PyTorch is simply not installed. Thanks to tsoltan.

If you tuned with **Maximum** on v3.5.8–v3.5.10, or a run ended with a crash, please re-tune or run **More options → Stability check → Tuned values**.

Everything from v3.5.10 / v3.5.9 included.
