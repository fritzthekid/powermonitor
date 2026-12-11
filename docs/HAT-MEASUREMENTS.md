# UPS HAT measurements (issue 02)

Vendor and schematic facts: `docs/UPS-HAT-REFERENCE.md`. This file holds **only measured data** and its interpretation.
Every number here names its source file.

## Open question: the −0.020 A reading

After the charger was pulled, the HAT repeatedly reported **−0.020 A** at 7.43 / 7.34 V (`docs/STATE.md` §5).
We expected about **−0.2 A**: the Pi 1 B+ with its Wi-Fi stick draws ≈ 0.25 A at 5 V, which is ≈ 0.2 A at 7.4 V on the battery side.

The schematic (read 2026-12-10) puts the 0.1 Ω shunt R1 between the battery and the node that feeds both the
charger jack and the 5 V converter. So the INA219 should see the **full** battery current on battery. The schematic
therefore rules out "the INA219 measures something other than the battery current", **if our board matches the
schematic**. Remaining hypotheses:

1. A transient right after the switch-over, and the readings were taken too early. (The pull test with `settle_s` answers this.)
2. Our board revision differs from the schematic (shunt value or position).
3. The Pi was partly powered from somewhere else at the time, e.g. back-fed through a USB port.
4. The current register is wrong while the shunt register is right (calibration lost). The probe logs `raw_shunt`
   and `raw_cal`, so this is visible: current_mA must be 10 × shunt_mV.

**Status:** open, waiting for the pull test and discharge run (USER ACTION below).

## Data received so far

### Float current, charger on, battery full (2026-12-10, 14:24–15:57)

Source: owner's logger `~/work/usp-hat/UPS_HAT/UPS_HAT/ups_hat_log.py` on aletheia (vendor `INA219.py`, 1 Hz),
files `.ina.log` and `ina.log` (4913 lines, times without date). Pi running, charger on the whole time.

| Time | Bus V | Shunt mV | Current mA |
|---|---|---|---|
| 14:24:28 | 8.404 | 4.06 | 40.6 |
| 14:34:54 | 8.388 | 2.13 | 21.3 |
| 15:56:22 | 8.420 | 0.96 | 9.6 |

- Across all 4913 samples the current stayed between +7.9 and +22.2 mA (median 13.0 mA), and bus voltage between
  8.388 and 8.420 V. There was no discharge sample.
- In every sample current_mA = 10 × shunt_mV, which is consistent with a 0.1 Ω shunt and intact calibration.
- This fits the schematic: with the charger on, the Pi is fed from the charger and the shunt sees only the battery's
  float/top-off current, which decays as the cells fill.
- Consequence for issue 03: with the charger on, the current is small and **positive**. Values close to 0 mA are
  normal on mains. The "on battery" condition has to rely on a clearly negative current (and/or voltage), never on
  "≤ 0".

### Charger pulled for ~50 s, guard in dry-run (2026-12-10 17:49:37–17:50:31)

Source: `/var/log/powermonitor/guard.log` on aletheia (guard, 2 s interval, owner pulled the charger).

| Time | State | Bus V | Current mA |
|---|---|---|---|
| 17:48:55 | MAINS | 8.436 | +8.1 |
| 17:49:41 | POWER_LOSS (since 17:49:37) | 8.392 | **−18.4** |
| 17:50:31 | POWER_RETURN, outage_s=50 | 8.432 | +14.4 |

The −20 mA anomaly is reproduced, with a full battery and the charger unplugged: −18.4 mA × 8.39 V ≈ 0.15 W, while the
Pi draws ≈ 1.25 W. The guard detected the outage only because its threshold (−10 mA) is below the anomaly.

### Hypothesis: the shunt is 0.01 Ω, not 0.1 Ω (factor 10)

Not verified. Every observation so far fits a shunt ten times smaller than the schematic and the vendor calibration assume:

