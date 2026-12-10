# Development

Needs Python ≥ 3.11, `make`, `rsync`, `ssh`. Optional: `systemd-analyze` for the unit check.
The first `make test` / `make lint` creates `.venv/` and installs the dev tools (pytest, ruff) into it.

| Command | What it does | Hardware? |
|---|---|---|
| `make test` | all unit tests; no Bluetooth, I²C or root needed | no |
| `make lint` | `ruff check`, `ruff format --check`, `systemd-analyze verify` on every `deploy/**/*.service` (skipped with a message if the tool is missing) | no |
| `make format` | apply ruff formatting and fixes | no |
| `make deploy HOST=tiwaz DRY_RUN=1` | show what a deploy would do; changes nothing (reads the remote state over ssh) | ssh access |
| `make deploy HOST=tiwaz` | deploy (also `HOST=aletheia`) | **USER ACTION** |
| `make rollback HOST=tiwaz` | go back to the previous release | **USER ACTION** |

CI (GitHub Actions) runs `make test lint` only. It never deploys.

## Layout

```
src/powermonitor/          hardware-free logic (ble.py: BLE logger state machine)
src/powermonitor/adapters/ thin hardware code (ble_scan.py: bleak scanner)
tests/                     pytest; test names carry the acceptance criterion (test_acN_...)
deploy/hosts.toml          per host: base directory, files to copy, units and what restarts them
deploy/<host>/*.service    systemd units
deploy/deploytool.py       deploy/rollback planner and executor
nano/                      Arduino sketch (parked, issue 05)
vendor/waveshare/          unmodified vendor script, reference only
docs/                      state, vendor reference, issues
```

## How deployment works

Host names are ssh aliases (`aletheia`, `tiwaz`), resolved via `~/.ssh/config` or `/etc/hosts`. The repo holds no addresses.

On the host, under `base` (`/home/eduard/powermonitor`):

```
releases/<id>/    <id> = hash of the release content; contains the files plus MANIFEST
current  -> releases/<id>
previous -> releases/<id>
```

A deploy:
1. reads the remote state (read-only, also in dry-run mode),
2. does **nothing** if `current` already has the same content (idempotent),
3. otherwise copies the release with rsync, moves `previous` and then `current` (atomic symlink swap),
4. installs changed units into `/etc/systemd/system`, runs `daemon-reload` if needed, enables new units,
5. restarts only the units whose unit file or `depends` files changed,
6. deletes releases other than `current` and `previous`.

`make rollback` swaps `current` and `previous` and brings the units back to that release.
The tool refuses any command containing `reboot`, `poweroff`, `shutdown`, `nmcli`, `nft` or `iptables`.

`sudo` runs on the host. In a terminal it can ask for a password (`ssh -t`). Without a terminal it needs passwordless sudo.

## USER ACTION: first deploy to tiwaz

The old logger currently runs there as a **systemd user unit** (`~/.config/systemd/user/netzwaechter.service`). It is
disabled and lingering is off, so it would not survive a reboot. Its code and venv are in `~/work/netzwaechter/` and it logs to
`~/work/netzwaechter/netzwaechter.log`. The new unit is a system unit and needs its own venv. Run this in a terminal,
because sudo on tiwaz asks for a password:

```
ssh tiwaz 'python3 -m venv ~/powermonitor/venv && ~/powermonitor/venv/bin/pip install bleak'
make deploy HOST=tiwaz DRY_RUN=1                       # review the plan
ssh tiwaz 'systemctl --user disable --now netzwaechter.service'
make deploy HOST=tiwaz
ssh tiwaz 'systemctl status powermonitor-ble.service; tail /var/log/powermonitor/ble.log'
```

The new log is `/var/log/powermonitor/ble.log` (the line format is unchanged). The old log and `~/work/netzwaechter/` stay
where they are. Delete them yourself once the new service works.

## USER ACTION: aletheia

`make deploy HOST=aletheia` currently only installs the package skeleton (no service yet; the guard follows in issue 03).
Packages needed there for issue 02/03: `sudo apt install python3-smbus i2c-tools`.
