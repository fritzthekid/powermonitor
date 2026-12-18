"""Issue #8: health checks of a connected Wi-Fi link (broadcast reception, router ping) with diagnostics.

Pure logic with injected time and counts; adapters with fake runners and files.
Network names are made up (public repo).
"""

import subprocess
from pathlib import Path

import pytest

from powermonitor import wifi_health as wh
from powermonitor import wifi_watchdog as ww
from powermonitor.wifi_health import Health, HealthSettings

REPO = Path(__file__).resolve().parent.parent


def play(steps, s=None, dt=30.0):
    """steps: [(connected, bcast, ping_ok)] -> events, diag reasons, reconnect reasons, each with its t."""
    h = Health(s or HealthSettings(diag_every_s=0))
    ev, diag, rec = [], [], []
    for i, (c, b, p) in enumerate(steps):
        t = i * dt
        r = h.step(t, c, b, p)
        ev += [(t, k) for k, _ in r.events]
        if r.diag:
            diag.append((t, r.diag))
        if r.reconnect:
            rec.append((t, r.reconnect))
            h.reconnected(t)
    return ev, diag, rec


# AC1: no broadcast for deaf_after_s while connected -> WIFI_DEAF, diagnosis, re-activation ----------------


def test_ac1_deaf_after_five_minutes_without_broadcasts():
    ev, diag, rec = play([(True, 0, None)] * 12)  # 330 s connected, nothing heard
    assert ev == [(300.0, "WIFI_DEAF")]
    assert diag == [(300.0, "deaf")] and rec == [(300.0, "deaf")]


def test_ac1_broadcasts_keep_it_quiet():
    assert play([(True, 0, None), (True, 3, None)] * 40) == ([], [], [])


def test_ac1_still_deaf_after_reconnect_is_found_again_after_another_interval():
    ev, _, rec = play([(True, 0, None)] * 22)
    assert [t for t, _ in rec] == [300.0, 600.0]


def test_ac1_hearing_again_is_logged_with_the_silence():
    h = Health(HealthSettings(diag_every_s=0, deaf_action="log"))
    for t in range(0, 330, 30):
        h.step(t, True, 0, None)
    r = h.step(330, True, 2, None)
    assert r.events == [("WIFI_HEARING", {"device": "wlan0", "silent_s": 330})]


def test_ac1_cannot_count_means_no_verdict_and_disconnected_resets():
    assert play([(True, None, None)] * 30) == ([], [], [])
    ev, _, _ = play([(True, 0, None)] * 9 + [(False, 0, None)] + [(True, 0, None)] * 9)
    assert ev == []  # 270 s, a drop, 270 s: never 300 s silent while connected


def test_ac1_log_action_diagnoses_but_does_not_reconnect():
    ev, diag, rec = play([(True, 0, None)] * 12, HealthSettings(diag_every_s=0, deaf_action="log"))
    assert ev == [(300.0, "WIFI_DEAF")] and diag == [(300.0, "deaf")] and rec == []


# AC2: router ping over the device ----------------------------------------------------------------------


def test_ac2_ping_is_due_every_interval_and_only_while_connected():
    h = Health(HealthSettings())
    assert h.ping_due(0, True) and not h.ping_due(0, False)
    h.step(0, True, 1, True)
    assert not h.ping_due(90, True) and h.ping_due(120, True)
    assert not Health(HealthSettings(ping_every_s=0)).ping_due(0, True)


def test_ac2_three_failed_pings_in_a_row_mean_no_traffic_once_then_ok_again():
    steps = [(True, 1, False)] * 4 + [(True, 1, True)]
    ev, diag, rec = play(steps, HealthSettings(diag_every_s=0, deaf_action="log"))
    assert ev == [(60.0, "WIFI_NO_TRAFFIC"), (120.0, "WIFI_TRAFFIC_OK")]
    assert diag == [(60.0, "no_traffic")]
    _, _, rec = play([(True, 1, False)] * 3)
    assert rec == [(60.0, "no_traffic")]


def test_ac2_one_failed_ping_is_not_enough():
    assert play([(True, 1, False), (True, 1, True)] * 5)[0] == []


# AC3: diagnostics ----------------------------------------------------------------------------------------


def test_ac3_periodic_diag_every_interval_for_comparison():
    _, diag, _ = play([(True, 1, None)] * 41, HealthSettings(diag_every_s=600))
    assert diag == [(0.0, "periodic"), (600.0, "periodic"), (1200.0, "periodic")]


