"""Issue 03: power guard state machine, events, unclean-boot detection, config, service loop."""

import io
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from powermonitor.fakebus import FakeBus
from powermonitor.guard import (
    BATTERY,
    CRITICAL,
    MAINS,
    Config,
    ConfigError,
    Guard,
    format_event,
    load_config,
    previous_run,
)
from powermonitor.guard_service import Events, NtpSynced, read_tail, run
from powermonitor.probe import SyncedAppender

REPO = Path(__file__).resolve().parent.parent
T0 = datetime(2026, 12, 10, 18, 0, 0)
CFG = Config(heartbeat_s=0, dry_run=False)  # heartbeats off unless a test wants them

MAINS_S = (8.4, 15.0)  # float current on mains
BATT_S = (7.4, -200.0)  # Pi running from the battery


class Feeder:
    """Drives a Guard with 2 s spaced samples; collects event kinds and shutdown requests."""

    def __init__(self, cfg=CFG):
        self.g = Guard(cfg)
        self.t = 0.0
        self.events = []
        self.shutdowns = 0

    def feed(self, *samples):
        out = []
        for s in samples:
            r = self.g.step(self.t, T0 + timedelta(seconds=self.t), s)
            out += r.events
            self.shutdowns += r.shutdown
            self.t += 2
        self.events += out
        return out

    def kinds(self):
        return [k for k, _ in self.events]


# --- AC1: mains loss after N samples, exactly one POWER_LOSS ---------------------------------------
def test_ac1_power_loss_after_n_consecutive_samples():
    f = Feeder()
    f.feed(MAINS_S, BATT_S, BATT_S)
    assert f.g.state == MAINS and f.kinds() == []
    f.feed(BATT_S)
    assert f.g.state == BATTERY and f.kinds() == ["POWER_LOSS"]


def test_ac1_single_sample_never_changes_state():
    f = Feeder()
    for _ in range(10):
        f.feed(BATT_S, MAINS_S)
    assert f.g.state == MAINS and f.kinds() == []


def test_ac1_exactly_one_power_loss_per_transition():
    f = Feeder()
    f.feed(*[BATT_S] * 50)
    assert f.kinds() == ["POWER_LOSS"]


def test_ac1_power_loss_reports_time_of_first_battery_sample():
    f = Feeder()
    f.feed(MAINS_S, BATT_S, BATT_S, BATT_S)
    ((_, kv),) = f.events
    assert kv["since"] == T0 + timedelta(seconds=2)


def test_ac1_n_is_configurable():
    f = Feeder(replace(CFG, loss_samples=5))
    f.feed(*[BATT_S] * 4)
    assert f.g.state == MAINS
    f.feed(BATT_S)
    assert f.g.state == BATTERY


def test_ac1_small_negative_current_inside_hysteresis_is_not_battery():
    f = Feeder()
    f.feed(*[(8.4, -5.0)] * 20)  # between battery_below_ma (-10) and mains_above_ma (-2)
    assert f.g.state == MAINS


def test_ac1_anomalous_minus_20_mA_counts_as_battery():
    f = Feeder()
    f.feed(*[(7.43, -20.3)] * 3)
    assert f.g.state == BATTERY


# --- AC2: mains return after M samples, hysteresis, one POWER_RETURN with duration ---------------
def on_battery():
    f = Feeder()
    f.feed(MAINS_S, BATT_S, BATT_S, BATT_S)  # outage starts at t=2
    f.events.clear()
    return f


def test_ac2_power_return_after_m_samples_with_outage_duration():
    f = on_battery()
    f.feed(*[BATT_S] * 10, MAINS_S, MAINS_S)
    assert f.g.state == BATTERY
    f.feed(MAINS_S)
    assert f.g.state == MAINS
    ((kind, kv),) = f.events
    assert kind == "POWER_RETURN"
    # loss at t=2 (first battery sample), return at t=28 (first mains sample)
    assert kv["outage_s"] == 26
    assert kv["since"] == T0 + timedelta(seconds=2)


def test_ac2_exactly_one_power_return():
    f = on_battery()
    f.feed(*[MAINS_S] * 30)
    assert f.kinds() == ["POWER_RETURN"]


