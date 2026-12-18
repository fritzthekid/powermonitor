"""Issue #6 AC1: Wi-Fi watchdog. Pure logic (injected time and NM states); nmcli via a fake runner."""

import subprocess
from pathlib import Path

import pytest

from powermonitor import wifi_watchdog as ww
from powermonitor.wifi_watchdog import Settings, Watchdog, read_state, reconnect, run

REPO = Path(__file__).resolve().parent.parent
UP, DOWN, CONNECTING, UNAVAILABLE = 100, 30, 50, 20


def play(states, s=None, dt=10.0):
    """Run the logic over (state per check) every dt seconds; return [(t, kind)] and reconnect times."""
    wd = Watchdog(s or Settings())
    events, reconnects = [], []
    for i, st in enumerate(states):
        t = i * dt
        r = wd.step(t, st)
        events += [(t, k) for k, _ in r.events]
        if r.reconnect:
            reconnects.append(t)
    return events, reconnects


def test_ac1_nothing_happens_while_connected():
    assert play([UP] * 100) == ([], [])


def test_ac1_first_reconnect_only_after_the_grace_time():
    events, rec = play([UP] + [DOWN] * 10)  # down from t=10
    assert (10.0, "WIFI_DOWN") in events
    assert rec == [60.0]  # 10 + 45 s grace -> first check at/after 55 s is t=60


def test_ac1_retries_every_retry_s_while_still_down():
    _, rec = play([UP] + [DOWN] * 40)  # 400 s down
    assert rec == [60.0, 180.0, 300.0]


def test_ac1_up_again_is_logged_with_duration_and_attempts_and_resets():
    wd = Watchdog(Settings())
    for t, st in [(0, UP), (10, DOWN), (60, DOWN), (70, UP)]:
        r = wd.step(t, st)
    assert r.events == [("WIFI_UP", {"device": "wlan0", "down_s": 60, "attempts": 1})]
    assert wd.step(80, DOWN).events[0][0] == "WIFI_DOWN"
    assert wd.attempts == 0


def test_ac1_no_attempt_while_nm_is_connecting_by_itself_up_to_busy_max():
    _, rec = play([UP] + [CONNECTING] * 30)  # busy from t=10
    assert rec == [130.0, 250.0]  # busy_max 120 s, then it is treated as stuck (and retried)


def test_ac1_boot_without_link_waits_for_nm_first():
    _, rec = play([CONNECTING] * 5 + [UP] * 5)
    assert rec == []


def test_ac1_missing_stick_is_logged_once_and_never_acted_on():
    events, rec = play([UP] + [UNAVAILABLE] * 30 + [None] * 10)
    assert [k for _, k in events] == ["WIFI_ABSENT"]
    assert rec == []


def test_ac1_dry_run_logs_the_attempt_but_does_not_reconnect():
    wd = Watchdog(Settings(dry_run=True))
    wd.step(0, DOWN)
    r = wd.step(50, DOWN)
    assert r.events[0][0] == "WIFI_RECONNECT" and r.events[0][1]["dry_run"] == "yes"
    assert r.reconnect is False


class FakeRun:
    def __init__(self, rc=0, out="", err="", exc=None):
        self.calls = []
        self.rc, self.out, self.err, self.exc = rc, out, err, exc

    def __call__(self, argv, **kw):
        self.calls.append(argv)
        if self.exc:
            raise self.exc
        return subprocess.CompletedProcess(argv, self.rc, self.out, self.err)


def test_ac1_reads_nm_state_of_the_device():
    f = FakeRun(out="GENERAL.STATE:30 (disconnected)\n")
    assert read_state("wlan0", run=f) == 30
    assert f.calls == [["nmcli", "-t", "-f", "GENERAL.STATE", "device", "show", "wlan0"]]
    assert read_state("wlan9", run=FakeRun(rc=10, err="Error: Device 'wlan9' not found.")) is None
    assert read_state("wlan0", run=FakeRun(exc=subprocess.TimeoutExpired("nmcli", 15))) is None