def test_ac3_diag_context_counts_broadcasts_since_the_last_diag():
    h = Health(HealthSettings())
    h.step(0, True, 5, None)
    h.step(30, True, 7, None)
    assert h.diag_context(60) == {"connected_s": 60, "bcast": 12, "silent_s": 30}
    assert h.diag_context(90)["bcast"] == 0


PROC = """Inter-| sta-|   Quality        |   Discarded packets               | Missed | WE
 face | tus | link level noise |  nwid  crypt   frag  retry   misc | beacon | 22
 wlan0: 0000   37.  -73.  -256        0      4      0      0    224        2
"""


def test_ac3_parses_proc_net_wireless():
    assert wh.parse_proc_wireless(PROC, "wlan0") == {
        "quality": 37,
        "signal_dbm": -73,
        "disc_crypt": 4,
        "disc_misc": 224,
        "missed_beacon": 2,
    }
    assert wh.parse_proc_wireless(PROC, "wlan1") == {}


def test_ac3_rekey_age_from_the_last_group_rekey_in_the_journal():
    j = (
        "1797325000.1 aletheia wpa_supplicant[328]: wlan0: WPA: Group rekeying completed with x [GTK=CCMP]\n"
        "1797325300.5 aletheia wpa_supplicant[328]: wlan0: CTRL-EVENT-SIGNAL-CHANGE above=0\n"
        "1797325600.2 aletheia wpa_supplicant[328]: wlan0: WPA: Group rekeying completed with x [GTK=CCMP]\n"
    )
    assert wh.parse_rekey_age(j, 1797325660.2) == 60
    assert wh.parse_rekey_age("", 0) == "-"


def test_ac3_wifi_list_gives_the_in_use_network_and_others_on_its_channel():
    out = " :100:11:270 Mbit/s\n*:45:13:130 Mbit/s\n :20:13:54 Mbit/s\n :9:13:54 Mbit/s\n"
    assert wh.parse_wifi_list(out) == {
        "signal_pct": "45",
        "chan": "13",
        "rate": '"130 Mbit/s"',
        "same_chan": 2,
    }
    assert wh.parse_wifi_list(" :100:11:270 Mbit/s\n") == {}


class Runner:
    def __init__(self, answers):
        self.answers, self.calls = answers, []

    def __call__(self, argv, **kw):
        self.calls.append(argv)
        for key, (rc, out) in self.answers.items():
            if key in " ".join(argv):
                return subprocess.CompletedProcess(argv, rc, out, "")
        return subprocess.CompletedProcess(argv, 1, "", "unexpected")


def test_ac3_diagnose_collects_everything_and_survives_missing_tools(tmp_path):
    proc = tmp_path / "wireless"
    proc.write_text(PROC)
    r = Runner(
        {
            "GENERAL.CONNECTION": (0, "Shed\\:Net\n"),
            "wifi list": (0, "*:45:13:130 Mbit/s\n :20:13:54 Mbit/s\n"),
            "journalctl": (0, "100.0 x wpa_supplicant[1]: wlan0: WPA: Group rekeying completed\n"),
            "route show default": (0, "default via 192.168.7.1 proto dhcp src 192.168.7.9 metric 600\n"),
            "ping": (0, ""),
        }
    )
    d = wh.diagnose("wlan0", run=r, now=lambda: 160.0, proc=proc)
    assert d["profile"] == '"Shed:Net"' and d["signal_dbm"] == -73 and d["chan"] == "13"
    assert d["same_chan"] == 1 and d["rekey_ago_s"] == 60 and d["ping"] == "ok"
    assert ["ping", "-I", "wlan0", "-c", "1", "-W", "3", "-q", "192.168.7.1"] in r.calls
    empty = wh.diagnose("wlan0", run=Runner({}), now=lambda: 0.0, proc=tmp_path / "missing")
    assert empty["ping"] == "-" and empty["rekey_ago_s"] == "-"


# AC4: the watchdog loop: findings, WIFI_DIAG line, re-activation of the current profile ------------------


class FakeIO:
    def __init__(self, bcasts, ping=True, profile="home", wired=None):
        self.bcasts, self.ping_ok, self.prof = list(bcasts), ping, profile
        self.pings = 0
        self.wired_links = list(wired or [])  # per step; empty = no wired link
        self.has_ipv4 = True

    def ipv4(self):
        return self.has_ipv4

    def wired(self):
        return self.wired_links.pop(0) if self.wired_links else None

    def bcast(self):
        return self.bcasts.pop(0) if self.bcasts else 0

    def ping(self):
        self.pings += 1
        return self.ping_ok

    def diagnose(self):
        return {"signal_dbm": -73, "ping": "ok"}

    def profile(self):
        return self.prof


