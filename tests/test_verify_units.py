"""Issue 03 AC10: unit-file check (deploy/verify_units.py) used by make lint."""

import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "deploy"))
from verify_units import substitute_missing_executables, verify  # noqa: E402


def test_ac10_missing_executable_is_substituted_for_verify():
    text = "[Service]\nExecStart=/usr/local/bin/undervolt-guard.sh\nExecStartPre=-/usr/bin/true\n"
    out = substitute_missing_executables(text, exists=lambda p: p == "/usr/bin/true")
    assert "ExecStart=/bin/true\n" in out
    assert "ExecStartPre=-/usr/bin/true" in out


def test_ac10_skips_with_message_when_systemd_analyze_missing():
    msgs = []
    assert verify([Path("x.service")], which=lambda _: None, out=msgs.append) == 0
    assert msgs == ["SKIP unit check: systemd-analyze not installed"]


def fake_run(rc, output):
    return lambda *a, **k: subprocess.CompletedProcess(a, rc, output, "")


def test_ac10_warning_output_fails_the_check(tmp_path):
    unit = tmp_path / "a.service"
    unit.write_text("[Service]\nExecStart=/bin/true\n")
    msgs = []
    assert verify([unit], which=lambda _: "/x", run=fake_run(0, "Unknown key 'Bogus'"), out=msgs.append) == 1
    assert msgs[0].startswith("FAIL")


def test_ac10_clean_output_passes(tmp_path):
    unit = tmp_path / "a.service"
    unit.write_text("[Service]\nExecStart=/bin/true\n")
    assert verify([unit], which=lambda _: "/x", run=fake_run(0, ""), out=lambda _: None) == 0
