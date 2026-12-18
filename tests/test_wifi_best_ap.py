"""Issue #9: the Wi-Fi watchdog picks the best access point (reconnect, health reconnect, roaming, no IPv4).

Pure logic with injected time and a fake NetworkManager; the nmcli/ip adapters with a fake runner.
Network names and BSSIDs are made up (public repo).
"""

import subprocess

import pytest

from powermonitor import wifi_health as wh
from powermonitor import wifi_watchdog as ww
from powermonitor.wifi_health import Health, HealthSettings
from powermonitor.wifi_roam import Roam, RoamSettings
from powermonitor.wifi_watchdog import Profile, Seen, Settings, Watchdog, attempt, candidates

A1, A2, A3, B1 = "TEST:AP:01", "TEST:AP:02", "TEST:AP:03", "TEST:AP:B1"  # fake BSSIDs (public repo)
HOME = Profile("home", "HomeNet", 10)
SHED = Profile("shed", "ShedNet", 5)


class FakeNM:
    def __init__(self, profiles=(HOME, SHED), seen=(), up_ok=(), device_ok=False, cached=None):
        self._profiles, self._seen = list(profiles), list(seen)
        self._cached = list(cached) if cached is not None else list(seen)
        self.up_ok, self.device_ok = set(up_ok), device_ok
        self.calls = []

    def profiles(self):
        return self._profiles

    def scan(self, rescan=True):
        self.calls.append("scan" if rescan else "cached")
        return self._seen if rescan else self._cached

    def connect_device(self):
        self.calls.append("device")
        return self.device_ok, "device result"

    def connection_up(self, name, ap=None):
        self.calls.append(f"up {name}@{ap}" if ap else f"up {name}")
        return (name, ap) in self.up_ok or name in self.up_ok, "result"


def results(events):
    return [(kv["via"], kv.get("ap"), kv["ok"]) for k, kv in events if k == "WIFI_RECONNECT_RESULT"]


# AC1: candidates ----------------------------------------------------------------------------------


def test_ac1_every_visible_access_point_of_a_known_network_strongest_first():
    seen = [Seen("HomeNet", 44, "1", A1), Seen("HomeNet", 100, "1", A2), Seen("Other", 99, "6", "CC:00")]
    seen.append(Seen("ShedNet", 60, "13", B1))
    assert [(p.name, v.bssid) for p, v in candidates([HOME, SHED], seen)] == [
        ("home", A2),
        ("shed", B1),
        ("home", A1),
    ]


def test_ac1_equal_signal_goes_to_the_higher_priority():
    seen = [Seen("ShedNet", 70, "13", B1), Seen("HomeNet", 70, "1", A1)]
    assert [p.name for p, _ in candidates([SHED, HOME], seen)] == ["home", "shed"]


def test_ac1_a_bssid_binding_is_respected():
    bound = Profile("home", "HomeNet", 10, A1.lower())
    seen = [Seen("HomeNet", 100, "1", A2), Seen("HomeNet", 40, "1", A1)]
    assert [v.bssid for _, v in candidates([bound], seen)] == [A1]


# AC2: reconnect round to the best access points ------------------------------------------------------


def test_ac2_normal_round_connects_to_the_strongest_access_point_with_ap():
    nm = FakeNM(seen=[Seen("HomeNet", 44, "1", A1), Seen("HomeNet", 100, "1", A2)], up_ok={("home", A2)})
    ev = attempt(Watchdog(Settings()), "normal", nm)
    assert nm.calls == ["scan", f"up home@{A2}"]
    assert results(ev) == [('"home"', A2, "yes")]


def test_ac2_next_best_until_one_works_at_most_max_aps_then_device_connect():
    seen = [Seen("HomeNet", 90, "1", A1), Seen("HomeNet", 80, "1", A2), Seen("HomeNet", 70, "1", A3)]
    seen.append(Seen("ShedNet", 60, "13", B1))
    nm = FakeNM(seen=seen, device_ok=True)
    ev = attempt(Watchdog(Settings(max_aps=3)), "normal", nm)
    assert nm.calls == ["scan", f"up home@{A1}", f"up home@{A2}", f"up home@{A3}", "device"]
    assert results(ev)[-1] == ('"device"', None, "yes")


