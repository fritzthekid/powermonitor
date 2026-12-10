# 02 — UPS HAT: raw-value probe and transition analysis

Blocks issue 03 (thresholds). Hardware steps are **USER ACTION**. Vendor facts: `docs/UPS-HAT-REFERENCE.md`.

## Goal

Understand how the INA219 on the Waveshare UPS HAT behaves when the charger is removed and re-attached, and during a
full discharge, using exact timestamped raw data. Resolve the unexplained −0.020 A reading
(expected ≈ −0.2 A while the Pi runs on battery) and produce the numbers needed for the thresholds in issue 03.

## Acceptance criteria

1. A probe tool `ups-probe` reads, once per second, bus voltage (V), shunt voltage (mV), current (mA) and power (W)
   from the INA219 at address 0x42 (configurable) and appends `YYYY-MM-DD HH:MM:SS bus_V shunt_mV current_mA power_W`
   lines to a CSV file; it flushes each line and fsyncs at most every 10 s (SD-card wear). Read errors are written as
   `ERR` lines and do not stop the tool.
2. INA219 register parsing is a pure function with tests: two's-complement conversion is correct for 16-bit values,
   specifically `0xFFFF -> −1`, `0x8000 -> −32768`, `0x7FFF -> 32767` (fixing the vendor `65535` bug), and unit scaling
   (shunt LSB 10 µV, bus LSB 4 mV after `>> 3`, current LSB 0.1 mA, power LSB 2 mW) is tested with fixed register values.
3. A fake-bus adapter lets every test run without I²C hardware.
4. An analysis tool reads a probe CSV and reports, with tests on synthetic series:
   a. each sign change of the current (charge -> discharge and back) with timestamp,
   b. median current and bus voltage in the 10 s before and the 10 s after each transition (outliers do not shift the median),
   c. time from the transition to the first stable sample (stable = 5 consecutive samples within 15 mA),
   d. any sample with bus voltage below a given level, and any gap > 3 s between samples,
   e. a flag `ANOMALY_LOW_DISCHARGE` for discharge-side samples with |current| < 50 mA lasting ≥ 5 s while a configured
      "expected load" (default 150 mA) is set. Flag logic is unit-tested.
5. A discharge-run mode (`ups-probe --until-low V`) is documented; it never shuts anything down itself.
6. `docs/HAT-MEASUREMENTS.md` is created from real data after the **USER ACTION** below and states what the anomaly was;
   until then it contains only the open question. Claude Code does not fill in numbers it did not receive.

## USER ACTION (Eduard)

1. Start the probe on aletheia, USB power meter in the supply line (note meter readings with clock time).
2. Charger on for 1 min -> **pull the charger from the wall socket**, 60 s -> plug it back, 60 s.
3. Separately: fully charge, remove charger, log until the Pi (or the HAT) stops; do this once with the 5 V load of the
   normal Pi setup. Keep the serial console attached.
4. Send both CSVs and the meter notes.

## Status (2026-12-10)

Done in code (GitHub #2), tests named `test_acN_*`:
- AC1: `src/powermonitor/probe.py` and `bin/ups-probe`. The line format adds raw register columns at the end,
  as required by the decision "raw register values are logged" (`tests/test_probe.py`).
- AC2 and AC3: `src/powermonitor/ina219.py` and `src/powermonitor/fakebus.py` (`tests/test_ina219.py`).
- AC4 a–e: `src/powermonitor/analyze.py` and `bin/ups-analyze` (`tests/test_analyze.py`). Sign changes use a
  5 mA deadband (configurable), so noise around 0 mA is not counted as a transition.
- AC5: `--until-low V` stops logging after 3 low samples and never shuts down (tested). It is documented in
  `docs/HAT-MEASUREMENTS.md`.
- AC6: `docs/HAT-MEASUREMENTS.md` holds the open question plus the float data the owner has already logged.

Also found, beyond the issue: the schematic shows the shunt carries the battery current, and the HY2120-OB
cut-off is 2.80 V/cell (`docs/UPS-HAT-REFERENCE.md`).
Not run on aletheia yet: the probe against the real INA219 (USER ACTION, procedure in `docs/HAT-MEASUREMENTS.md`).

## Decisions

- Raw register values are logged so that calibration or shunt problems are visible; no calibration changes are made
  unless the data shows the need (then a separate issue).
- Vendor `INA219.py` is used as a reference only; the new reader is a small clean implementation with the fixed sign
  handling and the same register scaling, covered by the tests above.
- Sampling 1 Hz is enough for this issue; the guard (issue 03) decides its own rate.
- Before the discharge run, look up the cell cut-off voltage on paper: read the schematic and the HY2120 datasheet
  linked from the vendor wiki, then record the value and its source in `docs/UPS-HAT-REFERENCE.md`. The discharge
  run then confirms or refutes it. Also check which vendor demo package (`UPS_HAT.7z` or `UPS_HAT_V2.zip`) the
  script on aletheia came from.

## Follow-up: shunt correction (2026-12-10)

The voltage steps at four charger transitions show the current reads 10× too low (`docs/HAT-MEASUREMENTS.md`).
Criterion: with `shunt_ohm` (default 0.1 Ω = vendor) current and power are scaled by 0.1 / shunt_ohm, the shunt
voltage and the registers stay unchanged; the guard uses `shunt_ohm = 0.01` and real-mA thresholds.
Tests: `test_shunt_*` in `tests/test_ina219.py` and `tests/test_guard.py`. `ups-probe` keeps the vendor scaling
(its logs stay comparable with the earlier data).

## Non-goals

- Computing a real state of charge from voltage (no reliable model for these cells under load).
- Changing HAT hardware or INA219 calibration registers.
- Wi-Fi or network analysis.
