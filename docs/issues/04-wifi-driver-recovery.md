# 04 — (optional, low priority) Wi-Fi recovery on aletheia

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
