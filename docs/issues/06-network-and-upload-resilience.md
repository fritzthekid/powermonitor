# 06 — Wi-Fi that recovers by itself, and upload errors that are visible

GitHub: #6. Draft 2026-12-12. **Closed 2026-12-14:** all five acceptance criteria done and verified on aletheia. Builds on issue 04 (Wi-Fi recovery, partly superseded) and issue #5 (cloud log).

## Goal

- aletheia's Wi-Fi comes back by itself after the access point was not seen for a while, also on battery.
- A cloud upload that keeps failing is visible (cause and duration), not only its first error.

## Findings (test with `dry_run = false`, 2026-12-11)

Charger of the UPS HAT pulled at 17:40:36 (only the HAT; the access point stays powered, Ethernet was plugged in).
`POWER_LOSS` 17:40:40 → `LOW_BATTERY_SHUTDOWN bus_v=6.596 dry_run=no` 20:27:54 (2 h 47 min on battery) → `STOP`
20:27:56 → `System Power Off` 20:28:02, clean. Next boot 20:28:15; at 20:28:57 the pack was charging at 1.93 A.

**Item 1: Wi-Fi does not recover after `no-secrets`.**
- 17:45:00 `wlan0: activated -> failed (ssid-not-found)`, 17:45:13 reconnect `need-auth -> failed (no-secrets)`.
  Then no further attempt for 2 h 43 min, until the shutdown. After the reboot Wi-Fi came up at once (20:29:26).
- `connection.autoconnect-retries = 0` (set by the owner on 2026-12-11) did **not** help: after `no-secrets`
  NetworkManager blocks the profile; the retry counter does not apply.
- All three drops so far were **on battery** (2026-12-11 01:55 and 07:59, details in issue 04; 17:45, 4.5 min after the
  charger was pulled); none in 6 h on mains afterwards. The access point is always powered. Unclear whether the stick
  (Edimax EW-7811Un) suffers on battery power or it is coincidence.

**Item 2: HTTP 423 at every stop (a guard bug), and upload errors hidden after the first one.**

Corrected 2026-12-12 16:00 (the first reading blamed Nextcloud locks from downloads or the web UI; wrong):
- Every 423 so far came 1–2 s after a `STOP`, from the process that was stopping:

  | STOP | `cloud upload failing ... HTTP 423` | PID |
  |---|---|---|
  | 2026-12-11 17:29:14 | 17:29:15 | 665 |
  | 2026-12-12 15:10:23 | 15:10:25 | 956 |
  | 2026-12-12 15:16:57 | 15:16:59 | 1726 |

- Cause, in `guard_service.main`: writing `STOP` calls `on_event`, which wakes the upload thread (PUT starts); at the
  same time the `finally` block runs `uploader.once()` in the main thread. Two concurrent PUTs of the same file:
  Nextcloud locks the file during the first, the second gets 423. `Uploader.once()` is also not thread-safe
  (`uploaded`, `failing`). So every restart (each CI deploy) logs one harmless but misleading 423.
- Not the cause: downloading the file in the browser. The owner downloaded it twice (15:37, 15:49) while the running
  process (PID 1917, since 15:17:05) uploaded without any error; the downloads were complete (9227 bytes, same as
  local). A manual `curl -T` PUT at about 15:58 got HTTP 204.
- I misread the journal at first: `failing` lines from different processes looked like one long streak. A process
  only prints `works again` after it has failed itself, so silence of a new process means its uploads work.
- Still unexplained: in the boot after the armed shutdown, PID 291 logged `failing ... Temporary failure in name
  resolution` at 2026-12-11 20:28:56 (Wi-Fi came up at 20:29:26) and `works again` only at 2026-12-12 02:14:57.
  The guard logs only the first error of a streak, so the 5 h 46 min in between cannot be told apart.
  Nothing was lost; the lines stayed local and caught up.

