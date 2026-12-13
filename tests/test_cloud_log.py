"""Issue #5: small log (changes only, STATUS on signal) and logging to Nextcloud.

AC1 = log only changed values (bus_v ±0.1 V, current ±0.5 mA), events and status changes always,
      a signal forces the current status.
AC2 = log goes to cloud.orthos.selfhost.eu, user aletheia, folder voltage-log.
"""

import threading
import urllib.error
from dataclasses import replace
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

from powermonitor import guard_service
from powermonitor.cloud import DavClient, Uploader, dav_url, pending, read_password
from powermonitor.fakebus import FakeBus
from powermonitor.guard import Config, Guard, load_config
from powermonitor.guard_service import Events, run, start_uploader
from powermonitor.logstore import AliveFile, DayLog, day_files, prune_candidates

REPO = Path(__file__).resolve().parent.parent
T0 = datetime(2026, 12, 10, 18, 0, 0)
CFG = Config(heartbeat_s=0, dry_run=True, reading_v_step=0.1, reading_ma_step=0.5)


def readings(cfg, samples):
    g = Guard(cfg)
    out = []
    for i, s in enumerate(samples):
        out += [(k, kv) for k, kv in g.step(i * 2, T0, s).events]
    return out


def kinds(events):
    return [k for k, _ in events]


# --- AC1: only changed values ------------------------------------------------------------------
def test_ac1_first_sample_is_logged_as_baseline():
    assert kinds(readings(CFG, [(8.4, 9.0)])) == ["READING"]


def test_ac1_unchanged_values_are_not_logged():
    assert kinds(readings(CFG, [(8.4, 9.0)] + [(8.43, 9.4)] * 50)) == ["READING"]


def test_ac1_voltage_change_of_0_1_v_is_logged():
    ev = readings(CFG, [(8.4, 9.0), (8.45, 9.0), (8.5, 9.0)])
    assert kinds(ev) == ["READING", "READING"]
    assert ev[1][1] == {"state": "MAINS", "bus_v": 8.5, "current_ma": 9.0}


def test_ac1_current_change_of_0_5_mA_is_logged_both_directions():
    ev = readings(CFG, [(8.4, 9.0), (8.4, 9.4), (8.4, 9.5), (8.4, 9.1), (8.4, 9.0)])
    assert [kv["current_ma"] for _, kv in ev] == [9.0, 9.5, 9.0]


def test_ac1_slow_drift_accumulates_against_last_logged_value():
    samples = [(8.4, 9.0 + 0.1 * i) for i in range(11)]  # +0.1 mA per sample
    assert [kv["current_ma"] for _, kv in readings(CFG, samples)] == pytest.approx([9.0, 9.5, 10.0])


def test_ac1_steps_are_configurable_and_zero_is_off():
    off = replace(CFG, reading_v_step=0.0, reading_ma_step=0.0)
    assert readings(off, [(8.4, 9.0), (7.0, 50.0)]) == []
    coarse = replace(CFG, reading_ma_step=5.0)
    assert len(readings(coarse, [(8.4, 9.0), (8.4, 13.0), (8.4, 14.0)])) == 2


def test_ac1_status_change_is_always_logged_and_counts_as_reading():
    ev = readings(CFG, [(8.4, 9.0)] + [(7.4, -200.0)] * 3 + [(7.4, -200.1)] * 5)
    # the jump itself is a change (READING); POWER_LOSS follows after N=3 samples and carries the values,
    # so the small changes afterwards are not logged
    assert kinds(ev) == ["READING", "READING", "POWER_LOSS"]


def test_ac1_required_actions_are_logged():
    ev = readings(replace(CFG, shutdown_v=7.0), [(7.4, -200.0)] * 3 + [(6.9, -200.0)] * 3)
    assert "LOW_BATTERY_SHUTDOWN" in kinds(ev)


def test_ac1_signal_forces_status_line():
    events, lines = collect_events()
    flag = threading.Event()
    calls = iter(range(10))

    def read():
        if next(calls) == 3:
            flag.set()  # as the SIGUSR1 handler does
        return (8.4, 9.0)

    run(
        Guard(CFG),
        read,
        events,
        lambda: None,
        mono=lambda: 0,
        wall=lambda: T0,
        sleep=lambda d: None,
        max_steps=6,
        status_request=flag,
    )
    assert [line.split()[2] for line in lines] == ["READING", "STATUS"]
    assert "STATUS state=MAINS bus_v=8.4 current_ma=9 errors=0" in lines[1]
    assert not flag.is_set()


def test_ac1_sigusr1_is_wired_to_the_status_request(tmp_path, monkeypatch):
    handlers = {}
    seen = {}
    monkeypatch.setattr(guard_service.signal, "signal", lambda sig, h: handlers.__setitem__(sig, h))
    monkeypatch.setattr(guard_service, "NtpSynced", lambda: lambda: True)
    monkeypatch.setattr("powermonitor.adapters.i2c.open_bus", lambda n: FakeBus())

    def fake_run(*a, status_request=None, **k):
        handlers[guard_service.signal.SIGUSR1](10, None)
        seen["set"] = status_request.is_set()

    monkeypatch.setattr(guard_service, "run", fake_run)
    cfg = tmp_path / "g.toml"
    cfg.write_text("")
    guard_service.main(
        ["--config", str(cfg), "--log-dir", str(tmp_path / "l"), "--state-dir", str(tmp_path / "s")]
    )
    assert seen == {"set": True}


