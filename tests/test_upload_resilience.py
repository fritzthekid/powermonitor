"""Issue #6: Wi-Fi recovery and upload resilience.

AC4 = no two uploads ever run at the same time; at the end the upload thread is stopped first, then the last
      upload runs alone (two concurrent PUTs of one file made Nextcloud answer 423 at every stop).
"""

import threading
import time
from datetime import date

from powermonitor import guard_service
from powermonitor.cloud import Uploader
from powermonitor.fakebus import FakeBus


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
