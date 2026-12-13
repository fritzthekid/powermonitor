"""Issue #6: Wi-Fi recovery and upload resilience.

AC2 = every change of upload error is logged, a reminder while it lasts, the state is in STATUS.
AC3 = HTTP errors carry Nextcloud's message; 423 is named as a lock.
AC5 = a STATUS line every status_interval_s (liveness in the cloud).
AC4 = no two uploads ever run at the same time; at the end the upload thread is stopped first, then the last
      upload runs alone (two concurrent PUTs of one file made Nextcloud answer 423 at every stop).
"""

import io
import socket
import threading
import time
import urllib.error
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

from powermonitor import guard_service
from powermonitor.cloud import DavClient, Uploader, UploadError, classify
from powermonitor.fakebus import FakeBus
from powermonitor.guard import Config, ConfigError, Guard, load_config
from powermonitor.guard_service import Events, run


class SlowClient:
    """Fake DavClient: put takes a while and records overlaps (what Nextcloud answers with 423)."""

    def __init__(self, delay=0.05, gate=None):
        self.delay = delay
        self.gate = gate
        self.active = 0
        self.max_active = 0
        self.puts = []
        self._m = threading.Lock()

    def put(self, name, data):
        with self._m:
            self.active += 1
            self.max_active = max(self.max_active, self.active)
        try:
            if self.gate is not None:
                self.gate.wait(5)
            time.sleep(self.delay)
            self.puts.append((name, data))
        finally:
            with self._m:
                self.active -= 1


def uploader(tmp_path, client, warnings):
    return Uploader(tmp_path, client, interval_s=60, today=lambda: date(2026, 12, 13), warn=warnings.append)


