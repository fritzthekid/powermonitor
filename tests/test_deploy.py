"""Issue 01: deployment chain (deploy/deploytool.py). No network: plans are pure, execution is injected."""

import re
from pathlib import Path

import pytest
from deploytool import (
    FORBIDDEN,
    HOSTS_FILE,
    REPO,
    DeployError,
    RemoteState,
    Step,
    collect_files,
    execute,
    load_hosts,
    make_manifest,
    manifest_text,
    parse_manifest,
    parse_state,
    plan_deploy,
    plan_rollback,
    release_id,
    state_query,
)

HOSTS = load_hosts(HOSTS_FILE.read_text())
TIWAZ = HOSTS["tiwaz"]
UNIT = "deploy/tiwaz/powermonitor-ble.service"


def manifest(**overrides):
    m = {
        "src/powermonitor/__init__.py": "a" * 64,
        "src/powermonitor/ble.py": "b" * 64,
        "src/powermonitor/adapters/__init__.py": "c" * 64,
        "src/powermonitor/adapters/ble_scan.py": "d" * 64,
        UNIT: "e" * 64,
    }
    m.update(overrides)
    return {k: v for k, v in m.items() if v is not None}


def deployed(m, previous=None, releases=()):
    rid = release_id(m)
    return RemoteState(
        current=rid,
        previous=release_id(previous) if previous else None,
        releases=sorted({rid, *releases}),
        current_manifest=m,
        previous_manifest=previous or {},
    )


def texts(steps):
    return [s.text() for s in steps]


def restarts(steps):
    return [s.text() for s in steps if "systemctl restart" in s.text()]


# --- AC4: copy only what the host needs, install units, reload, restart affected ----------------


def test_ac4_hosts_toml_defines_aletheia_and_tiwaz():
    assert {"aletheia", "tiwaz"} <= set(HOSTS)


def test_ac4_tiwaz_gets_ble_code_and_unit_only():
    files = collect_files(REPO, TIWAZ)
    assert UNIT in files
    assert "src/powermonitor/ble.py" in files
    assert all(p.startswith(("src/powermonitor/", "deploy/tiwaz/")) for p in files)


def test_ac4_aletheia_gets_no_ble_code():
    files = collect_files(REPO, HOSTS["aletheia"])
    assert not any("ble" in p for p in files)
    assert not any(p.startswith("deploy/tiwaz/") for p in files)


def test_ac4_first_deploy_copies_installs_reloads_enables_restarts():
    m = manifest()
    t = texts(plan_deploy(TIWAZ, m, RemoteState(), "/stage"))
    rid = release_id(m)
    assert any(
        x.startswith("rsync -a --delete /stage/ tiwaz:/home/eduard/powermonitor/releases/" + rid) for x in t
    )
    assert any("ln -sfn releases/" + rid + " current.tmp" in x for x in t)
    assert not any("previous.tmp" in x for x in t)
    i = t.index
    install = next(x for x in t if x.startswith("sudo install"))
    assert install.endswith("/etc/systemd/system/powermonitor-ble.service")
    reload = "sudo systemctl daemon-reload"
    enable = "sudo systemctl enable powermonitor-ble.service"
    restart = "sudo systemctl restart powermonitor-ble.service"
    assert i(install) < i(reload) < i(enable) < i(restart)


def test_ac4_code_change_restarts_without_reinstalling_unit():
    old = manifest()
    new = manifest(**{"src/powermonitor/ble.py": "f" * 64})
    t = texts(plan_deploy(TIWAZ, new, deployed(old), "/stage"))
    assert restarts(plan_deploy(TIWAZ, new, deployed(old), "/stage")) == [
        "sudo systemctl restart powermonitor-ble.service"
    ]
    assert not any(x.startswith("sudo install") or "daemon-reload" in x for x in t)


def test_ac4_change_unrelated_to_unit_does_not_restart_it():
    old = manifest()
    new = manifest(**{"src/powermonitor/unrelated.py": "1" * 64})
    assert restarts(plan_deploy(TIWAZ, new, deployed(old), "/stage")) == []


