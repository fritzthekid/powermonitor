"""Issue #7: the Wi-Fi watchdog scans before each attempt and, after an hour down, tries all known profiles.

Pure logic with injected time and a fake NetworkManager; the nmcli adapters with a fake runner.
Network names here are made up (public repo).
"""

import subprocess

from powermonitor import wifi_watchdog as ww
from powermonitor.wifi_watchdog import Profile, Seen, Settings, Watchdog, attempt, plan

UP, DOWN = 100, 30
HOME = Profile("home", "HomeNet", 0)
TRAVEL = Profile("travel", "Phone Hotspot", 5)
SHED = Profile("shed", "Shed:AP", 0)


class FakeNM:
    def __init__(self, profiles=(HOME, TRAVEL), seen=(), device_ok=False, up_ok=()):
        self._profiles, self._seen = list(profiles), list(seen)
        self.device_ok, self.up_ok = device_ok, set(up_ok)
        self.calls = []

    def profiles(self):
        return self._profiles

    def scan(self):
        self.calls.append("scan")
        return self._seen

    def connect_device(self):
        self.calls.append("device")
        return self.device_ok, "device result"

    def connection_up(self, name, ap=None):
        self.calls.append(f"up {name}")
        return name in self.up_ok, f"up {name} result"


def kinds(events):
    return [k for k, _ in events]


def results(events):
    return [(kv["via"], kv["ok"]) for k, kv in events if k == "WIFI_RECONNECT_RESULT"]


# AC1: scan before each attempt, logged ------------------------------------------------------------


def test_ac1_each_attempt_starts_with_a_scan_that_logs_the_known_networks():
    nm = FakeNM(
        seen=[Seen("HomeNet", 81, "1"), Seen("HomeNet", 52, "11"), Seen("Neighbour", 40, "6")], device_ok=True
    )
    ev = attempt(Watchdog(Settings()), "normal", nm)
    assert nm.calls[0] == "scan"
    assert ev[0] == ("WIFI_SCAN", {"device": "wlan0", "visible": 2, "known": '"home:81/ch1,travel:-"'})


# AC2: nothing known visible -> no connection attempt ------------------------------------------------


def test_ac2_no_known_network_visible_means_no_connect_attempt():
    nm = FakeNM(seen=[Seen("Neighbour", 40, "6")])
    ev = attempt(Watchdog(Settings()), "normal", nm)
    assert nm.calls == ["scan"]
    assert results(ev) == [('"-"', "no")]
    assert ev[-1][1]["detail"] == '"no known network visible"'


# AC3 (order changed by issue #9 AC2): visible known profiles strongest first, then device connect -------


def test_ac3_visible_profiles_strongest_first_until_one_works():
    nm = FakeNM(seen=[Seen("HomeNet", 40, "1"), Seen("Phone Hotspot", 90, "6")], up_ok={"home"})
    ev = attempt(Watchdog(Settings()), "normal", nm)
    assert nm.calls == ["scan", "up travel", "up home"]
    assert results(ev) == [('"travel"', "no"), ('"home"', "yes")]


def test_ac3_device_connect_only_as_the_fallback():
    nm = FakeNM(seen=[Seen("HomeNet", 81, "1")], device_ok=True)
    ev = attempt(Watchdog(Settings()), "normal", nm)
    assert nm.calls == ["scan", "up home", "device"]
    assert results(ev) == [('"home"', "no"), ('"device"', "yes")]


def test_ac3_profiles_that_are_not_visible_are_not_tried_in_a_normal_round():
    assert plan("normal", [HOME, TRAVEL], [Seen("HomeNet", 70, "1")]) == ["home"]


# AC4: after an hour down, a full round over all known profiles, then hourly ------------------------------


def test_ac4_full_round_after_one_hour_down_then_every_hour_normal_rounds_in_between():
    wd, rounds = Watchdog(Settings()), []
    t = 0.0
    wd.step(t, UP)
    while t < 3 * 3600:
        t += 30
        r = wd.step(t, DOWN)
        if r.action:
            rounds.append((t, r.action))
    full = [t for t, a in rounds if a == "full"]
    # down at 30 s, attempts at 90 + k*120 s: the first slot with >= 1 h down is 3690 s, then 1 h later
    assert full == [3690.0, 7290.0]
    assert rounds[0] == (90.0, "normal")
    assert all(a == "normal" for t, a in rounds if t not in full)
    gaps = [b - a for (a, _), (b, _) in zip(rounds, rounds[1:], strict=False)]
    assert max(gaps) <= 120.0  # the full round replaces one normal attempt, the rhythm stays


