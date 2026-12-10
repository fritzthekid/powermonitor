#!/usr/bin/env python3
"""Check every deploy/**/*.service with `systemd-analyze verify`.

The interpreter of ExecStart (e.g. the venv on tiwaz) does not exist on a dev machine, which
verify reports as an error. So the check runs on a temporary copy in which missing executables are
replaced by /bin/true. Verify exits 0 on unknown keys and only warns, so any output counts as failure.
Skips with a message if systemd-analyze is not installed.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
_EXEC_RE = re.compile(r"^(Exec[A-Za-z]+=)([-@:+!]*)(\S+)(.*)$")


def substitute_missing_executables(text: str, exists=os.path.exists) -> str:
    out = []
    for line in text.splitlines():
        m = _EXEC_RE.match(line)
        if m and m.group(3).startswith("/") and not exists(m.group(3)):
            line = f"{m.group(1)}{m.group(2)}/bin/true{m.group(4)}"
        out.append(line)
    return "\n".join(out) + "\n"


def verify(units: list[Path], which=shutil.which, run=subprocess.run, out=print) -> int:
    if not which("systemd-analyze"):
        out("SKIP unit check: systemd-analyze not installed")
        return 0
    failed = 0
    with tempfile.TemporaryDirectory() as tmp:
        for unit in units:
            copy = Path(tmp, unit.name)
            copy.write_text(substitute_missing_executables(unit.read_text()))
            res = run(["systemd-analyze", "verify", str(copy)], capture_output=True, text=True)
            msg = (res.stdout + res.stderr).strip()
            if res.returncode != 0 or msg:
                failed += 1
                out(f"FAIL {unit}: {msg}")
            else:
                out(f"ok   {unit}")
    return 1 if failed else 0


def main() -> int:
    units = sorted((REPO / "deploy").rglob("*.service"))
    return verify(units)


if __name__ == "__main__":
    sys.exit(main())
