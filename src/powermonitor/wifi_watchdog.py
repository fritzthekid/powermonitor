"""Wi-Fi watchdog for aletheia (issue #6 AC1, issue #7 scan and full round, issue #9 best access point).

The access point sometimes vanishes for 30-40 s (beacon loss). When it is back, it first rejects the client
with a stale association (PREV_AUTH_NOT_VALID); wpa_supplicant reads that as a wrong key, NetworkManager asks
for a new one, has no secret agent on a headless Pi, fails with `no-secrets` and blocks the profile for good.
A plain `nmcli device connect wlan0` a little later works. This watchdog does exactly that:

- "down" = the device is not `connected` (NM state 100); a missing stick (state < 30) is never acted on;
- first reconnect after `grace_s` down (default 45 s: the AP must have dropped its stale state),
  then again every `retry_s` (default 120 s) while it stays down;
- no attempt while NM is busy connecting by itself (states 40-90), unless that lasts longer than `busy_max_s`;
- before each attempt it scans and logs which known networks are visible (WIFI_SCAN); with none visible it
  does not try (issue #7); otherwise it connects to the strongest access points of known networks, one by one
  (`connection up ... ap <BSSID>`), and only then lets NM pick (`device connect`) (issue #9);
- after `full_after_s` down (default 1 h), and then every `full_every_s` (1 h), a full round tries *all*
  known Wi-Fi profiles by priority, visible or not (hidden networks, a scan that missed one) (issue #7).
Never touches other devices, profiles, the firewall, or reboots.

Lines go to stdout (journal) in the guard's line format: WIFI_DOWN, WIFI_RECONNECT, WIFI_RECONNECT_RESULT,
WIFI_UP, WIFI_ABSENT, WIFI_SCAN, WIFI_ROAM, START/STOP. Decision logic (`Watchdog`, `plan`, `candidates`,
`attempt`, `wifi_roam.Roam`) is pure; nmcli lives in the adapters below.
"""

from __future__ import annotations

import argparse
import re
import signal
import subprocess
import sys
import time
from dataclasses import dataclass, field

from powermonitor import wifi_health as wh
from powermonitor import wifi_roam as wr
from powermonitor.guard import format_event
from powermonitor.guard_service import NtpSynced, now_wall

CONNECTED = 100
BUSY = range(40, 100)  # prepare .. secondaries: NM is activating by itself
ABSENT_BELOW = 30  # unknown (0), unmanaged (10), unavailable (20): stick missing or radio off


@dataclass
class Settings:
    device: str = "wlan0"
    check_s: float = 30.0  # each check starts nmcli: ~0.2 s CPU on the Pi 1, so not more often
    grace_s: float = 45.0
    retry_s: float = 120.0
    busy_max_s: float = 120.0
    full_after_s: float = 3600.0  # down this long: the next attempt is a full round over all known profiles
    full_every_s: float = 3600.0  # ... and again this often while it stays down
    dry_run: bool = False
    max_aps: int = 3  # issue #9: best access points tried per round before NM picks by itself

    def problems(self) -> list[str]:
        out = []
        if not self.device or any(c.isspace() for c in self.device):
            out.append("device must be a single interface name")
        if self.check_s <= 0:
            out.append("check_s must be > 0")
        if self.grace_s < 0 or self.retry_s <= 0 or self.busy_max_s < 0:
            out.append("grace_s, busy_max_s must be >= 0 and retry_s > 0")
        if self.full_after_s < 0 or self.full_every_s <= 0:
            out.append("full_after_s must be >= 0 and full_every_s > 0")
        if self.max_aps < 1:
            out.append("max_aps must be >= 1")
        return out


@dataclass
class Step:
    events: list[tuple[str, dict]] = field(default_factory=list)
    action: str | None = None  # "normal" or "full": the caller runs attempt() (also in dry run: scan only)
    dry_run: bool = False

    @property
    def reconnect(self) -> bool:
        """True if this step really connects (not in dry run)."""
        return self.action is not None and not self.dry_run