def test_ac2_value_on_the_boundary_does_not_flap():
    f = on_battery()
    f.feed(*[(8.0, -2.0)] * 30)  # exactly mains_above_ma: not mains
    assert f.g.state == BATTERY and f.kinds() == []
    g = Feeder()
    g.feed(*[(8.0, -10.0)] * 30)  # exactly battery_below_ma: not battery
    assert g.g.state == MAINS and g.kinds() == []


def test_ac2_alternating_around_boundary_does_not_flap():
    f = on_battery()
    f.feed(*[(8.0, -1.0), (8.0, -3.0)] * 20)
    assert f.kinds() == []


def test_ac2_outage_duration_uses_monotonic_clock():
    g = Guard(CFG)
    for i in range(3):
        g.step(100 + i, T0, BATT_S)
    out = []
    for i in range(3):  # wall clock jumps back (NTP), monotonic keeps going
        out += g.step(400 + i, T0 - timedelta(hours=1), MAINS_S).events
    assert out[0][1]["outage_s"] == 300


# --- AC3: shutdown after K low samples on battery, exactly once; never on mains ------------------
LOW = (6.5, -200.0)


def test_ac3_low_battery_shutdown_after_k_samples():
    f = on_battery()
    f.feed(LOW, LOW)
    assert f.shutdowns == 0
    f.feed(LOW)
    assert f.shutdowns == 1 and f.g.state == CRITICAL
    ((kind, kv),) = f.events
    assert kind == "LOW_BATTERY_SHUTDOWN" and kv["bus_v"] == 6.5 and kv["dry_run"] == "no"


def test_ac3_shutdown_requested_exactly_once():
    f = on_battery()
    f.feed(*[LOW] * 20)
    f.feed(*[MAINS_S] * 3, *[BATT_S] * 3, *[LOW] * 5)  # second outage in the same run
    assert f.shutdowns == 1


def test_ac3_low_voltage_on_mains_never_shuts_down():
    f = Feeder()
    f.feed(*[(6.0, 500.0)] * 50)  # charging an empty pack
    assert f.shutdowns == 0 and f.kinds() == []


def test_ac3_low_samples_must_be_consecutive():
    f = on_battery()
    f.feed(*[LOW, LOW, BATT_S] * 10)
    assert f.shutdowns == 0


def test_ac3_service_loop_calls_shutdown_once():
    calls = []
    seq = iter([BATT_S] * 3 + [LOW] * 10)
    events, _ = make_events()
    run(
        Guard(CFG),
        lambda: next(seq),
        events,
        lambda: calls.append(1),
        mono=lambda: 0,
        wall=lambda: T0,
        sleep=lambda d: None,
        max_steps=13,
    )
    assert calls == [1]


# --- AC4 / AC5: read errors and implausible readings -----------------------------------------------
def test_ac4_read_errors_never_change_state_or_shut_down():
    f = on_battery()
    f.feed(LOW, LOW, *[None] * 50)
    assert f.g.state == BATTERY and f.shutdowns == 0


def test_ac4_e_errors_log_one_sensor_error_and_recovery_logs_sensor_ok():
    f = Feeder()
    f.feed(*[None] * 9)
    assert f.kinds() == []
    f.feed(None)
    assert f.kinds() == ["SENSOR_ERROR"]
    f.feed(*[None] * 20)
    assert f.kinds() == ["SENSOR_ERROR"]
    f.feed(MAINS_S)
    assert f.kinds() == ["SENSOR_ERROR", "SENSOR_OK"]


def test_ac4_short_error_burst_logs_nothing():
    f = Feeder()
    f.feed(*[None] * 5, MAINS_S)
    assert f.kinds() == []


def test_ac4_service_loop_turns_exceptions_into_errors():
    def read():
        raise OSError(121, "Remote I/O error")

    events, buf = make_events()
    run(
        Guard(CFG),
        read,
        events,
        lambda: None,
        mono=lambda: 0,
        wall=lambda: T0,
        sleep=lambda d: None,
        max_steps=10,
    )
    assert "SENSOR_ERROR count=10 reason=read_error" in buf.getvalue()


