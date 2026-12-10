# (parked) Integrate and harden the BLE watcher (Nano -> tiwaz)

**Parked** by the owner on 2026-12-10 (was "issue 05"; GitHub #5 is the cloud logging). Do not work on the Nano or this issue until it is picked up again.

Independent witness for mains outages: the Nano is powered from a wall adapter on the monitored socket; silence = outage.
Low priority now that the HAT can report outages itself, but the code exists and works.

## Goal

Bring the existing BLE logger into the repository, deploy it to tiwaz as a service, and add detection by measured
voltage so the Nano can also report an outage while it keeps running (divider on the charger side).

## Acceptance criteria

1. Existing behaviour is unchanged; the 25 existing tests stay green. They were translated to English and given
   `test_acN_` names during the rename on 2026-12-10, and keep those names from now on (they map to: dedupe, `AUSFALL` after gap, one event only, `WIEDER_DA` with duration, seq rollback = `NEUSTART`,
   uint16 wrap is no restart, foreign packets ignored, measurement logging rules, line format).
2. New events `NETZ_WEG` / `NETZ_DA` from the measured voltage: `NETZ_WEG` when `mv` is below `low_mv` (default 3500)
   for 2 consecutive new-seq samples; `NETZ_DA` when above `high_mv` (default 4500) for 2 consecutive samples;
   a single outlier changes nothing; values between the thresholds change nothing (hysteresis). Duplicates (same seq)
   are not counted as samples. Each acceptance bullet has its own test.
3. If the Nano is silent while the state is `NETZ_WEG`, the logger still reports `AUSFALL` once, and on return
   `WIEDER_DA` — the two event families do not duplicate each other (tested).
4. The service file has real paths from the deployment chain; the BLE address and gap are configuration.
5. `make nano-build` compiles the sketch reproducibly (arduino-cli, `arduino:mbed_nano:nano33ble`, library
   `ArduinoBLE` pinned), `make nano-flash PORT=/dev/ttyACM0` flashes it (**USER ACTION**; never part of CI); the sketch sends the **minimum** voltage over each 2 s interval (sampled
   continuously) so short dips are not missed. The packet layout (`uint16 mV`, `uint16 seq`) stays compatible.

## Decisions

- Re-flashing changes the advertised name from `netzwaechter` to `powermonitor`. Nothing depends on the name,
  because the logger matches on the BLE address.
- Keep the Nano as an optional, separate witness; do not feed its data into the power guard (issue 03).
- Time source is tiwaz (NTP), so these timestamps are trustworthy even when aletheia's are not.

## Non-goals

- GATT connections, pairing, multiple Nanos, BLE on aletheia (Pi 1 B+ has no Bluetooth).
- Alerting.
