"""ups-probe: log the UPS HAT's INA219 once per second (issue 02).

Line format (space separated, one sample per line):

    YYYY-MM-DD HH:MM:SS bus_V shunt_mV current_mA power_W raw_shunt raw_bus raw_current raw_power raw_cal

The raw_* columns are the register values in hex. raw_cal is the calibration register as read before it
is rewritten: anything other than 0x1000 means the chip lost its setup. Read errors give
`YYYY-MM-DD HH:MM:SS ERR <message>` and the probe continues. Lines starting with `#` are comments.

Each line is flushed. fsync runs at most every `fsync_interval` seconds (SD-card wear), and on exit.
`--until-low V` ends the run (exit code 0) after `low_count` consecutive samples below V. The probe
never shuts anything down.

Run on aletheia: bin/ups-probe --out ~/ups-probe.csv   (or: python3 -m powermonitor.probe ...)
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from datetime import datetime

from powermonitor.ina219 import DEFAULT_ADDR, INA219, Sample

TIME_FMT = "%Y-%m-%d %H:%M:%S"
COLUMNS = "date time bus_V shunt_mV current_mA power_W raw_shunt raw_bus raw_current raw_power raw_cal"


def format_sample(wall: datetime, s: Sample) -> str:
    r = s.raw
    return (
        f"{wall.strftime(TIME_FMT)} {s.bus_v:.3f} {s.shunt_mv:.2f} {s.current_ma:.1f} {s.power_w:.3f} "
        f"{r.shunt:04x} {r.bus:04x} {r.current:04x} {r.power:04x} {r.cal:04x}"
    )


def format_error(wall: datetime, exc: BaseException) -> str:
    msg = " ".join(f"{type(exc).__name__}: {exc}".split())  # always one line
    return f"{wall.strftime(TIME_FMT)} ERR {msg}"


class SyncedAppender:
    """Write lines, flush each one, fsync at most every `interval` seconds (monotonic clock)."""

    def __init__(self, f, interval: float = 10.0, clock=time.monotonic, fsync=os.fsync):
        self.f = f
        self.interval = interval
        self.clock = clock
        self.fsync = fsync
        self.last_sync: float | None = None
        self.dirty = False

    def write(self, line: str) -> None:
        self.f.write(line + "\n")
        self.f.flush()
        self.dirty = True
        now = self.clock()
        if self.last_sync is None or now - self.last_sync >= self.interval:
            self.sync(now)

    def sync(self, now: float | None = None) -> None:
        if self.dirty:
            self.fsync(self.f.fileno())
            self.dirty = False
        self.last_sync = self.clock() if now is None else now


def run(
    read,
    out: SyncedAppender,
    wall=lambda: datetime.now().astimezone(),
    mono=time.monotonic,
    sleep=time.sleep,
    interval: float = 1.0,
    until_low: float | None = None,
    low_count: int = 3,
    max_samples: int | None = None,
) -> str:
    """Sample until stopped. `read()` returns a Sample or raises. Returns why it stopped."""
    start = mono()
    n = 0
    low = 0
    while max_samples is None or n < max_samples:
        now = wall()
        try:
            s = read()
        except Exception as e:  # any read problem is logged, never fatal
            out.write(format_error(now, e))
            low = 0
        else:
            out.write(format_sample(now, s))
            low = low + 1 if until_low is not None and s.bus_v < until_low else 0
            if until_low is not None and low >= low_count:
                out.write(f"# until-low: bus_V < {until_low} for {low_count} samples, stopping")
                return "low"
        n += 1
        delay = start + n * interval - mono()  # fixed grid, no drift
        if delay > 0:
            sleep(delay)
    return "max_samples"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Log UPS HAT INA219 readings once per second.")
    ap.add_argument("--out", required=True, help="file to append to")
    ap.add_argument("--addr", type=lambda v: int(v, 0), default=DEFAULT_ADDR, help="I2C address (0x42)")
    ap.add_argument("--bus", type=int, default=1, help="I2C bus number (1)")
    ap.add_argument("--interval", type=float, default=1.0, help="seconds between samples (1)")
    ap.add_argument("--fsync-interval", type=float, default=10.0, help="max seconds between fsyncs (10)")
    ap.add_argument("--until-low", type=float, metavar="V", help="stop after 3 samples below V")
    a = ap.parse_args(argv)

    from powermonitor.adapters.i2c import open_bus

    ina = INA219(open_bus(a.bus), a.addr)
    with open(a.out, "a", encoding="ascii") as f:
        out = SyncedAppender(f, a.fsync_interval)
        out.write(
            f"# ups-probe start {datetime.now().astimezone().strftime(TIME_FMT)} addr=0x{a.addr:02x} "
            f"bus={a.bus} interval={a.interval} until_low={a.until_low}"
        )
        out.write(f"# columns: {COLUMNS}")
        try:
            ina.configure()
        except OSError as e:
            out.write(format_error(datetime.now().astimezone(), e))  # read_raw retries the setup
        try:
            reason = run(ina.read, out, interval=a.interval, until_low=a.until_low)
        except KeyboardInterrupt:
            reason = "interrupted"
        out.write(f"# ups-probe stop {datetime.now().astimezone().strftime(TIME_FMT)} reason={reason}")
        out.sync()
    return 0


if __name__ == "__main__":
    sys.exit(main())
