from datetime import datetime, timedelta, timezone

import pytest

from powermonitor_ble import Monitor, format_event, is_target, parse_adv

T0 = datetime(2026, 12, 7, 0, 0, 0, tzinfo=timezone(timedelta(hours=1)))


def w(s):
    return T0 + timedelta(seconds=s)


def kinds(lines):
    return [line.split()[2] for line in lines]


# --- Criterion 1: duplicates yield one line ---------------------------------
def test_ac1_duplicate_seq_yields_one_line():
    m = Monitor()
    first = m.feed(0, w(0), 4900, 5)
    assert kinds(first) == ["MESSUNG"]
    for i in range(1, 8):
        assert m.feed(0.1 * i, w(0.1 * i), 4900, 5) == []


def test_ac1_duplicates_do_not_keep_outage_timer_alive():
    m = Monitor(gap=8)
    m.feed(0, w(0), 4900, 5)
    m.feed(7, w(7), 4900, 5)                 # duplicate, no new seq
    assert kinds(m.tick(8.5, w(8.5))) == ["AUSFALL"]


# --- Criterion 2: outage after gap, exactly once, with time of last packet
def test_ac2_no_outage_before_gap_elapsed():
    m = Monitor(gap=8)
    m.feed(0, w(0), 4900, 1)
    assert m.tick(8.0, w(8)) == []           # exactly gap is not yet an outage


def test_ac2_outage_after_gap_with_time_of_last_packet():
    m = Monitor(gap=8)
    m.feed(0, w(0), 4900, 1)
    out = m.tick(8.5, w(8.5))
    assert kinds(out) == ["AUSFALL"]
    assert 'letzte_meldung="2026-12-07 00:00:00"' in out[0]
    assert out[0].startswith("2026-12-07 00:00:08 AUSFALL")


def test_ac2_outage_reported_only_once():
    m = Monitor(gap=8)
    m.feed(0, w(0), 4900, 1)
    assert len(m.tick(9, w(9))) == 1
    assert m.tick(10, w(10)) == []
    assert m.tick(500, w(500)) == []


def test_ac2_no_outage_without_any_packet():
    assert Monitor().tick(1000, w(1000)) == []


# --- Criterion 3: return with duration ------------------------------------
def test_ac3_return_with_gap_duration():
    m = Monitor(gap=8)
    m.feed(0, w(0), 4900, 1)
    m.tick(9, w(9))
    out = m.feed(100, w(100), 4900, 2)
    assert kinds(out)[0] == "WIEDER_DA"
    assert "dauer_s=100" in out[0]
    assert 'ausfall_seit="2026-12-07 00:00:00"' in out[0]


def test_ac3_return_reported_only_once():
    m = Monitor(gap=8)
    m.feed(0, w(0), 4900, 1)
    m.tick(9, w(9))
    m.feed(100, w(100), 4900, 2)
    out = m.feed(102, w(102), 4900, 3)
    assert "WIEDER_DA" not in kinds(out)


def test_ac3_new_outage_after_return_is_reported_again():
    m = Monitor(gap=8)
    m.feed(0, w(0), 4900, 1)
    m.tick(9, w(9))
    m.feed(100, w(100), 4900, 2)
    assert kinds(m.tick(110, w(110))) == ["AUSFALL"]


# --- Criterion 4: seq going backwards = Nano restart ------------------------
def test_ac4_seq_rollback_is_restart_not_outage():
    m = Monitor()
    m.feed(0, w(0), 4900, 120)
    out = m.feed(2, w(2), 4900, 0)
    assert "NEUSTART" in kinds(out)
    assert "AUSFALL" not in kinds(out)


def test_ac4_restart_after_outage_reports_both_in_order():
    m = Monitor(gap=8)
    m.feed(0, w(0), 4900, 120)
    m.tick(9, w(9))
    out = m.feed(60, w(60), 4900, 0)
    assert kinds(out)[:2] == ["WIEDER_DA", "NEUSTART"]


def test_ac4_wrap_65535_to_0_is_not_restart():
    m = Monitor()
    m.feed(0, w(0), 4900, 65535)
    out = m.feed(2, w(2), 4900, 0)
    assert "NEUSTART" not in kinds(out)


def test_ac4_forward_seq_gap_is_not_restart():
    m = Monitor()
    m.feed(0, w(0), 4900, 10)
    out = m.feed(10, w(10), 4900, 15)
    assert "NEUSTART" not in kinds(out)


# --- Criterion 5: ignore foreign devices and packets ------------------------
def test_ac5_address_compared_case_insensitively():
    assert is_target("94:8a:4a:f1:28:39", "94:8A:4A:F1:28:39")
    assert not is_target("AA:BB:CC:DD:EE:FF", "94:8A:4A:F1:28:39")
    assert not is_target("", "94:8A:4A:F1:28:39")
    assert not is_target(None, "94:8A:4A:F1:28:39")


def test_ac5_parse_valid_packet():
    # 4900 mV = 0x1324 -> 24 13, seq 7 -> 07 00
    assert parse_adv({0xFFFF: b"\x24\x13\x07\x00"}) == (4900, 7)


@pytest.mark.parametrize("data", [None, {}, {0x004C: b"\x24\x13\x07\x00"},
                                  {0xFFFF: b"\x24\x13"}, {0xFFFF: b""}])
def test_ac5_parse_foreign_or_short_packets_yield_none(data):
    assert parse_adv(data) is None


def test_ac5_parse_ignores_trailing_bytes():
    assert parse_adv({0xFFFF: b"\x24\x13\x07\x00\xAA\xBB"}) == (4900, 7)


# --- Measurement lines: only on change or once per minute ------------------
def test_measurement_logged_only_on_change_above_step():
    m = Monitor(mv_step=20, mv_every=60)
    assert kinds(m.feed(0, w(0), 4900, 1)) == ["MESSUNG"]
    assert m.feed(2, w(2), 4910, 2) == []             # +10 mV, below step
    assert kinds(m.feed(4, w(4), 4930, 3)) == ["MESSUNG"]   # +30 mV vs. last logged
    assert kinds(m.feed(6, w(6), 4900, 4)) == ["MESSUNG"]   # drop -30 mV


def test_measurement_logged_at_least_once_per_minute():
    m = Monitor(mv_every=60)
    m.feed(0, w(0), 4900, 1)
    assert m.feed(59, w(59), 4900, 2) == []
    assert kinds(m.feed(60, w(60), 4900, 3)) == ["MESSUNG"]


# --- Criterion 6: machine-readable lines -----------------------------------
def test_ac6_line_format_time_kind_key_value():
    line = format_event("MESSUNG", w(5), mv=4900, seq=7)
    assert line == "2026-12-07 00:00:05 MESSUNG mv=4900 seq=7"


def test_ac6_every_line_is_single_line_starting_with_date_time():
    m = Monitor(gap=8)
    lines = m.feed(0, w(0), 4900, 1) + m.tick(9, w(9)) + m.feed(30, w(30), 4900, 2)
    for line in lines:
        assert "\n" not in line
        datetime.strptime(" ".join(line.split()[:2]), "%Y-%m-%d %H:%M:%S")
