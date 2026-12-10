"""Local log storage for the guard (issue #5): day files as an upload buffer, plus the alive file.

- Day files `<log_dir>/YYYY-MM-DD.log` (date from the line's own timestamp). They buffer lines until the cloud
  upload has them; uploaded files older than `keep_days` are deleted, so the local log stays small.
- Event lines are fsynced at once; READING lines at most every `reading_sync_s` (SD-card wear).
- `<state_dir>/alive` holds one line, overwritten: the last HEARTBEAT, or STOP / LOW_BATTERY_SHUTDOWN.
  The next start reads it to detect an unclean end (guard.previous_run).
"""

from __future__ import annotations

import os
import re
import time
from datetime import date
from pathlib import Path

DAY_RE = re.compile(r"^(\d{4}-\d\d-\d\d)\.log$")


def day_of(line: str) -> str:
    return line[:10]


class DayLog:
    def __init__(self, log_dir: Path, reading_sync_s: float = 30.0, clock=time.monotonic, fsync=os.fsync):
        self.dir = Path(log_dir)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.reading_sync_s = reading_sync_s
        self.clock = clock
        self.fsync = fsync
        self.day: str | None = None
        self.f = None
        self.last_sync: float | None = None
        self.dirty = False

    def write(self, line: str) -> None:
        day = day_of(line)
        if day != self.day:
            self.close()
            self.f = open(self.dir / f"{day}.log", "a", encoding="ascii", errors="replace")  # noqa: SIM115
            self.day = day
        self.f.write(line + "\n")
        self.f.flush()
        self.dirty = True
        kind = line.split(maxsplit=3)[2] if line.count(" ") >= 2 else ""
        now = self.clock()
        if kind != "READING" or self.last_sync is None or now - self.last_sync >= self.reading_sync_s:
            self.sync(now)

    def sync(self, now: float | None = None) -> None:
        if self.f is not None and self.dirty:
            self.fsync(self.f.fileno())
            self.dirty = False
        self.last_sync = self.clock() if now is None else now

    def close(self) -> None:
        if self.f is not None:
            self.sync()
            self.f.close()
            self.f = None
            self.day = None


class AliveFile:
    """One line, overwritten in place and fsynced (one small write per heartbeat)."""

    def __init__(self, path: Path, fsync=os.fsync):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.fsync = fsync

    def write(self, line: str) -> None:
        with open(self.path, "w", encoding="ascii", errors="replace") as f:
            f.write(line + "\n")
            f.flush()
            self.fsync(f.fileno())

    def read(self) -> str:
        try:
            return self.path.read_text(encoding="ascii", errors="replace").strip()
        except FileNotFoundError:
            return ""


def day_files(log_dir: Path) -> dict[str, int]:
    """name -> size of the day files in log_dir."""
    out = {}
    for p in Path(log_dir).glob("*.log"):
        if DAY_RE.match(p.name):
            out[p.name] = p.stat().st_size
    return out


def prune_candidates(
    files: dict[str, int], uploaded: dict[str, int], today: date, keep_days: int
) -> list[str]:
    """Day files older than keep_days whose current size has been uploaded completely."""
    out = []
    for name, size in sorted(files.items()):
        d = date.fromisoformat(DAY_RE.match(name).group(1))
        if (today - d).days > keep_days and uploaded.get(name) == size:
            out.append(name)
    return out