def test_ac4_unit_removed_from_release_is_disabled_and_deleted():
    old = manifest()
    new = manifest(**{UNIT: None})
    t = texts(plan_deploy(TIWAZ, new, deployed(old), "/stage"))
    assert "sudo systemctl disable --now powermonitor-ble.service" in t
    assert "sudo rm -f /etc/systemd/system/powermonitor-ble.service" in t
    assert "sudo systemctl daemon-reload" in t


def test_ac4_dry_run_prints_every_step_and_runs_nothing():
    steps = plan_deploy(TIWAZ, manifest(), RemoteState(), "/stage")
    printed, ran = [], []
    execute(steps, TIWAZ, dry_run=True, run=lambda *a, **k: ran.append(a), out=printed.append)
    assert ran == []
    assert len(printed) == len(steps)
    assert all(p.startswith("DRY-RUN ") for p in printed)


def test_ac4_real_run_sends_remote_steps_through_ssh():
    steps = [Step("remote", "sudo systemctl daemon-reload", "x"), Step("local", ("rsync", "a", "b"), "y")]
    ran = []
    execute(steps, TIWAZ, dry_run=False, run=lambda argv, check: ran.append(argv), out=lambda _: None)
    assert ran == [["ssh", "tiwaz", "sudo systemctl daemon-reload"], ["rsync", "a", "b"]]


# --- AC5: idempotent, keeps previous release, rollback ---------------------------------------


def test_ac5_release_id_depends_only_on_content():
    assert release_id(manifest()) == release_id(dict(reversed(list(manifest().items()))))
    assert release_id(manifest()) != release_id(manifest(**{"src/powermonitor/ble.py": "0" * 64}))


def test_ac5_second_deploy_of_same_content_does_nothing():
    m = manifest()
    assert plan_deploy(TIWAZ, m, deployed(m), "/stage") == []


def test_ac5_deploy_keeps_old_current_as_previous_and_prunes_older():
    old, older = manifest(), manifest(**{"src/powermonitor/ble.py": "9" * 64})
    new = manifest(**{"src/powermonitor/ble.py": "f" * 64})
    state = deployed(old, previous=older, releases=[release_id(older)])
    t = texts(plan_deploy(TIWAZ, new, state, "/stage"))
    assert any(f"ln -sfn releases/{release_id(old)} previous.tmp" in x for x in t)
    assert f"rm -rf /home/eduard/powermonitor/releases/{release_id(older)}" in t
    assert not any(f"rm -rf /home/eduard/powermonitor/releases/{release_id(old)}" in x for x in t)


def test_ac5_rollback_swaps_current_and_previous_and_restarts():
    prev = manifest()
    cur = manifest(**{"src/powermonitor/ble.py": "f" * 64})
    steps = plan_rollback(TIWAZ, deployed(cur, previous=prev))
    t = texts(steps)
    assert any(f"ln -sfn releases/{release_id(cur)} previous.tmp" in x for x in t)
    assert any(f"ln -sfn releases/{release_id(prev)} current.tmp" in x for x in t)
    assert restarts(steps) == ["sudo systemctl restart powermonitor-ble.service"]


def test_ac5_rollback_restores_previous_unit_file():
    prev = manifest()
    cur = manifest(**{UNIT: "7" * 64})
    t = texts(plan_rollback(TIWAZ, deployed(cur, previous=prev)))
    assert any(x.startswith("sudo install") for x in t)
    assert "sudo systemctl daemon-reload" in t


def test_ac5_rollback_without_previous_is_an_error():
    with pytest.raises(DeployError):
        plan_rollback(TIWAZ, deployed(manifest()))


def test_ac5_manifest_round_trip():
    m = manifest()
    assert parse_manifest(manifest_text(m)) == m