**New Wi-Fi stick (2026-12-12 14:47).** The owner replaced the Edimax EW-7811Un (RTL8188CUS, driver `rtl8192cu`) with
an RTL8188EUS stick (USB `0bda:8179`, driver `rtl8xxxu`, firmware `rtl8188eufw.bin`, kernel 6.18.65+rpt-rpi-v6). The
`ubnt.Box` profile connected to the new `wlan0` unchanged: signal 91 %, gateway ping 1.7–8 ms; new MAC, so a new DHCP
address (192.168.4.149 instead of .148). With Ethernet plugged in, the default route goes via `eth0` (metric 100 vs. 600),
so uploads do not use Wi-Fi then. The real comparison is a battery run with Ethernet unplugged: do drops still happen?
If not, the old stick was the cause. The driver name for any reload must be configuration (no longer `rtl8192cu`).

**Drop with the new stick, on mains (2026-12-12 22:00).** Ethernet unplugged, aletheia on mains, RTL8188EUS:

| Time | Event (journal) |
|---|---|
| 17:27:37 | last line that reached Nextcloud (the guard uploads only when the file grows) |
| 22:00:15 | `wpa_supplicant: CTRL-EVENT-BEACON-LOSS` (no beacons from the access point) |
| 22:00:18 | `CTRL-EVENT-DISCONNECTED reason=4 locally_generated=1`; re-auth: `send auth ... (try 3/3)`, `authentication ... timed out` |
| 22:00:33 | NM: `link timed out`, `activated -> failed (ssid-not-found)` |
| 22:00:52 | NM autoconnect: `authenticated`, associated, `4way_handshake -> disconnected`; NM: `disconnected during association, asking for new key`, `no secrets: No agents were available`, `failed (no-secrets)`. **No further attempt.** |
| 22:01:43 | guard: `cloud upload failing ... urlopen error` (lines stay local) |
| 12-13 ~14:00 | owner on the serial console; Ethernet plugged in → `cloud upload works again` 14:06:47 |
| 12-13 ~14:07 | owner: `sudo nmcli connection up ubnt.Box` → connected at once (signal 96 %, gateway ping 2–4 ms) |

Conclusions:
- **Not the stick, not the battery:** the same sequence happened with the Edimax (12-11 01:55, 07:59, 17:45, on battery)
  and with the new stick on mains.
- **Trigger: the access point is gone for 30–40 s** (beacon loss, no answer to auth), and the first handshake after it
  returns fails (AP probably not fully up). Times so far: 01:55, 07:59, 17:45, 22:00. Cause on the AP side unknown
  (scheduled restart? channel change?); the AP is always powered.
- **The real problem is NetworkManager:** one failed 4-way handshake makes it ask for a new key; without a secret agent
  (headless) that ends in `no-secrets` and the profile stays blocked. `autoconnect-retries = 0` (still set) does not
  help. A plain `nmcli connection up ubnt.Box` recovers at once, which is what AC1's watchdog does.
- Until the watchdog exists: keep Ethernet plugged in or the serial console at hand.

