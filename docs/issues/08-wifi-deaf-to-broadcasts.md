# 08 — Wi-Fi "connected" but deaf to broadcasts: detect, diagnose, re-activate

GitHub: #8. Opened 2026-12-15. Builds on #6 and #7 (the watchdog). Feature description: `docs/WIFI-WATCHDOG.md`.

## Findings (2026-12-15, aletheia in the basement on the basement network)

- Overnight nobody could reach aletheia over Wi-Fi: ping and ssh failed, and an `arp-scan` from itaka did not list
  its Wi-Fi address at all. Plugging in Ethernet made it reachable again (over the cable only).
- At the same time aletheia's side looked healthy: NetworkManager "connected", wpa_supplicant renewed the group key
  every 10 min ("Group rekeying completed"), the Nextcloud upload ran without errors (STATUS `upload=ok` at 08:36),
  the watchdog logged no `WIFI_DOWN`.
- **Measured with Ethernet plugged in (10:2x):** 400 UDP broadcasts from itaka arrived on eth0 and **0 on wlan0**;
  wlan0's receive counter did not move at all (not even "dropped"). A ping from aletheia to the router over wlan0
  worked (5/5, the replies arrived on wlan0). So unicast works, broadcast/multicast does not.
- Consequence: ARP and IPv6 neighbour discovery need broadcast/multicast, so nobody in the LAN can find aletheia's
  Wi-Fi address; aletheia's own outbound connections keep working because it asks, and the answer is unicast.
- Right after connecting to this network (02:27) aletheia was reachable over Wi-Fi (ssh at 02:31 worked).
- **Hypothesis (not proven):** after a group-key change the stick/driver (RTL8188EUS, `rtl8xxxu`) cannot decrypt
  group-addressed frames any more (wrong or missing group key in the driver). Fits: works after connecting, fails
  later, unicast unaffected. The access point changes the group key every 10 min.
- A manual reconnect to test this failed: the ssh user may not control NetworkManager ("Not authorized to control
  networking"). The watchdog runs as root and does it (AC4), so its log will show whether a re-activation brings
  broadcasts back and when they stop again (`rekey_ago_s` in `WIFI_DIAG`).
- `iw` is not installed; the diagnostics use `/proc/net/wireless`, nmcli, sysfs counters and the journal.

## Goal

- The watchdog notices when a connected link cannot be reached (deaf to broadcasts, or no traffic at all).
- Each finding is logged with enough detail to find the cause later (signal, counters, time since the last rekey).
- The link is re-activated once per finding, so aletheia becomes reachable again without a cable.

## Acceptance criteria

1. **Deaf:** while connected, no broadcast/multicast on the device for `deaf_after_s` (300 s) → `WIFI_DEAF
   silent_s=...`, a `WIFI_DIAG reason=deaf`, and (deaf_action = reconnect) a re-activation. Broadcasts reset the
   timer; "cannot count" is never read as deaf; a disconnect resets everything; a link that is still deaf after a
   re-activation is found again after another interval; `WIFI_HEARING` when broadcasts come back.
   Test `test_ac1_*` in `tests/test_wifi_health.py`.
2. **No traffic:** a router ping over the device every `ping_every_s` (120 s) while connected; `ping_fail_n` (3)
   failures in a row → `WIFI_NO_TRAFFIC`, diag, re-activation; `WIFI_TRAFFIC_OK` when a ping works again.
   Test `test_ac2_*`.
3. **Diagnostics:** `WIFI_DIAG` with the fields listed in `docs/WIFI-WATCHDOG.md`, on each finding and every
   `diag_every_s` (600 s in the test phase); parsers for `/proc/net/wireless`, the rekey journal, the nmcli list;
   missing tools give `-`, not a crash. Test `test_ac3_*`.
4. **Re-activation in the loop:** `WIFI_RECONNECT round=deaf|no_traffic profile="..."`, then
   `nmcli --wait 60 connection up id <current profile> ifname wlan0`, result line `via="<profile>"`; the dry run logs
   but does not connect; a healthy link only pings and writes the periodic diag. Test `test_ac4_*`.
5. **Broadcast counter:** AF_PACKET socket bound to the device with a classic BPF filter (packet type broadcast or
   multicast); counts only those, drains the backlog on open, returns "unknown" without root and retries; logged
   once as `WIFI_BCAST_UNKNOWN`. Test `test_ac5_*`.
6. **Settings and safety:** command-line options with validation, START line shows them; the module never touches
   other interfaces, the firewall, never reboots and sends nothing but the router ping. Test `test_ac6_*`.

## Decisions

- Passive broadcast counting instead of an active probe: nothing needs to run on another host.
- Re-activation of the current profile (not a driver reload, not a reboot); one per finding, at most every 5 min.
- The periodic `WIFI_DIAG` is for the test phase; later `--diag-every-s 0`.

## Non-goals

- Fixing the driver or the access point's rekey interval; swapping the stick (decided after the data is in).

## Status

**Done in code 2026-12-15** (`src/powermonitor/wifi_health.py`, loop in `wifi_watchdog.check_health`).
The real counter was checked on aletheia without root in an isolated network namespace (`unshare -rn`, veth pair):
50 of 50 broadcasts counted; of 50 unicasts exactly 1 (the ARP request the first one triggers); an unknown
device and a missing root give "unknown". **Not yet verified:** the checks on the real link (needs the deploy).