def test_ac4_full_round_tries_all_known_profiles_by_priority_even_invisible_ones():
    nm = FakeNM(profiles=[HOME, TRAVEL, SHED], seen=[Seen("HomeNet", 80, "1")], up_ok={"shed"})
    ev = attempt(Watchdog(Settings()), "full", nm)
    assert nm.calls == ["scan", "up travel", "up home", "up shed"]  # priority 5 first, then visible first
    assert results(ev)[-1] == ('"shed"', "yes")


def test_ac4_reconnect_line_says_which_round_and_the_counter_resets_when_up():
    wd = Watchdog(Settings(full_after_s=60))
    wd.step(0, UP)
    wd.step(30, DOWN)
    assert wd.step(90, DOWN).events[0][1]["round"] == "full"
    assert wd.step(210, DOWN).events[0][1]["round"] == "normal"
    wd.step(240, UP)
    wd.step(270, DOWN)
    assert wd.step(330, DOWN).events[0][1]["round"] == "full"


def test_ac4_full_round_settings_are_validated():
    assert Settings(full_every_s=0).problems()
    assert Settings(full_after_s=-1).problems()
    assert not Settings().problems()


# AC5: dry run scans and says what it would try, never connects ------------------------------------------


def test_ac5_dry_run_scans_and_logs_the_plan_but_never_connects():
    nm = FakeNM(seen=[Seen("HomeNet", 81, "1")])
    wd = Watchdog(Settings(dry_run=True))
    ev = attempt(wd, "normal", nm)
    assert nm.calls == ["scan"]
    assert ev[-1][1]["detail"] == '"dry run, would try: home, device"'
    assert attempt(wd, "full", nm)[-1][1]["detail"] == '"dry run, would try: travel, home"'


# AC6: adapters: exact nmcli commands, only on the Wi-Fi device ----------------------------------------------


class Runner:
    def __init__(self, answers):
        self.answers, self.calls = answers, []

    def __call__(self, argv, **kw):
        self.calls.append(argv)
        for key, (rc, out) in self.answers.items():
            if key in " ".join(argv):
                return subprocess.CompletedProcess(argv, rc, out, "")
        return subprocess.CompletedProcess(argv, 10, "", "unexpected")


def test_ac6_reads_wifi_profiles_with_ssid_and_priority_and_skips_other_types():
    r = Runner(
        {
            "NAME,TYPE": (
                0,
                "home:802-11-wireless\nlo:loopback\nWired connection 1:802-3-ethernet\n"
                "shed\\:x:802-11-wireless\n",
            ),
            "id home": (0, "HomeNet\n0\n\n"),
            "id shed:x": (0, "Shed\\:AP\n7\nTEST\\:AP\\:01\n"),
        }
    )
    assert ww.wifi_profiles(run=r) == [
        Profile("home", "HomeNet", 0),
        Profile("shed:x", "Shed:AP", 7, "TEST:AP:01"),
    ]
    assert r.calls[1] == [
        "nmcli",
        "-g",
        "802-11-wireless.ssid,connection.autoconnect-priority,802-11-wireless.bssid",
        "connection",
        "show",
        "id",
        "home",
    ]


def test_ac6_scan_parses_terse_output_with_escaped_colons_and_skips_hidden():
    out = "*:TEST\\:AP\\:01:HomeNet:81:1\n :test\\:ap\\:02:Shed\\:AP:40:11\n :TEST\\:AP\\:03::30:6\nbroken\n"
    r = Runner({"wifi list": (0, out)})
    assert ww.scan("wlan0", run=r) == [
        Seen("HomeNet", 81, "1", "TEST:AP:01", True),
        Seen("Shed:AP", 40, "11", "TEST:AP:02", False),
    ]
    assert r.calls == [
        [
            "nmcli",
            "-t",
            "-f",
            "IN-USE,BSSID,SSID,SIGNAL,CHAN",
            "device",
            "wifi",
            "list",
            "ifname",
            "wlan0",
            "--rescan",
            "yes",
        ]
    ]
    assert ww.scan("wlan0", run=Runner({})) == []


def test_ac6_connection_up_is_bound_to_the_wifi_device():
    r = Runner({"connection up": (0, "Connection successfully activated")})
    assert ww.connection_up("home", "wlan0", run=r) == (True, "Connection successfully activated")
    assert r.calls == [["nmcli", "--wait", "60", "connection", "up", "id", "home", "ifname", "wlan0"]]


def test_ac6_full_round_settings_are_command_line_options(monkeypatch, capsys):
    monkeypatch.setattr(ww, "NtpSynced", lambda: lambda: True)
    seen = {}
    monkeypatch.setattr(ww, "run", lambda wd, emit, **k: seen.setdefault("s", wd.s))
    assert ww.main(["--full-after-s", "1800", "--full-every-s", "7200"]) == 0
    assert (seen["s"].full_after_s, seen["s"].full_every_s) == (1800.0, 7200.0)
    assert "full_after_s=1800 " in capsys.readouterr().out
