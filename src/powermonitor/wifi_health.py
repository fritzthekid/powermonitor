"""Wi-Fi health checks for the watchdog while NetworkManager says "connected" (issue #8).

Found 2026-12-15 in the basement: wlan0 stayed associated, uploads (outbound) worked, the router answered
a ping over wlan0, but no broadcast reached wlan0 any more (0 of 400 test broadcasts). Nobody in the LAN
could resolve aletheia's Wi-Fi address (ARP/NDP are broadcast/multicast), so ping and ssh to it failed.
NM and the watchdog of issue #6/#7 saw nothing wrong.

Two checks, only while the device is connected:
- broadcast reception: broadcast/multicast frames arriving on the device are counted (AF_PACKET socket with a
  kernel filter, passive); none for `deaf_after_s` -> WIFI_DEAF;
- router ping over the device every `ping_every_s`; `ping_fail_n` failures in a row -> WIFI_NO_TRAFFIC.
  Skipped while another wired interface has a link (WIFI_PING_SKIPPED / WIFI_PING_RESUMED): the host then
  answers ARP for its Wi-Fi address on the cable too, the router may send the replies there, and a ping bound
  to the Wi-Fi device fails although the link is fine (seen 2026-12-15).
- IPv4 address on the device (issue #9 AC5): connected without one for `noip_after_s` -> WIFI_NO_IPV4 (seen
  2026-12-18: DHCP timed out, IPv6 worked, NM said "connected", nothing in the LAN could reach the Pi).
On a finding: one WIFI_DIAG line (signal, rate, channel, counters, time since the last group rekey, ...),
then (deaf_action = reconnect) one re-activation of the current profile. `diag_every_s` adds a periodic
WIFI_DIAG for comparison with the healthy state.

Decision logic (`Health`) is pure; sockets, ping, nmcli, /proc and the journal live in the adapters below.
"""

from __future__ import annotations

import contextlib
import ctypes
import re
import socket
import struct
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path

# --- pure logic ------------------------------------------------------------------------------------


@dataclass
class HealthSettings:
    deaf_after_s: float = 300.0  # no broadcast/multicast for this long while connected -> WIFI_DEAF (0 = off)
    ping_every_s: float = 120.0  # router ping over the device (0 = off)
    ping_fail_n: int = 3  # failures in a row -> WIFI_NO_TRAFFIC
    diag_every_s: float = 600.0  # periodic WIFI_DIAG, test phase of issue #8 (0 = off)
    deaf_action: str = "reconnect"  # or "log"
    noip_after_s: float = 180.0  # connected without an IPv4 address this long -> WIFI_NO_IPV4 (0 = off)

    def problems(self) -> list[str]:
        out = []
        if min(self.deaf_after_s, self.ping_every_s, self.diag_every_s, self.noip_after_s) < 0:
            out.append("deaf_after_s, ping_every_s, diag_every_s, noip_after_s must be >= 0")
        if self.ping_fail_n < 1:
            out.append("ping_fail_n must be >= 1")
        if self.deaf_action not in ("reconnect", "log"):
            out.append("deaf_action must be reconnect or log")
        return out


@dataclass
class HealthStep:
    events: list[tuple[str, dict]] = field(default_factory=list)
    diag: str | None = None  # reason for a WIFI_DIAG line: deaf, no_traffic, periodic
    reconnect: str | None = None  # reason for a reconnect: deaf, no_traffic, no_ipv4


