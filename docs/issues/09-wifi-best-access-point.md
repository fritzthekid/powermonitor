# 09 — Wi-Fi watchdog picks the best access point

GitHub: #9. Opened 2026-12-18. Builds on #6/#7 (reconnect, scan, full round) and #8 (health checks).
Feature description: `docs/WIFI-WATCHDOG.md`.

## Background

Until now the access point was chosen by a BSSID binding in the NetworkManager profile, set by hand. After every
move of aletheia or a repeater the binding had to be changed by hand (USER ACTION, sudo), or aletheia stayed on a
far access point:

- 2026-12-15: aletheia in the basement, home profile bound to the upstairs access point; changed by hand to a
  repeater next to aletheia.
- 2026-12-18: aletheia back upstairs. The profile was still bound to the repeater (now at -76 dBm, channel 1), the
  original access point was at -37 dBm. NetworkManager reconnected to the repeater, got **no IPv4 address** (DHCP
  timed out while the repeater was re-establishing its uplink), and still reported "connected" because IPv6
  worked. The watchdog saw nothing wrong: no gateway means no ping verdict, and broadcasts still arrived.
  Fixed by hand (`nmcli connection modify ... bssid`, then `connection up`).

NetworkManager picks an access point only when it activates a profile and then sticks to it; with a binding it
never considers another. `nmcli connection up id <profile> ifname wlan0 ap <BSSID>` connects a profile to one
given access point for this activation only, without changing the profile (checked on aletheia, NM 1.52.1).

## Goal

- On a reconnect the watchdog scans and connects to the strongest access point of a known network itself.
- While connected on a weak access point, it moves to a clearly better one (with hysteresis, no flapping).
- Connected without an IPv4 address counts as a fault and leads to the same reconnect.
- No BSSID binding is needed any more; moving aletheia or a repeater needs no change on the Pi.

## Acceptance criteria

1. **Candidates:** from a scan with BSSIDs, every visible access point whose SSID belongs to a known Wi-Fi profile
   is a candidate (profile, BSSID, signal), strongest first, ties by profile priority. A profile that still has a
   BSSID binding only gets that access point (an explicit binding is respected). Test `test_ac1_*` in
   `tests/test_wifi_best_ap.py`.
2. **Reconnect to the best access point:** a normal round (issue #7) tries the best `max_aps` (3) candidates with
   `nmcli --wait 60 connection up id <profile> ifname wlan0 ap <BSSID>`, strongest first, until one works; only
   then `nmcli device connect wlan0` as a fallback. Nothing known visible: no attempt (as before). The result
   line names the profile and the access point (`via="<profile>" ap=<BSSID>`). The full round (issue #7 AC4) is
   unchanged. Dry run: `would try: <profile>@<BSSID>, ..., device`. Test `test_ac2_*`.
3. **Health findings use it too:** the re-activation after `WIFI_DEAF` / `WIFI_NO_TRAFFIC` (issue #8) is the
   same scan-and-best round, falling back to the current profile without `ap` if no candidate works. Test
   `test_ac3_*`.
4. **Roam while connected:** every `roam_check_s` (120 s) while connected, the cached scan list (`--rescan no`,
   no radio scan) gives the current access point's signal. Only if it is below `roam_below` (50 %) a real scan
   follows. If a candidate is at least `roam_margin` (20 percentage points) stronger on `roam_confirm_n` (2)
   checks in a row (same access point), the watchdog logs `WIFI_ROAM from=<BSSID> from_signal=.. to=<BSSID>
   to_signal=.. profile=".."` and connects to it (`connection up ... ap`). At most one roam per `roam_gap_s`
   (600 s). Dry run: logs, does not connect. `roam_check_s = 0` turns it off. Test `test_ac4_*`.
5. **No IPv4 address:** connected, but no IPv4 address on the device for `noip_after_s` (180 s) →
   `WIFI_NO_IPV4 for_s=..`, a `WIFI_DIAG reason=no_ipv4` and the reconnect of AC3 (deaf_action = reconnect).
   Works with a cable plugged in too (unlike the router ping). Test `test_ac5_*`.
6. **Adapters and settings:** the scan reads `IN-USE,BSSID,SSID,SIGNAL,CHAN` (escaped `:` in BSSIDs and SSIDs);
   profiles also read `802-11-wireless.bssid`; `connection_up` adds `ap <BSSID>` only when given; IPv4 check with
   `ip -4 -o addr show dev wlan0`. Options `--max-aps`, `--roam-check-s`, `--roam-below`, `--roam-margin`,
   `--roam-confirm-n`, `--roam-gap-s`, `--noip-after-s`, validated, shown in the START line. Test `test_ac6_*`.

## Decisions

- Signal first, priority only breaks ties: the user's rule is "grab the best one". Priorities still decide what
  NetworkManager does by itself (autoconnect, the `device connect` fallback) and the full round.
- Roaming uses NM's cached list for the cheap check; a radio scan (~3 s, can disturb the link) only when the
  current signal is already weak. On a good link nothing changes.
- Hysteresis by margin, confirmation and a minimum gap, so two similar access points do not cause flapping
  (that was the reason for the binding).
- An existing binding is respected rather than silently overridden: removing it is a one-time USER ACTION
  (`sudo nmcli connection modify <profile> 802-11-wireless.bssid ""`).
- Signal values are NM's percentages (0-100), as in `WIFI_SCAN`.

## Non-goals

- Changing NetworkManager or wpa_supplicant roaming settings, or the profiles themselves.
- 5 GHz / band steering; a USB reset of a hung stick.

## Status

**Done in code 2026-12-18** (`wifi_watchdog.candidates`, `try_best`, `check_roam`, `src/powermonitor/wifi_roam.py`,
`wifi_health` IPv4 check; tests `tests/test_wifi_best_ap.py`, 32 tests; the issue #7 and #8 tests were adapted to
the new order). The adapters were run read-only on aletheia (temporary copy, no connect): profiles with
priority and BSSID binding, the cached list with BSSID and the in-use access point, the candidates and the IPv4
check came out right. **Not yet verified on the device:** a real reconnect or roam with `ap` (needs the deploy
and the BSSID binding removed: USER ACTION).
