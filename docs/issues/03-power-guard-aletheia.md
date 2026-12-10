# 03 — Power guard on aletheia: outage log and clean shutdown

Depends on issue 02 for threshold values (until then provisional defaults, clearly marked). Hardware steps are **USER ACTION**.

GitHub: #3 (the owner's scope: reuse the fb-slideshow runner for deployment, adapt `undervolt-guard.sh` /
`undervolt-guard.service`; nano/tiwaz out of scope). #4 was a duplicate created from this file and is closed.

## Status (2026-12-10)

Done in code. Each AC has `test_acN_*` tests in `tests/test_guard.py` and `tests/test_verify_units.py`.
- Guard: `src/powermonitor/guard.py` (pure) and `guard_service.py` (loop, adapters). Started by
  `deploy/aletheia/undervolt-guard.sh` from `undervolt-guard.service`; config `deploy/aletheia/guard.toml`
  (`dry_run = true`, provisional thresholds).
- Deployment chain: `Makefile` plus `.github/workflows/ci.yml` on the self-hosted runner itaka (fb-slideshow pattern),
  `docs/DEVELOPMENT.md`.
- Verified: `make test` (143 passed), `make lint`, `make deploy`, and `make check-aletheia` against aletheia
  (imports and config valid with Python 3.13 on armv6l).
- Not done / USER ACTION: move the runner to this repo, install the script and unit, optional sudoers rule,
  dry-run day (`docs/DEVELOPMENT.md`). The guard has not run against the real INA219 yet.
- Additional events beyond the ACs: `START`, `STOP` (clean marker), `HEARTBEAT`, `UNCLEAN_RESTART` (the guard
  process died but the Pi kept running, recognised by `boot_id`).

## Goal

On aletheia, record every mains outage and return with a trustworthy timestamp, detect unclean power loss at the next
boot, and shut the Pi down cleanly while the battery still has reserve. The log must survive the outage.

## Acceptance criteria

State machine `MAINS -> BATTERY -> CRITICAL`, fed by (bus voltage, current, timestamp) samples. Pure logic, tested with
injected time, no real I²C, no real shutdown.

1. **Mains loss:** `BATTERY` is entered only after the "on battery" condition held for N consecutive samples
   (default N=3); one sample never changes state. Exactly one `POWER_LOSS` event is logged per transition.
2. **Mains return:** `MAINS` is re-entered only after the "mains" condition held for M consecutive samples
   (default M=3) with hysteresis between the two conditions (no flapping with a value sitting on the boundary);
   exactly one `POWER_RETURN` event with the outage duration is logged.
3. **Shutdown:** in `BATTERY`, when the bus voltage stayed below `shutdown_v` for K consecutive samples, the guard logs
   `LOW_BATTERY_SHUTDOWN` (with voltage), then calls the injected shutdown function exactly once. In `MAINS`
   a low voltage never triggers a shutdown (charging voltage drop, glitch).
4. **Read errors:** I²C read failures never trigger a state change or shutdown by themselves; E consecutive failures
   (default 10) log one `SENSOR_ERROR` and keep the previous state; recovery logs `SENSOR_OK`.
5. **Implausible readings** (bus voltage outside 0–12 V, current outside ±3.2 A) are discarded like read errors.
6. **Dry run:** with `--dry-run` the shutdown function is never called, only logged.
7. **Event log:** each event is one line `YYYY-MM-DD HH:MM:SS KIND key=value ...` with `time_synced=yes|no`
   (from `timedatectl show -p NTPSynchronized`, injected in tests). Lines are flushed and fsynced per event; no
   per-sample writes except an optional low-rate heartbeat (default every 60 s, configurable, used in criterion 8).
8. **Unclean-boot detection:** at start-up the guard compares the last heartbeat/event of the previous run with a
   clean-shutdown marker; if the previous run did not end with `LOW_BATTERY_SHUTDOWN` or a marker written by the
   systemd stop path, it logs `UNCLEAN_BOOT last_heartbeat="..."`. Tested with fake log files.
9. **Config:** thresholds (`shutdown_v`, N, M, K, E, current/voltage conditions) come from a config file with
   documented defaults; invalid config is rejected with an error at start (tested).
10. **Service:** a systemd unit starts the guard after boot, restarts it on failure, and writes the clean-shutdown
    marker on stop. `systemd-analyze verify` passes (see issue 01).

## Decisions

- The "on battery" condition is **not** hard-coded to a current threshold until issue 02 explains the −0.02 A reading.
  Provisional default: `current < 0` for N samples **and** `|current| > 10 mA`; replace after issue 02.
  The guard config makes this an explicit pair of parameters.
- `shutdown_v` is a measured value (from the discharge run in issue 02), above the HAT's own cell cut-off
  (not stated on the vendor wiki; see `docs/UPS-HAT-REFERENCE.md`), with
  time for a clean shutdown. Provisional default for development only: 6.6 V (2S pack; **to be replaced by data**).
- Shutdown via `systemctl poweroff` through the injected function; the adapter is the only place that calls it.
- Service and script keep the existing names `undervolt-guard.service` / `/usr/local/bin/undervolt-guard.sh`
  (owner, #3); the script is a thin wrapper, and the logic is the tested Python package.
- Deployment = rsync to `~/powermonitor` by CI on itaka; installing to `/usr/local/bin` and `/etc/systemd/system`
  stays a USER ACTION (sudo needs a password on aletheia).
- The provisional "on battery" condition is `current < battery_below_ma` (-10 mA as read; since the shunt correction -100 mA real, `shunt_ohm = 0.01`), and "mains" is
  `current > mains_above_ma` (-2 mA, now -20 mA real). The gap between them is the hysteresis.
- Sign convention `current < 0` = running on battery is confirmed by both the vendor wiki and our measurements.
  Only the magnitude threshold is open.
- Sampling interval 2 s default (configurable). Python, minimal dependencies, runs as a systemd service on aletheia.
- Event kinds are English here (`POWER_LOSS`, `POWER_RETURN`, ...); mapping to the legacy German BLE kinds is documented, not forced.

## Non-goals

- Remote alerting, web UI, RTC support (possible follow-up; the `time_synced` flag is the mitigation), Wi-Fi recovery.
- Estimating remaining runtime or percent charge.
- Controlling the HAT (no writes to INA219 beyond what the reader needs).

## USER ACTION

- Install via the deployment chain, run with `--dry-run` for a day, pull the charger once and compare the log with
  reality; only then enable real shutdown.
