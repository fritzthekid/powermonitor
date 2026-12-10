"""Issue 02, AC1 (probe line format, flush/fsync, read errors) and AC5 (--until-low never shuts down)."""

import io
import re
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from powermonitor import probe
from powermonitor.fakebus import FakeBus
from powermonitor.ina219 import CALIBRATION, INA219, REG_BUS, REG_CALIBRATION, REG_CURRENT, Raw, scale
from powermonitor.probe import SyncedAppender, format_error, format_sample, run

T0 = datetime(2026, 12, 10, 15, 0, 0)
LINE_RE = re.compile(
    r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d -?\d+\.\d{3} -?\d+\.\d{2} -?\d+\.\d -?\d+\.\d{3}"
    r"( [0-9a-f]{4}){5}$"
)


class Clock:
    def __init__(self):
        self.t = 0.0

    def mono(self):
        return self.t

    def wall(self):
        return T0 + timedelta(seconds=self.t)

    def sleep(self, d):
        self.t += d


class Out:
    """SyncedAppender on a StringIO, recording fsync times."""

    def __init__(self, clock, interval=10.0):
        self.buf = io.StringIO()
        self.buf.fileno = lambda: 99
        self.fsyncs = []
        self.appender = SyncedAppender(self.buf, interval, clock.mono, lambda fd: self.fsyncs.append(clock.t))

    def lines(self):
        return self.buf.getvalue().splitlines()


def sample(bus_v=7.4, current_ma=-200.0):
    bus = int(round(bus_v / 0.004)) << 3
    cur = int(round(current_ma * 10)) & 0xFFFF
    return scale(Raw(shunt=cur, bus=bus, current=cur, power=150, cal=CALIBRATION))


# --- AC1: line format --------------------------------------------------------------------------
def test_ac1_sample_line_format():
    line = format_sample(T0, sample(7.432, -20.3))
    assert line == "2026-12-10 15:00:00 7.432 -2.03 -20.3 0.300 ff35 3a10 ff35 0096 1000"
    assert LINE_RE.match(line)


def test_ac1_error_line_is_single_line_err():
    line = format_error(T0, OSError(121, "Remote I/O\nerror"))
    assert line.startswith("2026-12-10 15:00:00 ERR ")
    assert "\n" not in line


def test_ac1_probe_samples_once_per_second_on_fixed_grid():
    c = Clock()
    o = Out(c)
    calls = []

    def read():
        calls.append(c.t)
        c.t += 0.3  # a slow read must not shift the grid
        return sample()

    run(read, o.appender, c.wall, c.mono, c.sleep, max_samples=5)
    assert calls == pytest.approx([0, 1, 2, 3, 4])
    assert [line[:19] for line in o.lines()] == [f"2026-12-10 15:00:0{i}" for i in range(5)]
    assert all(LINE_RE.match(line) for line in o.lines())


def test_ac1_read_errors_are_logged_and_do_not_stop_the_probe():
    c = Clock()
    o = Out(c)
    results = iter([sample(), OSError(121, "Remote I/O error"), OSError(5, "x"), sample()])

    def read():
        r = next(results)
        if isinstance(r, Exception):
            raise r
        return r

    run(read, o.appender, c.wall, c.mono, c.sleep, max_samples=4)
    kinds = [line.split()[2] for line in o.lines()]
    assert kinds[0] != "ERR" and kinds[1:3] == ["ERR", "ERR"] and kinds[3] != "ERR"


def test_ac1_every_line_is_flushed():
    c = Clock()
    flushed = []

    class F(io.StringIO):
        def flush(self):
            flushed.append(self.getvalue().count("\n"))

        def fileno(self):
            return 99

    out = SyncedAppender(F(), 10, c.mono, lambda fd: None)
    for i in range(3):
        out.write(f"line {i}")
    assert flushed == [1, 2, 3]


def test_ac1_fsync_at_most_every_10_s():
    c = Clock()
    o = Out(c)
    run(lambda: sample(), o.appender, c.wall, c.mono, c.sleep, max_samples=35)
    assert o.fsyncs == [0, 10, 20, 30]
    assert all(b - a >= 10 for a, b in zip(o.fsyncs, o.fsyncs[1:], strict=False))


def test_ac1_final_sync_writes_pending_lines():
    c = Clock()
    o = Out(c)
    run(lambda: sample(), o.appender, c.wall, c.mono, c.sleep, max_samples=3)
    o.appender.sync()
    assert o.fsyncs == [0, 3]


def test_ac1_probe_with_fake_bus_end_to_end():
    c = Clock()
    o = Out(c)
    b = FakeBus({REG_CALIBRATION: CALIBRATION, REG_BUS: 1858 << 3, REG_CURRENT: 0xFFFF - 202})
    ina = INA219(b)
    b.fail.append(REG_BUS)
    run(ina.read, o.appender, c.wall, c.mono, c.sleep, max_samples=2)
    assert o.lines()[0].split()[2] == "ERR"
    assert o.lines()[1].split()[2:5] == ["7.432", "0.00", "-20.3"]


# --- AC5: --until-low ends the run, never shuts down -----------------------------------------
def run_voltages(volts, until_low, low_count=3):
    c = Clock()
    o = Out(c)
    it = iter(volts)
    reason = run(
        lambda: sample(next(it)),
        o.appender,
        c.wall,
        c.mono,
        c.sleep,
        until_low=until_low,
        low_count=low_count,
        max_samples=len(volts),
    )
    return reason, o.lines()


def test_ac5_until_low_stops_after_consecutive_low_samples():
    reason, lines = run_voltages([6.5, 6.1, 5.9, 5.9, 5.8, 5.7], until_low=6.0)
    assert reason == "low"
    assert len([line for line in lines if not line.startswith("#")]) == 5
    assert lines[-1].startswith("# until-low")


def test_ac5_single_low_sample_does_not_stop():
    reason, _ = run_voltages([6.5, 5.9, 6.5, 5.9, 5.9, 6.5], until_low=6.0)
    assert reason == "max_samples"


def test_ac5_read_error_resets_low_count():
    c = Clock()
    o = Out(c)
    seq = iter([5.9, 5.9, None, 5.9, 5.9, 6.5])

    def read():
        v = next(seq)
        if v is None:
            raise OSError("x")
        return sample(v)

    assert run(read, o.appender, c.wall, c.mono, c.sleep, until_low=6.0, max_samples=6) == "max_samples"


def test_ac5_probe_contains_no_shutdown_call():
    src = Path(probe.__file__).read_text()
    for word in ("poweroff", "reboot", "shutdown", "halt", "systemctl", "subprocess", "os.system"):
        assert word not in src, word