| Observation | Reported (0.1 Ω assumed) | If R1 = 0.01 Ω |
|---|---|---|
| On battery (17:49, above) | −18.4 mA ≈ 0.15 W | −184 mA ≈ 1.5 W: matches the Pi's ≈ 1.25 W plus converter loss |
| Charging (STATE §5) | +0.18 A | +1.8 A: matches the "8.4V 2A" charger |
| Charge time for 5200 mAh | ≈ 29 h at 0.18 A | ≈ 2.9 h: matches the vendor's "about 3 hours" |

**Check (USER ACTION):** read the marking on R1, the 2512 resistor next to the INA219: `R100`/`0R1` = 0.1 Ω,
`R010`/`0R01`/`10m` = 0.01 Ω. A USB meter in the 5 V line during the pull test gives an independent check.
If confirmed: all currents (and power) are 10× the reported values, and the INA219 range becomes ±32 A. The fix is
a `shunt_ohm` setting applied in software; the register setup stays as the vendor's. The guard thresholds
are in reported units, so they keep working; they would be converted when the fix lands.

### Voltage steps at four charger transitions: the readings are 10× too small (2026-12-10)

Source: owner's 1 Hz logger `ina.log` on aletheia (vendor `INA219.py`), 14:34–19:09, 16379 lines. Medians of the 5 s
before and after each switch:

| Transition | ΔV | ΔI as read | R = ΔV/ΔI as read | R if the current is ×10 |
|---|---|---|---|---|
| unplug 17:49:35 | −44 mV | −26.3 mA | 1.67 Ω | 0.17 Ω |
| replug 17:50:27 | +48 mV | +32.8 mA | 1.46 Ω | 0.15 Ω |
| unplug 18:19:39 | −48 mV | −26.9 mA | 1.78 Ω | 0.18 Ω |
| replug 19:04:02 | +96 mV | +57.0 mA | 1.68 Ω | 0.17 Ω |

The step is the battery's internal resistance × the real change of battery current, independent of what else feeds the Pi.
Two fresh NCR18650GA in series, plus holder contacts and protection MOSFETs, are expected at ≈ 0.1–0.2 Ω. Only the ×10
column fits; 1.7 Ω would mean badly degraded cells. Consistent with it:
- On battery: −18.7 mA median as read (18:19:39–19:04:01, 2651 samples, range −22.2..−18.2), ×10 = 187 mA × 8.4 V ≈ 1.55 W,
  which is the Pi (≈ 1.25 W) plus converter loss. So the Pi does run from the HAT.
- 44 min outage: ×10 = 138 mAh ≈ 4 % of 3300 mAh, and 8.412 → 8.216 V (4.21 → 4.11 V/cell) fits that.
- Expected runtime to the HAT cut-off: ≈ 3300 mAh / 187 mA ≈ 16–17 h (as read it would be ≈ 170 h). The discharge
  run decides it beyond doubt.

**Conclusion (strong, not final):** the current and power registers read 10× too low. The likely cause is a 0.01 Ω
shunt (schematic: 0.1 Ω). The guard is unaffected because its thresholds are in the same units (−10 mA as read = −100 mA real).

Also seen: during charging the reading jitters by ≈ ±0.7 mA as read, so `reading_ma_step = 0.5` gives a READING every
few seconds (12 lines in the first 2 min after the 19:08 restart).

### Discharge run, guard in dry-run (2026-12-10 19:38 – 2026-12-11 ~11:40)

Source: guard day files from Nextcloud (`voltage-log/2026-12-10.log`, `2026-12-11.log`; READING step 0.1 V / 20 mA,
currents ×10 corrected, `shunt_ohm = 0.01`). Owner rebooted once at 20:11 (no effect on the run).

