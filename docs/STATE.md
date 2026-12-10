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
(see issue 05).

## 3. Hosts and hardware

### aletheia (the Pi that must log outages)
- Raspberry Pi **1 Model B+ Rev 1.2**, armv6l, 512 MB RAM, 40-pin header. Kernel `6.18.65+rpt-rpi-v6`.
- Raspberry Pi OS Lite 32-bit **Trixie**, NetworkManager. User `eduard`. `ssh aletheia` (name fixed in `/etc/hosts`;
  access from the workstation goes through a NAT firewall, so the Pi sees the firewall's address).
- **No RTC.** After a boot without network the clock is wrong until NTP syncs. Check with
  `timedatectl show -p NTPSynchronized --value`.
- Serial console enabled (`enable_uart=1`, `console=serial0,115200` in `/boot/firmware/cmdline.txt`), used with
  `tio /dev/ttyUSB0`. This is the rescue path when Wi-Fi is down.
- Tuning done: cloud-init disabled (`/etc/cloud/cloud-init.disabled`), swap off (`Mechanism=none` in
  `/etc/rpi/swap.conf`), persistent journal. Boot takes ~2 min (NetworkManager ~33–40 s).
- Wi-Fi: Edimax EW-7811Un USB stick (RTL8188CUS, driver `rtl8192cu`), SSID `ubnt.Box`, power save off,
  unlimited autoconnect retries. **Known problem:** the stick/driver hangs from time to time (`Connection to AP lost`,
  roaming to a second AP times out, scans return nothing). `modprobe -r rtl8192cu && modprobe rtl8192cu` fixes it.
  Not caused by supply voltage (`get_throttled` stayed `0x0`).
- A cosmetic warning `sudo: unable to resolve host aletheia` may still appear (needs `127.0.1.1 aletheia` in `/etc/hosts`).
- I²C: must be enabled (`raspi-config nonint do_i2c 0`), packages `python3-smbus i2c-tools`.

### UPS HAT (Waveshare, 2×18650 in series, 6–8.4 V)
Vendor facts (address, charger 8.4 V 2 A, 5 V/2.5 A output, protections, open questions): see `docs/UPS-HAT-REFERENCE.md`.
- INA219 at **0x42** on I²C bus 1. Vendor script `INA219.py` (runs on aletheia; **not yet in the repo**, will go to `vendor/waveshare/`, issue 01; calibration
  `32V_2A`: shunt assumed **0.1 Ω**, current LSB 0.1 mA, power LSB 2 mW).
- Vendor script "Percent" is only `(bus_V − 6) / 2.4`, clamped to 0..100. **Not a state of charge.**
  It jumps ~15 % when the charger is plugged in (voltage rises with charge current).
- Vendor bug: negative values use `value -= 65535` instead of `65536` (0.1 mA error, harmless).
- Observed sign convention: **positive current = charging, negative = discharging**. The vendor wiki states the same.
- Which exact HAT variant (and its real shunt value / cell cut-off voltage) is **not verified**. The wiki gives no
  cut-off voltage. The HY2120 datasheet and the schematic are the next sources (see reference doc).
- Per owner: aletheia has always been powered only through the HAT (no second supply on its micro-USB).

### tiwaz (RPi 4, always on)
- Built-in Bluetooth (needed `rfkill unblock bluetooth`, then the adapter needed ~10 s to come up).
- Python 3.13.5. sudo asks for a password.
- Old BLE logger (checked 2026-12-10, read-only): code and venv in `~/work/netzwaechter/`, log
  `~/work/netzwaechter/netzwaechter.log`, run as a **user** unit `~/.config/systemd/user/netzwaechter.service` (disabled,
  `Linger=no`, so it does not survive a reboot). Last entry: `AUSFALL` at 2026-12-07 18:33:29; the Nano has been silent since then.
  It is replaced by the system unit `powermonitor-ble.service` (venv `~/powermonitor/venv`, see `docs/DEVELOPMENT.md`).

### Arduino Nano 33 BLE Sense Rev2 (nRF52840, NINA-B306)
**Parked** (owner decision 2026-12-10): no Nano work until issue 05 is picked up again.
- Advertises as `netzwaechter` (current firmware; the renamed source says `powermonitor`, which takes effect only after re-flashing; the logger matches on the address, not the name), BLE address `94:8A:4A:F1:28:39`, manufacturer data company id `0xFFFF`:
  `uint16 mV (LE)`, `uint16 seq (LE)`, new packet every 2 s (the radio repeats each packet several times per second).
- `mV = analogRead(A0, 12 bit) * 6600 / 4095` (100k/100k divider). Without a divider A0 reads noise.
- Built with `arduino-cli` (`arduino:mbed_nano`, library `ArduinoBLE`). Source in `nano/powermonitor/powermonitor.ino`.
- Gotchas: 5V pin is **not connected** unless the VUSB solder pads are bridged; max 3.3 V on any I/O pin;
  USB ports of a Pi 1 B+ are only powered after the kernel starts (no SD card -> no power on the Nano).

## 4. Software inventory

| Component | Where | Status |
|---|---|---|
| BLE outage logger (`powermonitor.ble`: pure `Monitor`, `parse_adv`, `format_event`; adapter `powermonitor.adapters.ble_scan`) | `src/powermonitor/` | works on tiwaz (still runs there as the old `netzwaechter.py`, see §3), 25 pytest tests green (logic only; the bleak/adapter part is only verified by use), captured one real outage |
| systemd unit `powermonitor-ble.service` | `deploy/tiwaz/` | real paths from the deployment chain; `systemd-analyze verify` passes; not installed yet |
| Nano sketch | `nano/powermonitor/` | works (seen on phone and tiwaz); parked |
| Vendor `INA219.py` | on aletheia only (target `vendor/waveshare/`) | works on aletheia, behaves as described above |
| UPS guard / power event logger for aletheia | — | **does not exist yet** (issues 02, 03) |
| Repo scaffolding, CI, deployment | `Makefile`, `deploy/`, `.github/` | issue 01: done in code and tests, first real deploy is a USER ACTION |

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

### Open anomaly (blocks threshold design)
After removing the charger the HAT repeatedly reported −0.020 A instead of ≈ −0.2 A. Not explained. Hypotheses:
a transient right after the switch, a state of the HAT's charge/power-path circuit, or a calibration/shunt mismatch.
The owner will repeat the pull test with a USB meter in the line while logging raw registers at 1 Hz (issue 02).
Until then, **do not hard-code a "mains lost" current threshold**.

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
- Shutdown threshold must be **above** the HAT's own cell cut-off (unknown), with margin for a clean shutdown (~30–60 s).
- A single I²C read error or glitch must never trigger a shutdown.
