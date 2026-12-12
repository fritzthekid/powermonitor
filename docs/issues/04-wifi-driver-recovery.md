# 04 — (optional, low priority) Wi-Fi recovery on aletheia

**Superseded in part by issue 06** (2026-12-12): NetworkManager reconnect first, driver reload only as fallback.

Wi-Fi is convenient, not required: the logs can be read over cable or serial. Do this only after 01–03.

## Goal

When the USB Wi-Fi stick hangs (Edimax EW-7811Un, driver `rtl8192cu`), recover it automatically without affecting the
power guard.

## Acceptance criteria

1. A watchdog decides "Wi-Fi is down" only after F consecutive failed gateway pings (default F=3, 60 s apart), and
   not at all while the interface is administratively down or no default route is expected. Pure logic, tested with
   injected ping results and time.
2. On "down" it logs `WIFI_RECOVER`, reloads the driver (`modprobe -r rtl8192cu`, wait, `modprobe rtl8192cu`),
   waits, then asks NetworkManager to reconnect the configured connection. The commands go through an injected
   executor; tests assert the exact command sequence and that it runs at most once per cool-down interval
   (default 10 min).
3. The watchdog never touches `eth0`, the firewall or other connections, and never reboots.
4. It runs as a separate systemd unit; the power guard (issue 03) does not depend on it and keeps running when it fails.
5. Recovery attempts and results are logged with the same event line format.

## Decisions

- Connection name and gateway discovery are configuration, not hard-coded (`ubnt.Box` is the current profile).
- A different stick is the real fix; this issue is only the software mitigation.

## Non-goals

- Pinning to a BSSID, changing AP settings, roaming tuning, replacing NetworkManager.

## Findings (2026-12-11)

Wi-Fi was dead in the morning of 2026-12-11. From the journal of that boot (2026-12-10 20:11 → 2026-12-11 11:17):

| Time | What happened |
|---|---|
| 12-11 01:55:27 | `wlan0: CTRL-EVENT-DISCONNECTED reason=4 locally_generated=1` (inactivity), then NM `activated -> failed (ssid-not-found)`. Reconnected by itself; no upload error. |
| 07:59:33 | Same disconnect again, `ssid-not-found`. |
| 08:00:02 | Reconnect attempt: `need-auth -> failed (reason 'no-secrets')`. **NetworkManager stopped retrying**; wlan0 stayed down. |
| 08:01:54 | Guard: `cloud upload failing ... Temporary failure in name resolution` (lines stay local). |
| 09:08:23 | Owner plugged in Ethernet (`eth0: Link is Up`). |
| 09:10:53 | Guard: `cloud upload works again` (buffered lines uploaded; issue #5). |

Interpretation:
- Not a driver hang: the stick (Edimax EW-7811Un, RTL8188CUS, driver `rtl8192cu`) stayed present; the access point
  was not seen for a while (`ssid-not-found`), and after a `no-secrets` failure NetworkManager gave up for good.
- So the first fix is "always reconnect", not a driver reload.

Mitigation applied by the owner (2026-12-11, on aletheia, not in the repo): the Wi-Fi profiles have
`connection.autoconnect = yes` and `connection.autoconnect-retries = 0` (retry forever). Ethernet is still plugged in.

Consequences for this issue:
- AC2 order: first make sure NetworkManager is still trying (`nmcli connection up <profile>`); a driver reload only if
  that does not bring the link back.
- The production site has a different access point: a separate NM profile, also with `autoconnect-retries = 0`.
  The profile name stays configuration (see Decisions); the guard does not depend on Wi-Fi.
- To verify the mitigation: the next `ssid-not-found` / `no-secrets` in the journal should be followed by a reconnect
  without manual action (`journalctl -u NetworkManager | grep wlan0`).
