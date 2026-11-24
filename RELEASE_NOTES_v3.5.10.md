## v3.5.10

**Fixed / improved**
- **The final voltage + memory combination gets its own hot VRAM soak.** When the memory test failed with the undervolted core at the factory memory clock, the memory was searched with the core at factory voltage – and the final combination was only checked briefly. Now it gets the full hot soak (memory steps down or the voltage goes up until it is clean).
- **Power limit search looks one step further:** −5 % can be just above what an undervolted card draws; −10 % is now checked before keeping 0 %.
- The progress bar shows 100 % when the run is done.

Everything from v3.5.9 included (first-run crash fix, false driver-reset detection, power-limit/undervolt fix, app folder instead of single exe).
