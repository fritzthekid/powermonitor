"""Wi-Fi watchdog for aletheia (issue #6 AC1).

The access point sometimes vanishes for 30-40 s (beacon loss). When it is back, it first rejects the client
with a stale association (PREV_AUTH_NOT_VALID); wpa_supplicant reads that as a wrong key, NetworkManager asks
for a new one, has no secret agent on a headless Pi, fails with `no-secrets` and blocks the profile for good.
A plain `nmcli device connect wlan0` a little later works. This watchdog does exactly that:

- "down" = the device is not `connected` (NM state 100); a missing stick (state < 30) is never acted on;
- first reconnect after `grace_s` down (default 45 s: the AP must have dropped its stale state),
  then again every `retry_s` (default 120 s) while it stays down;
- no attempt while NM is busy connecting by itself (states 40-90), unless that lasts longer than `busy_max_s`;
- reconnects the *device*, so NM picks the best visible profile by priority (works at home and at the
  production site without configuration). Never touches other devices, the firewall, or reboots.

Lines go to stdout (journal) in the guard's line format: WIFI_DOWN, WIFI_RECONNECT, WIFI_RECONNECT_RESULT,
WIFI_UP, WIFI_ABSENT, START/STOP. Decision logic (`Watchdog`) is pure; nmcli lives in the adapter below.
"""

from __future__ import annotations

import argparse
import re
import signal
import subprocess
import sys
import time
from dataclasses import dataclass, field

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
    dry_run: bool = False

    def problems(self) -> list[str]:
        out = []
        if not self.device or any(c.isspace() for c in self.device):
            out.append("device must be a single interface name")
        if self.check_s <= 0:
            out.append("check_s must be > 0")
        if self.grace_s < 0 or self.retry_s <= 0 or self.busy_max_s < 0:
            out.append("grace_s, busy_max_s must be >= 0 and retry_s > 0")
        return out


@dataclass
class Step:
    events: list[tuple[str, dict]] = field(default_factory=list)
    reconnect: bool = False  # caller runs `nmcli device connect <device>` and reports via Watchdog.result()


class Watchdog:
    def __init__(self, s: Settings):
        self.s = s
        self.up: bool | None = None  # unknown at start
        self.absent = False
        self.down_since: float | None = None
        self.busy_since: float | None = None
        self.last_attempt: float | None = None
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
            self.down_since = self.busy_since = self.last_attempt = None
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
        self.last_attempt = mono
        self.attempts += 1
        r.events.append(
            (
                "WIFI_RECONNECT",
                {
                    "device": self.s.device,
                    "attempt": self.attempts,
                    "down_s": round(mono - self.down_since),
                    "nm_state": state,
                    "dry_run": "yes" if self.s.dry_run else "no",
                },
            )
        )
        r.reconnect = not self.s.dry_run
        return r

    def result(self, ok: bool, detail: str) -> tuple[str, dict]:
        return (
            "WIFI_RECONNECT_RESULT",
            {
                "device": self.s.device,
                "attempt": self.attempts,
                "ok": "yes" if ok else "no",
                "detail": f'"{detail}"',
            },
        )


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
    connect=None,
    max_steps: int | None = None,
) -> None:
    state = state or (lambda: read_state(wd.s.device))
    connect = connect or (lambda: reconnect(wd.s.device))
    n = 0
    while max_steps is None or n < max_steps:
        r = wd.step(mono(), state())
        for kind, kv in r.events:
            emit(kind, kv)
        if r.reconnect:
            emit(*wd.result(*connect()))
        n += 1
        sleep(wd.s.check_s)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        description="powermonitor Wi-Fi watchdog (reconnects the device after a drop)"
    )
    ap.add_argument("--device", default=Settings.device)
    ap.add_argument("--check-s", type=float, default=Settings.check_s)
    ap.add_argument("--grace-s", type=float, default=Settings.grace_s)
    ap.add_argument("--retry-s", type=float, default=Settings.retry_s)
    ap.add_argument("--busy-max-s", type=float, default=Settings.busy_max_s)
    ap.add_argument("--dry-run", action="store_true", help="log WIFI_RECONNECT but do not run nmcli connect")
    a = ap.parse_args(argv)
    s = Settings(a.device, a.check_s, a.grace_s, a.retry_s, a.busy_max_s, a.dry_run)
    if s.problems():
        print("invalid settings: " + "; ".join(s.problems()), file=sys.stderr)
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
            "dry_run": "yes" if s.dry_run else "no",
        },
    )
    try:
        run(Watchdog(s), emit)
    finally:
        emit("STOP", {"device": s.device})
    return 0


if __name__ == "__main__":
    sys.exit(main())