| Time | Bus V | Current |
|---|---|---|
| 12-10 19:38:38 POWER_LOSS | 8.36 | −184 mA |
| 12-11 00:00 | 7.87 | −219 mA |
| 04:47 | 7.35 | −216 mA |
| 08:31 | 6.99 | −250 mA |
| 10:05 | 6.75 | −252 mA |
| 10:32:18 LOW_BATTERY_SHUTDOWN (dry run) | 6.596 | |
| 10:46 | 6.50 | −261 mA |
| 11:36:00 last line | 5.996 | −281 mA |

- On battery ≥ 16.0 h, ≈ 3460 mAh (±5 %, integrated from the logged lines), 217 mA mean, ≈ 25 Wh. That is the rated
  3300 mAh of the NCR18650GA: **the factor 10 is confirmed** (uncorrected it would be 346 mAh). Cells are healthy.
- Current rises as the voltage falls (constant power of the Pi through the buck converter).
- Below ≈ 6.75 V the voltage drops fast (6.75 → 6.0 V in 90 min). `shutdown_v = 6.6` was reached after 14.9 h with
  more than 64 min (≥ 290 mAh) left: kept as the measured value.
- The final cut-off (≈ 5.6 V) is not in the log: logging stopped after 11:36, the Pi lost power uncleanly. On the next
  boot the guard logged `UNCLEAN_BOOT` (with `time_synced=no`: no RTC, the clock was wrong until NTP). No filesystem
  errors in the boot log.

### Alternative: the Pi is not (only) powered by the HAT

Photos of the setup (2026-12-10 18:01, owner, kept outside the repo) show:
- A USB gadget (transparent blue stick) in the HAT's "5V OUT" port. Per the schematic that port only supplies
  power (data lines not connected), so the gadget only draws current.
- A red cable leaving the setup next to it; where it goes is not visible.
- The serial console cable on pins 6/8/10 (GND/TXD/RXD), with its red 5 V wire unconnected (no back-feed).
- Cells: 2× Panasonic NCR18650GA 3300 mAh (not the 2600 mAh the vendor script assumes).

If the red cable powers the Pi from a separate supply, the battery only feeds the gadget and the HAT itself:
18.4 mA × 8.39 V ≈ 0.15 W ≈ 26 mA at 5 V, which is typical for an idle USB gadget. That would explain the
−18 mA without any shunt error, and also why the Pi never rebooted when the charger was pulled.
Superseded by the voltage-step analysis above: the factor 10 is the better explanation, and the power balance
says the Pi runs from the HAT.

## How to run the measurements (USER ACTION)

Copy the code to aletheia (no installation needed; needs `python3-smbus`, already installed):

    rsync -a src bin aletheia:powermonitor/

Stop the old logger first, so that two programs don't rewrite the INA219 registers at the same time:

    ssh aletheia 'pkill -f ups_hat_log.py'

**Pull test** (USB meter in the 5 V line; note the meter readings with clock time):

    ssh -t aletheia 'powermonitor/bin/ups-probe --out ~/pull-test.csv'    # -t: Ctrl-C reaches the probe
    # A: charger on 1 min -> pull the adapter from the wall socket (barrel plug stays in), 60 s -> back in, 60 s
    # B: then pull the barrel plug from the HAT, 60 s -> back in, 60 s -> Ctrl-C

A and B differ electrically: in A the unpowered adapter stays on `EB+`. Note the clock time of each step.

**Discharge run** (charge fully, serial console attached, then pull the charger and let it run):

    ssh aletheia 'nohup powermonitor/bin/ups-probe --out ~/discharge.csv >/dev/null 2>&1 &'

The run continues until the HAT cuts off (the expectation from the datasheet is ≈ 5.6 V, see the reference doc).
Up to the last 10 s of data can be lost at the cut-off (fsync interval). To stop at a voltage of your choice instead,
add `--until-low 6.2`. The probe then only stops logging; it never shuts anything down.

Analyse (here or on aletheia):

    scp aletheia:pull-test.csv aletheia:discharge.csv .
    bin/ups-analyze pull-test.csv
    bin/ups-analyze discharge.csv --below 6.2

Send both files and the meter notes. The results go into this file.
