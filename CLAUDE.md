# CLAUDE.md — project conventions

Project: **powermonitor** (formerly "netzwaechter") — power-outage logging for a Raspberry Pi ("aletheia") with a UPS HAT,
plus an optional BLE watcher chain (Arduino Nano 33 BLE -> Raspberry Pi 4 "tiwaz").
Read `docs/STATE.md` first, then `docs/UPS-HAT-REFERENCE.md` (vendor facts), `docs/DEVELOPMENT.md` and `docs/issues/`.
Current focus: **aletheia + UPS HAT** (issues 02, 03). Parked: issue 01 (scaffolding/deploy, branch
`parked/issue-01-scaffolding-deploy`), the Nano / BLE chain and tiwaz (`docs/issues/parked-ble-watcher-integration.md`). Do not work on them unless asked.

## Working rules

- Owner (Eduard); **code, docs, commit messages and issues are in English**.
- Answers: concise, direct, with copy-pasteable commands.
- **Every requirement is covered by an exact test.** A requirement without a test is not done.
  Name tests after the acceptance criterion they cover (e.g. `test_ac3_...`) so the mapping is greppable.
- **Separate logic from hardware.** Decision logic is pure functions/classes (time and I/O injected),
  tested with `pytest` on a normal machine. Hardware access (I²C, BLE, systemd, shutdown) lives in thin adapters.
- Issues are written with the sections **Goal / Acceptance criteria / Decisions / Non-goals**.
- **GitHub issues are the tracker, `docs/issues/` holds the details.** Every new piece of work gets a GitHub issue
  (number, short description, open/closed). Its spec, findings and status go to `docs/issues/NN-<slug>.md` with the
  same number NN; the doc names `GitHub: #NN`, the issue links the doc. Commits say `Refs #NN`, close with `Closes #NN`.
  Older docs without a GitHub issue (01, 02, 04, parked BLE) get one when they are picked up again.
- Steps that need the physical hardware are marked **USER ACTION**. Do not pretend to have run them.
  Say clearly what was verified (tests, dry runs) and what was not (on-device behaviour).
- **Never run `poweroff`, `reboot`, firewall or network changes on a live host without asking.**
  Anything that shuts down is guarded by `--dry-run` and tested through an injected shutdown function.
- Target constraints: `aletheia` is a Raspberry Pi 1 B+ (armv6l, 512 MB, slow SD card, no RTC), Raspberry Pi OS Lite
  32-bit (Trixie, Python 3.13). Keep dependencies minimal, avoid chatty SD-card writes, flush/fsync event lines.
- Do not invent measurements. Thresholds that depend on measurements are configuration with a provisional default,
  clearly marked in code and docs, until real data replaces them.