class Health:
    def __init__(self, s: HealthSettings, device: str = "wlan0"):
        self.s, self.device = s, device
        self.connected_since: float | None = None
        self.last_bcast: float | None = None
        self.bcast_total = 0  # broadcasts seen since the last WIFI_DIAG
        self.deaf = False
        self.fails = 0
        self.no_traffic = False
        self.last_ping: float | None = None
        self.last_diag: float | None = None
        self.wired_if: str | None = None  # another wired interface with a link: no router ping meanwhile
        self.noip_since: float | None = None
        self.noip = False

    def wired(self, other: str | None) -> list[tuple[str, dict]]:
        """Note whether another wired interface has a link; events when that changes. Failures counted
        before it came up do not count afterwards (they may have been answered on the cable)."""
        if other == self.wired_if:
            return []
        before, self.wired_if = self.wired_if, other
        if other is None:
            return [("WIFI_PING_RESUMED", {"device": self.device, "wired": before})]
        self.fails = 0
        if before is not None:
            return []  # one wired link replaced by another: still skipped
        return [("WIFI_PING_SKIPPED", {"device": self.device, "wired": other, "reason": "wired_link"})]

    def ping_due(self, mono: float, connected: bool) -> bool:
        return (
            connected
            and self.wired_if is None
            and self.s.ping_every_s > 0
            and (self.last_ping is None or mono - self.last_ping >= self.s.ping_every_s)
        )

    def step(
        self, mono: float, connected: bool, bcast: int | None, ping_ok: bool | None, ipv4: bool | None = None
    ) -> HealthStep:
        """bcast = broadcasts counted since the last step (None = cannot count, e.g. not root);
        ping_ok = result of a ping done for this step (None = no ping this step);
        ipv4 = the device has an IPv4 address (None = unknown)."""
        r = HealthStep()
        if not connected:
            self.connected_since = self.last_bcast = None
            self.deaf = self.no_traffic = self.noip = False
            self.fails = 0
            self.last_ping = self.noip_since = None
            return r
        if self.connected_since is None:
            self.connected_since = self.last_bcast = mono
        dev = {"device": self.device}

        if bcast:
            self.bcast_total += bcast
            if self.deaf:
                r.events.append(("WIFI_HEARING", {**dev, "silent_s": round(mono - self.last_bcast)}))
                self.deaf = False
            self.last_bcast = mono
        elif bcast is not None and self.s.deaf_after_s > 0 and not self.deaf:
            silent = mono - self.last_bcast
            if silent >= self.s.deaf_after_s:
                self.deaf = True
                r.events.append(("WIFI_DEAF", {**dev, "silent_s": round(silent)}))
                r.diag = "deaf"
                if self.s.deaf_action == "reconnect":
                    r.reconnect = "deaf"

        if ping_ok is not None:
            self.last_ping = mono
            if ping_ok:
                if self.no_traffic:
                    r.events.append(("WIFI_TRAFFIC_OK", {**dev, "failed_pings": self.fails}))
                self.fails, self.no_traffic = 0, False
            else:
                self.fails += 1
                if self.fails >= self.s.ping_fail_n and not self.no_traffic:
                    self.no_traffic = True
                    r.events.append(("WIFI_NO_TRAFFIC", {**dev, "failed_pings": self.fails}))
                    r.diag = r.diag or "no_traffic"
                    if self.s.deaf_action == "reconnect":
                        r.reconnect = r.reconnect or "no_traffic"

        if ipv4 is True:
            self.noip_since, self.noip = None, False
        elif ipv4 is False and self.s.noip_after_s > 0 and not self.noip:
            if self.noip_since is None:
                self.noip_since = mono
            if mono - self.noip_since >= self.s.noip_after_s:
                self.noip = True
                r.events.append(("WIFI_NO_IPV4", {**dev, "for_s": round(mono - self.noip_since)}))
                r.diag = r.diag or "no_ipv4"
                if self.s.deaf_action == "reconnect":
                    r.reconnect = r.reconnect or "no_ipv4"

        if (
            r.diag is None
            and self.s.diag_every_s > 0
            and (self.last_diag is None or mono - self.last_diag >= self.s.diag_every_s)
        ):
            r.diag = "periodic"
        if r.diag:
            self.last_diag = mono
        return r

    def diag_context(self, mono: float) -> dict:
        """Fields from the logic for WIFI_DIAG; resets the broadcast count."""
        out = {
            "connected_s": round(mono - self.connected_since) if self.connected_since is not None else "-",
            "bcast": self.bcast_total,
            "silent_s": round(mono - self.last_bcast) if self.last_bcast is not None else "-",
        }
        self.bcast_total = 0
        return out

    def reconnected(self, mono: float) -> None:
        """After a re-activation: count silence and pings anew (a link that is still deaf is found again)."""
        self.last_bcast = mono
        self.deaf = self.no_traffic = self.noip = False
        self.fails = 0
        self.noip_since = None


# --- adapters --------------------------------------------------------------------------------------

