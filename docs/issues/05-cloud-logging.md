# 05 — Logging on the cloud, small log

GitHub: #5 (owner). Builds on the guard of issue 03.

## Goal

- Keep the log small.
- Keep the log on the cloud (`cloud.orthos.selfhost.eu`, user `aletheia`, folder `voltage-log`), not on aletheia's SD card.

## Acceptance criteria

1. Only changed values are logged: a `READING` line when the bus voltage moved ≥ 0.1 V or the current moved ≥ 0.5 mA
   since the last logged value. Events (required actions such as `LOW_BATTERY_SHUTDOWN`, and status changes such as
   `POWER_LOSS` / `POWER_RETURN`) are always logged. A signal forces a `STATUS` line with the current values
   (`kill -USR1`, via `sudo systemctl kill -s USR1 undervolt-guard.service` or `make status-now`).
2. The log goes to `cloud.orthos.selfhost.eu`, user `aletheia`, folder `voltage-log`, one file per day
   (`YYYY-MM-DD.log`). The app password comes from `$APP_PASSWORD` (USER ACTION) and is never in the repo.

## Decisions

- **Nextcloud over WebDAV** (`/remote.php/dav/files/aletheia/voltage-log/`), Python `urllib`, no new packages.
  WebDAV has no append, so a day file is uploaded whole (PUT) when it grew. That's a few KB per day.
- **Local day files are a buffer, not the log.** During a mains outage the router is most likely down too, so lines
  are written to `/var/log/powermonitor/YYYY-MM-DD.log` first. They are uploaded right after every event and at least
  every 5 min, and deleted 7 days after a complete upload (`keep_days`). Nothing is lost while the network is down.
- **Upload in a background thread** of the guard, with a 20 s HTTP timeout. A slow or dead network never delays the guard.
  Upload failures go to the journal (once per failure streak), not into the log.
- **HEARTBEAT is no longer logged.** It overwrites one line in `/var/lib/powermonitor/alive` (with `boot_id`). `STOP` and
  `LOW_BATTERY_SHUTDOWN` are written there too, so unclean-end detection (issue 03 AC8) works without heartbeats in the log.
- **The first sample of an outage gives a `READING`** (it is a real change); `POWER_LOSS` follows after N samples.
- **Password:** `APP_PASSWORD` from the environment, else from `/etc/powermonitor/cloud.env` (root, mode 600, line
  `APP_PASSWORD=...`, or two lines: login name, app password). The guard reads the file itself, so the installed unit does not need to change.
  Without a password the upload is off, the guard logs locally and says so in the journal and in `START ... cloud=off`.
- The thresholds (`reading_v_step`, `reading_ma_step`) and the cloud settings are in `deploy/aletheia/guard.toml`.
- `--log FILE` (used by the installed wrapper of issue 03) still works and means "the directory of FILE".

## Non-goals

- Live streaming / dashboards; syncing back from the cloud; uploading the old `guard.log` (stays on aletheia).
- Encrypting the log at rest on the cloud.

## USER ACTION (Eduard)

See `docs/DEVELOPMENT.md` ("USER ACTION 4: cloud logging"): create the app password for user `aletheia`, write it to
`/etc/powermonitor/cloud.env`, install the updated wrapper, and extend the sudoers rule for `make status-now`.

## Status (2026-12-10)

Done in code: `tests/test_cloud_log.py` (`test_ac1_*`, `test_ac2_*`). Smoke run of the service on itaka with a fake bus:
READING, STATUS on SIGUSR1, STOP, alive file.

On aletheia since 2026-12-10 19:18:47: `START ... cloud=on`; `voltage-log/2026-12-10.log` is on Nextcloud (HTTP 200).
Network down and catch-up seen on 2026-12-11: Wi-Fi lost at 08:00, `cloud upload failing` at 08:01:54, lines kept
locally, `cloud upload works again` at 09:10:53 after Ethernet was plugged in (details in issue 04).
