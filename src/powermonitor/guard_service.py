"""undervolt-guard: run the power guard on aletheia (issue 03).

Started by /usr/local/bin/undervolt-guard.sh (deploy/aletheia/) from undervolt-guard.service, as root
(needs I2C and poweroff). Lines go to day files in --log-dir (buffer for the cloud upload, issue #5);
event lines are fsynced at once. HEARTBEATs only overwrite <state-dir>/alive. A STOP line is written when
systemd stops the service (SIGTERM); a run that ends without it is reported as UNCLEAN_BOOT /
UNCLEAN_RESTART at the next start. SIGUSR1 logs a STATUS line and triggers an upload:
    sudo systemctl kill -s USR1 undervolt-guard.service

    python3 -m powermonitor.guard_service --config guard.toml --log-dir /var/log/powermonitor
    python3 -m powermonitor.guard_service --config guard.toml --check-config
"""

from __future__ import annotations

import argparse
import contextlib
import os
import signal
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

from powermonitor.cloud import DavClient, Uploader, read_password
from powermonitor.guard import ConfigError, Guard, format_event, load_config, previous_run
from powermonitor.ina219 import DEFAULT_ADDR, INA219
from powermonitor.logstore import AliveFile, DayLog

TAIL_BYTES = 16384


def now_wall() -> datetime:
    return datetime.now().astimezone()


class Events:
    """Formats and routes event lines.

    - HEARTBEAT goes only to the alive file (with boot_id), never to the log (keeps the log small).
    - STOP and LOW_BATTERY_SHUTDOWN go to the log and the alive file (clean-end marker).
    - Everything else goes to the log; READING lines are not echoed to the journal.
    `on_event` is called after every non-READING log line (wakes the cloud upload)."""

    def __init__(self, writer, synced, wall=now_wall, echo=print, alive=None, boot="", on_event=None):
        self.writer = writer
        self.synced = synced
        self.wall = wall
        self.echo = echo
        self.alive = alive
        self.boot = boot
        self.on_event = on_event

    def emit(self, kind: str, wall: datetime | None = None, **kv) -> str:
        wall = wall or self.wall()
        if kind == "HEARTBEAT" and self.alive is not None:
            line = format_event(kind, wall, self.synced(), **kv, boot_id=self.boot)
            self.alive.write(line)
            return line
        line = format_event(kind, wall, self.synced(), **kv)
        self.writer.write(line)
        if self.alive is not None and kind in ("STOP", "LOW_BATTERY_SHUTDOWN"):
            self.alive.write(format_event(kind, wall, self.synced(), **kv, boot_id=self.boot))
        if kind not in ("HEARTBEAT", "READING"):
            self.echo(line)
            if self.on_event:
                self.on_event()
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
    status_request: threading.Event | None = None,
    status_extra=None,
) -> None:
    """Main loop. read() returns (bus_v, current_ma) or raises. shutdown() is called at most once,
    and never in dry-run mode. When status_request is set (SIGUSR1), a STATUS line is logged;
    status_extra() adds fields to it (the upload state)."""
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
            if kind == "STATUS" and status_extra is not None:
                kv.update(status_extra())
            events.emit(kind, t, **kv)
        if status_request is not None and status_request.is_set():
            status_request.clear()
            kind, kv = guard.status()
            if status_extra is not None:
                kv.update(status_extra())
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


def start_uploader(cfg, log_dir: Path):
    """Background cloud upload, or None (with a message) if not configured."""
    if not cfg.cloud_url:
        print("cloud upload off (no cloud_url in the config)", file=sys.stderr)
        return None
    password = read_password(os.environ, Path(cfg.cloud_password_file))
    if not password:
        print(f"cloud upload off: no APP_PASSWORD (env or {cfg.cloud_password_file})", file=sys.stderr)
        return None
    client = DavClient(cfg.cloud_url, cfg.cloud_user, cfg.cloud_dir, password)
    up = Uploader(log_dir, client, cfg.upload_interval_s, cfg.keep_days)
    up.start()
    return up


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="powermonitor UPS guard")
    ap.add_argument("--config", required=True)
    ap.add_argument("--log-dir", default="/var/log/powermonitor", help="day files YYYY-MM-DD.log")
    ap.add_argument("--log", help="deprecated: its directory is used as --log-dir")
    ap.add_argument("--state-dir", default="/var/lib/powermonitor", help="alive file")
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

    ina = INA219(open_bus(a.bus), a.addr, cfg.shunt_ohm)
    log_dir = Path(a.log).parent if a.log else Path(a.log_dir)
    alive = AliveFile(Path(a.state_dir) / "alive")
    me = boot_id()
    previous = previous_run([alive.read()], me)
    daylog = DayLog(log_dir)
    uploader = start_uploader(cfg, log_dir)
    events = Events(daylog, NtpSynced(), alive=alive, boot=me, on_event=uploader.wake if uploader else None)
    status_request = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    signal.signal(signal.SIGUSR1, lambda *_: status_request.set())
    try:
        if previous:
            events.emit(previous[0], **previous[1])
        events.emit(
            "START",
            boot_id=me,
            dry_run="yes" if cfg.dry_run else "no",
            shutdown_v=cfg.shutdown_v,
            shunt_ohm=cfg.shunt_ohm,
            interval_s=cfg.interval_s,
            cloud="on" if uploader else "off",
        )
        with contextlib.suppress(OSError):  # read_raw() retries the setup; errors are counted by the guard
            ina.configure()

        def read():
            s = ina.read()
            return s.bus_v, s.current_ma

        try:
            run(
                Guard(cfg),
                read,
                events,
                poweroff,
                status_request=status_request,
                status_extra=uploader.status_kv if uploader else lambda: {"upload": "off"},
            )
        finally:
            events.emit("STOP")
    finally:
        daylog.close()
        if uploader:  # stop the upload thread, then the last upload alone (no concurrent PUT, issue #6 AC4)
            with contextlib.suppress(Exception):
                uploader.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