@pytest.mark.parametrize("sample", [(-0.1, -200.0), (12.1, -200.0), (7.4, -3201.0), (7.4, 3201.0)])
def test_ac5_implausible_readings_are_discarded_like_errors(sample):
    f = on_battery()
    f.feed(*[sample] * 10)
    assert f.g.state == BATTERY and f.kinds() == ["SENSOR_ERROR"]


def test_ac5_implausible_low_voltage_does_not_shut_down():
    f = on_battery()
    f.feed(*[(0.0 - 1, -200.0)] * 20)
    assert f.shutdowns == 0


# --- AC6: dry run ---------------------------------------------------------------------------------
def test_ac6_dry_run_never_calls_shutdown_but_logs_it():
    calls = []
    seq = iter([BATT_S] * 3 + [LOW] * 10)
    events, buf = make_events()
    run(
        Guard(replace(CFG, dry_run=True)),
        lambda: next(seq),
        events,
        lambda: calls.append(1),
        mono=lambda: 0,
        wall=lambda: T0,
        sleep=lambda d: None,
        max_steps=13,
    )
    assert calls == []
    assert "LOW_BATTERY_SHUTDOWN bus_v=6.5 shutdown_v=6.6 dry_run=yes" in buf.getvalue()


def test_ac6_cli_dry_run_overrides_config(tmp_path, capsys):
    from powermonitor.guard_service import main

    cfg = tmp_path / "g.toml"
    cfg.write_text("dry_run = false\n")
    assert main(["--config", str(cfg), "--dry-run", "--check-config"]) == 0
    assert "dry_run=True" in capsys.readouterr().out


# --- AC7: event lines, time_synced, flush + fsync per event, heartbeat ------------------------------
def make_events(synced=lambda: True):
    buf = io.StringIO()
    buf.fileno = lambda: 3
    fsyncs = []
    appender = SyncedAppender(buf, interval=0, clock=lambda: 0, fsync=fsyncs.append)
    events = Events(appender, synced, wall=lambda: T0, echo=lambda line: None)
    events.fsyncs = fsyncs
    return events, buf


def test_ac7_event_line_format():
    line = format_event("POWER_RETURN", T0, True, since=T0 - timedelta(seconds=26), outage_s=26, bus_v=8.392)
    expected = '2026-12-10 18:00:00 POWER_RETURN since="2026-12-10 17:59:34" outage_s=26 bus_v=8.392'
    assert line == expected + " time_synced=yes"


def test_ac7_time_synced_no():
    assert format_event("START", T0, False).endswith(" time_synced=no")


def test_ac7_each_event_is_fsynced():
    events, buf = make_events()
    events.emit("POWER_LOSS", bus_v=7.4)
    events.emit("POWER_RETURN", outage_s=3)
    assert len(events.fsyncs) == 2 and buf.getvalue().count("\n") == 2


def test_ac7_no_per_sample_writes_without_events():
    events, buf = make_events()
    run(
        Guard(CFG),
        lambda: MAINS_S,
        events,
        lambda: None,
        mono=lambda: 0,
        wall=lambda: T0,
        sleep=lambda d: None,
        max_steps=100,
    )
    assert buf.getvalue() == ""


def test_ac7_heartbeat_at_configured_rate():
    f = Feeder(replace(CFG, heartbeat_s=60))
    f.feed(*[MAINS_S] * 61)  # 0..120 s in 2 s steps
    hb = [kv for k, kv in f.events if k == "HEARTBEAT"]
    assert len(hb) == 3  # t = 0, 60, 120
    assert hb[0] == {"state": MAINS, "bus_v": 8.4, "current_ma": 15.0}


def test_ac7_heartbeat_tolerates_sample_jitter():
    g = Guard(replace(CFG, heartbeat_s=60))
    times = []
    for i in range(91):  # 2 s grid, each sample 0..0.4 s late (seen on aletheia: 62 s heartbeats)
        mono = i * 2 + (0.4 if i % 2 else 0.0)
        if g.step(mono, T0, MAINS_S).events:
            times.append(round(mono))
    assert times == [0, 60, 120, 180]


def test_ac7_ntp_synced_is_cached_once_yes():
    calls = []

    class R:
        def __init__(self, out):
            self.stdout = out

    answers = iter(["no\n", "yes\n"])

    def fake_run(argv, **kw):
        calls.append(argv)
        return R(next(answers))

    s = NtpSynced(fake_run)
    assert [s(), s(), s(), s()] == [False, True, True, True]
    assert calls[0] == ["timedatectl", "show", "-p", "NTPSynchronized", "--value"] and len(calls) == 2


