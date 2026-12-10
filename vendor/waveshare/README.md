# Waveshare vendor code (unmodified)

`INA219.py` is the Waveshare UPS HAT demo script, copied **unmodified** from aletheia. Reference only: it is not imported or deployed.
The new reader (issue 02) is a separate, clean implementation.

**USER ACTION (issue 01):** copy it in, then record which demo package it came from (`UPS_HAT.7z` or `UPS_HAT_V2.zip`,
see `docs/UPS-HAT-REFERENCE.md`):

    scp aletheia:<path>/INA219.py vendor/waveshare/

Known issues of the script (see `docs/STATE.md` §3):
- Sign conversion of negative register values uses `value -= 65535` instead of `65536` (0.1 mA error, harmless).
- "Percent" is `(bus_V - 6) / 2.4`, clamped to 0..100: a voltage mapping, not a state of charge.