**History and ruled-out causes (owner's earlier sessions since 2026-12-04, checked again 2026-12-13).**

The drops started before the UPS HAT and before the new stick. On 2026-12-05 23:58:38 (old stick, Pi on a power bank)
the old driver logged `rtlwifi: AP off, try to reconnect now`, `Connection to AP ... lost`, then the client switched to a
second access point with the same SSID, which did not answer the authentication (3 tries, timeout).

| Suspect | Result | Source |
|---|---|---|
| Wi-Fi power save | off: `802-11-wireless.powersave = disable` on the profile since 2026-12-04/05; `iw dev wlan0 get power_save` → off (2026-12-13) | owner, checked |
| Supply voltage | `vcgencmd get_throttled` = `0x0`, ≈ 4.94 V, no voltage messages at the drop (power bank, 2026-12-06) | owner |
| Roaming to the second AP | the profile is bound to the first AP's BSSID since 2026-12-05/06; at 2026-12-12 22:00 all attempts went to that AP only | checked |
| Stick / driver | same pattern with RTL8188CUS (`rtl8192cu`) and RTL8188EUS (`rtl8xxxu`) | journal |
| Battery operation | 2026-12-12 22:00 was on mains | journal |
| Regulatory domain | `country DE` | owner |
| NM giving up for good | `autoconnect-retries = 0` set; does not help after `no-secrets` | journal |

Common pattern: the access point stops sending beacons (`BEACON-LOSS` / `AP off`), does not answer authentication for
30–40 s, and NetworkManager gives up after the first failed handshake. Most likely cause: on the access point (a Ubiquiti
device, by its MAC prefix): scheduled channel optimisation or restart, a "minimum RSSI" kick (unlikely at 96–100 %
signal), or firmware. **USER ACTION:** look in the AP / controller log at 2026-12-05 23:58:38, 2026-12-11 01:55:27,
07:59:33, 17:45:00 and 2026-12-12 22:00:15. Independent of the cause, aletheia needs AC1; the production site has a
different access point anyway.

**The access point changes channel: that is when aletheia drops off (found 2026-12-13).** From the
`wpa_supplicant` lines `SME: Trying to authenticate ... freq=` and `CTRL-EVENT-BEACON-LOSS` of the last three boots:

| Time | Channel | Event |
|---|---|---|
| 2026-12-10 20:12 | 1 (2412 MHz) | connected |
| 2026-12-11 01:55 | **11** (2462 MHz) | drop, reconnected on 11 |
| 2026-12-11 17:45 | **1** | drop → `no-secrets`, NM gave up |
| 2026-12-11 20:29 | 1 | connected after the reboot |
| 2026-12-12 09:08 – 2026-12-13 14:07 | 11 | (switched back to 11 in between; Ethernet was in, not seen) |
| 2026-12-12 22:00 | 11 | beacon loss, both attempts on 11, handshake failed → NM gave up |
| 2026-12-13 17:20:44 | 11 | beacon loss, recovered by itself |
| 2026-12-13 17:52:04 | 11 | beacon loss, first attempt on the old channel 11 |
| 2026-12-13 17:52:37 | **1** | attempt on channel 1, handshake failed → `no-secrets`, NM gave up |
| 2026-12-13 ~18:10 | 1 | `nmcli device connect wlan0` (owner) → connected, signal 85 % |

- The access point switches between channel 1 and 11 on its own (automatic channel selection or a scheduled channel
  optimisation). Clients lose it for 30–40 s; the first handshake on the new channel fails, and NetworkManager gives up.
  2026-12-12 22:00 is not fully explained by this (both attempts on 11; maybe switched away and back).
- Moving the Pi about 1 m away from the access point (owner, 2026-12-13, to avoid overloading the receiver) lowered
  the signal from 96–100 % to 85 %, but did not prevent the drop at 17:52.
- **Fix on the access point (USER ACTION):** set a fixed channel instead of "auto" and switch off automatic or nightly
  channel optimisation (UniFi: radio settings of the AP). Then watch whether drops stop.
- **Fix on aletheia:** AC1 (watchdog), needed anyway for the production site, where the access point is not ours.
- The new upload error logging (AC2) worked on its first real failure: `17:54:03 cloud upload failing ...`,
  `18:09:04 cloud upload works again after 15m01s` (Ethernet plugged in).

**Why NetworkManager gives up: the 17:52 drop in detail (2026-12-13).** Kernel, `wpa_supplicant` and NM lines:

| Time | What happens |
|---|---|
| 17:52:00.71 | `CTRL-EVENT-BEACON-LOSS` (the AP left channel 11) |
| 17:52:03.28 | `CTRL-EVENT-DISCONNECTED reason=4 locally_generated=1` |
| 17:52:04.65 – 05.27 | **attempt 1** on the old channel 11: `send auth ... (try 1/3)` … `(try 3/3)` within 0.6 s, `authentication ... timed out`. The kernel's 3 tries in `dmesg` are one attempt. |
| 17:52:18.71 | NM: `activated -> failed (ssid-not-found)` |
| 17:52:36.87 | NM: `auto-activating connection 'ubnt.Box'` |
| 17:52:37.30 – .36 | **attempt 2** on channel 1: `authenticated`, `associated`, then at once `deauthenticated ... (Reason: 2=PREV_AUTH_NOT_VALID)`: the AP still holds stale state for aletheia from before the switch |
| 17:52:37.37 | `wpa_supplicant`: `4-Way Handshake failed - pre-shared key may be incorrect`, `SSID-TEMP-DISABLED ... reason=WRONG_KEY` |
| 17:52:37.41 – .44 | NM: `disconnected during association, asking for new key` → `no secrets: No agents were available` → `failed (no-secrets)`: **profile blocked, no further attempt** |

- Two attempts within 33 s; the second was not a wrong password but the AP rejecting a stale association. NM takes it
  as a wrong key, and on a headless system (no secret agent) blocks the profile at once.
- `connection.auth-retries = -1` (NM default, 3) does not help: without an agent NM fails immediately.
- A later attempt works: the owner's `nmcli device connect wlan0` (~18:10) connected at once.

**Drop 2026-12-14 06:48 without a channel switch.** `CTRL-EVENT-BEACON-LOSS` 06:48:54, re-auth timed out,
06:49:31 `deauthenticated ... PREV_AUTH_NOT_VALID`, `no-secrets`, NM gave up; both attempts on channel 1 (2412 MHz).
So a channel switch is one trigger, not the only one: the AP also vanishes for 30-40 s on the same channel (radio
restart?). A fixed channel on the AP may not be enough; the watchdog (AC1) is needed either way. The periodic STATUS
(AC5) worked meanwhile: 2026-12-14 00:17:57 and 06:17:57, `upload=ok`.

## Acceptance criteria (draft)

1. A Wi-Fi watchdog (separate systemd unit, pure decision logic tested with injected time and states) runs
   `nmcli connection up <profile>` when the configured Wi-Fi profile has not been activated for F consecutive checks;
   at most once per cool-down; never touches `eth0`, the firewall or other connections; never reboots. Driver reload
   (issue 04) only as a later fallback if the reconnect does not help. Each attempt and its result is logged.
   Refinements (2026-12-13): reconnect **the device** (`nmcli device connect wlan0`), so NM picks the best visible
   profile by priority (home: `ubnt.Box` and a fallback AP; production site: its own profile) instead of a fixed
   profile name; wait 30–60 s after the drop before the first reconnect, so the AP has dropped its stale state
   (`PREV_AUTH_NOT_VALID`, see the 17:52 detail).
   **Done in code 2026-12-14:** `src/powermonitor/wifi_watchdog.py` (pure `Watchdog` + nmcli adapter),
   `deploy/aletheia/wifi-watchdog.{sh,service}`; down = NM state != 100, absent (< 30, stick missing) never acted
   on; first `nmcli --wait 60 device connect wlan0` after `grace_s` 45 s down, then every `retry_s` 120 s; no
   attempt while NM is connecting by itself (40-90) for up to `busy_max_s` 120 s; journal lines `WIFI_DOWN`,
   `WIFI_RECONNECT`, `WIFI_RECONNECT_RESULT ok=yes|no detail="..."`, `WIFI_UP down_s=... attempts=...`,
   `WIFI_ABSENT`. Tests `test_ac1_*` in `tests/test_wifi_watchdog.py`. Dry run on aletheia 2026-12-14 11:17 (Wi-Fi
   down since 06:49, shortened times): `WIFI_DOWN nm_state=30`, `WIFI_RECONNECT attempt=1 ... dry_run=yes`.
   Install: `docs/DEVELOPMENT.md` USER ACTION 5.
   **Verified on aletheia 2026-12-14** (installed 12:12, Wi-Fi down since 06:49): `12:12:44 WIFI_DOWN nm_state=30`,
   `12:13:37 WIFI_RECONNECT attempt=1 down_s=53`, `12:13:40 WIFI_RECONNECT_RESULT ok=yes`, `12:13:50 WIFI_UP down_s=66
   attempts=1`. Tuning afterwards: checks every 30 s instead of 10 s (each check starts nmcli: 37 s CPU in 17 min at
   10 s on the Pi 1), and terminal escapes stripped from nmcli's output (journald showed the result line as blob).
2. The guard writes every **change** of upload error (kind and detail, e.g. HTTP 423 → DNS error) to the journal,
   plus a reminder while it persists (e.g. hourly), and `STATUS` shows the upload state (`upload=ok` or
   `upload=failing since=... last_error=...`). (Telling the streaks of different processes apart needs no code:
   journald shows the PID with every line, e.g. `undervolt-guard.sh[3149]`.)
   **Done 2026-12-13:** journal lines `cloud upload failing ...` (first), `... still failing since ..., now: ...`
   (error changed), `... still failing since ...: ...` (reminder, `reminder_s` = 1 h), `cloud upload works again after
   15m00s`; STATUS fields `upload=pending|ok|failing|off`, when failing `upload_since="..." upload_error=<code>` with
   code `dns|timeout|refused|network|http_<status>|error`. Tests `test_ac2_*` in `tests/test_upload_resilience.py`.
3. HTTP 423 is reported as "locked by Nextcloud", with the reason from the response body (Sabre XML message).
   **Done 2026-12-13:** e.g. `PUT 2026-12-13.log: HTTP 423 locked by Nextcloud: "voltage-log/2026-12-13.log" is locked`.
   Tests `test_ac3_*`.
4. **Fix of the shutdown race:** no two uploads ever run at the same time. `Uploader.once()` is serialised by a lock;
   at the end `main` stops the upload thread (`stop = True`, `wake()`, `join` with the HTTP timeout as bound) and only
   then does the last upload. Tests: two threads calling `once()` never overlap (a fake client that fails on
   concurrent `put`); the shutdown path uploads the `STOP` line exactly once and logs no error.
   **Done 2026-12-13** (`Uploader.start/close`, lock in `once`; `tests/test_upload_resilience.py`, `test_ac4_*`).
   **Verified on aletheia 2026-12-13 14:19** (`make restart`): STOP 14:19:01, stopped 14:19:03, START 14:19:08, no
   `cloud upload failing` and no 423 in the journal.
5. **Liveness in the cloud:** the guard writes a `STATUS` line every `status_interval_s` (default 6 h, 0 = off,
   configuration in `guard.toml`), in addition to the one on SIGUSR1, and it is uploaded like any event. Then a gap of
   more than that in the cloud log means the guard or the upload is down, not just "nothing changed". Background
   (2026-12-12/13): from 22:00:25 until 14:09 no line was written at all (values within 0.1 V / 20 mA, no events), so the
   day file 2026-12-13.log did not exist, which looked like a dead guard; it was alive (heartbeat in
   `/var/lib/powermonitor/alive`, which is not uploaded). Test with injected time: STATUS after each interval, none
   before; the timer is not reset by READING lines.
   **Done 2026-12-13:** `Guard._periodic_status`, first STATUS one interval after the start, then every interval
   (half a sample interval of tolerance for jitter); a STATUS on SIGUSR1 does not shift the rhythm. The periodic STATUS
   carries the upload state like the one on request and wakes the upload. `guard.toml`: `status_interval_s = 21600.0`.
   Tests `test_ac5_*` in `tests/test_upload_resilience.py`.

## Decisions (to make)

- Profile name(s) are configuration: the production site has a different access point.
- Whether to also record Wi-Fi state (connected or not) in the guard log, to confirm or refute "drops on battery".
- After the fix of AC4, a 423 is a real lock on the server: watch whether it happens at all before doing more.

## Non-goals

- Changing the access point, NetworkManager replacement, roaming tuning.

## Open question

- The Pi was up again 13 s after the power-off and charging at 1.93 A at 20:28:57, although the owner says the charger
  was unplugged hours before. Find out what powered it back up (charger plugged in? HAT behaviour?). It matters for the
  "halted Pi stays off when mains returns" caveat of `dry_run = false`.
- **Answered 2026-12-12: it did not come back after 13 s; the clock was wrong.** aletheia has no RTC, so at boot the
  clock starts from the last saved time (~20:28) and the journal stamps the boot "20:28:15". `uptime` and timesyncd
  show the truth: `Initial clock synchronization to Sat 2026-12-12 02:10:31` at 111 s after boot, so the real boot was
  **≈ 02:08:40**. The Pi stayed off for ≈ 5 h 40 min and started when the charger was plugged back in (owner active at
  02:22, `cloud upload works again` 02:14:57). The "1.93 A at 20:28:57" is really ≈ 02:09. So with this HAT a halted
  Pi does boot again when mains returns. Journal times before the NTP sync of a boot are not reliable; the guard
  already flags this with `time_synced=no/yes`.
- Also seen 2026-12-12 15:10–15:25: `PUT 2026-12-12.log: HTTP 423` again (file locked in Nextcloud), see item 2.
