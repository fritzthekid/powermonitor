"""Issue 02, AC4: analysis of probe files, on synthetic series."""

from datetime import datetime, timedelta

import pytest

from powermonitor.analyze import (
    Config,
    Point,
    below,
    gaps,
    low_discharge,
    medians,
    parse,
    report,
    settle_time,
    transitions,
)

T0 = datetime(2026, 12, 10, 15, 0, 0)


def series(currents, volts=None, start=0, step=1.0):
    volts = volts or [8.4] * len(currents)
    return [
        Point(T0 + timedelta(seconds=start + i * step), v, c)
        for i, (c, v) in enumerate(zip(currents, volts, strict=True))
    ]


def pull_test():
    """60 s charging at +180 mA / 8.0 V, then 60 s discharging at -200 mA / 7.4 V."""
    return series([180.0] * 60 + [-200.0] * 60, [8.0] * 60 + [7.4] * 60)


# --- AC4 parsing -------------------------------------------------------------------------------
def test_ac4_parse_probe_lines_errors_and_comments():
    lines = [
        "# ups-probe start ...",
        "2026-12-10 15:00:00 7.432 -2.03 -20.3 0.150 ff35 1d08 ff35 004b 1000",
        "2026-12-10 15:00:01 ERR OSError: [Errno 121] Remote I/O error",
        "garbage",
        "2026-12-10 15:00:02 7.430 -2.02 -20.2 0.150 ff36 1d08 ff36 004b 1000",
    ]
    points, errors = parse(lines)
    assert errors == 1
    assert [(p.t.second, p.bus_v, p.current_ma) for p in points] == [(0, 7.432, -20.3), (2, 7.43, -20.2)]


# --- AC4a: sign changes with timestamp -------------------------------------------------------
def test_ac4a_each_sign_change_with_timestamp_and_direction():
    pts = series([180.0] * 5 + [-200.0] * 5 + [150.0] * 5)
    tr = transitions(pts, deadband=5)
    assert [(t.t, t.direction) for t in tr] == [
        (T0 + timedelta(seconds=5), "charge->discharge"),
        (T0 + timedelta(seconds=10), "discharge->charge"),
    ]


def test_ac4a_noise_inside_deadband_is_not_a_transition():
    pts = series([10.0, 3.0, -4.0, 2.0, -1.0, 9.0])
    assert transitions(pts, deadband=5) == []


def test_ac4a_crossing_through_deadband_counts_once():
    pts = series([20.0, 2.0, 0.0, -3.0, -20.0, -20.0])
    tr = transitions(pts, deadband=5)
    assert len(tr) == 1 and tr[0].index == 4


# --- AC4b: medians before/after, robust to outliers -------------------------------------------
def test_ac4b_median_current_and_voltage_before_and_after():
    pts = pull_test()
    b, a = medians(pts, T0 + timedelta(seconds=60), 10)
    assert b == {"current_ma": 180.0, "bus_v": 8.0}
    assert a == {"current_ma": -200.0, "bus_v": 7.4}


def test_ac4b_outliers_do_not_shift_the_median():
    cur = [180.0] * 60 + [-200.0] * 60
    cur[55], cur[57] = 3000.0, -3000.0  # spikes before
    cur[62] = 2000.0  # spike after
    pts = series(cur, [8.0] * 60 + [7.4] * 60)
    b, a = medians(pts, T0 + timedelta(seconds=60), 10)
    assert b["current_ma"] == 180.0 and a["current_ma"] == -200.0


def test_ac4b_window_is_exactly_10_s():
    pts = series([1.0] * 5 + [100.0] * 10 + [-200.0] * 10 + [-1.0] * 5)  # outside values only beyond 10 s
    b, a = medians(pts, T0 + timedelta(seconds=15), 10)
    assert b["current_ma"] == 100.0 and a["current_ma"] == -200.0


# --- AC4c: time to stable ------------------------------------------------------------------------
def test_ac4c_settle_time_first_of_5_samples_within_15_mA():
    cur = [180.0] * 3 + [-20.0, -150.0, -60.0, -190.0, -200.0, -205.0, -195.0, -200.0, -210.0]
    pts = series(cur)
    # from index 3: first window of 5 within 15 mA starts at index 6 (-190 .. -205)
    assert settle_time(pts, 3, n=5, tolerance=15) == 3.0


