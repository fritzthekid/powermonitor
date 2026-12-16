# powermonitor: current state (as of 2026-12-10)

Project renamed from "netzwaechter" to **powermonitor** on 2026-12-10. Old logs and the Nano firmware that is
currently flashed still use the old name.

## 1. Purpose

Log mains (power-grid) outages of a small home setup with exact timestamps, and shut the Raspberry Pi
"aletheia" down cleanly before its battery runs out. The log must survive an outage and be readable later
(over cable/serial if Wi-Fi is down). Wi-Fi reliability on aletheia is explicitly **secondary**.

## 2. Topology

```
 wall socket ── charger ──► Waveshare UPS HAT (2×18650, INA219 @ I²C 0x42) ──► aletheia (RPi 1 B+)
                                                                              │ serial console (3.3 V USB adapter, tio)
 tiwaz (RPi 4, always on, NTP, built-in BT) ◄── BLE advertising ── Nano 33 BLE Sense Rev2 (A0 = 100k/100k divider)
```

The BLE chain (Nano -> tiwaz) was built first, as a powerbank-based experiment. With the UPS HAT it is **optional**
(see `docs/issues/parked-ble-watcher-integration.md`).

## 3. Hosts and hardware

### aletheia (the Pi that must log outages)
- Raspberry Pi **1 Model B+ Rev 1.2**, armv6l, 512 MB RAM, 40-pin header. Kernel `6.18.65+rpt-rpi-v6`.
- Raspberry Pi OS Lite 32-bit **Trixie**, NetworkManager. User `eduard`. `ssh aletheia` goes over **Wi-Fi only**
  (alias in `~/.ssh/config` on the workstation, also used by the CI; see `docs/DEVELOPMENT.md`); the Wi-Fi address
  is pinned in the router's DHCP settings. Access from the workstation goes through a NAT firewall, so the Pi sees
  the firewall's address. Ethernet exists on the board but is not used in production (only for analysis).
- **No RTC.** After a boot without network the clock is wrong until NTP syncs. Check with
  `timedatectl show -p NTPSynchronized --value`.
- Serial console enabled (`enable_uart=1`, `console=serial0,115200` in `/boot/firmware/cmdline.txt`), used with
  `tio /dev/ttyUSB0`. This is the rescue path when Wi-Fi is down.
- Old `/usr/local/bin/undervolt-guard.sh` + `undervolt-guard.service` (active): watches `vcgencmd get_throttled`,
  which cannot see an outage behind the HAT; replaced by the powermonitor guard (issue 03). Also
  `/usr/local/bin/wlan-guard.sh` (driver reload, cf. issue 04). sudo needs a password; `eduard` is in group `i2c`.
- Tuning done: cloud-init disabled (`/etc/cloud/cloud-init.disabled`), swap off (`Mechanism=none` in
  `/etc/rpi/swap.conf`), persistent journal. Boot takes ~2 min (NetworkManager ~33–40 s).
- Wi-Fi: USB stick with RTL8188EUS (driver `rtl8xxxu`); the Edimax EW-7811Un (`rtl8192cu`) hangs and is not
  usable. Power save off on both profiles. aletheia stands in the basement.