def test_ac1_reconnects_only_the_device_never_anything_else():
    f = FakeRun(out="Device 'wlan0' successfully activated with '967c...'.")
    assert reconnect("wlan0", run=f) == (True, "Device 'wlan0' successfully activated with '967c...'.")
    assert f.calls == [["nmcli", "--wait", "60", "device", "connect", "wlan0"]]
    ok, detail = reconnect("wlan0", run=FakeRun(rc=4, err='Error: Connection activation failed: "x"'))
    assert not ok and '"' not in detail


def test_ac1_loop_reports_attempt_and_result_and_never_touches_other_devices():
    states = iter([UP, DOWN, DOWN, DOWN, DOWN, DOWN, DOWN, UP])
    t = [0.0]
    lines, nmcli = [], []

    class FakeNM:
        def profiles(self):
            return [ww.Profile("home", "HomeNet")]

        def scan(self):
            return [ww.Seen("HomeNet", 80, "1")]

        def connect_device(self):
            nmcli.append("connect wlan0")
            return True, "ok"

        def connection_up(self, name, ap=None):
            nmcli.append(f"up {name}")
            return True, "ok"

    run(
        Watchdog(Settings()),
        lambda k, kv: lines.append((k, kv)),
        mono=lambda: t[0],
        sleep=lambda d: t.__setitem__(0, t[0] + d),
        state=lambda: next(states),
        nm=FakeNM(),
        max_steps=8,
    )
    kinds = [k for k, _ in lines]
    assert kinds == ["WIFI_DOWN", "WIFI_RECONNECT", "WIFI_SCAN", "WIFI_RECONNECT_RESULT", "WIFI_UP"]
    lines.remove(lines[2])
    assert lines[2][1]["ok"] == "yes" and nmcli == ["up home"]  # issue #9: the best visible one first


@pytest.mark.parametrize(
    "bad", [Settings(device=""), Settings(device="wlan0 eth0"), Settings(check_s=0), Settings(retry_s=0)]
)
def test_ac1_invalid_settings_are_rejected(bad):
    assert bad.problems()


def test_ac1_no_command_in_the_module_touches_eth0_firewall_or_reboot():
    src = (REPO / "src/powermonitor/wifi_watchdog.py").read_text()
    code = src.split('"""', 2)[2]  # without the module docstring
    for word in ("eth0", "iptables", "nft", "ufw", "reboot", "poweroff", "modprobe"):
        assert word not in code


def test_ac1_deploy_files_start_the_watchdog_for_wlan0():
    sh = (REPO / "deploy/aletheia/wifi-watchdog.sh").read_text()
    unit = (REPO / "deploy/aletheia/wifi-watchdog.service").read_text()
    assert "-m powermonitor.wifi_watchdog --device wlan0" in sh
    assert "ExecStart=/usr/local/bin/wifi-watchdog.sh" in unit and "After=NetworkManager.service" in unit


def test_ac1_main_logs_start_and_stop_in_the_guard_line_format(monkeypatch, capsys):
    monkeypatch.setattr(ww, "NtpSynced", lambda: lambda: True)
    monkeypatch.setattr(ww, "run", lambda *a, **k: None)
    assert ww.main(["--dry-run"]) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[0].split()[2] == "START" and "device=wlan0" in out[0] and "dry_run=yes" in out[0]
    assert out[1].split()[2] == "STOP"
    assert ww.main(["--check-s", "0"]) == 2


def test_ac1_result_detail_has_no_terminal_escapes_or_control_characters():
    out = "\x1b[2K Device 'wlan0' successfully activated with '967c'.\r\n"
    ok, detail = reconnect("wlan0", run=FakeRun(out=out))
    assert detail == "Device 'wlan0' successfully activated with '967c'."
    assert detail.isprintable()


def test_ac1_checks_every_30_s_by_default():
    """nmcli costs ~0.2 s CPU per call on the Pi 1 (37 s CPU in 17 min at 10 s)."""
    assert Settings().check_s == 30.0
    wd, t, rec = Watchdog(Settings()), 0.0, []
    for st in [UP] + [DOWN] * 12:  # one check every 30 s
        if wd.step(t, st).reconnect:
            rec.append(t)
        t += 30
    assert rec == [90.0, 210.0, 330.0]  # down at 30 s: first attempt at the first check >= 45 s later