class Watchdog:
    def __init__(self, s: Settings):
        self.s = s
        self.up: bool | None = None  # unknown at start
        self.absent = False
        self.down_since: float | None = None
        self.busy_since: float | None = None
        self.last_attempt: float | None = None
        self.last_full: float | None = None
        self.attempts = 0

    def step(self, mono: float, state: int | None) -> Step:
        """state = NM device state (GENERAL.STATE number), None if the device does not exist."""
        r = Step()
        if state is None or state < ABSENT_BELOW:
            if not self.absent:
                r.events.append(
                    ("WIFI_ABSENT", {"device": self.s.device, "nm_state": "none" if state is None else state})
                )
            self.absent = True
            self.down_since = self.busy_since = None
            return r
        self.absent = False
        if state == CONNECTED:
            if self.up is False and self.down_since is not None:
                r.events.append(
                    (
                        "WIFI_UP",
                        {
                            "device": self.s.device,
                            "down_s": round(mono - self.down_since),
                            "attempts": self.attempts,
                        },
                    )
                )
            self.up = True
            self.down_since = self.busy_since = self.last_attempt = self.last_full = None
            self.attempts = 0
            return r
        if self.up is not False:
            r.events.append(("WIFI_DOWN", {"device": self.s.device, "nm_state": state}))
            self.up = False
            self.down_since = mono
        if state in BUSY:
            if self.busy_since is None:
                self.busy_since = mono
            if mono - self.busy_since < self.s.busy_max_s:
                return r
        else:
            self.busy_since = None
        if mono - self.down_since < self.s.grace_s:
            return r
        if self.last_attempt is not None and mono - self.last_attempt < self.s.retry_s:
            return r
        down_s = mono - self.down_since
        full = down_s >= self.s.full_after_s and (
            self.last_full is None or mono - self.last_full >= self.s.full_every_s
        )
        self.last_attempt = mono
        if full:
            self.last_full = mono
        self.attempts += 1
        r.action, r.dry_run = ("full" if full else "normal"), self.s.dry_run
        r.events.append(
            (
                "WIFI_RECONNECT",
                {
                    "device": self.s.device,
                    "attempt": self.attempts,
                    "round": r.action,
                    "down_s": round(down_s),
                    "nm_state": state,
                    "dry_run": "yes" if self.s.dry_run else "no",
                },
            )
        )
        return r

    def result(self, ok: bool, detail: str, via: str = "device", ap: str = "") -> tuple[str, dict]:
        kv = {"device": self.s.device, "attempt": self.attempts, "via": f'"{via}"'}
        if ap:
            kv["ap"] = ap
        kv.update({"ok": "yes" if ok else "no", "detail": f'"{detail}"'})
        return "WIFI_RECONNECT_RESULT", kv


# --- one attempt: scan, then connect (pure orchestration, NM access injected) ---------------------


@dataclass
class Profile:
    name: str  # NM connection name
    ssid: str
    priority: int = 0
    bssid: str = ""  # BSSID binding in the profile ("" = none); respected (issue #9 AC1)


@dataclass
class Seen:
    ssid: str
    signal: int  # NM's percentage 0-100
    chan: str = ""
    bssid: str = ""
    in_use: bool = False  # the access point the device is connected to


def _q(text: str) -> str:
    return text.replace('"', "'")


def plan(action: str, profiles: list[Profile], seen: list[Seen]) -> list[str]:
    """Profile names to try with `connection up`, in order (after `device connect` in a normal round).

    normal: only known profiles that the scan shows, strongest first;
    full:   all known profiles, highest priority first, then the visible/stronger ones.
    """
    best = {}
    for v in seen:
        best[v.ssid] = max(best.get(v.ssid, -1), v.signal)
    if action == "normal":
        vis = [p for p in profiles if p.ssid in best]
        return [p.name for p in sorted(vis, key=lambda p: (-best[p.ssid], -p.priority, p.name))]
    return [p.name for p in sorted(profiles, key=lambda p: (-p.priority, -best.get(p.ssid, -1), p.name))]


def candidates(profiles: list[Profile], seen: list[Seen]) -> list[tuple[Profile, Seen]]:
    """Every visible access point of a known profile's SSID (issue #9 AC1): strongest first, ties by priority.
    A profile with a BSSID binding only gets that access point."""
    out = []
    for v in seen:
        for p in profiles:
            if p.ssid != v.ssid:
                continue
            if p.bssid and v.bssid and p.bssid.upper() != v.bssid.upper():
                continue
            out.append((p, v))
    return sorted(out, key=lambda c: (-c[1].signal, -c[0].priority, c[0].name, c[1].bssid))


