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

## Findings on the real link (2026-12-15, after the deploy)

Measured with 100 test broadcasts per minute from itaka and wlan0's receive counter; healthy is ~110-140 per
100 sent (other hosts' broadcasts count too). Times are local; the basement access point changes the group key at
`:x6:05` every 10 min.

- **Original stick (RTL8188EUS, `rtl8xxxu`), power save on:** 0 broadcasts 11:01-11:05; `WIFI_DEAF silent_s=310`
  at 11:06:38 (`signal_dbm=-81`, `disc_crypt=0`, `rekey_ago_s=34`, `ping=ok`); the re-activation (`ok=yes`,
  7 s) brought broadcasts back at once (119-134 per minute).
- **Second stick (RTL8192CU, `rtl8192cu`):** -68 to -72 dBm, but the access point dropped it three times for
  inactivity (reason 4) within a minute, then it saw no network at all. Not usable.
- **Original stick, power save off** (`802-11-wireless.powersave disable`): healthy 12:08-12:15; **deaf from
  about 20 s after the 12:16:05 rekey**; `WIFI_DEAF` 12:21:41 (`signal_dbm=-73`, `disc_crypt=0`,
  `missed_beacon=0`), re-activation `ok=yes` 12:21:48; then healthy through the rekeys at 12:26 and 12:36 and on
  until 15:16 (periodic `WIFI_DIAG` every 10 min, 770-860 broadcasts each).
- **Second deaf episode** right after the **15:16:05** rekey; `WIFI_DEAF` 15:21:22. This time the re-activation
  **left the stick hung**: authentication to both access points timed out, a scan showed no network at all, and
  the watchdog's retries logged `visible=0`. Only unplugging the stick (15:24) helped; it reconnected at once.
- So: power save is not the cause. Deafness starts right after a group rekey, but only after some of them (2 of
  ~20 today), and the signal and the driver's crypt counters look normal. The rekey hypothesis stands; the stick
  or its driver is the prime suspect, not the access point (same pattern with the earlier home access point).
- **False alarms from the cable:** with Ethernet plugged in, aletheia answers ARP for its Wi-Fi address on eth0
  too, and the router then sometimes sends the replies to eth0. A ping bound to wlan0 then fails although the
  link is fine. Counted on aletheia: rounds of 40 pings over wlan0 with 0 replies had +55 packets on eth0 and +2
  on wlan0; a round with 40 replies had +12 / +42. This caused the `WIFI_NO_TRAFFIC` re-activations at 14:57,
  15:07 and 15:14, and early measurements over a repeater that looked like outages. Fixed by AC7.
- **Address conflict:** at the 15:14 re-activation DHCP offered the old address again, NetworkManager's duplicate
  address detection found another device answering for it (a mesh node that answers ARP for the clients behind
  it), and aletheia took a new address. Pin aletheia's Wi-Fi address in the router's DHCP settings.
- **Repeater:** at 15:29 aletheia moved to a repeater of the home network (profile bound to the repeater,
  priority 10; basement profile priority 5). At about -17 dBm (repeater right next to it) and later at -59 dBm,
  broadcasts arrive normally and pings over Wi-Fi take 6-37 ms when the reply comes back over Wi-Fi. When the
  repeater was unplugged, NetworkManager fell back to the basement profile within a second; it does not switch
  back on its own while that link works.
- **30 h on the repeater without the cable (2026-12-15 17:02 to 2026-12-16 23:17):** no `WIFI_DEAF`, no
  `WIFI_NO_TRAFFIC`, no `WIFI_DOWN`, no re-activation; every periodic `WIFI_DIAG` had `ping=ok`, -57 to -60 dBm
  and 180-620 broadcasts per 10 min (so `deaf_after_s` = 300 s leaves a wide margin even in the quietest hour).
  Reachable from the LAN at the end. So the deafness belongs to this stick together with the basement access
  point, not to the stick alone.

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
7. **No router ping while a cable has a link:** while another physical, non-wireless interface has carrier, the
   router ping is skipped (`WIFI_PING_SKIPPED wired=<if> reason=wired_link` once, `WIFI_PING_RESUMED` when it is
   gone), failures counted before do not count afterwards, and `WIFI_DIAG` says `ping=skipped`. The broadcast
   check keeps running. Test `test_ac7_*`.

## Decisions

- Passive broadcast counting instead of an active probe: nothing needs to run on another host.
- Re-activation of the current profile (not a driver reload, not a reboot); one per finding, at most every 5 min.
- The periodic `WIFI_DIAG` is for the test phase; later `--diag-every-s 0`.
- With a cable plugged in the router ping is skipped rather than fixed with ARP settings (`arp_ignore`,
  `arp_announce`): that would be a network change on the host, and the cable is only there for analysis.

## Non-goals

- Fixing the driver or the access point's rekey interval; swapping the stick (decided after the data is in).

## Status

**Closed 2026-12-16.** Deployed 2026-12-15 11:01; the deaf check works on the real link (four findings on the
basement access point, three re-activations restored broadcasts, one left the stick hung). AC7 (no router ping
while a cable has a link) added the same day after the cable artefact. Then 30 h on the repeater without a
single finding. The real counter was also checked on aletheia without root in an isolated network namespace
(`unshare -rn`, veth pair): 50 of 50 broadcasts counted; of 50 unicasts exactly 1 (the ARP request).

**Left open, as separate work if it comes back:** a USB reset by the watchdog for a hung stick (no network
visible); another chipset; Wi-Fi findings in the uploaded cloud log (today only in the journal on aletheia).
