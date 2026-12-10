# Development and deployment (aletheia)

CI and deployment follow the pattern of fb-slideshow: a self-hosted GitHub Actions runner on **itaka** (home LAN)
runs the tests on every push and, on `main`, deploys the code to aletheia over ssh.

| Command | What it does | Needs |
|---|---|---|
| `make test` | all unit tests, with Python 3.13.5 as on aletheia (venv `.venv-ci` via uv) | — |
| `make lint` | ruff check + format check, `systemd-analyze verify` on `deploy/**/*.service` | — |
| `make deploy` | rsync `src/ bin/ deploy/aletheia/` to `aletheia:~/powermonitor` (user files only, no sudo) | ssh |
| `make check-aletheia` | on aletheia: import the code, validate `guard.toml`, compare the installed script/unit with the repo copies | ssh |
| `make restart` | `sudo -n systemctl restart undervolt-guard.service` (warns if the sudoers rule is missing) | sudoers rule |
| `make status` | service status, last lines of `/var/log/powermonitor/guard.log` | ssh |
| `make ci` | test + deploy + check-aletheia + restart | |

CI (`.github/workflows/ci.yml`): `make test lint` on every push; on `main` also deploy, check, restart and status.
There is no `pull_request` trigger because the repo is public and forks must never run on itaka.

## What runs where on aletheia

```
/etc/systemd/system/undervolt-guard.service   installed by hand (USER ACTION), runs:
/usr/local/bin/undervolt-guard.sh             installed by hand (USER ACTION), starts:
~/powermonitor/src/powermonitor/guard_service.py   copied by make deploy (CI)
~/powermonitor/deploy/aletheia/guard.toml          thresholds, dry_run (copied by make deploy)
/var/log/powermonitor/guard.log                    event log (POWER_LOSS, POWER_RETURN, ...)
```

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

## USER ACTION 3: dry-run day, then real shutdown

1. Leave the guard in dry-run for a day. Pull the charger once (60 s) and compare
   `ssh aletheia tail -20 /var/log/powermonitor/guard.log` with what you did and when.
2. After issue 02's discharge run, replace the PROVISIONAL values in `deploy/aletheia/guard.toml`
   (`battery_below_ma`, `mains_above_ma`, `shutdown_v`), then set `dry_run = false`, via a commit to `main` (CI deploys it).

The guard, `ups-probe` and the old `ups_hat_log.py` may run at the same time. They all write the same calibration
values to the INA219, so they don't disturb each other.