def _label(c: tuple[Profile, Seen]) -> str:
    return f"{c[0].name}@{c[1].bssid}" if c[1].bssid else c[0].name


def try_best(wd: Watchdog, nm, profiles: list[Profile], seen: list[Seen]) -> tuple[list, bool]:
    """Connect to the best `max_aps` candidates, strongest first, until one works (issue #9 AC2/AC3)."""
    out = []
    for p, v in candidates(profiles, seen)[: wd.s.max_aps]:
        ok, detail = nm.connection_up(p.name, ap=v.bssid or None)
        out.append(wd.result(ok, detail, via=_q(p.name), ap=v.bssid))
        if ok:
            return out, True
    return out, False


def scan_summary(profiles: list[Profile], seen: list[Seen]) -> dict:
    """WIFI_SCAN fields: how many networks are visible, and each known profile with signal/channel or '-'."""
    best: dict[str, Seen] = {}
    for v in seen:
        if v.ssid not in best or v.signal > best[v.ssid].signal:
            best[v.ssid] = v
    known = []
    for p in profiles:
        v = best.get(p.ssid)
        known.append(f"{p.name}:{v.signal}/ch{v.chan}" if v else f"{p.name}:-")
    return {"visible": len({v.ssid for v in seen if v.ssid}), "known": f'"{_q(",".join(known))}"'}


def attempt(wd: Watchdog, action: str, nm) -> list[tuple[str, dict]]:
    """Run one reconnect attempt; return the log events. `nm` offers profiles(), scan(), connect_device()
    and connection_up(name), each connect returning (ok, detail). In dry run: scan and log only."""
    profiles, seen = nm.profiles(), nm.scan()
    out = [("WIFI_SCAN", {"device": wd.s.device, **scan_summary(profiles, seen)})]
    order = plan(action, profiles, seen)
    if wd.s.dry_run:
        if action == "normal":
            best = [_label(c) for c in candidates(profiles, seen)[: wd.s.max_aps]]
            would = best + (["device"] if best else [])
        else:
            would = order
        detail = "dry run, would try: " + (", ".join(would) or "nothing (no known network visible)")
        out.append(wd.result(False, _q(detail), via="-"))
        return out
    if action == "normal":
        if not order:
            out.append(wd.result(False, "no known network visible", via="-"))
            return out
        tried, ok = try_best(wd, nm, profiles, seen)
        out += tried
        if ok:
            return out
        ok, detail = nm.connect_device()
        out.append(wd.result(ok, detail, via="device"))
        return out
    if not order:
        out.append(wd.result(False, "no Wi-Fi profiles known to NetworkManager", via="-"))
    for name in order:
        ok, detail = nm.connection_up(name)
        out.append(wd.result(ok, detail, via=_q(name)))
        if ok:
            break
    return out


# --- adapter (nmcli) -----------------------------------------------------------------------------