def test_ac1_heartbeat_goes_to_alive_file_not_to_the_log(tmp_path):
    alive = AliveFile(tmp_path / "alive", fsync=lambda fd: None)
    events, lines = collect_events(alive=alive)
    events.emit("HEARTBEAT", state="MAINS", bus_v=8.4)
    events.emit("HEARTBEAT", state="MAINS", bus_v=8.5)
    assert lines == []
    assert alive.read().startswith("2026-12-10 18:00:00 HEARTBEAT state=MAINS bus_v=8.5 boot_id=b1")


def test_ac1_stop_is_written_to_log_and_alive_file(tmp_path):
    alive = AliveFile(tmp_path / "alive", fsync=lambda fd: None)
    events, lines = collect_events(alive=alive)
    events.emit("STOP")
    assert lines[0].split()[2] == "STOP" and alive.read().split()[2] == "STOP"


def collect_events(alive=None, on_event=None):
    lines = []

    class W:
        def write(self, line):
            lines.append(line)

    return Events(
        W(), lambda: True, wall=lambda: T0, echo=lambda _: None, alive=alive, boot="b1", on_event=on_event
    ), lines


def test_ac1_events_wake_the_upload_but_readings_do_not():
    wakes = []
    events, _ = collect_events(on_event=lambda: wakes.append(1))
    events.emit("READING", bus_v=8.4)
    events.emit("POWER_LOSS", bus_v=7.4)
    assert wakes == [1]


# --- local day files (buffer) -------------------------------------------------------------------
def test_ac2_day_files_split_by_line_date_and_fsync_events_at_once(tmp_path):
    t = [0.0]
    syncs = []
    log = DayLog(tmp_path, reading_sync_s=30, clock=lambda: t[0], fsync=lambda fd: syncs.append(t[0]))
    log.write("2026-12-10 23:59:58 READING bus_v=8.4")
    t[0] = 1
    log.write("2026-12-10 23:59:59 READING bus_v=8.5")  # within 30 s: no fsync
    t[0] = 2
    log.write("2026-12-11 00:00:01 POWER_LOSS bus_v=7.4")  # day switch + event: fsync
    log.close()
    assert sorted(day_files(tmp_path)) == ["2026-12-10.log", "2026-12-11.log"]
    assert (tmp_path / "2026-12-10.log").read_text().count("\n") == 2
    assert syncs[0] == 0 and 1 not in syncs and 2 in syncs


def test_ac2_prune_only_uploaded_files_older_than_keep_days():
    files = {"2026-12-01.log": 100, "2026-12-02.log": 100, "2026-12-09.log": 100}
    uploaded = {"2026-12-01.log": 100, "2026-12-02.log": 90}  # 12-02 grew after upload
    assert prune_candidates(files, uploaded, date(2026, 12, 10), keep_days=7) == ["2026-12-01.log"]


# --- AC2: Nextcloud WebDAV ----------------------------------------------------------------------
def test_ac2_dav_url_for_aletheia_voltage_log():
    assert (
        dav_url("https://cloud.orthos.selfhost.eu/", "aletheia", "voltage-log", "2026-12-10.log")
        == "https://cloud.orthos.selfhost.eu/remote.php/dav/files/aletheia/voltage-log/2026-12-10.log"
    )


def test_ac2_repo_config_targets_the_owners_cloud():
    cfg = load_config((REPO / "deploy/aletheia/guard.toml").read_text())
    assert (cfg.cloud_url, cfg.cloud_user, cfg.cloud_dir) == (
        "https://cloud.orthos.selfhost.eu",
        "aletheia",
        "voltage-log",
    )
    # issue: ±0.5 mA as read; real mA after the shunt correction, raised to 20 mA (charging jitter ±7 mA)
    assert (cfg.reading_v_step, cfg.reading_ma_step, cfg.shunt_ohm) == (0.1, 20.0, 0.01)


def test_ac2_password_from_env_wins_then_file(tmp_path):
    f = tmp_path / "cloud.env"
    f.write_text("# app password\nAPP_PASSWORD='abc-def'\n")
    assert read_password({"APP_PASSWORD": "env"}, f) == "env"
    assert read_password({}, f) == "abc-def"
    assert read_password({}, tmp_path / "missing") is None


def test_ac2_password_file_as_nextcloud_shows_it_login_then_password(tmp_path):
    f = tmp_path / "cloud.env"
    f.write_text("aletheia\nAbCde-12345-fGhIj-67890-kLmNo\n")
    assert read_password({}, f) == "AbCde-12345-fGhIj-67890-kLmNo"
    f.write_text("# nothing yet\nOTHER=1\n")
    assert read_password({}, f) is None


