# 01 — Project scaffolding, test setup and deployment chain

Owner of this issue: Claude Code (end to end). Read `docs/STATE.md` first.

## Goal

A single repository with a reproducible local test run and a safe, repeatable deployment to the two Raspberry Pis
(`aletheia`, `tiwaz`) over SSH, so that issues 02–05 can be developed test-first without touching live hosts by accident.

## Acceptance criteria

1. `make test` runs all unit tests on a normal Linux machine **without** Bluetooth, I²C or root, and fails on any red test.
   The existing 25 BLE logger tests (now `tests/test_ble.py`) pass unchanged apart from the import line and formatting.
2. `make lint` runs a linter/formatter check (ruff or equivalent) and a unit-file check (`systemd-analyze verify` for
   every `*.service`, skipped with a clear message if the tool is missing).
3. Repository layout separates: `src/powermonitor/` (importable, hardware-free logic), `adapters/` or equivalent thin
   hardware code, `tests/`, `deploy/` (units, config), `nano/` (Arduino sketch, left as is), `vendor/waveshare/INA219.py`
   (unmodified copy, with a note on its known bug and on which vendor demo package it came from, see
   `docs/UPS-HAT-REFERENCE.md`), `docs/`.
4. `make deploy HOST=aletheia` and `make deploy HOST=tiwaz` copy only the files that host needs, install/refresh the
   systemd units, `daemon-reload`, and restart only the affected service. `DRY_RUN=1` prints every action and changes nothing.
5. Deployment is idempotent (running it twice changes nothing the second time) and keeps the previous release so
   `make rollback HOST=...` restores it.
6. Deployment never reboots or powers off a host and never touches network/firewall configuration. A test asserts the
   deploy command list contains none of `reboot`, `poweroff`, `shutdown`, `nmcli`, `nft`, `iptables`.
7. Host names come from `~/.ssh/config` aliases (`aletheia`, `tiwaz`); no addresses or secrets are stored in the repo.
8. A short `docs/DEVELOPMENT.md` explains the commands above and which steps need the real hardware.

## Decisions

- Python 3.13 (what Trixie ships); runtime dependencies kept minimal (`bleak` on tiwaz, `python3-smbus` on aletheia);
  dev tools (pytest, ruff) only in a dev extra.
- Packaging: plain package + `pyproject.toml`; installed on the Pis into a venv (tiwaz) or system Python with apt
  packages (aletheia, armv6l: avoid anything that needs compiling).
- Deployment: `rsync`/`scp` + `ssh` + systemd units, driven by `make`; **no** Ansible, Docker or cloud services unless
  Claude Code argues a concrete benefit in the PR.
- CI (if any, e.g. GitHub Actions) runs only hardware-free tests and lint; it never deploys.
- Keep the German event kind names of the BLE logger for now (`AUSFALL`, `WIEDER_DA`, `NEUSTART`, `MESSUNG`); renaming
  needs its own decision because existing logs use them.

## Non-goals

- Docker/Kubernetes, packaging as .deb, cloud logging, dashboards, alerting by mail/push.
- Automated hardware-in-the-loop tests (hardware checks are documented manual steps).
- Changing the behaviour of the BLE logger (only moving/packaging it).
- Nano build/flash tooling (`make nano-build`, `make nano-flash`). The Nano is parked; this moved to issue 05.

## Status (2026-12-10)

Done in code: AC1–7 and AC8 (`docs/DEVELOPMENT.md`). Each AC has `test_acN_*` tests in `tests/test_deploy.py` and `tests/test_scaffolding.py`.
Verified: `make test` (75 passed, 1 skipped), `make lint`, and `make deploy DRY_RUN=1` against both hosts (read-only state query).
Open (**USER ACTION**): copy `vendor/waveshare/INA219.py` in (its test is skipped until then); create the venv on tiwaz,
retire the old user unit and run the first real deploy (see `docs/DEVELOPMENT.md`); `make deploy HOST=aletheia`.
Not verified: real deploy, rollback and idempotency on a host.