def read_state(device: str, run=subprocess.run) -> int | None:
    """NM state number of the device, None if it does not exist or nmcli fails."""
    try:
        res = run(
            ["nmcli", "-t", "-f", "GENERAL.STATE", "device", "show", device],
            capture_output=True,
            text=True,
            timeout=15,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if res.returncode != 0:
        return None
    for line in res.stdout.splitlines():  # GENERAL.STATE:100 (connected)
        if line.startswith("GENERAL.STATE:"):
            try:
                return int(line.split(":", 1)[1].split()[0])
            except (ValueError, IndexError):
                return None
    return None


_ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


def clean(text: str) -> str:
    """nmcli output as one printable line: no terminal escapes (e.g. ESC[2K, which made journald show
    the line as blob data), no control characters, no double quotes (the value is quoted in the log line)."""
    text = _ANSI.sub("", text)
    text = "".join(c if c.isprintable() else " " for c in text)
    return " ".join(text.split()).replace('"', "'")[:160]


def _terse_split(line: str) -> list[str]:
    """Split an `nmcli -t` line at ':'; nmcli escapes ':' and '\\' in values with a backslash."""
    fields, cur, esc = [], "", False
    for c in line:
        if esc:
            cur, esc = cur + c, False
        elif c == "\\":
            esc = True
        elif c == ":":
            fields.append(cur)
            cur = ""
        else:
            cur += c
    fields.append(cur)
    return fields


def _nmcli(argv: list[str], run, timeout: float) -> subprocess.CompletedProcess | None:
    try:
        return run(["nmcli", *argv], capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return None


def wifi_profiles(run=subprocess.run) -> list[Profile]:
    """Known Wi-Fi profiles (NM connections of type 802-11-wireless) with SSID and autoconnect priority."""
    res = _nmcli(["-t", "-f", "NAME,TYPE", "connection", "show"], run, 15)
    if res is None or res.returncode != 0:
        return []
    out = []
    for line in res.stdout.splitlines():
        f = _terse_split(line)
        if len(f) != 2 or f[1] != "802-11-wireless":
            continue
        det = _nmcli(
            [
                "-g",
                "802-11-wireless.ssid,connection.autoconnect-priority,802-11-wireless.bssid",
                "connection",
                "show",
                "id",
                f[0],
            ],
            run,
            15,
        )
        lines = det.stdout.splitlines() if det is not None and det.returncode == 0 else []
        ssid = ":".join(_terse_split(lines[0])) if lines else f[0]  # undo -g's escaping of ':' and '\\'
        try:
            prio = int(lines[1]) if len(lines) > 1 else 0
        except ValueError:
            prio = 0
        bssid = ":".join(_terse_split(lines[2])).strip() if len(lines) > 2 else ""
        out.append(Profile(f[0], ssid, prio, bssid))
    return out


def scan(device: str, run=subprocess.run, rescan: bool = True) -> list[Seen]:
    """Access points with BSSID; `rescan` = a fresh radio scan (`--rescan yes` waits for it), else NM's cached
    list (no radio scan). [] if it fails."""
    res = _nmcli(
        [
            "-t",
            "-f",
            "IN-USE,BSSID,SSID,SIGNAL,CHAN",
            "device",
            "wifi",
            "list",
            "ifname",
            device,
            "--rescan",
            "yes" if rescan else "no",
        ],
        run,
        45,
    )
    if res is None or res.returncode != 0:
        return []
    out = []
    for line in res.stdout.splitlines():
        f = _terse_split(line)
        if len(f) != 5 or not f[2]:
            continue
        try:
            out.append(Seen(f[2], int(f[3]), f[4], f[1].upper(), f[0].strip() == "*"))
        except ValueError:
            continue
    return out


def connection_up(name: str, device: str, run=subprocess.run, ap: str | None = None) -> tuple[bool, str]:
    """`nmcli --wait 60 connection up id <name> ifname <device> [ap <BSSID>]`: one named profile on this
    device only; with `ap`, to that access point for this activation (the profile is not changed)."""
    argv = ["--wait", "60", "connection", "up", "id", name, "ifname", device]
    if ap:
        argv += ["ap", ap]
    res = _nmcli(argv, run, 75)
    if res is None:
        return False, "nmcli did not answer"
    return res.returncode == 0, clean(res.stdout + res.stderr)


class NM:
    """The real NetworkManager adapter for attempt()."""

    def __init__(self, device: str, run=subprocess.run):
        self.device, self.run = device, run

    def profiles(self):
        return wifi_profiles(self.run)

    def scan(self, rescan: bool = True):
        return scan(self.device, self.run, rescan)

    def connect_device(self):
        return reconnect(self.device, self.run)

    def connection_up(self, name, ap=None):
        return connection_up(name, self.device, self.run, ap)


def reconnect(device: str, run=subprocess.run) -> tuple[bool, str]:
    """`nmcli --wait 60 device connect <device>`: NM activates the best available profile for it."""
    try:
        res = run(
            ["nmcli", "--wait", "60", "device", "connect", device], capture_output=True, text=True, timeout=75
        )
    except (OSError, subprocess.SubprocessError) as e:
        return False, clean(str(e))
    text = clean(res.stdout + res.stderr)
    return res.returncode == 0, text


def run(
    wd: Watchdog,
    emit,
    mono=time.monotonic,
    sleep=time.sleep,
    state=None,
    nm=None,
    max_steps: int | None = None,
    health: wh.Health | None = None,
    hio=None,
    roam: wr.Roam | None = None,
) -> None:
    """The loop. With `health` (issue #8) it also checks a connected link; `hio` offers bcast(), ping(),
    wired(), ipv4(), diagnose() and profile() (default: wifi_health.HealthIO). With `roam` (issue #9) it moves
    to a clearly better access point while connected."""
    state = state or (lambda: read_state(wd.s.device))
    nm = nm or NM(wd.s.device)
    if health is not None and hio is None:
        hio = wh.HealthIO(wd.s.device)
    n = 0
    while max_steps is None or n < max_steps:
        t, st = mono(), state()
        r = wd.step(t, st)
        for kind, kv in r.events:
            emit(kind, kv)
        if r.action:
            for kind, kv in attempt(wd, r.action, nm):
                emit(kind, kv)
        if health is not None:
            check_health(wd, health, hio, nm, emit, t, st == CONNECTED, mono)
        if roam is not None and roam.due(t, st == CONNECTED):
            check_roam(wd, roam, nm, emit, t, health, mono)
        n += 1
        sleep(wd.s.check_s)


def check_health(wd: Watchdog, health: wh.Health, hio, nm, emit, t: float, connected: bool, mono) -> None:
    """One health step: count broadcasts, ping when due, log findings and WIFI_DIAG, re-activate if asked."""
    for kind, kv in health.wired(hio.wired()):
        emit(kind, kv)
    ping_ok = hio.ping() if health.ping_due(t, connected) else None
    bcast = hio.bcast()
    if bcast is None and not getattr(health, "bcast_unknown_logged", False):
        emit(
            "WIFI_BCAST_UNKNOWN", {"device": wd.s.device, "detail": '"cannot count broadcasts (root needed)"'}
        )
        health.bcast_unknown_logged = True
    ipv4 = hio.ipv4() if connected else None
    h = health.step(t, connected, bcast, ping_ok, ipv4)
    for kind, kv in h.events:
        emit(kind, kv)
    if h.diag:
        emit(
            "WIFI_DIAG", {"device": wd.s.device, "reason": h.diag, **health.diag_context(t), **hio.diagnose()}
        )
    if h.reconnect:
        name = hio.profile()
        emit(
            "WIFI_RECONNECT",
            {
                "device": wd.s.device,
                "round": h.reconnect,
                "profile": f'"{_q(name or "-")}"',
                "dry_run": "yes" if wd.s.dry_run else "no",
            },
        )
        if wd.s.dry_run:
            return
        profiles, seen = nm.profiles(), nm.scan()
        emit("WIFI_SCAN", {"device": wd.s.device, **scan_summary(profiles, seen)})
        tried, ok = try_best(wd, nm, profiles, seen)
        for kind, kv in tried:
            emit(kind, kv)
        if not ok:  # no candidate worked: the current profile, NM picks the access point
            ok, detail = nm.connection_up(name) if name else (False, "no active profile")
            emit(*wd.result(ok, detail, via=_q(name or "-")))
        health.reconnected(mono())


def check_roam(wd: Watchdog, roam: wr.Roam, nm, emit, t: float, health, mono) -> None:
    """One roaming check (issue #9 AC4): cheap look at the current signal, a real scan only if it is weak."""
    profiles = nm.profiles()
    seen = nm.scan(rescan=False)
    cur = next((v for v in seen if v.in_use), None)
    if roam.weak(cur.signal if cur else None):
        seen = nm.scan(rescan=True)
        cur = next((v for v in seen if v.in_use), cur)
    others = [c for c in candidates(profiles, seen) if cur is None or c[1].bssid != cur.bssid]
    best = others[0] if others else None
    go = roam.decide(
        t,
        (cur.bssid, cur.signal) if cur else None,
        (best[1].bssid, best[1].signal) if best else None,
    )
    if not go or cur is None or best is None:
        return
    p, v = best
    emit(
        "WIFI_ROAM",
        {
            "device": wd.s.device,
            "from": cur.bssid or "-",
            "from_signal": cur.signal,
            "to": v.bssid or "-",
            "to_signal": v.signal,
            "profile": f'"{_q(p.name)}"',
            "dry_run": "yes" if wd.s.dry_run else "no",
        },
    )
    if wd.s.dry_run:
        return
    ok, detail = nm.connection_up(p.name, ap=v.bssid or None)
    emit(*wd.result(ok, detail, via=_q(p.name), ap=v.bssid))
    if health is not None:
        health.reconnected(mono())


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        description="powermonitor Wi-Fi watchdog (reconnects the device after a drop)"
    )
    ap.add_argument("--device", default=Settings.device)
    ap.add_argument("--check-s", type=float, default=Settings.check_s)
    ap.add_argument("--grace-s", type=float, default=Settings.grace_s)
    ap.add_argument("--retry-s", type=float, default=Settings.retry_s)
    ap.add_argument("--busy-max-s", type=float, default=Settings.busy_max_s)
    ap.add_argument("--full-after-s", type=float, default=Settings.full_after_s)
    ap.add_argument("--full-every-s", type=float, default=Settings.full_every_s)
    hs = wh.HealthSettings
    ap.add_argument("--deaf-after-s", type=float, default=hs.deaf_after_s, help="0 = no broadcast check")
    ap.add_argument("--ping-every-s", type=float, default=hs.ping_every_s, help="0 = no router ping")
    ap.add_argument("--ping-fail-n", type=int, default=hs.ping_fail_n)
    ap.add_argument(
        "--diag-every-s", type=float, default=hs.diag_every_s, help="0 = WIFI_DIAG only on findings"
    )
    ap.add_argument("--deaf-action", choices=["reconnect", "log"], default=hs.deaf_action)
    ap.add_argument("--noip-after-s", type=float, default=hs.noip_after_s, help="0 = no IPv4 check")
    ap.add_argument("--max-aps", type=int, default=Settings.max_aps, help="access points tried per round")
    rs = wr.RoamSettings
    ap.add_argument("--roam-check-s", type=float, default=rs.check_s, help="0 = no roaming")
    ap.add_argument("--roam-below", type=int, default=rs.below, help="percent")
    ap.add_argument("--roam-margin", type=int, default=rs.margin, help="percentage points")
    ap.add_argument("--roam-confirm-n", type=int, default=rs.confirm_n)
    ap.add_argument("--roam-gap-s", type=float, default=rs.gap_s)
    ap.add_argument("--dry-run", action="store_true", help="scan and log, but never connect")
    a = ap.parse_args(argv)
    s = Settings(
        a.device,
        a.check_s,
        a.grace_s,
        a.retry_s,
        a.busy_max_s,
        a.full_after_s,
        a.full_every_s,
        a.dry_run,
        a.max_aps,
    )
    h = wh.HealthSettings(
        a.deaf_after_s, a.ping_every_s, a.ping_fail_n, a.diag_every_s, a.deaf_action, a.noip_after_s
    )
    r = wr.RoamSettings(a.roam_check_s, a.roam_below, a.roam_margin, a.roam_confirm_n, a.roam_gap_s)
    problems = s.problems() + h.problems() + r.problems()
    if problems:
        print("invalid settings: " + "; ".join(problems), file=sys.stderr)
        return 2
    synced = NtpSynced()

    def emit(kind, kv):
        print(format_event(kind, now_wall(), synced(), **kv), flush=True)

    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    emit(
        "START",
        {
            "device": s.device,
            "grace_s": s.grace_s,
            "retry_s": s.retry_s,
            "full_after_s": s.full_after_s,
            "deaf_after_s": h.deaf_after_s,
            "diag_every_s": h.diag_every_s,
            "deaf_action": h.deaf_action,
            "noip_after_s": h.noip_after_s,
            "max_aps": s.max_aps,
            "roam_check_s": r.check_s,
            "roam_below": r.below,
            "roam_margin": r.margin,
            "dry_run": "yes" if s.dry_run else "no",
        },
    )
    try:
        run(Watchdog(s), emit, health=wh.Health(h, s.device), roam=wr.Roam(r) if r.check_s > 0 else None)
    finally:
        emit("STOP", {"device": s.device})
    return 0


if __name__ == "__main__":
    sys.exit(main())
