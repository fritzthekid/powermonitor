# Development and deployment (aletheia)

CI and deployment follow the pattern of fb-slideshow: a self-hosted GitHub Actions runner on **itaka** (home LAN)
runs the tests on every push and, on `main`, deploys the code to aletheia over ssh.

| Command | What it does | Needs |
|---|---|---|
| `make test` | all unit tests, with Python 3.13.5 as on aletheia (venv `.venv-ci` via uv) | — |
| `make hooks` | once per clone: activates `.githooks/pre-commit` (refuses `.claude/`, `bck/`, `*.env`, app passwords and MAC addresses/BSSIDs; runs lint + tests on the staged files; bypass with `git commit --no-verify`) | — |
| `make lint` | ruff check + format check, `systemd-analyze verify` on `deploy/**/*.service` | — |
| `make deploy` | rsync `src/ bin/ deploy/aletheia/` to `aletheia:~/powermonitor` (user files only, no sudo) | ssh |
| `make check-aletheia` | on aletheia: import the code, validate `guard.toml`, compare the installed script/unit with the repo copies | ssh |
| `make restart` | `sudo -n systemctl restart undervolt-guard.service` (warns if the sudoers rule is missing) | sudoers rule |
| `make status` | service status, alive file, last lines of today's log `/var/log/powermonitor/YYYY-MM-DD.log` | ssh |
| `make status-now` | the guard logs a `STATUS` line now (SIGUSR1) and uploads | sudoers rule |
| `make ci` | test + deploy + check-aletheia + restart | |

CI (`.github/workflows/ci.yml`): `make test lint` on every push; on `main` also deploy, check, restart and status.
There is no `pull_request` trigger because the repo is public and forks must never run on itaka.

## ssh access to aletheia (itaka, also used by the CI runner)

The runner on itaka runs as the owner's user, so `make` and the CI use the `aletheia` alias from
`~/.ssh/config`. aletheia is reached over **Wi-Fi only**, as in production (no Ethernet there); its Wi-Fi address
is pinned in the router's DHCP settings. A lost first packet (the address is resolved through a mesh node) is
covered by ssh's own retries; the Makefile adds `ConnectTimeout=20 ConnectionAttempts=3`.

```
Host aletheia
    HostName <aletheia's Wi-Fi address>
    HostKeyAlias aletheia
    ConnectTimeout 20
    ConnectionAttempts 3
```

For analysis with a cable plugged in: `ssh -o HostName=<Ethernet address> aletheia` (same host key through
`HostKeyAlias`). Note: with the cable in, aletheia also answers for its Wi-Fi address on the cable, so a reply
from the Wi-Fi address then says nothing about Wi-Fi (`docs/issues/08-wifi-deaf-to-broadcasts.md`).

## What runs where on aletheia

```
/etc/systemd/system/undervolt-guard.service   installed by hand (USER ACTION), runs:
/usr/local/bin/undervolt-guard.sh             installed by hand (USER ACTION), starts:
~/powermonitor/src/powermonitor/guard_service.py   copied by make deploy (CI)
~/powermonitor/deploy/aletheia/guard.toml          thresholds, dry_run (copied by make deploy)
/var/log/powermonitor/YYYY-MM-DD.log               day files: buffer for the cloud (issue #5), deleted 7 days after upload
/var/lib/powermonitor/alive                        last HEARTBEAT / STOP (unclean-end detection)
/etc/powermonitor/cloud.env                        APP_PASSWORD=... for Nextcloud (root, 600; USER ACTION)
Nextcloud: aletheia / voltage-log/YYYY-MM-DD.log   the log (issue #5)
```

The old `/var/log/powermonitor/guard.log` (issue 03) is no longer written. Delete it whenever you like.

The service runs as root (I²C and poweroff). It runs code from `~/powermonitor`, which `eduard` can write to; this is
acceptable because `eduard` already has sudo. Code changes reach the guard after `make restart`.

## USER ACTION 1: move the runner from fb-slideshow to powermonitor (on itaka)

The runner is registered to `fritzthekid/richards-show` (= fb-slideshow). Claude Code was not allowed to change it.

```
cd ~/.actions-runner
systemctl --user stop actions-runner.service
./config.sh remove --token "$(gh api -X POST repos/fritzthekid/fb-slideshow/actions/runners/remove-token --jq .token)"
./config.sh --unattended --url https://github.com/fritzthekid/powermonitor --name itaka --labels itaka --replace \
  --token "$(gh api -X POST repos/fritzthekid/powermonitor/actions/runners/registration-token --jq .token)"
systemctl --user start actions-runner.service
gh api repos/fritzthekid/powermonitor/actions/runners --jq '.runners[] | [.name, .status] | @tsv'
```

Optionally fix the description in `~/.config/systemd/user/actions-runner.service` (`fritzthekid/richards-show` → `powermonitor`).

