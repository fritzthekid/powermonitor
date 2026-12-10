"""undervolt-guard: run the power guard on aletheia (issue 03).

Started by /usr/local/bin/undervolt-guard.sh (deploy/aletheia/) from undervolt-guard.service, as root
(needs I2C and poweroff). Every event line is flushed and fsynced. A STOP line is written when systemd
stops the service (SIGTERM); a run that ends without it is reported as UNCLEAN_BOOT / UNCLEAN_RESTART
at the next start.

    python3 -m powermonitor.guard_service --config guard.toml --log /var/log/powermonitor/guard.log
    python3 -m powermonitor.guard_service --config guard.toml --check-config
"""

from __future__ import annotations

import argparse
import contextlib
import os
import signal
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

from powermonitor.guard import ConfigError, Guard, format_event, load_config, previous_run
from powermonitor.ina219 import DEFAULT_ADDR, INA219
from powermonitor.probe import SyncedAppender

TAIL_BYTES = 16384


def now_wall() -> datetime:
    return datetime.now().astimezone()


class Events:
    """Formats and writes event lines: flush + fsync per line (interval 0), copy to stdout (journal)
    for everything except heartbeats."""

    def __init__(self, appender: SyncedAppender, synced, wall=now_wall, echo=print):
        self.appender = appender
        self.synced = synced
        self.wall = wall
        self.echo = echo

    def emit(self, kind: str, wall: datetime | None = None, **kv) -> str:
        line = format_event(kind, wall or self.wall(), self.synced(), **kv)
        self.appender.write(line)
        if kind != "HEARTBEAT":
            self.echo(line)
        return line


def run(
    guard: Guard,
    read,
    events: Events,
    shutdown,
    mono=time.monotonic,
    wall=now_wall,
    sleep=time.sleep,
    max_steps: int | None = None,
) -> None:
    """Main loop. read() returns (bus_v, current_ma) or raises. shutdown() is called at most once,
    and never in dry-run mode."""
    start = mono()
    n = 0
    while max_steps is None or n < max_steps:
        t = wall()
        try:
            sample = read()
        except Exception:  # read errors are counted by the guard, never fatal
            sample = None
        r = guard.step(mono(), t, sample)
        for kind, kv in r.events:
            events.emit(kind, t, **kv)
        if r.shutdown and not guard.cfg.dry_run:
            shutdown()
        n += 1
        delay = start + n * guard.cfg.interval_s - mono()
        if delay > 0:
            sleep(delay)


def read_tail(path: Path, size: int = TAIL_BYTES) -> list[str]:
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell() - size))
            data = f.read().decode("ascii", errors="replace")
    except FileNotFoundError:
        return []
    lines = data.splitlines()
    return lines[1:] if len(data) >= size else lines  # first line may be cut


# --- adapters (hardware / system) ----------------------------------------------------------------


class NtpSynced:
    """timedatectl show -p NTPSynchronized. Once 'yes' it stays yes (no more subprocess calls)."""

    def __init__(self, run=subprocess.run):
        self.run = run
        self.synced = False

    def __call__(self) -> bool:
        if not self.synced:
            try:
                out = self.run(
                    ["timedatectl", "show", "-p", "NTPSynchronized", "--value"],
                    capture_output=True,
                    text=True,
                    timeout=5,
                ).stdout
                self.synced = out.strip() == "yes"
            except (OSError, subprocess.SubprocessError):
                return False
        return self.synced


def boot_id() -> str:
    try:
        return Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    except OSError:
        return "unknown"


def poweroff() -> None:
    """The only place that powers the Pi off."""
    subprocess.run(["systemctl", "poweroff"], check=False)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="powermonitor UPS guard")
    ap.add_argument("--config", required=True)
    ap.add_argument("--log", default="/var/log/powermonitor/guard.log")
    ap.add_argument("--dry-run", action="store_true", help="never shut down (overrides the config)")
    ap.add_argument("--check-config", action="store_true", help="validate the config and exit")
    ap.add_argument("--addr", type=lambda v: int(v, 0), default=DEFAULT_ADDR)
    ap.add_argument("--bus", type=int, default=1)
    a = ap.parse_args(argv)

    try:
        cfg = load_config(Path(a.config).read_text())
    except (OSError, ConfigError) as e:
        print(f"config error: {a.config}: {e}", file=sys.stderr)
        return 2
    if a.dry_run and not cfg.dry_run:
        cfg = type(cfg)(**{**cfg.__dict__, "dry_run": True})
    if a.check_config:
        print(f"config ok: {cfg}")
        return 0

    from powermonitor.adapters.i2c import open_bus

    ina = INA219(open_bus(a.bus), a.addr)
    log = Path(a.log)
    previous = previous_run(read_tail(log), boot_id())
    with open(log, "a", encoding="ascii") as f:
        events = Events(SyncedAppender(f, interval=0), NtpSynced())
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
        if previous:
            events.emit(previous[0], **previous[1])
        events.emit(
            "START",
            boot_id=boot_id(),
            dry_run="yes" if cfg.dry_run else "no",
            shutdown_v=cfg.shutdown_v,
            interval_s=cfg.interval_s,
        )
        with contextlib.suppress(OSError):  # read_raw() retries the setup; errors are counted by the guard
            ina.configure()

        def read():
            s = ina.read()
            return s.bus_v, s.current_ma

        try:
            run(Guard(cfg), read, events, poweroff)
        finally:
            events.emit("STOP")
    return 0


if __name__ == "__main__":
    sys.exit(main())