def test_ac2_nothing_known_visible_means_no_attempt():
    nm = FakeNM(seen=[Seen("Other", 90, "6", "CC:00")])
    ev = attempt(Watchdog(Settings()), "normal", nm)
    assert nm.calls == ["scan"] and ev[-1][1]["detail"] == '"no known network visible"'


def test_ac2_dry_run_names_profile_and_access_point():
    nm = FakeNM(seen=[Seen("HomeNet", 44, "1", A1), Seen("HomeNet", 100, "1", A2)])
    ev = attempt(Watchdog(Settings(dry_run=True)), "normal", nm)
    assert nm.calls == ["scan"]
    assert ev[-1][1]["detail"] == f'"dry run, would try: home@{A2}, home@{A1}, device"'


def test_ac2_full_round_is_unchanged_profiles_by_priority_without_ap():
    nm = FakeNM(seen=[Seen("ShedNet", 90, "13", B1)], up_ok={"home"})
    attempt(Watchdog(Settings()), "full", nm)
    assert nm.calls == ["scan", "up home"]


# AC3: the health reconnect uses the best access point too ------------------------------------------------


class FakeIO:
    def __init__(self, bcasts=None, ipv4=True, profile="home", wired=None):
        self.bcasts, self.v4, self.prof, self.cable = list(bcasts or []), ipv4, profile, wired

    def bcast(self):
        return self.bcasts.pop(0) if self.bcasts else 2

    def ping(self):
        return True

    def wired(self):
        return self.cable

    def ipv4(self):
        return self.v4

    def diagnose(self):
        return {"signal_dbm": -76}

    def profile(self):
        return self.prof


def loop(io, nm, steps, s=None, h=None, roam=None):
    t, lines = [0.0], []
    ww.run(
        Watchdog(s or Settings()),
        lambda k, kv: lines.append((k, kv)),
        mono=lambda: t[0],
        sleep=lambda d: t.__setitem__(0, t[0] + d),
        state=lambda: 100,
        nm=nm,
        max_steps=steps,
        health=Health(h or HealthSettings(diag_every_s=0)) if h is not False else None,
        hio=io,
        roam=roam,
    )
    return lines


def test_ac3_deaf_link_reconnects_to_the_best_access_point_not_the_bound_old_one():
    nm = FakeNM(seen=[Seen("HomeNet", 44, "1", A1), Seen("HomeNet", 100, "1", A2)], up_ok={("home", A2)})
    lines = loop(FakeIO(bcasts=[0] * 20), nm, 12)
    assert [k for k, _ in lines] == [
        "WIFI_DEAF",
        "WIFI_DIAG",
        "WIFI_RECONNECT",
        "WIFI_SCAN",
        "WIFI_RECONNECT_RESULT",
    ]
    assert nm.calls == ["scan", f"up home@{A2}"] and lines[-1][1]["ap"] == A2


def test_ac3_falls_back_to_the_current_profile_when_no_candidate_works():
    nm = FakeNM(seen=[Seen("HomeNet", 44, "1", A1)])
    loop(FakeIO(bcasts=[0] * 20), nm, 12)
    assert nm.calls == ["scan", f"up home@{A1}", "up home"]


# AC4: roaming --------------------------------------------------------------------------------------------


def test_ac4_roams_after_two_checks_when_another_access_point_is_clearly_stronger():
    r = Roam(RoamSettings())
    assert r.due(0, True)
    assert not r.decide(0, (A1, 44), (A2, 100))
    assert not r.due(60, True) and r.due(120, True)
    assert r.decide(120, (A1, 44), (A2, 100))


def test_ac4_no_roam_on_a_good_link_or_with_a_small_margin_or_a_changing_target():
    r = Roam(RoamSettings())
    assert not r.decide(0, (A1, 55), (A2, 100)) and not r.decide(120, (A1, 55), (A2, 100))  # 55 >= below
    assert not r.decide(240, (A1, 40), (A2, 59)) and not r.decide(360, (A1, 40), (A2, 59))  # margin 19
    assert not r.decide(480, (A1, 40), (A2, 90)) and not r.decide(600, (A1, 40), (A3, 90))  # other target
    assert r.decide(720, (A1, 40), (A3, 90))