def test_ac5_parse_remote_state():
    cur, prev = manifest(), manifest(**{UNIT: "7" * 64})
    text = (
        f"current={release_id(cur)}\nprevious={release_id(prev)}\n"
        f"release={release_id(cur)}\nrelease={release_id(prev)}\nrelease=junk\n"
        f"--- current\n{manifest_text(cur)}--- previous\n{manifest_text(prev)}"
    )
    st = parse_state(text)
    assert (st.current, st.previous) == (release_id(cur), release_id(prev))
    assert st.releases == [release_id(cur), release_id(prev)]
    assert (st.current_manifest, st.previous_manifest) == (cur, prev)


def test_ac5_parse_state_of_fresh_host():
    st = parse_state("")
    assert st.current is None and st.previous is None and st.releases == []


def test_ac5_parse_state_rejects_non_hex_ids():
    assert parse_state("current=../../etc\n").current is None


# --- AC6: never reboot, power off, or touch network/firewall ---------------------------------


def all_plans():
    m1 = manifest()
    m2 = manifest(**{"src/powermonitor/ble.py": "f" * 64, UNIT: "7" * 64})
    m3 = manifest(**{UNIT: None})
    plans = []
    for host in HOSTS.values():
        files = make_manifest(collect_files(REPO, host))
        plans.append(plan_deploy(host, files, RemoteState(), "/stage"))
        plans.append(plan_deploy(host, files, deployed(m1, previous=m2, releases=["0" * 12]), "/stage"))
        plans.append([Step("remote", state_query(host), "query")])
    plans.append(plan_deploy(TIWAZ, m2, deployed(m1), "/stage"))
    plans.append(plan_deploy(TIWAZ, m3, deployed(m1), "/stage"))
    plans.append(plan_rollback(TIWAZ, deployed(m2, previous=m1)))
    plans.append(plan_rollback(TIWAZ, deployed(m1, previous=m3)))
    return plans


def test_ac6_no_deploy_command_contains_forbidden_words():
    for steps in all_plans():
        for s in steps:
            for word in FORBIDDEN:
                assert word not in s.text(), s.text()


@pytest.mark.parametrize("word", FORBIDDEN)
def test_ac6_executor_refuses_forbidden_commands(word):
    ran = []
    with pytest.raises(DeployError):
        execute([Step("remote", f"sudo {word} now", "x")], TIWAZ, False, run=ran.append, out=lambda _: None)
    assert ran == []


# --- AC7: host names are ssh aliases, no addresses or secrets in the repo -------------------


@pytest.mark.parametrize("bad", ["192.168.1.5", "eduard@tiwaz", "tiwaz.local", "fd38::1"])
def test_ac7_host_must_be_bare_alias(bad):
    with pytest.raises(DeployError):
        load_hosts(f'[hosts."{bad}"]\nbase = "/home/x/powermonitor"\ninclude = []\n')


IPV4 = re.compile(r"\b\d{1,3}(\.\d{1,3}){3}\b")
IPV6 = re.compile(r"\b[0-9a-f]{1,4}(:[0-9a-f]{0,4}){4,}\b", re.I)
SECRET = re.compile(r"password\s*=|PRIVATE KEY|token\s*=", re.I)


def test_ac7_no_addresses_or_secrets_in_deploy_config():
    paths = [*Path(REPO, "deploy").rglob("*"), REPO / "Makefile", REPO / "pyproject.toml"]
    for p in (p for p in paths if p.is_file() and p.suffix != ".pyc"):
        text = p.read_text()
        assert not IPV4.search(text), p
        assert not IPV6.search(text), p
        assert not SECRET.search(text), p


# --- consistency: unit files point at the deployed release ------------------------------------


def test_unit_files_use_the_host_base_from_hosts_toml():
    for host in HOSTS.values():
        for u in host.units:
            text = (REPO / host.unit_path(u.name)).read_text()
            assert f"PYTHONPATH={host.base}/current/src" in text
            assert f"ExecStart={host.base}/venv/bin/python " in text
