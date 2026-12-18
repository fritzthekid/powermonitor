# Wi-Fi watchdog (aletheia)

`wifi-watchdog.service` brings aletheia's Wi-Fi back by itself after NetworkManager has given up on it.
Introduced with issue #6 (AC1; analysis in `docs/issues/06-network-and-upload-resilience.md`); scan and full
round added with issue #7 (`docs/issues/07-wifi-watchdog-scan-and-full-round.md`); health checks of a connected
link with issue #8 (`docs/issues/08-wifi-deaf-to-broadcasts.md`); best access point, roaming and the IPv4 check
with issue #9 (`docs/issues/09-wifi-best-access-point.md`).

## Why it is needed

From time to time the access point is not seen for 30–40 s (beacon loss). When it comes back, it first rejects
aletheia's stale association. wpa_supplicant reads that as a wrong password, NetworkManager asks for a new one,
finds nobody to ask on a headless Pi (`no-secrets`) and blocks the profile **for good**. Without help, Wi-Fi stays
down until someone runs `nmcli device connect wlan0`, which works at once. The watchdog runs that command for you.

## How it works

Every **30 s** it reads the NetworkManager state of `wlan0` (`nmcli -t -f GENERAL.STATE device show wlan0`):

| NM state | Meaning | Watchdog does |
|---|---|---|
| 100 | connected | nothing; if it was down before: logs `WIFI_UP` |
| 30–39 | disconnected / NM gave up | logs `WIFI_DOWN`; an attempt once it has been down for **45 s**, then every **120 s** |
| 40–99 | NM is connecting by itself | logs `WIFI_DOWN` too, but waits up to **120 s**; still busy after that: attempts as above |
| < 30 or device missing | stick unplugged, radio off, driver gone | logs `WIFI_ABSENT` once, does nothing |