ETH_P_ALL = 0x0003
SO_ATTACH_FILTER = 26
PACKET_BROADCAST, PACKET_MULTICAST = 1, 2
# classic BPF: accept only frames whose packet type is broadcast or multicast, first 64 bytes
_BPF = [
    (0x30, 0, 0, 0xFFFFF004),  # ldb [SKF_AD_OFF + SKF_AD_PKTTYPE]
    (0x15, 2, 0, PACKET_BROADCAST),  # jeq #1 -> accept
    (0x15, 1, 0, PACKET_MULTICAST),  # jeq #2 -> accept
    (0x06, 0, 0, 0),  # ret #0 (drop)
    (0x06, 0, 0, 64),  # accept: ret #64
]


class BroadcastCounter:
    """Counts broadcast/multicast frames received on the device. take() -> count since the last take(),
    None if it cannot count (no root, device gone); it reopens on the next call."""

    def __init__(self, device: str, opener=None):
        self.device = device
        self.sock = None
        self._prog = None
        self.opener = opener or self._open

    def _open(self):
        s = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(ETH_P_ALL))
        try:
            code = b"".join(struct.pack("HBBI", *ins) for ins in _BPF)
            self._prog = ctypes.create_string_buffer(code)
            fprog = struct.pack("HL", len(_BPF), ctypes.addressof(self._prog))
            s.setsockopt(socket.SOL_SOCKET, SO_ATTACH_FILTER, fprog)
            s.bind((self.device, 0))
            s.setblocking(False)
        except OSError:
            s.close()
            raise
        return s

    def take(self) -> int | None:
        if self.sock is None:
            try:
                self.sock = self.opener()
            except OSError:
                return None
            self._drain()  # frames from before the filter was attached do not count
            return 0
        try:
            return self._drain()
        except OSError:
            self.close()
            return None

    def _drain(self) -> int:
        n = 0
        while True:
            try:
                _, addr = self.sock.recvfrom(64)
            except BlockingIOError:
                return n
            if len(addr) > 2 and addr[2] in (PACKET_BROADCAST, PACKET_MULTICAST):
                n += 1

    def close(self):
        if self.sock is not None:
            self.sock.close()
        self.sock = None