## USER ACTION 2: install the guard on aletheia (replaces the old vcgencmd guard)

The old `undervolt-guard.sh` watched `vcgencmd get_throttled`. That flag never fires behind the HAT's regulated 5 V,
so it could not see an outage. The new one reads the INA219 and starts in **dry-run** mode (`dry_run = true`).

```
make deploy
ssh -t aletheia 'sudo cp /usr/local/bin/undervolt-guard.sh /usr/local/bin/undervolt-guard.sh.old &&
  sudo install -m 755 powermonitor/deploy/aletheia/undervolt-guard.sh /usr/local/bin/ &&
  sudo install -m 644 powermonitor/deploy/aletheia/undervolt-guard.service /etc/systemd/system/ &&
  sudo systemctl daemon-reload && sudo systemctl restart undervolt-guard.service'
make check-aletheia status
```

Optional, so that CI can restart the guard after a deploy (only this one command, no password):

```
ssh -t aletheia 'echo "eduard ALL=(root) NOPASSWD: /usr/bin/systemctl restart undervolt-guard.service" |
  sudo tee /etc/sudoers.d/powermonitor-guard >/dev/null && sudo chmod 440 /etc/sudoers.d/powermonitor-guard &&
  sudo visudo -cf /etc/sudoers.d/powermonitor-guard'
```

## USER ACTION 3: dry-run day, then real shutdown (done 2026-12-11: `dry_run = false`)

1. Leave the guard in dry-run for a day. Pull the charger once (60 s) and compare
   `ssh aletheia tail -20 /var/log/powermonitor/guard.log` with what you did and when.
2. After issue 02's discharge run, replace the PROVISIONAL values in `deploy/aletheia/guard.toml`
   (`battery_below_ma`, `mains_above_ma`, `shutdown_v`), then set `dry_run = false`, via a commit to `main` (CI deploys it).

## USER ACTION 4: cloud logging (issue #5)

1. In Nextcloud (`cloud.orthos.selfhost.eu`) as user `aletheia`: Settings → Security → create an app password.
2. Store it on aletheia (it asks for your sudo password, then reads the app password without echoing it):
   ```
   ssh -t aletheia 'sudo install -d -m 700 /etc/powermonitor && read -rsp "app password: " pw && echo &&
     printf "APP_PASSWORD=%s\n" "$pw" | sudo tee /etc/powermonitor/cloud.env >/dev/null &&
     sudo chmod 600 /etc/powermonitor/cloud.env'
   ```
3. Install the updated wrapper. `make check-aletheia` warns until you do; the old one keeps working meanwhile:
   ```
   ssh -t aletheia 'sudo install -m 755 powermonitor/deploy/aletheia/undervolt-guard.sh /usr/local/bin/ &&
     sudo systemctl restart undervolt-guard.service'
   ```
4. Optional, for `make status-now`: allow the signal in the same sudoers file:
   ```
   ssh -t aletheia 'echo "eduard ALL=(root) NOPASSWD: /usr/bin/systemctl kill -s USR1 undervolt-guard.service" |
     sudo tee -a /etc/sudoers.d/powermonitor-guard >/dev/null && sudo visudo -cf /etc/sudoers.d/powermonitor-guard'
   ```
   The file may also hold two lines, login name then app password, as Nextcloud shows them.
5. Check: `make status` shows `START ... cloud=on`; in Nextcloud, `voltage-log/` has today's file.

## USER ACTION 5: Wi-Fi watchdog (issue #6 AC1)

What it does and how to operate it: `docs/WIFI-WATCHDOG.md`.

After CI has deployed it (merge to `main`), install the wrapper and the unit once, enable it, and allow CI to
restart it (same sudoers file as the guard):
```
ssh -t aletheia 'cd powermonitor/deploy/aletheia &&
  sudo install -m 755 wifi-watchdog.sh /usr/local/bin/ &&
  sudo install -m 644 wifi-watchdog.service /etc/systemd/system/ &&
  sudo systemctl daemon-reload && sudo systemctl enable --now wifi-watchdog.service &&
  echo "eduard ALL=(root) NOPASSWD: /usr/bin/systemctl restart wifi-watchdog.service" |
    sudo tee -a /etc/sudoers.d/powermonitor-guard >/dev/null && sudo visudo -cf /etc/sudoers.d/powermonitor-guard'
```
Check: `journalctl -u wifi-watchdog -f` shows `START device=wlan0 ...`; when Wi-Fi is down: `WIFI_DOWN`, after 45 s
`WIFI_RECONNECT`, `WIFI_RECONNECT_RESULT ok=yes`, `WIFI_UP down_s=...`. `make check-aletheia` warns until installed.
Undo: `sudo systemctl disable --now wifi-watchdog.service`.

The guard, `ups-probe` and the old `ups_hat_log.py` may run at the same time. They all write the same calibration
values to the INA219, so they don't disturb each other.