def test_ac2_no_password_in_the_repo():
    for p in [*Path(REPO, "deploy").rglob("*"), *Path(REPO, "src").rglob("*.py")]:
        if p.is_file() and p.suffix in (".toml", ".py", ".sh", ".service"):
            assert "APP_PASSWORD=" not in p.read_text().replace("APP_PASSWORD=...", ""), p


class FakeHTTP:
    def __init__(self, status=None):
        self.requests = []
        self.status = status or {}

    def __call__(self, req, timeout):
        self.requests.append((req.get_method(), req.full_url, req.get_header("Authorization"), req.data))
        code = self.status.get(req.get_method(), 201)
        if code >= 400:
            raise urllib.error.HTTPError(req.full_url, code, "x", {}, None)

        class R:
            status = code

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        return R()


def client(http):
    return DavClient("https://cloud.orthos.selfhost.eu", "aletheia", "voltage-log", "pw", opener=http)


def test_ac2_put_creates_folder_once_and_uploads_with_basic_auth():
    http = FakeHTTP({"MKCOL": 405})  # folder exists
    c = client(http)
    c.put("2026-12-10.log", b"line\n")
    c.put("2026-12-10.log", b"line\nline\n")
    methods = [m for m, *_ in http.requests]
    assert methods == ["MKCOL", "PUT", "PUT"]
    assert http.requests[1][1].endswith("/remote.php/dav/files/aletheia/voltage-log/2026-12-10.log")
    assert http.requests[1][2] == "Basic YWxldGhlaWE6cHc="  # aletheia:pw
    assert http.requests[2][3] == b"line\nline\n"


def test_ac2_put_error_raises():
    with pytest.raises(OSError):
        client(FakeHTTP({"PUT": 401})).put("x.log", b"")


def test_ac2_uploader_uploads_new_and_grown_files_only(tmp_path):
    http = FakeHTTP()
    up = Uploader(tmp_path, client(http), today=lambda: date(2026, 12, 10), warn=lambda m: None)
    (tmp_path / "2026-12-10.log").write_text("a\n")
    up.once()
    up.once()
    (tmp_path / "2026-12-10.log").write_text("a\nb\n")
    up.once()
    puts = [r for r in http.requests if r[0] == "PUT"]
    assert [p[3] for p in puts] == [b"a\n", b"a\nb\n"]
    assert pending(day_files(tmp_path), up.uploaded) == []


def test_ac2_network_failure_keeps_lines_local_and_warns_once(tmp_path):
    http = FakeHTTP({"MKCOL": 500})
    warnings = []
    up = Uploader(tmp_path, client(http), keep_days=1, today=lambda: date(2026, 12, 10), warn=warnings.append)
    (tmp_path / "2026-12-01.log").write_text("old\n")
    up.once()
    up.once()
    assert (tmp_path / "2026-12-01.log").exists()  # not uploaded -> never deleted
    assert len(warnings) == 1
    http.status = {"MKCOL": 405}
    up.once()
    assert warnings[-1].startswith("cloud upload works again after ")
    assert not (tmp_path / "2026-12-01.log").exists()  # uploaded and old -> pruned


def test_ac2_upload_off_without_url_or_password(tmp_path, monkeypatch, capsys):
    assert start_uploader(Config(), tmp_path) is None
    monkeypatch.delenv("APP_PASSWORD", raising=False)
    cfg = Config(cloud_url="https://c.example", cloud_user="u", cloud_password_file=str(tmp_path / "none"))
    assert start_uploader(cfg, tmp_path) is None
    assert "no APP_PASSWORD" in capsys.readouterr().err


@pytest.mark.parametrize(
    "text",
    [
        'cloud_url = "http://insecure"\ncloud_user = "a"',
        'cloud_url = "https://x"',
        "reading_ma_step = -1",
        "keep_days = 0",
        "cloud_user = 3",
    ],
)
def test_ac2_invalid_cloud_config_is_rejected(text):
    from powermonitor.guard import ConfigError

    with pytest.raises(ConfigError):
        load_config(text)


def test_ac2_old_log_dir_argument_still_works(tmp_path, monkeypatch):
    """The installed /usr/local/bin/undervolt-guard.sh still passes --log FILE."""
    monkeypatch.setattr(guard_service, "NtpSynced", lambda: lambda: True)
    monkeypatch.setattr("powermonitor.adapters.i2c.open_bus", lambda n: FakeBus())
    monkeypatch.setattr(guard_service, "run", lambda *a, **k: None)
    cfg = tmp_path / "g.toml"
    cfg.write_text("")
    guard_service.main(
        ["--config", str(cfg), "--log", str(tmp_path / "l" / "guard.log"), "--state-dir", str(tmp_path)]
    )
    assert len(list((tmp_path / "l").glob("20*.log"))) == 1


def test_ac2_today_file_name_is_iso_date():
    d = (T0 + timedelta(hours=7)).strftime("%Y-%m-%d")
    assert f"{d}.log" == "2026-12-11.log"