class FakeNM:
    """Since issue #9 a health reconnect scans and connects to the best access point."""

    def __init__(self):
        self.calls = []

    def profiles(self):
        return [ww.Profile("home", "HomeNet")]

    def scan(self, rescan=True):
        return [ww.Seen("HomeNet", 70, "6", "TEST:AP:01")]

    def connection_up(self, name, ap=None):
        self.calls.append(name)
        return True, "Connection successfully activated"


def loop(io, steps, s=None, h=None):
    t, lines, nm = [0.0], [], FakeNM()
    ww.run(
        ww.Watchdog(s or ww.Settings()),
        lambda k, kv: lines.append((k, kv)),
        mono=lambda: t[0],
        sleep=lambda d: t.__setitem__(0, t[0] + d),
        state=lambda: 100,
        nm=nm,
        max_steps=steps,
        health=Health(h or HealthSettings(diag_every_s=0)),
        hio=io,
    )
    return lines, nm


def test_ac4_deaf_link_is_diagnosed_and_its_profile_reactivated():
    lines, nm = loop(FakeIO([0] * 20), 12)
    kinds = [k for k, _ in lines]
    assert kinds == ["WIFI_DEAF", "WIFI_DIAG", "WIFI_RECONNECT", "WIFI_SCAN", "WIFI_RECONNECT_RESULT"]
    diag = lines[1][1]
    assert diag["reason"] == "deaf" and diag["signal_dbm"] == -73 and diag["bcast"] == 0
    assert lines[2][1]["round"] == "deaf" and lines[2][1]["profile"] == '"home"'
    assert lines[4][1]["ok"] == "yes" and lines[4][1]["via"] == '"home"'
    assert nm.calls == ["home"]


def test_ac4_dry_run_logs_but_does_not_reactivate():
    lines, nm = loop(FakeIO([0] * 20), 12, s=ww.Settings(dry_run=True))
    assert [k for k, _ in lines][-1] == "WIFI_RECONNECT" and lines[-1][1]["dry_run"] == "yes"
    assert nm.calls == []


def test_ac4_healthy_link_only_pings_and_writes_periodic_diag():
    io = FakeIO([2] * 41)
    lines, nm = loop(io, 41, h=HealthSettings(diag_every_s=600))
    assert [k for k, _ in lines] == ["WIFI_DIAG"] * 3 and nm.calls == []
    assert io.pings == 11  # every 120 s over 1200 s


# AC5: broadcast counter ------------------------------------------------------------------------------------


class FakeSock:
    def __init__(self, frames):
        self.frames = list(frames)

    def recvfrom(self, n):
        if not self.frames:
            raise BlockingIOError
        return b"x", ("wlan0", 0x0806, self.frames.pop(0), 1, b"")

    def close(self):
        pass


def test_ac5_counts_only_broadcast_and_multicast_frames_and_skips_the_first_backlog():
    socks = [FakeSock([1, 1]), None]
    c = wh.BroadcastCounter("wlan0", opener=lambda: socks.pop(0))
    assert c.take() == 0  # opening drains what queued before the filter
    c.sock.frames = [1, 2, 0, 4, 2]  # broadcast, multicast, host, outgoing, multicast
    assert c.take() == 3
    assert c.take() == 0


def test_ac5_no_permission_means_unknown_and_it_retries():
    def fail():
        raise PermissionError("not root")

    c = wh.BroadcastCounter("wlan0", opener=fail)
    assert c.take() is None and c.take() is None


def test_ac5_kernel_filter_accepts_broadcast_and_multicast_only():
    ld, jeq1, jeq2, drop, accept = wh._BPF
    assert ld == (0x30, 0, 0, 0xFFFFF004)  # load packet type
    assert jeq1[3] == wh.PACKET_BROADCAST and jeq1[1] == 2  # -> accept
    assert jeq2[3] == wh.PACKET_MULTICAST and jeq2[1] == 1  # -> accept
    assert drop == (0x06, 0, 0, 0) and accept[0] == 0x06 and accept[3] > 0


# AC6: settings, command line, safety ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad",
    [HealthSettings(deaf_after_s=-1), HealthSettings(ping_fail_n=0), HealthSettings(deaf_action="reboot")],
)
def test_ac6_invalid_health_settings_are_rejected(bad):
    assert bad.problems()