def test_ac4_at_most_one_roam_per_gap():
    r = Roam(RoamSettings(confirm_n=1))
    assert r.decide(0, (A1, 30), (A2, 90))
    assert not r.decide(120, (A2, 30), (A1, 90))
    assert r.decide(600, (A2, 30), (A1, 90))


def test_ac4_disconnect_resets_and_check_s_zero_turns_it_off():
    r = Roam(RoamSettings())
    r.decide(0, (A1, 30), (A2, 90))
    assert not r.due(120, False) and r.streak == 0
    assert not Roam(RoamSettings(check_s=0)).due(0, True)


def test_ac4_loop_scans_only_when_weak_then_logs_and_connects_with_ap():
    seen = [Seen("HomeNet", 44, "1", A1, True), Seen("HomeNet", 100, "1", A2)]
    nm = FakeNM(seen=seen, up_ok={("home", A2)})
    lines = loop(FakeIO(), nm, 5, h=False, roam=Roam(RoamSettings()))  # checks at 0 and 120 s
    assert nm.calls == ["cached", "scan", "cached", "scan", f"up home@{A2}"]
    roam = [kv for k, kv in lines if k == "WIFI_ROAM"]
    assert roam == [
        {
            "device": "wlan0",
            "from": A1,
            "from_signal": 44,
            "to": A2,
            "to_signal": 100,
            "profile": '"home"',
            "dry_run": "no",
        }
    ]
    assert lines[-1][0] == "WIFI_RECONNECT_RESULT" and lines[-1][1]["ap"] == A2


def test_ac4_good_link_never_scans_the_radio():
    seen = [Seen("HomeNet", 85, "1", A1, True), Seen("HomeNet", 100, "1", A2)]
    nm = FakeNM(seen=seen)
    lines = loop(FakeIO(), nm, 10, h=False, roam=Roam(RoamSettings()))
    assert set(nm.calls) == {"cached"} and lines == []


def test_ac4_dry_run_logs_the_roam_but_does_not_connect():
    seen = [Seen("HomeNet", 44, "1", A1, True), Seen("HomeNet", 100, "1", A2)]
    nm = FakeNM(seen=seen)
    lines = loop(FakeIO(), nm, 5, s=Settings(dry_run=True), h=False, roam=Roam(RoamSettings()))
    assert [k for k, _ in lines] == ["WIFI_ROAM"] and lines[0][1]["dry_run"] == "yes"
    assert not any(c.startswith("up") for c in nm.calls)


# AC5: connected without an IPv4 address ------------------------------------------------------------------


def test_ac5_no_ipv4_for_three_minutes_is_a_finding_with_diag_and_reconnect():
    h = Health(HealthSettings(diag_every_s=0))
    out = [(t, h.step(t, True, 2, None, False)) for t in range(0, 241, 30)]
    found = [(t, r) for t, r in out if r.events]
    assert [(t, r.events[0][0], r.diag, r.reconnect) for t, r in found] == [
        (180, "WIFI_NO_IPV4", "no_ipv4", "no_ipv4")
    ]
    assert found[0][1].events[0][1] == {"device": "wlan0", "for_s": 180}


def test_ac5_an_address_or_a_disconnect_resets_and_unknown_never_counts():
    h = Health(HealthSettings(diag_every_s=0))
    for t in range(0, 151, 30):
        assert not h.step(t, True, 2, None, False).events
    h.step(180, True, 2, None, True)
    assert not h.step(210, True, 2, None, False).events  # counting starts again
    h.step(240, False, 0, None, None)
    assert all(not h.step(t, True, 2, None, None).events for t in range(270, 900, 30))
    assert all(
        not Health(HealthSettings(noip_after_s=0)).step(t, True, 2, None, False).events for t in (0, 999)
    )


def test_ac5_loop_reconnects_to_the_best_access_point_even_with_a_cable():
    nm = FakeNM(seen=[Seen("HomeNet", 100, "1", A2)], up_ok={("home", A2)})
    lines = loop(FakeIO(ipv4=False, wired="cable0"), nm, 8)
    assert [k for k, _ in lines][:4] == ["WIFI_PING_SKIPPED", "WIFI_NO_IPV4", "WIFI_DIAG", "WIFI_RECONNECT"]
    lines = lines[1:]
    assert lines[2][1]["round"] == "no_ipv4" and nm.calls == ["scan", f"up home@{A2}"]