def _cmd(argv, run, timeout) -> subprocess.CompletedProcess | None:
    try:
        return run(argv, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return None


def gateway(device: str, run=subprocess.run) -> str | None:
    """IPv4 default gateway of the device (`ip -4 route show default dev <device>`)."""
    res = _cmd(["ip", "-4", "route", "show", "default", "dev", device], run, 10)
    if res is None or res.returncode != 0:
        return None
    m = re.search(r"\bvia (\d+\.\d+\.\d+\.\d+)", res.stdout)
    return m.group(1) if m else None


def ping_gateway(device: str, run=subprocess.run) -> bool | None:
    """One ping to the router, bound to the device; None if there is no gateway on it."""
    gw = gateway(device, run)
    if gw is None:
        return None
    res = _cmd(["ping", "-I", device, "-c", "1", "-W", "3", "-q", gw], run, 10)
    return res is not None and res.returncode == 0


def parse_proc_wireless(text: str, device: str) -> dict:
    """/proc/net/wireless: link quality, signal dBm, discarded crypt/misc, missed beacons."""
    for line in text.splitlines():
        if line.strip().startswith(device + ":"):
            f = line.split(":", 1)[1].split()
            try:
                return {
                    "quality": int(float(f[1])),
                    "signal_dbm": int(float(f[2])),
                    "disc_crypt": int(f[5]),
                    "disc_misc": int(f[8]),
                    "missed_beacon": int(f[9]),
                }
            except (IndexError, ValueError):
                return {}
    return {}


def parse_rekey_age(journal: str, now: float) -> int | str:
    """Seconds since the last 'Group rekeying completed' in `journalctl -o short-unix` output, '-' if none."""
    last = None
    for line in journal.splitlines():
        if "Group rekeying completed" in line:
            try:
                last = float(line.split()[0])
            except (IndexError, ValueError):
                continue
    return round(now - last) if last is not None else "-"


def _terse(line: str) -> list[str]:
    out, cur, esc = [], "", False
    for c in line:
        if esc:
            cur, esc = cur + c, False
        elif c == "\\":
            esc = True
        elif c == ":":
            out.append(cur)
            cur = ""
        else:
            cur += c
    out.append(cur)
    return out


def parse_wifi_list(text: str) -> dict:
    """`nmcli -t -f IN-USE,SIGNAL,CHAN,RATE device wifi list`: the in-use network and how many other
    access points share its channel."""
    rows = [_terse(x) for x in text.splitlines()]
    rows = [r for r in rows if len(r) == 4]
    cur = next((r for r in rows if r[0] == "*"), None)
    if cur is None:
        return {}
    same = sum(1 for r in rows if r is not cur and r[2] == cur[2])
    return {"signal_pct": cur[1], "chan": cur[2], "rate": f'"{cur[3]}"', "same_chan": same}


def _sys_counters(device: str, root=Path("/sys/class/net")) -> dict:
    out = {}
    for name in ("rx_packets", "rx_dropped", "tx_errors", "tx_dropped"):
        try:
            out[name] = int((root / device / "statistics" / name).read_text())
        except (OSError, ValueError):
            out[name] = "-"
    return out


def other_wired_link(device: str, root=Path("/sys/class/net")) -> str | None:
    """The first physical, non-wireless interface other than `device` whose carrier is up, else None."""
    try:
        names = sorted(x.name for x in root.iterdir())
    except OSError:
        return None
    for name in names:
        d = root / name
        if name in (device, "lo") or (d / "wireless").exists() or (d / "phy80211").exists():
            continue
        if not (d / "device").exists():  # virtual (bridge, veth, tun, ...)
            continue
        try:
            if (d / "carrier").read_text().strip() == "1":
                return name
        except OSError:
            continue
    return None


def diagnose(
    device: str, run=subprocess.run, now=time.time, proc=Path("/proc/net/wireless"), skip_ping=False
) -> dict:
    """WIFI_DIAG fields from the system (without the ones from the logic)."""
    out: dict = {}
    res = _cmd(["nmcli", "-t", "-g", "GENERAL.CONNECTION", "device", "show", device], run, 15)
    if res is not None and res.returncode == 0 and res.stdout.strip():
        out["profile"] = '"' + ":".join(_terse(res.stdout.strip())).replace('"', "'") + '"'
    with contextlib.suppress(OSError):
        out.update(parse_proc_wireless(proc.read_text(), device))
    res = _cmd(
        [
            "nmcli",
            "-t",
            "-f",
            "IN-USE,SIGNAL,CHAN,RATE",
            "device",
            "wifi",
            "list",
            "ifname",
            device,
            "--rescan",
            "no",
        ],
        run,
        15,
    )
    if res is not None and res.returncode == 0:
        out.update(parse_wifi_list(res.stdout))
    res = _cmd(
        ["journalctl", "-u", "wpa_supplicant", "--since", "-2h", "-o", "short-unix", "--no-pager", "-q"],
        run,
        20,
    )
    out["rekey_ago_s"] = (
        parse_rekey_age(res.stdout, now()) if res is not None and res.returncode == 0 else "-"
    )
    if skip_ping:
        out["ping"] = "skipped"
    else:
        ok = ping_gateway(device, run)
        out["ping"] = "-" if ok is None else ("ok" if ok else "fail")
    out.update(_sys_counters(device))
    return out


def has_ipv4(device: str, run=subprocess.run) -> bool | None:
    """`ip -4 -o addr show dev <device>`: True if it has an IPv4 address, None if `ip` fails."""
    res = _cmd(["ip", "-4", "-o", "addr", "show", "dev", device], run, 10)
    if res is None or res.returncode != 0:
        return None
    return " inet " in f" {res.stdout}"


def current_profile(device: str, run=subprocess.run) -> str | None:
    res = _cmd(["nmcli", "-t", "-g", "GENERAL.CONNECTION", "device", "show", device], run, 15)
    if res is None or res.returncode != 0 or not res.stdout.strip():
        return None
    return ":".join(_terse(res.stdout.strip()))


class HealthIO:
    """The real system adapter for the watchdog's health step."""

    def __init__(self, device: str, run=subprocess.run):
        self.device, self.run = device, run
        self.counter = BroadcastCounter(device)

    def bcast(self) -> int | None:
        return self.counter.take()

    def ping(self) -> bool | None:
        return ping_gateway(self.device, self.run)

    def wired(self) -> str | None:
        return other_wired_link(self.device)

    def ipv4(self) -> bool | None:
        return has_ipv4(self.device, self.run)

    def diagnose(self) -> dict:
        return diagnose(self.device, self.run, skip_ping=self.wired() is not None)

    def profile(self) -> str | None:
        return current_profile(self.device, self.run)