def test_ac4_concurrent_passes_never_overlap_and_upload_once(tmp_path):
    (tmp_path / "2026-12-13.log").write_text("a\n")
    c, warnings = SlowClient(), []
    up = uploader(tmp_path, c, warnings)
    threads = [threading.Thread(target=up.once) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert c.max_active == 1
    assert c.puts == [("2026-12-13.log", b"a\n")]  # the later passes see it uploaded already
    assert warnings == []


def test_ac4_close_uploads_the_stop_line_exactly_once_without_error(tmp_path):
    day = tmp_path / "2026-12-13.log"
    day.write_text("START\n")
    c, warnings = SlowClient(), []
    up = uploader(tmp_path, c, warnings)
    up.start()
    for _ in range(100):  # first pass of the thread
        if c.puts:
            break
        time.sleep(0.01)
    day.write_text("START\nSTOP\n")
    up.wake()  # what writing STOP does (on_event)
    up.close()  # what main does right after
    assert not up.thread.is_alive()
    assert c.max_active == 1
    assert [d for _, d in c.puts] == [b"START\n", b"START\nSTOP\n"]
    assert warnings == []


def test_ac4_close_skips_the_last_pass_if_an_upload_hangs(tmp_path):
    (tmp_path / "2026-12-13.log").write_text("a\n")
    gate = threading.Event()
    c, warnings = SlowClient(delay=0, gate=gate), []
    up = uploader(tmp_path, c, warnings)
    up.start()
    up.close(join_timeout=0.1)  # thread is stuck in put
    assert warnings == ["cloud upload: last pass skipped, an upload is still running"]
    assert c.max_active == 1
    gate.set()
    up.thread.join(5)
    assert c.puts == [("2026-12-13.log", b"a\n")]


def test_ac4_service_closes_the_uploader_after_stop(tmp_path, monkeypatch):
    calls = []

    class FakeUploader:
        def wake(self):
            calls.append("wake")

        def once(self):
            calls.append("once")

        def close(self):
            calls.append("close")

        def status_kv(self):
            return {"upload": "ok"}

    monkeypatch.setattr(guard_service, "NtpSynced", lambda: lambda: True)
    monkeypatch.setattr("powermonitor.adapters.i2c.open_bus", lambda n: FakeBus())
    monkeypatch.setattr(guard_service, "start_uploader", lambda cfg, log_dir: FakeUploader())
    monkeypatch.setattr(guard_service, "run", lambda *a, **k: None)
    cfg = tmp_path / "g.toml"
    cfg.write_text("")
    guard_service.main(
        ["--config", str(cfg), "--log-dir", str(tmp_path / "l"), "--state-dir", str(tmp_path / "s")]
    )
    assert calls[-1] == "close" and "once" not in calls  # no extra pass racing the woken thread
    assert calls.count("close") == 1


# --- AC2: every change of upload error is visible, reminder while it lasts, state in STATUS -------
class Clock:
    def __init__(self):
        self.t = 0.0
        self.wall0 = datetime(2026, 12, 13, 20, 0, 0)

    def mono(self):
        return self.t

    def wall(self):
        return self.wall0 + timedelta(seconds=self.t)


class ScriptedClient:
    """put raises the next scripted error (None = success)."""

    def __init__(self, script):
        self.script = list(script)

    def put(self, name, data):
        e = self.script.pop(0) if self.script else None
        if e is not None:
            raise e


def errors_uploader(tmp_path, script, clock, warnings, reminder_s=3600):
    (tmp_path / "2026-12-13.log").write_text("a\n")
    return Uploader(
        tmp_path,
        ScriptedClient(script),
        today=lambda: date(2026, 12, 13),
        warn=warnings.append,
        reminder_s=reminder_s,
        wall=clock.wall,
        mono=clock.mono,
    )


def dns_error():
    return urllib.error.URLError(socket.gaierror(-3, "Temporary failure in name resolution"))


def test_ac2_first_error_change_of_error_and_recovery_are_logged(tmp_path):
    c, w = Clock(), []
    up = errors_uploader(tmp_path, [dns_error(), dns_error(), UploadError("PUT x", 423), None], c, w)
    for dt in (0, 300, 600, 900):
        c.t = dt
        up.once()
    assert len(w) == 3
    assert w[0].startswith("cloud upload failing (lines stay local until it works): <urlopen error")
    assert (
        w[1]
        == "cloud upload still failing since 2026-12-13 20:00:00, now: PUT x: HTTP 423 locked by Nextcloud"
    )
    assert w[2] == "cloud upload works again after 15m00s"


def test_ac2_same_error_is_repeated_only_as_hourly_reminder(tmp_path):
    c, w = Clock(), []
    up = errors_uploader(tmp_path, [dns_error()] * 30, c, w)
    for i in range(25):  # every 5 min for 2 h
        c.t = i * 300
        up.once()
    assert [x.split(":")[0] for x in w] == [
        "cloud upload failing (lines stay local until it works)",
        "cloud upload still failing since 2026-12-13 20",
        "cloud upload still failing since 2026-12-13 20",
    ]


def test_ac2_status_shows_upload_state(tmp_path):
    c, w = Clock(), []
    up = errors_uploader(tmp_path, [dns_error(), None], c, w)
    assert up.status_kv() == {"upload": "pending"}
    c.t = 60
    up.once()
    assert up.status_kv() == {
        "upload": "failing",
        "upload_since": datetime(2026, 12, 13, 20, 1, 0),
        "upload_error": "dns",
    }
    up.once()
    assert up.status_kv() == {"upload": "ok"}


@pytest.mark.parametrize(
    "error, code",
    [
        (urllib.error.URLError(socket.gaierror(-3, "x")), "dns"),
        (urllib.error.URLError(TimeoutError()), "timeout"),
        (TimeoutError("read timed out"), "timeout"),
        (urllib.error.URLError(ConnectionRefusedError()), "refused"),
        (urllib.error.URLError(OSError(101, "Network is unreachable")), "network"),
        (UploadError("PUT x", 401), "http_401"),
        (PermissionError("local file"), "error"),
    ],
)
def test_ac2_error_codes(error, code):
    assert classify(error) == code


def test_ac2_status_line_carries_the_upload_state():
    lines = []

    class W:
        def write(self, line):
            lines.append(line)

    events = Events(W(), lambda: True, wall=lambda: datetime(2026, 12, 13, 20, 0), echo=lambda _: None)
    flag = threading.Event()
    flag.set()
    extra = {"upload": "failing", "upload_since": datetime(2026, 12, 13, 19, 0), "upload_error": "http_423"}
    run(
        Guard(Config(heartbeat_s=0)),
        lambda: (8.4, 60.0),
        events,
        lambda: None,
        mono=lambda: 0,
        wall=lambda: datetime(2026, 12, 13, 20, 0),
        sleep=lambda d: None,
        max_steps=1,
        status_request=flag,
        status_extra=lambda: extra,
    )
    status = [x for x in lines if " STATUS " in x][0]
    assert 'upload=failing upload_since="2026-12-13 19:00:00" upload_error=http_423' in status


# --- AC3: Nextcloud's reason, 423 named as a lock -------------------------------------------------
SABRE_423 = (
    b'<?xml version="1.0" encoding="utf-8"?>\n<d:error xmlns:d="DAV:" xmlns:s="http://sabredav.org/ns">'
    b"<s:exception>OCA\\DAV\\Connector\\Sabre\\Exception\\FileLocked</s:exception>"
    b'<s:message>"voltage-log/2026-12-13.log" is locked</s:message></d:error>'
)


def http_error_opener(code, body):
    def opener(req, timeout):
        if req.get_method() == "MKCOL":
            raise urllib.error.HTTPError(req.full_url, 405, "exists", {}, io.BytesIO(b""))
        raise urllib.error.HTTPError(req.full_url, code, "x", {}, io.BytesIO(body))

    return opener


def test_ac3_423_names_the_lock_and_nextclouds_message():
    c = DavClient(
        "https://c.example", "aletheia", "voltage-log", "pw", opener=http_error_opener(423, SABRE_423)
    )
    with pytest.raises(UploadError) as e:
        c.put("2026-12-13.log", b"a\n")
    assert (
        str(e.value)
        == 'PUT 2026-12-13.log: HTTP 423 locked by Nextcloud: "voltage-log/2026-12-13.log" is locked'
    )
    assert classify(e.value) == "http_423"


def test_ac3_error_without_body_still_reports_the_status():
    c = DavClient("https://c.example", "aletheia", "voltage-log", "pw", opener=http_error_opener(500, b""))
    with pytest.raises(UploadError, match=r"^PUT x.log: HTTP 500$"):
        c.put("x.log", b"")


# --- AC5: periodic STATUS line (liveness in the cloud) ---------------------------------------------
def statuses(cfg, n, start=0.0, sample=(8.48, 60.0), interval=2.0):
    g = Guard(cfg)
    out = []
    for i in range(n):
        t = start + i * interval
        out += [t for k, _ in g.step(t, datetime(2026, 12, 13), sample).events if k == "STATUS"]
    return out


def test_ac5_status_every_interval_from_the_start_none_before():
    cfg = Config(heartbeat_s=0, status_interval_s=3600)
    assert statuses(cfg, 1800) == []  # 0 .. 3598 s
    assert statuses(cfg, 3 * 1800 + 1) == [3600.0, 7200.0, 10800.0]


def test_ac5_readings_do_not_reset_the_timer():
    cfg = Config(heartbeat_s=0, status_interval_s=3600, reading_v_step=0.1, reading_ma_step=20)
    g = Guard(cfg)
    got = []
    for i in range(1801):
        sample = (8.48, 60.0 + (100 if i % 2 else 0))  # a READING on every sample
        got += [
            (k, i * 2) for k, _ in g.step(i * 2.0, datetime(2026, 12, 13), sample).events if k == "STATUS"
        ]
    assert got == [("STATUS", 3600)]


def test_ac5_tolerates_sample_jitter():
    cfg = Config(heartbeat_s=0, status_interval_s=3600)
    # samples drift to 2.1 s: STATUS must not slip by a whole interval of samples each time
    assert statuses(cfg, 3500, interval=2.1)[:2] == pytest.approx([3599.1, 7198.2], abs=1.1)


def test_ac5_off_by_default_and_with_zero():
    assert statuses(Config(heartbeat_s=0), 20000) == []
    assert statuses(Config(heartbeat_s=0, status_interval_s=0), 20000) == []


@pytest.mark.parametrize("text", ["status_interval_s = -1", "status_interval_s = 30"])
def test_ac5_invalid_interval_is_rejected(text):
    with pytest.raises(ConfigError):
        load_config(text)


def test_ac5_repo_config_has_a_status_every_6_hours():
    cfg = load_config((Path(__file__).resolve().parent.parent / "deploy/aletheia/guard.toml").read_text())
    assert cfg.status_interval_s == 21600


def test_ac5_periodic_status_carries_upload_state_and_wakes_the_upload():
    lines, wakes = [], []

    class W:
        def write(self, line):
            lines.append(line)

    events = Events(
        W(),
        lambda: True,
        wall=lambda: datetime(2026, 12, 13, 20, 0),
        echo=lambda _: None,
        on_event=lambda: wakes.append(1),
    )
    t = [0.0]  # time advances only by sleep, like the real loop
    run(
        Guard(Config(heartbeat_s=0, status_interval_s=60)),
        lambda: (8.48, 60.0),
        events,
        lambda: None,
        mono=lambda: t[0],
        wall=lambda: datetime(2026, 12, 13, 20, 0),
        sleep=lambda d: t.__setitem__(0, t[0] + d),
        max_steps=40,
        status_extra=lambda: {"upload": "ok"},
    )
    status = [x for x in lines if " STATUS " in x]
    assert len(status) == 1 and "errors=0 upload=ok" in status[0]
    assert wakes  # STATUS is not a READING: it wakes the upload like an event