def test_ac5_log_action_does_not_reconnect():
    h = Health(HealthSettings(diag_every_s=0, deaf_action="log"))
    r = [h.step(t, True, 2, None, False) for t in range(0, 181, 30)][-1]
    assert r.events and r.reconnect is None


# AC6: adapters and settings ------------------------------------------------------------------------------


class Runner:
    def __init__(self, answers):
        self.answers, self.calls = answers, []

    def __call__(self, argv, **kw):
        self.calls.append(argv)
        for key, (rc, out) in self.answers.items():
            if key in " ".join(argv):
                return subprocess.CompletedProcess(argv, rc, out, "")
        return subprocess.CompletedProcess(argv, 10, "", "unexpected")


def test_ac6_connection_up_adds_ap_only_when_given():
    r = Runner({"connection up": (0, "Connection successfully activated")})
    assert ww.connection_up("home", "wlan0", run=r, ap=A2)[0]
    ww.connection_up("home", "wlan0", run=r)
    assert r.calls == [
        ["nmcli", "--wait", "60", "connection", "up", "id", "home", "ifname", "wlan0", "ap", A2],
        ["nmcli", "--wait", "60", "connection", "up", "id", "home", "ifname", "wlan0"],
    ]


def test_ac6_cached_list_does_not_rescan():
    r = Runner({"wifi list": (0, "")})
    ww.scan("wlan0", run=r, rescan=False)
    assert r.calls[0][-2:] == ["--rescan", "no"]


def test_ac6_ipv4_check_reads_ip_addr_of_the_device_only():
    have = Runner({"addr show": (0, "8: wlan0    inet 192.0.2.9/24 brd 192.0.2.255 scope global wlan0\n")})
    assert wh.has_ipv4("wlan0", run=have) is True
    assert have.calls == [["ip", "-4", "-o", "addr", "show", "dev", "wlan0"]]
    assert wh.has_ipv4("wlan0", run=Runner({"addr show": (0, "")})) is False
    assert wh.has_ipv4("wlan0", run=Runner({})) is None


@pytest.mark.parametrize(
    "bad",
    [
        ["--max-aps", "0"],
        ["--roam-check-s", "-1"],
        ["--roam-below", "101"],
        ["--roam-margin", "0"],
        ["--roam-confirm-n", "0"],
        ["--noip-after-s", "-1"],
    ],
)
def test_ac6_invalid_settings_are_rejected(bad, monkeypatch):
    monkeypatch.setattr(ww, "NtpSynced", lambda: lambda: True)
    assert ww.main(bad) == 2


def test_ac6_options_reach_the_loop_and_the_start_line(monkeypatch, capsys):
    monkeypatch.setattr(ww, "NtpSynced", lambda: lambda: True)
    seen = {}
    monkeypatch.setattr(
        ww, "run", lambda wd, emit, health=None, roam=None: seen.update(wd=wd, h=health, r=roam)
    )
    argv = ["--max-aps", "2", "--roam-check-s", "60", "--roam-below", "40", "--roam-margin", "25"]
    assert ww.main(argv + ["--roam-confirm-n", "3", "--roam-gap-s", "900", "--noip-after-s", "120"]) == 0
    r = seen["r"].s
    assert (r.check_s, r.below, r.margin, r.confirm_n, r.gap_s) == (60.0, 40, 25, 3, 900.0)
    assert seen["wd"].s.max_aps == 2 and seen["h"].s.noip_after_s == 120.0
    out = capsys.readouterr().out
    assert "max_aps=2" in out and "roam_check_s=60" in out and "noip_after_s=120" in out
    monkeypatch.setattr(ww, "run", lambda wd, emit, health=None, roam=None: seen.update(r=roam))
    ww.main(["--roam-check-s", "0"])
    assert seen["r"] is None


def test_ac6_defaults():
    r = RoamSettings()
    assert (r.check_s, r.below, r.margin, r.confirm_n, r.gap_s) == (120.0, 50, 20, 2, 600.0)
    assert Settings().max_aps == 3 and HealthSettings().noip_after_s == 180.0
