# 07 — Wi-Fi watchdog: look around before reconnecting, full round after an hour

GitHub: #7. Opened 2026-12-14. Builds on issue #6 (AC1, the watchdog). Feature description: `docs/WIFI-WATCHDOG.md`.

## Goal

- When Wi-Fi drops, the watchdog looks at what is actually there before it tries, and says so in the journal.
- If a reconnect through NetworkManager's own choice fails, the other visible known networks get a chance.
- If Wi-Fi is still down after an hour, every known Wi-Fi profile is tried, visible or not, and again every hour.

## Acceptance criteria

1. **Scan before each attempt:** each attempt starts with a fresh scan (`nmcli device wifi list ifname wlan0
   --rescan yes`) and logs `WIFI_SCAN visible=<networks> known="<profile>:<signal>/ch<channel>|-,..."` for every known
   Wi-Fi profile. Test `test_ac1_*` in `tests/test_wifi_scan_and_full_round.py`.
2. **Nothing known visible, no attempt:** then no connect command runs; the result line says
   `ok=no detail="no known network visible"`. Test `test_ac2_*`.
3. **Normal round:** first `nmcli device connect wlan0` (NM picks the profile); if that fails, `nmcli connection up
   id <profile> ifname wlan0` for each *visible* known profile, strongest signal first, until one works. One
   `WIFI_RECONNECT_RESULT via="<device|profile>"` per try. Test `test_ac3_*`.
4. **Full round:** once Wi-Fi has been down for `full_after_s` (default 3600 s), the next attempt is a full round, and
   again every `full_every_s` (3600 s) while it stays down: `connection up` for **all** known Wi-Fi profiles, highest
   `autoconnect-priority` first, then visible and stronger first, until one works. It takes the place of one normal
   attempt; the normal attempts every 120 s go on in between. `WIFI_RECONNECT round=normal|full`. Settings are
   validated and are command-line options (`--full-after-s`, `--full-every-s`). Test `test_ac4_*`.
5. **Dry run:** scans and logs `WIFI_SCAN`, then `WIFI_RECONNECT_RESULT ok=no detail="dry run, would try: ..."`;
   never connects. Test `test_ac5_*`.
6. **Adapters:** exact nmcli commands, every connect bound to `wlan0` (`ifname`); profile list skips non-Wi-Fi types;
   terse output with escaped `:` in names and SSIDs is parsed; a failing nmcli gives an empty result, not a crash.
   Test `test_ac6_*`.

## Decisions

- Only **known** profiles are tried; the watchdog never creates or changes profiles and never stores passwords.
  A profile without a saved password (`--ask`) cannot connect unattended and shows up as `ok=no`.
- The full round includes profiles the scan did not show: hidden SSIDs, or a scan that missed a weak network.
- The full round uses the slot of the next normal attempt, so it starts at most `retry_s` after the hour.
- Still no driver reload, no reboot, no other interfaces (issue #6 AC1 rules stay).

## Non-goals

- Picking networks by anything but priority and signal (no roaming logic, no BSSID pinning).
- Unknown open networks.

## Status

**Done in code 2026-12-14** (`src/powermonitor/wifi_watchdog.py`: `plan`, `attempt`, `scan_summary`, adapters
`wifi_profiles`, `scan`, `connection_up`). Checked on aletheia, read-only (temporary copy, dry run, Wi-Fi up): both
profiles found (1.4 s), scan 2.6 s, `WIFI_SCAN` summary and the dry-run plans for a normal and a full round correct.
The scan listed only one access point: the second one with the same SSID is only visible from another spot
(owner, 2026-12-14); a second source is planned in the basement, where aletheia may move.
**Caveat for that move:** the home profile is bound to one access point's BSSID (set 2026-12-05/06 against roaming
to the weak AP). The scan matches by SSID, so at a spot where only the other access point is visible it shows the
profile as visible, but neither `device connect` nor the full round can use that access point. Before the move,
either remove the binding or add a second profile bound to the other access point (USER ACTION).
**Not yet verified:** a real drop handled by the new rounds.
