# Waveshare UPS HAT: vendor reference

Source: <https://www.waveshare.com/wiki/UPS_HAT> (read 2026-12-10, page revision oldid=89364).
This file records **what the vendor page states**. Our own measurements live in `docs/STATE.md` §5 and, later,
`docs/HAT-MEASUREMENTS.md` (issue 02). If the vendor page and our data disagree, our data wins, and we note the
disagreement here.

## Which board

- The page covers only the original **"UPS HAT"**. It does not cover UPS HAT (B), (C) or (D).
- It links two demo packages:
  - "Demo codes": <https://files.waveshare.com/upload/d/d9/UPS_HAT.7z>
  - "Demo codes V2": <https://files.waveshare.com/wiki/UPS_HAT_B/UPS_HAT_V2.zip> (the path says `UPS_HAT_B`)
- The `INA219.py` on aletheia is byte-identical to the one in `UPS_HAT.7z` (see `vendor/waveshare/README.md`).
  We have not checked whether V2 uses different calibration or percentage logic.
- Schematic: <https://files.waveshare.com/upload/6/62/UPS_HAT_Schematic.pdf> (read; see next section).
  Not verified that our board matches this schematic revision.

## From the schematic (read 2026-12-10)

Source: `UPS_HAT_Schematic.pdf` (link above), one sheet. Values as printed:

- **Shunt `R1` = 0.1 Ω, 1 %, 2512.** INA219 `IN+` is on net `EB+`, `IN-` on the battery side of R1. INA219 `A1` = GND,
  `A0` = SDA, which gives address **0x42**. Vs = 3V3.
- `EB+` connects to the charger jack `CN1` (DC023) through fuse `R3` ("16V 3A 1812"), and through the power switch
  `S1` (SS-12D06) to net `8.4VCC`, which feeds the 5 V buck converter `U10` **APW7313**.
  Vout = 0.925 × (1 + R15/R16) with 68 k / 15 k ≈ 5.12 V. The 5 V goes to the 40-pin header (pins 2/4) and the USB port.
- So the shunt sits **between the battery and the shared charger/load node**, and the INA219 measures
  **battery current**: positive = into the battery (charging), negative = out of the battery (the Pi runs from it).
  While the charger supplies `EB+`, the Pi's load does **not** flow through the shunt. Bus voltage is measured at
  `IN-`, i.e. at the battery.
- **No charger IC on the board.** The jack is wired straight to `EB+`, so the supplied 8.4 V adapter is itself the
  CC/CV charger. This explains "use the supplied charger only", and why the bus voltage reads ≈ 8.4 V whenever the
  charger is plugged in.
- Protection: **HY2120-OB** (`U4`, 2-cell protection) with low-side MOSFETs AO4406A (`U1/U3/U5/U7/U8/U9`).
  Balancers: 2× **HY2213-BB3A** (`U2`, `U6`) with SI2302 and 62 Ω bleed resistors.

### HY2120-OB thresholds (datasheet DS-HY2120-V15_EN, variant table)

| Parameter | Per cell | 2S pack |
|---|---|---|
| Overcharge detection | 4.25 ± 0.025 V | 8.50 V |
| Overcharge release | 4.05 ± 0.05 V | 8.10 V |
| **Overdischarge detection** | **2.80 ± 0.08 V** | **5.60 V** (if both cells are equal) |
| Overdischarge release | 3.00 ± 0.1 V | 6.00 V |
| Discharge overcurrent detection | 100 ± 15 mV (across the protection MOSFETs) | |
| Overdischarge delay | 110 ms typ. (70–150) | |

The protection cuts off when **either** cell reaches 2.80 V, so with unbalanced cells the pack can cut off above 5.6 V.
This is the floor for `shutdown_v` (issue 03). The discharge run (issue 02) still has to measure it.

## Stated by the vendor

| Topic | Vendor statement |
|---|---|
| Monitor chip | INA219 (datasheet <https://files.waveshare.com/upload/1/10/Ina219.pdf>, demo `INA219.py`) |
| I²C address | `0x42` (FAQ, found with `sudo i2cdetect -y 1`) |
| Cells | "3.7V 18650 Li battery", 2 cells, "5200mAh in total for 2 batteries" (default program assumes 2× 2600 mAh). **Ours (photo): 2× Panasonic NCR18650GA 3300 mAh** |
| Cell handling | Do not mix old and new cells or cells of different brands |
| Charger | "8.4V 2A". Use the supplied charger only, because "the module may be destroyed by other unsuitable power adapters/chargers" |
| Charge time | "About 3 hours" (full charge, no load stated) |
| Output | 5 V; "onboard 5V regulator, up to 2.5A continuous output current"; extra 5 V USB output |
| Protection | "overcharge/discharge protection, over current protection, short circuit protection, and reverse protection, along with the equalizing charge feature" |
| Other ICs | Datasheets linked for **HY2120** (<https://files.waveshare.com/upload/0/04/DS-HY2120_EN.pdf>) and **HY2213** (<https://files.waveshare.com/upload/1/18/DS-HY2213_EN.pdf>). The page does not say what they do |
| Current sign | "If the current value is negative, it means that the batteries are powering the Raspberry Pi. If the current value is positive, it means that the batteries are charging." |
| Percentage | FAQ: shows "88%" even when fully charged with the default 5200 mAh program |
| Interface | 40-pin header, or wire I²C by hand with VCC on 3.3 V. Enable I²C via `raspi-config`. No GPIO pins are named for any other signal |
| Pi models | "supports Raspberry Pi series boards" (no list) |

## Not stated by the vendor (still unknown)

- Cut-off voltages are not on the wiki; they come from the schematic and the datasheet (section above).
- Calibration and ADC settings are only in the demo code (see `vendor/waveshare/README.md`).
- A voltage or current threshold for "mains present". The page gives only the sign convention.
- Switchover time when the charger is removed.

## Consistency with our observations

- The sign convention matches what we observed (positive = charging, negative = discharging).
- The 88 % note fits our finding that the vendor "Percent" is a voltage mapping, not a state of charge.
- The page explains nothing about the −0.020 A reading after the charger is pulled (STATE §5, issue 02). The
  schematic says the shunt carries the full battery current, so on battery we would expect ≈ −0.2 A. The
  schematic therefore does **not** explain the anomaly; see `docs/HAT-MEASUREMENTS.md`.
- The hardware section mentions an "8.4V interface" and "Jetson Nano Developer Kit", which look like text copied
  from another product. Do not rely on that section.
