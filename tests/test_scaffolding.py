"""Issue 01: repository layout, unit check (deploy/verify_units.py), development docs."""

import subprocess
from pathlib import Path

import pytest
from verify_units import substitute_missing_executables, verify

REPO = Path(__file__).resolve().parent.parent


# --- AC3: layout ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "path",
    ["src/powermonitor", "src/powermonitor/adapters", "tests", "deploy", "nano", "vendor/waveshare", "docs"],
)
def test_ac3_layout_directory_exists(path):
    assert (REPO / path).is_dir()


def test_ac3_logic_modules_do_not_import_hardware_libraries():
    for p in (REPO / "src/powermonitor").glob("*.py"):
        text = p.read_text()
        for lib in ("bleak", "smbus", "subprocess"):
            assert f"import {lib}" not in text and f"from {lib}" not in text, (p, lib)


def test_ac3_vendor_note_documents_known_bug():
    assert "65535" in (REPO / "vendor/waveshare/README.md").read_text()


def test_ac3_vendor_ina219_copied_unmodified():
    if not (REPO / "vendor/waveshare/INA219.py").exists():
        pytest.skip("USER ACTION: copy INA219.py from aletheia into vendor/waveshare/ (issue 01)")
    assert "65535" in (REPO / "vendor/waveshare/INA219.py").read_text()


# --- AC2: unit check --------------------------------------------------------------------------


def test_ac2_missing_executable_is_substituted_for_verify():
    text = "[Service]\nExecStart=/home/x/venv/bin/python -m a --log /l\nExecStartPre=-/usr/bin/true\n"
    out = substitute_missing_executables(text, exists=lambda p: p == "/usr/bin/true")
    assert "ExecStart=/bin/true -m a --log /l" in out
    assert "ExecStartPre=-/usr/bin/true" in out


def test_ac2_unit_check_skips_with_message_when_tool_missing():
    msgs = []
    assert verify([Path("x.service")], which=lambda _: None, out=msgs.append) == 0
    assert msgs == ["SKIP unit check: systemd-analyze not installed"]


def fake_run(rc, output):
    return lambda *a, **k: subprocess.CompletedProcess(a, rc, output, "")


def test_ac2_unit_check_fails_on_warning_output(tmp_path):
    unit = tmp_path / "a.service"
    unit.write_text("[Service]\nExecStart=/bin/true\n")
    msgs = []
    assert verify([unit], which=lambda _: "/x", run=fake_run(0, "Unknown key 'Bogus'"), out=msgs.append) == 1
    assert msgs[0].startswith("FAIL")


def test_ac2_unit_check_passes_on_clean_output(tmp_path):
    unit = tmp_path / "a.service"
    unit.write_text("[Service]\nExecStart=/bin/true\n")
    assert verify([unit], which=lambda _: "/x", run=fake_run(0, ""), out=lambda _: None) == 0


# --- AC1/2/4/5/9: make targets exist and are documented ---------------------------------------

TARGETS = ["test", "lint", "deploy", "rollback"]


@pytest.mark.parametrize("target", TARGETS)
def test_ac9_make_target_defined_and_documented(target):
    assert f"\n{target}:" in (REPO / "Makefile").read_text()
    assert f"make {target}" in (REPO / "docs/DEVELOPMENT.md").read_text()


def test_ac9_development_doc_marks_user_actions():
    assert "USER ACTION" in (REPO / "docs/DEVELOPMENT.md").read_text()
