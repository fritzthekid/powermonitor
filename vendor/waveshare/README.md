# Waveshare vendor code (unmodified)

`INA219.py` is the Waveshare UPS HAT demo script. Reference only: it is not imported or deployed.
The probe (issue 02, `src/powermonitor/ina219.py`) is a separate, clean implementation with the same register setup.

Provenance: copied 2026-12-10 from aletheia (`~/work/usp-hat/UPS_HAT/UPS_HAT/INA219.py`). It is byte-identical to
`UPS_HAT/INA219.py` in the vendor package "Demo codes" `UPS_HAT.7z` (<https://files.waveshare.com/upload/d/d9/UPS_HAT.7z>),
**not** the "V2" package. sha256 prefix `10aa1a6370313995`.

What it configures (on every start):
- calibration register `0x05` = 4096, assuming a 0.1 Ω shunt: current LSB 0.1 mA, power LSB 2 mW.
  The schematic confirms a 0.1 Ω shunt, see `docs/UPS-HAT-REFERENCE.md`.
- config register `0x00` = `0x3EEF`: 32 V bus range, gain /8 (±320 mV shunt), bus and shunt ADC 12 bit × 32 samples
  averaged (17.02 ms each), shunt and bus continuous.
- It rewrites the calibration register before most reads.

Known issues:
- Sign conversion of negative register values uses `value -= 65535` instead of `65536` (0.1 mA error, harmless).
- "Percent" is `(bus_V - 6) / 2.4`, clamped to 0..100: a voltage mapping, not a state of charge.
- Default address `0x40` in the constructor; the HAT is at `0x42` (the `__main__` block passes it).
