# powermonitor

Logs mains power outages on a Raspberry Pi 1 B+ ("aletheia") with a Waveshare UPS HAT, and shuts it down cleanly
before the battery is empty. There is also an optional BLE witness chain (Arduino Nano 33 BLE -> Raspberry Pi 4 "tiwaz").

Start with `CLAUDE.md`, then `docs/STATE.md`, `docs/UPS-HAT-REFERENCE.md` and `docs/issues/`.

| Path | Content |
|---|---|
| `tiwaz/` | BLE outage logger `powermonitor_ble.py`, its 25 tests, systemd unit (runs on tiwaz) |
| `nano/powermonitor/` | Nano 33 BLE sketch (parked, see `docs/issues/parked-ble-watcher-integration.md`) |
| `docs/` | state, vendor reference, issues |
| `docs/WIFI-WATCHDOG.md` | aletheia's Wi-Fi watchdog: what it does, log lines, how to operate it |

The project was called "netzwaechter" until 2026-12-10.
`vendor/waveshare/INA219.py`, the unmodified vendor script, still has to be copied in from aletheia (issue 01).

Run the tests: `python3 -m pytest -q` (needs pytest).

Development, CI and deployment: `docs/DEVELOPMENT.md` (`make test`, `make lint`, `make deploy`).

aletheia / UPS HAT tools (issue 02): `src/powermonitor/` (INA219 reader, probe, analysis), `bin/ups-probe`,
`bin/ups-analyze`; measurements in `docs/HAT-MEASUREMENTS.md`.