# --- AC8: unclean-boot detection -------------------------------------------------------------------
def log(*kinds_and_extra):
    return [f"2026-12-10 18:00:{i:02d} {k}" for i, k in enumerate(kinds_and_extra)]


START_A = "START boot_id=aaaa dry_run=yes time_synced=yes"


def test_ac8_clean_stop_gives_nothing():
    assert previous_run(log(START_A, "HEARTBEAT state=MAINS", "STOP time_synced=yes"), "bbbb") is None


def test_ac8_low_battery_shutdown_as_last_line_is_clean():
    assert previous_run(log(START_A, "POWER_LOSS", "LOW_BATTERY_SHUTDOWN bus_v=6.5"), "bbbb") is None


def test_ac8_power_cut_gives_unclean_boot_with_last_heartbeat():
    kind, kv = previous_run(log(START_A, "POWER_LOSS", "HEARTBEAT state=BATTERY"), "bbbb")
    assert kind == "UNCLEAN_BOOT"
    assert kv["last_heartbeat"] == datetime(2026, 12, 10, 18, 0, 2)
    assert kv["last_kind"] == "HEARTBEAT"


def test_ac8_same_boot_is_only_a_guard_restart():
    kind, _ = previous_run(log(START_A, "HEARTBEAT state=MAINS"), "aaaa")
    assert kind == "UNCLEAN_RESTART"


def test_ac8_no_previous_log_gives_nothing():
    assert previous_run([], "aaaa") is None


def test_ac8_read_tail_of_fake_log_file(tmp_path):
    p = tmp_path / "guard.log"
    p.write_text("\n".join(log(*["HEARTBEAT state=MAINS"] * 2000, "HEARTBEAT state=BATTERY")) + "\n")
    lines = read_tail(p, size=4096)
    assert lines[-1].endswith("HEARTBEAT state=BATTERY")
    assert all(line.startswith("2026-") for line in lines)  # partial first line dropped
    assert read_tail(tmp_path / "missing.log") == []


def test_ac8_service_writes_unclean_boot_then_start(tmp_path, monkeypatch):
    from powermonitor import guard_service

    (tmp_path / "state").mkdir()
    (tmp_path / "state" / "alive").write_text(
        "2026-12-10 18:00:01 HEARTBEAT state=BATTERY bus_v=7.4 current_ma=-200 boot_id=aaaa time_synced=yes\n"
    )
    cfgf = tmp_path / "g.toml"
    cfgf.write_text("heartbeat_s = 0\n")
    monkeypatch.setattr(guard_service, "boot_id", lambda: "bbbb")
    monkeypatch.setattr(guard_service, "NtpSynced", lambda: lambda: False)
    monkeypatch.setattr("powermonitor.adapters.i2c.open_bus", lambda n: FakeBus())

    def stop(*a, **k):
        raise KeyboardInterrupt

    monkeypatch.setattr(guard_service, "run", stop)
    with pytest.raises(KeyboardInterrupt):
        guard_service.main(
            [
                "--config",
                str(cfgf),
                "--log-dir",
                str(tmp_path / "log"),
                "--state-dir",
                str(tmp_path / "state"),
            ]
        )
    (day,) = (tmp_path / "log").glob("*.log")
    new = day.read_text().splitlines()
    assert [line.split()[2] for line in new] == ["UNCLEAN_BOOT", "START", "STOP"]
    assert 'last_heartbeat="2026-12-10 18:00:01"' in new[0]


# --- AC9: config ------------------------------------------------------------------------------------
def test_ac9_repo_config_is_valid_and_armed_after_the_dry_run():
    """Owner decision 2026-12-11: dry run done (discharge run, docs/HAT-MEASUREMENTS.md), shutdown armed."""
    cfg = load_config((REPO / "deploy/aletheia/guard.toml").read_text())
    assert cfg.dry_run is False
    assert cfg.shutdown_v == 6.6 and cfg.loss_samples == 3


def test_ac9_defaults_when_empty():
    assert load_config("") == Config()