def test_ac6_command_line_options_and_start_line(monkeypatch, capsys):
    monkeypatch.setattr(ww, "NtpSynced", lambda: lambda: True)
    seen = {}
    monkeypatch.setattr(ww, "run", lambda wd, emit, health=None, roam=None: seen.setdefault("h", health.s))
    argv = ["--deaf-after-s", "240", "--ping-every-s", "60", "--diag-every-s", "0", "--deaf-action", "log"]
    assert ww.main(argv) == 0
    h = seen["h"]
    assert (h.deaf_after_s, h.ping_every_s, h.diag_every_s, h.deaf_action) == (240.0, 60.0, 0.0, "log")
    out = capsys.readouterr().out
    assert "deaf_after_s=240" in out and "deaf_action=log" in out
    assert ww.main(["--ping-fail-n", "0"]) == 2


def test_ac6_defaults_for_the_test_phase():
    s = HealthSettings()
    assert (s.deaf_after_s, s.ping_every_s, s.ping_fail_n, s.diag_every_s, s.deaf_action) == (
        300.0,
        120.0,
        3,
        600.0,
        "reconnect",
    )


def test_ac6_no_command_in_the_module_touches_other_interfaces_firewall_or_reboot():
    code = (REPO / "src/powermonitor/wifi_health.py").read_text().split('"""', 2)[2]
    for word in ("eth0", "iptables", "nft", "ufw", "reboot", "poweroff", "modprobe", "sendto", "send("):
        assert word not in code


def test_ac5_a_counter_that_cannot_count_is_logged_once_and_never_read_as_deaf():
    lines, nm = loop(FakeIO([None] * 20), 15)
    assert [k for k, _ in lines] == ["WIFI_BCAST_UNKNOWN"] and nm.calls == []


# AC7: no router ping while another wired interface has a link (replies may arrive on the cable) ------------


def test_ac7_wired_link_skips_the_ping_logged_once_and_resumed():
    h = Health(HealthSettings())
    assert h.wired(None) == []
    assert h.wired("cable0") == [
        ("WIFI_PING_SKIPPED", {"device": "wlan0", "wired": "cable0", "reason": "wired_link"})
    ]
    assert h.wired("cable0") == [] and not h.ping_due(0, True)
    assert h.wired(None) == [("WIFI_PING_RESUMED", {"device": "wlan0", "wired": "cable0"})]
    assert h.ping_due(0, True)


def test_ac7_failures_before_the_cable_came_up_do_not_count():
    h = Health(HealthSettings(diag_every_s=0))
    h.step(0, True, 1, False)
    h.step(120, True, 1, False)
    h.wired("cable0")
    h.wired(None)
    r = h.step(240, True, 1, False)
    assert r.events == []  # only one failure counted since, not three


def test_ac7_loop_never_pings_or_reconnects_for_traffic_while_the_cable_has_a_link():
    io = FakeIO([2] * 20, ping=False, wired=["cable0"] * 20)
    lines, nm = loop(io, 20)
    assert [k for k, _ in lines] == ["WIFI_PING_SKIPPED"] and io.pings == 0 and nm.calls == []


def test_ac7_loop_resumes_pinging_when_the_cable_is_gone():
    io = FakeIO([2] * 20, ping=True, wired=["cable0"] * 3)
    lines, _ = loop(io, 10)
    assert [k for k, _ in lines] == ["WIFI_PING_SKIPPED", "WIFI_PING_RESUMED"] and io.pings >= 1


def _iface(root, name, carrier=None, wireless=False, physical=True):
    d = root / name
    d.mkdir()
    if carrier is not None:
        (d / "carrier").write_text(f"{carrier}\n")
    if wireless:
        (d / "wireless").mkdir()
    if physical:
        (d / "device").mkdir()


def test_ac7_finds_a_physical_wired_link_and_ignores_wifi_loopback_virtual_and_down(tmp_path):
    _iface(tmp_path, "lo", 1, physical=False)
    _iface(tmp_path, "wlan0", 1, wireless=True)
    _iface(tmp_path, "wlan1", 1, wireless=True)
    _iface(tmp_path, "veth0", 1, physical=False)
    _iface(tmp_path, "cable0", 0)
    assert wh.other_wired_link("wlan0", root=tmp_path) is None
    (tmp_path / "cable0" / "carrier").write_text("1\n")
    assert wh.other_wired_link("wlan0", root=tmp_path) == "cable0"
    assert wh.other_wired_link("wlan0", root=tmp_path / "missing") is None


def test_ac7_diagnose_says_skipped_and_does_not_ping(tmp_path):
    r = Runner({"route show default": (0, "default via 192.168.7.1\n"), "ping": (0, "")})
    d = wh.diagnose("wlan0", run=r, now=lambda: 0.0, proc=tmp_path / "missing", skip_ping=True)
    assert d["ping"] == "skipped" and not any("ping" in c for c in r.calls)