def test_ac4c_never_stable_gives_none():
    pts = series([-20.0, -200.0] * 6)
    assert settle_time(pts, 0, n=5, tolerance=15) is None


def test_ac4c_immediately_stable_is_zero():
    assert settle_time(series([-200.0] * 5), 0, 5, 15) == 0.0


# --- AC4d: below a level, gaps > 3 s -------------------------------------------------------------
def test_ac4d_samples_below_level():
    pts = series([-200.0] * 4, [6.2, 6.0, 5.95, 6.1])
    assert [p.bus_v for p in below(pts, 6.05)] == [6.0, 5.95]


def test_ac4d_gaps_longer_than_3_s():
    pts = series([1.0] * 3) + series([1.0] * 2, start=6) + series([1.0], start=9)
    assert gaps(pts, 3.0) == [(T0 + timedelta(seconds=2), T0 + timedelta(seconds=6), 4.0)]


def test_ac4d_error_lines_create_a_gap():
    lines = [f"2026-12-10 15:00:0{i} 7.4 -20.0 -200.0 1.5 0 0 0 0 1000" for i in (0, 1)]
    lines += [f"2026-12-10 15:00:0{i} ERR OSError: x" for i in (2, 3, 4)]
    lines += ["2026-12-10 15:00:05 7.4 -20.0 -200.0 1.5 0 0 0 0 1000"]
    points, errors = parse(lines)
    assert errors == 3 and len(gaps(points, 3.0)) == 1


# --- AC4e: ANOMALY_LOW_DISCHARGE -----------------------------------------------------------------
def test_ac4e_low_discharge_for_5_s_is_flagged():
    pts = series([180.0] * 5 + [-20.0] * 6 + [-200.0] * 5)  # -20 mA from t=5 to t=10
    flags = low_discharge(pts, Config(expected_load_ma=150))
    assert len(flags) == 1
    start, end, dur, med = flags[0]
    assert (start, end, dur, med) == (T0 + timedelta(seconds=5), T0 + timedelta(seconds=10), 5.0, -20.0)


def test_ac4e_shorter_than_5_s_is_not_flagged():
    pts = series([180.0] * 5 + [-20.0] * 5 + [-200.0] * 5)  # 4 s
    assert low_discharge(pts, Config()) == []


def test_ac4e_normal_discharge_is_not_flagged():
    assert low_discharge(series([-200.0] * 30), Config()) == []


def test_ac4e_charging_or_idle_low_current_is_not_flagged():
    assert low_discharge(series([20.0] * 30 + [0.0] * 30), Config()) == []


def test_ac4e_no_expected_load_disables_flag():
    pts = series([-20.0] * 30)
    assert low_discharge(pts, Config(expected_load_ma=None)) == []
    assert len(low_discharge(pts, Config(expected_load_ma=150))) == 1


def test_ac4e_gap_splits_runs():
    pts = series([-20.0] * 4) + series([-20.0] * 4, start=10)  # two runs of 3 s
    assert low_discharge(pts, Config()) == []


@pytest.mark.parametrize("current", [-49.9, -1.0])
def test_ac4e_boundary_below_50_mA_counts(current):
    assert len(low_discharge(series([current] * 6), Config())) == 1


def test_ac4e_exactly_50_mA_does_not_count():
    assert low_discharge(series([-50.0] * 10), Config()) == []


# --- AC4: report -------------------------------------------------------------------------------
def test_ac4_report_for_pull_test_with_anomaly():
    cur = [180.0] * 60 + [-20.0] * 30 + [-200.0] * 30
    pts = series(cur, [8.0] * 60 + [7.4] * 60)
    out = report(pts, 2, Config(below_v=7.5))
    kinds = [line.split()[0] for line in out]
    assert kinds == ["TRANSITION", "BELOW", "ANOMALY_LOW_DISCHARGE", "SUMMARY"]
    assert out[0] == (
        'TRANSITION at="2026-12-10 15:01:00" direction=charge->discharge before_ma=180.0 before_v=8.000 '
        "after_ma=-20.0 after_v=7.400 settle_s=0"
    )
    assert out[2].endswith("seconds=29 median_ma=-20.0 expected_load_ma=150")
    assert out[3] == "SUMMARY samples=120 errors=2"