@pytest.mark.parametrize(
    "text",
    [
        "shutdown_v = 5.5",  # below the HAT cut-off
        "shutdown_v = 8.5",
        "loss_samples = 0",
        "interval_s = 0",
        "battery_below_ma = 5",  # must be negative
        "battery_below_ma = -2\nmains_above_ma = -5",  # no hysteresis
        "loss_samples = 2.5",  # wrong type
        "dry_run = 1",  # wrong type
        "shutdown_volts = 6.6",  # unknown key
        "shutdown_v = ",  # invalid TOML
    ],
)
def test_ac9_invalid_config_is_rejected(text):
    with pytest.raises(ConfigError):
        load_config(text)


def test_ac9_invalid_config_stops_the_service_at_start(tmp_path, capsys):
    from powermonitor.guard_service import main

    cfg = tmp_path / "g.toml"
    cfg.write_text("shutdown_v = 4.0\n")
    assert main(["--config", str(cfg), "--check-config"]) == 2
    assert "config error" in capsys.readouterr().err


def test_ac9_int_accepted_for_float():
    assert load_config("shutdown_v = 7").shutdown_v == 7.0


# --- AC10: service files ------------------------------------------------------------------------------
def test_ac10_unit_runs_the_installed_wrapper_and_restarts():
    unit = (REPO / "deploy/aletheia/undervolt-guard.service").read_text()
    assert "ExecStart=/usr/local/bin/undervolt-guard.sh" in unit
    assert "Restart=always" in unit and "WantedBy=multi-user.target" in unit


def test_ac10_wrapper_starts_guard_with_repo_config():
    sh = (REPO / "deploy/aletheia/undervolt-guard.sh").read_text()
    assert "-m powermonitor.guard_service" in sh
    assert '--config "$BASE/deploy/aletheia/guard.toml"' in sh


def test_ac10_sigterm_path_writes_stop(tmp_path, monkeypatch):
    """systemd stops the service with SIGTERM -> SystemExit -> STOP in the log and the alive file."""
    from powermonitor import guard_service

    cfgf = tmp_path / "g.toml"
    cfgf.write_text("")
    monkeypatch.setattr(guard_service, "NtpSynced", lambda: lambda: True)
    monkeypatch.setattr("powermonitor.adapters.i2c.open_bus", lambda n: FakeBus())
    handlers = {}
    monkeypatch.setattr(guard_service.signal, "signal", lambda sig, h: handlers.__setitem__(sig, h))

    def run_until_sigterm(*a, **k):
        handlers[guard_service.signal.SIGTERM](15, None)

    monkeypatch.setattr(guard_service, "run", run_until_sigterm)
    with pytest.raises(SystemExit):
        guard_service.main(
            ["--config", str(cfgf), "--log-dir", str(tmp_path / "log"), "--state-dir", str(tmp_path / "st")]
        )
    (day,) = (tmp_path / "log").glob("*.log")
    assert day.read_text().splitlines()[-1].split()[2] == "STOP"
    alive = (tmp_path / "st" / "alive").read_text()
    assert alive.split()[2] == "STOP" and "boot_id=" in alive
    assert previous_run([alive], "x") is None


# --- follow-up: shunt correction ----------------------------------------------------------------
@pytest.mark.parametrize("text", ["shunt_ohm = 0", "shunt_ohm = -0.01", "shunt_ohm = 2.0"])
def test_shunt_invalid_shunt_ohm_is_rejected(text):
    with pytest.raises(ConfigError):
        load_config(text)


def test_shunt_repo_config_uses_real_mA_thresholds():
    cfg = load_config((Path(__file__).resolve().parent.parent / "deploy/aletheia/guard.toml").read_text())
    assert cfg.shunt_ohm == 0.01
    g = Guard(cfg)
    # values seen on aletheia, scaled x10: -183 mA on battery, +80 mA float on mains
    kinds = [k for i in range(4) for k, _ in g.step(i * 2, datetime(2026, 12, 10), (8.39, -183.0)).events]
    assert "POWER_LOSS" in kinds
    kinds = [k for i in range(4) for k, _ in g.step(10 + i * 2, datetime(2026, 12, 10), (8.43, 80.0)).events]
    assert "POWER_RETURN" in kinds
