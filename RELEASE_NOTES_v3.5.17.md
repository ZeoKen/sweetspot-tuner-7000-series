# RDNA 4 Sweet-Spot Tuner v3.5.17

- **Hot cards get their goal again.** If the card hit the 94 °C hotspot limit while the goal optimizer measured power limit × max clock, the tuner silently stayed at 0 % / factory clock – Quiet & cool did nothing. Now it turns the fans to full speed, cools down and measures again, then restores your fan curve. Thanks u/staticm00nlight.
- **Safer without the AI test.** When the AI test is not set up, the extra reserve over the FP16 matrix edge is doubled (Standard +24 mV instead of +12, Safest +36, Maximum +12) – a game crashed 24 mV above that edge on a user's card. Setting up the AI test (one click) still gives the most precise result.
- **AI test shows how hard it drove the GPU:** the log lists the reached clock and power and warns if the card did not boost during the AI test.
- **Linux: `--reset`** puts the card back to factory and removes the boot service (Linux is still experimental).

SHA-256 (zip): `<fill in>`
VirusTotal: `<fill in>`
