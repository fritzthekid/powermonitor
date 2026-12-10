"""ups-analyze: read a ups-probe file and report transitions, gaps, low voltage and anomalies (issue 02).

Output: one finding per line, `KIND key=value ...`:

    TRANSITION       at, direction (charge->discharge | discharge->charge), median current/voltage in the
                     `window` seconds before and after, settle_s (time to the first stable sample)
    BELOW            first/last sample below --below V, count
    GAP              consecutive samples more than `max_gap` seconds apart (ERR lines are not samples)
    ANOMALY_LOW_DISCHARGE  discharging (current < 0) but |current| < low_ma for >= min_duration s,
                     while an expected load is configured
    SUMMARY          sample and error counts

Sign changes use a deadband: |current| <= deadband_ma keeps the previous sign, so noise around 0 mA
is not a transition. Pure functions; the CLI only reads the file and prints.
"""

from __future__ import annotations

import argparse
import statistics
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta

TIME_FMT = "%Y-%m-%d %H:%M:%S"


@dataclass(frozen=True)
class Point:
    t: datetime
    bus_v: float
    current_ma: float


@dataclass(frozen=True)
class Config:
    deadband_ma: float = 5.0
    window_s: float = 10.0
    stable_n: int = 5
    stable_ma: float = 15.0
    max_gap_s: float = 3.0
    below_v: float | None = None
    expected_load_ma: float | None = 150.0
    low_ma: float = 50.0
    min_duration_s: float = 5.0


def parse(lines) -> tuple[list[Point], int]:
    """Samples and the number of ERR lines. Comments and malformed lines are skipped."""
    points, errors = [], 0
    for line in lines:
        p = line.split()
        if len(p) < 3 or line.startswith("#"):
            continue
        if p[2] == "ERR":
            errors += 1
            continue
        try:
            t = datetime.strptime(f"{p[0]} {p[1]}", TIME_FMT)
            points.append(Point(t, float(p[2]), float(p[4])))
        except (ValueError, IndexError):
            continue
    return points, errors


def _sign(current: float, deadband: float) -> int:
    return 1 if current > deadband else -1 if current < -deadband else 0


@dataclass(frozen=True)
class Transition:
    index: int
    t: datetime
    direction: str


def transitions(points: list[Point], deadband: float) -> list[Transition]:
    out, state = [], 0
    for i, p in enumerate(points):
        s = _sign(p.current_ma, deadband)
        if s == 0:
            continue
        if state and s != state:
            out.append(Transition(i, p.t, "charge->discharge" if s < 0 else "discharge->charge"))
        state = s
    return out


def medians(points: list[Point], t: datetime, window: float) -> tuple[dict, dict]:
    """Median current and voltage in [t-window, t) and [t, t+window)."""
    w = timedelta(seconds=window)

    def med(sel):
        if not sel:
            return {"current_ma": None, "bus_v": None}
        return {
            "current_ma": statistics.median(p.current_ma for p in sel),
            "bus_v": statistics.median(p.bus_v for p in sel),
        }

    before = [p for p in points if t - w <= p.t < t]
    after = [p for p in points if t <= p.t < t + w]
    return med(before), med(after)


def settle_time(points: list[Point], start: int, n: int, tolerance: float) -> float | None:
    """Seconds from points[start] to the first sample that begins n consecutive samples within tolerance."""
    for i in range(start, len(points) - n + 1):
        run = [p.current_ma for p in points[i : i + n]]
        if max(run) - min(run) <= tolerance:
            return (points[i].t - points[start].t).total_seconds()
    return None


def gaps(points: list[Point], max_gap: float) -> list[tuple[datetime, datetime, float]]:
    out = []
    for a, b in zip(points, points[1:], strict=False):
        d = (b.t - a.t).total_seconds()
        if d > max_gap:
            out.append((a.t, b.t, d))
    return out


def below(points: list[Point], level: float) -> list[Point]:
    return [p for p in points if p.bus_v < level]


def low_discharge(points: list[Point], cfg: Config) -> list[tuple[datetime, datetime, float, float]]:
    """Runs of discharge samples (current < 0) with |current| < low_ma lasting >= min_duration.
    A gap > max_gap ends a run. Empty if no expected load is configured."""
    if cfg.expected_load_ma is None:
        return []
    out, run = [], []

    def close():
        if run and (run[-1].t - run[0].t).total_seconds() >= cfg.min_duration_s:
            out.append(
                (
                    run[0].t,
                    run[-1].t,
                    (run[-1].t - run[0].t).total_seconds(),
                    statistics.median(p.current_ma for p in run),
                )
            )

    for p in points:
        hit = p.current_ma < 0 and abs(p.current_ma) < cfg.low_ma
        if hit and run and (p.t - run[-1].t).total_seconds() > cfg.max_gap_s:
            close()
            run = []
        if hit:
            run.append(p)
        else:
            close()
            run = []
    close()
    return out


def q(t: datetime) -> str:
    return '"' + t.strftime(TIME_FMT) + '"'


def _f(v, fmt):
    return "na" if v is None else format(v, fmt)


def report(points: list[Point], errors: int, cfg: Config) -> list[str]:
    lines = []
    for tr in transitions(points, cfg.deadband_ma):
        b, a = medians(points, tr.t, cfg.window_s)
        settle = settle_time(points, tr.index, cfg.stable_n, cfg.stable_ma)
        lines.append(
            f"TRANSITION at={q(tr.t)} direction={tr.direction} "
            f"before_ma={_f(b['current_ma'], '.1f')} before_v={_f(b['bus_v'], '.3f')} "
            f"after_ma={_f(a['current_ma'], '.1f')} after_v={_f(a['bus_v'], '.3f')} "
            f"settle_s={_f(settle, '.0f')}"
        )
    if cfg.below_v is not None:
        low = below(points, cfg.below_v)
        if low:
            lines.append(
                f"BELOW level_v={cfg.below_v} first={q(low[0].t)} "
                f"last={q(low[-1].t)} count={len(low)} min_v={min(p.bus_v for p in low):.3f}"
            )
    for a, b, d in gaps(points, cfg.max_gap_s):
        lines.append(f"GAP from={q(a)} to={q(b)} seconds={d:.0f}")
    for a, b, d, m in low_discharge(points, cfg):
        lines.append(
            f"ANOMALY_LOW_DISCHARGE from={q(a)} to={q(b)} "
            f"seconds={d:.0f} median_ma={m:.1f} expected_load_ma={cfg.expected_load_ma:g}"
        )
    lines.append(f"SUMMARY samples={len(points)} errors={errors}")
    return lines


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Analyse a ups-probe file.")
    ap.add_argument("file")
    ap.add_argument("--below", type=float, metavar="V", help="report samples below this bus voltage")
    ap.add_argument(
        "--expected-load-ma",
        type=float,
        default=150.0,
        help="expected discharge current; 0 disables the anomaly flag",
    )
    ap.add_argument("--deadband-ma", type=float, default=5.0)
    a = ap.parse_args(argv)
    cfg = Config(
        deadband_ma=a.deadband_ma,
        below_v=a.below,
        expected_load_ma=a.expected_load_ma or None,
    )
    with open(a.file, encoding="ascii", errors="replace") as f:
        points, errors = parse(f)
    print("\n".join(report(points, errors, cfg)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