`WIFI_DOWN` is logged **once per outage**, at the first check that finds `wlan0` not connected (or at start, if
it is already down). While it stays down there are only attempts, no new `WIFI_DOWN`. A drop that NetworkManager
repairs by itself between two checks leaves no line here (only in NetworkManager's own journal); one it repairs
while the watchdog waits shows as `WIFI_DOWN` … `WIFI_UP attempts=0`.

**An attempt** (normal round):
1. **Look around:** a fresh scan; `WIFI_SCAN` lists every known Wi-Fi profile with signal and channel, or `-` if
   it is not visible.
2. **No known network visible:** no connect at all (`ok=no detail="no known network visible"`).
3. **Best access point first (issue #9):** every visible access point of a known network is a candidate,
   strongest signal first (ties: higher profile priority). The best **3** are tried one by one with
   `nmcli connection up id <profile> ifname wlan0 ap <BSSID>` until one works. `ap` applies to this connection
   only; the profile is not changed. A profile with a BSSID binding only gets its bound access point.
4. Only if none works: `nmcli device connect wlan0` (NetworkManager picks by itself).

**Full round:** if Wi-Fi is still down after **1 hour**, the next attempt tries **all** known Wi-Fi profiles,
highest priority first, including ones the scan did not show (hidden networks, a missed weak one). Again every
hour while it stays down; the normal attempts every 120 s go on in between.

- **The 45 s wait** gives the access point time to forget the stale association; an immediate retry would be
  rejected the same way.
- So a drop is repaired after about **45–75 s** (the first check at least 45 s after the drop).

A real case (2026-12-14, Wi-Fi had been down for hours before the watchdog was installed):

```
12:12:42 START device=wlan0 grace_s=45 retry_s=120 dry_run=no
12:12:44 WIFI_DOWN device=wlan0 nm_state=30
12:13:37 WIFI_RECONNECT device=wlan0 attempt=1 down_s=53 nm_state=30 dry_run=no
12:13:40 WIFI_RECONNECT_RESULT device=wlan0 attempt=1 ok=yes detail="Device 'wlan0' successfully activated ..."
12:13:50 WIFI_UP device=wlan0 down_s=66 attempts=1
```

(Before issue #7, so without the `WIFI_SCAN` line and the `round`/`via` fields.)

## Health checks while connected (issue #8)

"Connected" in NetworkManager is not enough: in the basement on 2026-12-15, `wlan0` stayed associated and aletheia
could reach the internet, but **no broadcast reached `wlan0`**. Nobody in the LAN could look up its Wi-Fi address
(ARP/IPv6 neighbour discovery are broadcast/multicast), so ping and ssh to aletheia failed for hours. So while
connected the watchdog also checks:

- **Broadcast reception:** it counts broadcast/multicast frames arriving on `wlan0` (passive, a kernel filter on a
  raw socket; needs root). In a home LAN some arrive every few seconds. **None for 5 min** → `WIFI_DEAF`.
- **Router ping** over `wlan0` every **2 min**; **3 failures in a row** → `WIFI_NO_TRAFFIC`. Skipped while a
  cable (another wired interface) has a link: the router may then answer over the cable, and the ping would fail
  although Wi-Fi is fine (`WIFI_PING_SKIPPED` / `WIFI_PING_RESUMED`, `ping=skipped` in `WIFI_DIAG`).

- **IPv4 address (issue #9):** connected, but no IPv4 address on `wlan0` for **3 min** → `WIFI_NO_IPV4`
  (2026-12-18: DHCP timed out, IPv6 worked, NetworkManager said "connected", nobody could reach the Pi). Works
  with a cable plugged in too.

On a finding it writes one `WIFI_DIAG` line, then **reconnects once to the best access point** (`WIFI_RECONNECT
round=deaf|no_traffic|no_ipv4`, a fresh scan, then steps 3 of an attempt above; if no candidate works, the
current profile without `ap`). If the link is still deaf, the next
finding comes 5 min later. When broadcasts come back: `WIFI_HEARING silent_s=...`.

## Roaming while connected (issue #9)

NetworkManager chooses an access point when it connects and then sticks to it, however weak it gets. So every
**2 min** while connected the watchdog looks at the current signal in NetworkManager's cached list (no radio
scan). Only if it is **below 50 %** it scans. If another access point of a known network is **at least 20
points stronger on 2 checks in a row** (the same one), it logs `WIFI_ROAM` and connects to it
(`connection up ... ap <BSSID>`); then no further roam for **10 min**. On a good link it never scans. Margin,
confirmation and gap keep two similar access points from flapping.

**Scanning needs root.** The watchdog runs as root, so its scans are real. By hand as a normal user,
`nmcli device wifi list --rescan yes` silently shows NetworkManager's cached list, which may hold only the connected
access point; use `sudo` (or `sudo iw dev wlan0 scan`).

**No BSSID binding needed any more.** A binding in a profile is respected (only its access point is used), so to
let the watchdog choose, remove it once (USER ACTION):
`sudo nmcli connection modify <profile> 802-11-wireless.bssid ""`.

**Test phase:** a `WIFI_DIAG reason=periodic` line every **10 min** also while all is well, to compare the healthy
and the deaf state. Switch it off later with `--diag-every-s 0`.

`WIFI_DIAG` fields: `reason`, `profile`, `connected_s`, `bcast` (broadcasts counted since the last diag line),
`silent_s`, from `/proc/net/wireless` `quality`, `signal_dbm`, `disc_crypt` (frames it could not decrypt),
`disc_misc`, `missed_beacon`; from nmcli `signal_pct`, `chan`, `rate`, `same_chan` (other access points on that
channel, from the last scan); `rekey_ago_s` (seconds since the last group-key change in wpa_supplicant's journal),
`ping` (router ping now), and the interface counters `rx_packets`, `rx_dropped`, `tx_errors`, `tx_dropped`.

## Log lines

Lines go to the **systemd journal only** (not to `/var/log/powermonitor/` and not to the cloud), in the guard's
format `YYYY-MM-DD HH:MM:SS KIND key=value ... time_synced=yes|no`.

| Kind | When | Fields |
|---|---|---|
| `START` / `STOP` | service start / stop | `device`, `grace_s`, `retry_s`, `full_after_s`, `deaf_after_s`, `diag_every_s`, `deaf_action`, `noip_after_s`, `max_aps`, `roam_check_s`, `roam_below`, `roam_margin`, `dry_run` |
| `WIFI_DOWN` | first check that finds the device not connected | `nm_state` |
| `WIFI_RECONNECT` | before each attempt | `attempt`, `round=normal/full`, `down_s`, `nm_state`, `dry_run`; while connected `round=deaf/no_traffic/no_ipv4`, `profile` |
| `WIFI_SCAN` | scan at the start of each attempt | `visible` (networks seen), `known="profile:signal/chN,other:-"` |
| `WIFI_RECONNECT_RESULT` | after each connect try (several per attempt possible) | `attempt`, `via` (`device`, a profile, or `-`), `ap` (BSSID, when one was chosen), `ok=yes/no`, `detail` (nmcli's answer) |
| `WIFI_UP` | connected again after a drop | `down_s`, `attempts` |
| `WIFI_ABSENT` | device missing or unavailable (once) | `nm_state` (`none` = no device) |
| `WIFI_DEAF` | connected, but no broadcast for 5 min | `silent_s` |
| `WIFI_HEARING` | broadcasts arrive again after `WIFI_DEAF` | `silent_s` |
| `WIFI_NO_TRAFFIC` / `WIFI_TRAFFIC_OK` | 3 router pings over `wlan0` failed / work again | `failed_pings` |
| `WIFI_NO_IPV4` | connected without an IPv4 address for 3 min | `for_s` |
| `WIFI_ROAM` | moving to a clearly better access point while connected | `from`, `from_signal`, `to`, `to_signal`, `profile`, `dry_run` |
| `WIFI_PING_SKIPPED` / `WIFI_PING_RESUMED` | a cable got / lost its link: router ping paused / back | `wired`, `reason` |
| `WIFI_DIAG` | on a finding, and every 10 min in the test phase | see above |
| `WIFI_BCAST_UNKNOWN` | broadcasts cannot be counted (not root); logged once, never read as deaf | `detail` |

## What it never does

No reboot, no driver reload, no change to NetworkManager profiles, firewall or other interfaces. It only asks
NetworkManager to connect `wlan0` with profiles it already knows; it never creates or changes profiles or stores
passwords (a profile saved without its password cannot connect unattended and shows `ok=no`). A stick that has
disappeared (`WIFI_ABSENT`) is left alone.

## Operating it

On aletheia:

```
systemctl status wifi-watchdog                    # running?
journalctl -u wifi-watchdog -n 20                 # recent lines
journalctl -u wifi-watchdog --since today | grep -E 'WIFI_(DOWN|UP)'   # today's drops and recoveries
journalctl -u wifi-watchdog --since today | grep -E 'WIFI_(DEAF|HEARING|NO_TRAFFIC|NO_IPV4|DIAG)'   # health findings
journalctl -u wifi-watchdog --since today | grep -E 'WIFI_(ROAM|RECONNECT_RESULT)'   # which access point
sudo systemctl disable --now wifi-watchdog        # switch it off
```

- Installed once by hand: `docs/DEVELOPMENT.md`, USER ACTION 5. After that, CI deploys the code and restarts the
  service on every push to `main`; `make check-aletheia` warns if the installed wrapper or unit differ from the repo.
- Starts at boot, after NetworkManager. `Restart=always`: if it crashes, systemd restarts it after 10 s.
- Runs as root (`nmcli device connect` and the broadcast counter need it), with `Nice=10`. Cost: one short
  `nmcli` call every 30 s, a ping and a cached-list `nmcli` call every 2 min, an `ip` call every 30 s, a few
  nmcli/journal calls per `WIFI_DIAG`, plus a scan (~3 s) per attempt while Wi-Fi is down and per roaming check
  while the signal is weak.

### Settings

Command-line options, defaults in brackets: `--device` (wlan0), `--check-s` (30), `--grace-s` (45),
`--retry-s` (120), `--busy-max-s` (120), `--full-after-s` (3600), `--full-every-s` (3600), `--dry-run` (scans and
logs what it would try, never connects).
Health checks (issue #8): `--deaf-after-s` (300, 0 = off), `--ping-every-s` (120, 0 = off), `--ping-fail-n` (3),
`--diag-every-s` (600 in the test phase, 0 = only on findings), `--deaf-action` (`reconnect` or `log`).
Best access point (issue #9): `--max-aps` (3), `--noip-after-s` (180, 0 = off), `--roam-check-s` (120, 0 = no
roaming), `--roam-below` (50 %), `--roam-margin` (20 points), `--roam-confirm-n` (2), `--roam-gap-s` (600).
The unit uses the defaults. To change one on aletheia, add a drop-in with `sudo systemctl edit wifi-watchdog`:

```
[Service]
ExecStart=
ExecStart=/usr/local/bin/wifi-watchdog.sh --retry-s 300
```

To watch the logic without touching Wi-Fi, run it by hand:
`/usr/local/bin/wifi-watchdog.sh --dry-run --grace-s 5 --check-s 5` (no sudo needed; stop with Ctrl-C).

## Files

| File | Role |
|---|---|
| `src/powermonitor/wifi_watchdog.py` | logic (`Watchdog`, pure, tested) and the nmcli adapter |
| `src/powermonitor/wifi_health.py` | health checks while connected (`Health`, pure) and their adapters (issue #8, IPv4 check #9) |
| `src/powermonitor/wifi_roam.py` | roaming decision (`Roam`, pure) (issue #9) |
| `deploy/aletheia/wifi-watchdog.sh` | wrapper → `/usr/local/bin/`, runs the module from `~/powermonitor` |
| `deploy/aletheia/wifi-watchdog.service` | systemd unit → `/etc/systemd/system/` |
| `tests/test_wifi_watchdog.py` | tests `test_ac1_*` (issue #6) |
| `tests/test_wifi_scan_and_full_round.py` | tests `test_ac1_*` … `test_ac6_*` (issue #7) |
| `tests/test_wifi_health.py` | tests `test_ac1_*` … `test_ac7_*` (issue #8) |
| `tests/test_wifi_best_ap.py` | tests `test_ac1_*` … `test_ac6_*` (issue #9) |