- **Wi-Fi setup since 2026-12-15:** a repeater of the home network near aletheia (about -58 dBm). Two
  NetworkManager profiles:
  - home profile (SSID `ubnt.Box`), **bound to the repeater's BSSID**, autoconnect priority **10**;
  - basement profile (the basement access point's own network), priority **5**, as fallback.
  If the repeater is gone, NetworkManager falls back to the basement profile within seconds; it does **not**
  switch back by itself while that link works (`sudo nmcli connection up <home profile> ifname wlan0`).
  If the repeater moves or is replaced, its BSSID in the home profile must be updated (or the binding removed).
- **Known problems:** (1) after a short beacon loss NetworkManager blocks a profile (`no-secrets`, issue #6);
  (2) on the basement access point the stick sometimes went deaf to broadcasts right after a group rekey, so
  nobody could reach it (issue #8); on the repeater: no finding in 30 h. **`wifi-watchdog.service`** reconnects
  in both cases, see `docs/WIFI-WATCHDOG.md`. A re-activation once left the stick hung (no network visible);
  only unplugging it helped. Not caused by supply voltage (`get_throttled` stayed `0x0`).
- A cosmetic warning `sudo: unable to resolve host aletheia` may still appear (needs `127.0.1.1 aletheia` in `/etc/hosts`).
- I²C: must be enabled (`raspi-config nonint do_i2c 0`), packages `python3-smbus i2c-tools`.

### UPS HAT (Waveshare, 2×18650 in series, 6–8.4 V)
Vendor facts (address, charger 8.4 V 2 A, 5 V/2.5 A output, protections, open questions): see `docs/UPS-HAT-REFERENCE.md`.
- **Schematic (read 2026-12-10):** the 0.1 Ω shunt R1 sits between the battery and the node feeding both the charger jack
  and the 5 V buck converter (APW7313). So the INA219 measures **battery current**, and on mains the Pi's load does not
  pass through the shunt. There is no charger IC: the 8.4 V adapter is the CC/CV charger. Protection **HY2120-OB**:
  over-discharge at **2.80 V/cell (≈ 5.6 V pack)**, release 3.00 V/cell. Details: `docs/UPS-HAT-REFERENCE.md`.
- INA219 at **0x42** on I²C bus 1. Vendor script `INA219.py` (from `UPS_HAT.7z`, copy in `vendor/waveshare/`; calibration
  `32V_2A`: shunt assumed **0.1 Ω**, current LSB 0.1 mA, power LSB 2 mW).
- Vendor script "Percent" is only `(bus_V − 6) / 2.4`, clamped to 0..100. **Not a state of charge.**
  It jumps ~15 % when the charger is plugged in (voltage rises with charge current).
- Vendor bug: negative values use `value -= 65535` instead of `65536` (0.1 mA error, harmless).
- Observed sign convention: **positive current = charging, negative = discharging**. The vendor wiki states the same.
- Not verified that our board matches the schematic revision (shunt value/position, protection IC variant).
- Per owner: aletheia has always been powered only through the HAT (no second supply on its micro-USB).

### tiwaz (RPi 4, always on)
- Built-in Bluetooth (needed `rfkill unblock bluetooth`, then the adapter needed ~10 s to come up).
- Python venv with `bleak`. Hosts the BLE logger (see below).

### Arduino Nano 33 BLE Sense Rev2 (nRF52840, NINA-B306)
**Parked** (owner decision 2026-12-10): no Nano work until the parked BLE issue is picked up again.
- Advertises as `netzwaechter` (current firmware; the renamed source says `powermonitor`, which takes effect only after re-flashing; the logger matches on the address, not the name), BLE address `94:8A:4A:F1:28:39`, manufacturer data company id `0xFFFF`:
  `uint16 mV (LE)`, `uint16 seq (LE)`, new packet every 2 s (the radio repeats each packet several times per second).
- `mV = analogRead(A0, 12 bit) * 6600 / 4095` (100k/100k divider). Without a divider A0 reads noise.
- Built with `arduino-cli` (`arduino:mbed_nano`, library `ArduinoBLE`). Source in `nano/powermonitor/powermonitor.ino`.
- Gotchas: 5V pin is **not connected** unless the VUSB solder pads are bridged; max 3.3 V on any I/O pin;
  USB ports of a Pi 1 B+ are only powered after the kernel starts (no SD card -> no power on the Nano).

## 4. Software inventory

| Component | Where | Status |
|---|---|---|
| BLE outage logger (`powermonitor_ble.py`, pure `Monitor`, `parse_adv`, `format_event`) | `tiwaz/` | works on tiwaz (presumably still deployed under the old name `netzwaechter.py`, as the old unit file suggests), 25 pytest tests green (logic only; the bleak/adapter part is only verified by use), captured one real outage |
| systemd unit `powermonitor-ble.service` | `tiwaz/` | written, paths are placeholders, not verified to be installed |
| Nano sketch | `nano/powermonitor/` | works (seen on phone and tiwaz); parked |
| Vendor `INA219.py` | `vendor/waveshare/` (unmodified, from `UPS_HAT.7z`) | works on aletheia, behaves as described above |
| INA219 reader, `ups-probe`, `ups-analyze` (issue 02) | `src/powermonitor/`, `bin/` | tests green on a dev machine; **not yet run on aletheia** |
| UPS guard (`undervolt-guard`, issue 03) | `src/powermonitor/guard*.py`, `deploy/aletheia/` | tests green, code deployed to `~/powermonitor`; **not yet installed/running** (USER ACTION, `docs/DEVELOPMENT.md`) |
| CI / deployment chain | `Makefile`, `.github/workflows/ci.yml` | works: push to `main` → tests on itaka → deploy + restart on aletheia |
| Cloud logging (issue #5) | `src/powermonitor/cloud.py`, `logstore.py` | tests green; needs the app password (USER ACTION) |
| Repo scaffolding, CI, deployment | — | **does not exist yet** (issue 01) |

Log line format of the BLE logger (kept stable): `YYYY-MM-DD HH:MM:SS KIND key=value ...`, times inside a line in quotes;
kinds `START`, `MESSUNG`, `AUSFALL`, `WIEDER_DA`, `NEUSTART` (German names, legacy; may be kept or renamed via an explicit decision).
Gap threshold 8 s, measurement logged on ≥20 mV change or every 60 s.

## 5. Measurements so far

HAT (INA219, vendor script), Pi 1 B+ running, WLAN stick attached:

| Situation | Bus V | Current | Remark |
|---|---|---|---|
| charger on, battery full | 8.392 | **+21.8 mA** (2.18 mV shunt), stable | trickle/float |
| charger on, charging | 7.772 / 7.680 | +0.180 / +0.1886 A | ~1.4 W on battery side |
| charger just removed | 7.432 / 7.336 | **−0.0203 / −0.0204 A**, 0.150 W | **unexplained, see below** |
| (owner, same setup) | — | ≈ −0.2 A read at some point | consistent with the Pi |

Pi 1 B+ with Wi-Fi stick: about 0.25 A at 5 V (≈1.25 W) on a USB meter. At ~7.4 V that corresponds to ≈ 0.2 A on the
battery side including converter losses, so **≈ −0.2 A is the expected discharge current**.
When the charger was pulled the Pi did **not** reboot (switchover appears seamless; duration not measured).

Float current with charger on and battery full (owner's log, 2026-12-10 14:24–15:57, 4913 samples): +40.6 mA decaying
to +9.6 mA, bus 8.388–8.420 V. current = 10 × shunt mV throughout. Details: `docs/HAT-MEASUREMENTS.md`.

### Open anomaly (blocks threshold design)

**Update 2026-12-10 17:49:** reproduced by the guard: −18.4 mA at 8.39 V on battery. Leading hypothesis: the shunt is
0.01 Ω instead of 0.1 Ω (factor 10; it fits the Pi's load, the 2 A charger and the 3 h charge time). To check: the
marking on R1. Details: `docs/HAT-MEASUREMENTS.md`.
After removing the charger the HAT repeatedly reported −0.020 A instead of ≈ −0.2 A. Not explained. Hypotheses:
a transient right after the switch, a state of the HAT's charge/power-path circuit, or a calibration/shunt mismatch.
The owner will repeat the pull test with a USB meter in the line while logging raw registers at 1 Hz (issue 02).
Until then, **do not hard-code a "mains lost" current threshold**. The schematic says the shunt carries the full battery
current, so it does **not** explain the anomaly (hypotheses in `docs/HAT-MEASUREMENTS.md`).
The probe and analysis tools for this (issue 02) exist: `bin/ups-probe`, `bin/ups-analyze`.

## 6. Lessons from the powerbank phase (why the HAT)

- A plain powerbank gives no usable signal: `vcgencmd get_throttled` stayed `0x0` and the 5 V rail stayed ~4.94 V until
  the bank cut off hard. Runs: Pi on the last of 5 bars ≈ 3 h 14 min; Pi on a (presumably) full bank ≈ 21.6 h;
  Nano + 47 Ω load from 2 bars ≈ 16.2 h. Capacity estimate for the bank ≈ 20 Wh (rough).
- Banks may switch the output off at low load and interrupt the output when the charger disappears.
- 1000 µF capacitors only bridge ~1 ms at 0.5 A; not a UPS.
- The Pi 1 B+ has no ADC, no battery information; a powerbank as "UPS" cannot report its state of charge.

## 7. Constraints / risks to keep in mind

- aletheia is slow (700 MHz single core) and has a slow SD card: avoid per-second `sync`; event lines are rare, so
  fsync per event is fine, heartbeat/sampling logs must not be written every second.
- No RTC: timestamps right after a boot without NTP are wrong. Mark lines with `time_synced=yes/no`;
  an RTC (e.g. DS3231 on the same I²C bus) is a possible follow-up, not part of the current scope.
- Shutdown threshold must be **above** the HAT's own cell cut-off (datasheet: 2.80 V/cell, ≈ 5.6 V pack; not yet measured),
  with margin for a clean shutdown (~30–60 s).
- A single I²C read error or glitch must never trigger a shutdown.
