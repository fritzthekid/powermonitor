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
- **Open:** we have not yet checked which of these matches the `INA219.py` running on aletheia, or whether V2 uses
  different calibration or percentage logic.
- Schematic: <https://files.waveshare.com/upload/6/62/UPS_HAT_Schematic.pdf> (not yet read).

## Stated by the vendor

| Topic | Vendor statement |
|---|---|
| Monitor chip | INA219 (datasheet <https://files.waveshare.com/upload/1/10/Ina219.pdf>, demo `INA219.py`) |
| I²C address | `0x42` (FAQ, found with `sudo i2cdetect -y 1`) |
| Cells | "3.7V 18650 Li battery", 2 cells, "5200mAh in total for 2 batteries" (default program assumes 2× 2600 mAh) |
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

- Over-discharge / over-charge **cut-off voltages**. These are needed for `shutdown_v` in issue 03, which must sit
  above the cut-off. Likely source: the HY2120 datasheet together with the part suffix in the schematic. The two
  features above ("discharge protection", "equalizing charge") suggest that HY2120 is the 2-cell protection IC and
  HY2213 the balancer. **This is not confirmed.**
- Shunt resistor value, calibration, PGA/ADC settings. These are only in the demo code. Our reading of the code on
  aletheia: `32V_2A` calibration, 0.1 Ω shunt, current LSB 0.1 mA, power LSB 2 mW (see `docs/STATE.md` §3).
- A voltage or current threshold for "mains present". The page gives only the sign convention.
- Switchover time when the charger is removed.

## Consistency with our observations

- The sign convention matches what we observed (positive = charging, negative = discharging).
- The 88 % note fits our finding that the vendor "Percent" is a voltage mapping, not a state of charge.
- The page explains nothing about the −0.020 A reading after the charger is pulled (STATE §5, issue 02).
- The hardware section mentions an "8.4V interface" and "Jetson Nano Developer Kit", which look like text copied
  from another product. Do not rely on that section.
