"""Roaming for the Wi-Fi watchdog (issue #9 AC4): move to a clearly better access point while connected.

NetworkManager picks an access point when it activates a profile and then sticks to it, however weak it
gets, as long as the link holds. Here, every `check_s` while connected, the current signal is read from NM's
cached list (no radio scan). Only when it is below `below` the caller does a real scan. If a candidate
access point of a known network is at least `margin` stronger on `confirm_n` checks in a row (the same one),
it is time to roam; then not again for `gap_s`. Margin, confirmation and gap keep two similar access points
from causing flapping.

Signals are NM's percentages (0-100). Pure: time and scan results are passed in.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass
class RoamSettings:
    check_s: float = 120.0  # 0 = no roaming
    below: int = 50  # only roam away from an access point weaker than this (percent)
    margin: int = 20  # the other one must be at least this much stronger (percentage points)
    confirm_n: int = 2  # on this many checks in a row
    gap_s: float = 600.0  # at most one roam per this time

    def problems(self) -> list[str]:
        out = []
        if self.check_s < 0 or self.gap_s < 0:
            out.append("roam_check_s and roam_gap_s must be >= 0")
        if not 0 <= self.below <= 100 or not 0 < self.margin <= 100:
            out.append("roam_below must be 0..100 and roam_margin 1..100")
        if self.confirm_n < 1:
            out.append("roam_confirm_n must be >= 1")
        return out


class Roam:
    def __init__(self, s: RoamSettings):
        self.s = s
        self.last_check: float | None = None
        self.last_roam: float | None = None
        self.target: str | None = None  # BSSID that was better on the last check(s)
        self.streak = 0

    def due(self, mono: float, connected: bool) -> bool:
        if not connected:
            self.target, self.streak = None, 0
            return False
        return self.s.check_s > 0 and (self.last_check is None or mono - self.last_check >= self.s.check_s)

    def weak(self, current_signal: int | None) -> bool:
        """After the cheap check: is a real scan worth it? (unknown current = no)"""
        return current_signal is not None and current_signal < self.s.below

    def decide(self, mono: float, current: tuple[str, int] | None, best: tuple[str, int] | None) -> bool:
        """One check. current / best = (BSSID, signal) of the connected access point and of the strongest
        other candidate (None if unknown / none). True = roam to `best` now."""
        self.last_check = mono
        if (
            current is None
            or best is None
            or best[0] == current[0]
            or current[1] >= self.s.below
            or best[1] - current[1] < self.s.margin
        ):
            self.target, self.streak = None, 0
            return False
        if best[0] != self.target:
            self.target, self.streak = best[0], 0
        self.streak += 1
        if self.streak < self.s.confirm_n:
            return False
        if self.last_roam is not None and mono - self.last_roam < self.s.gap_s:
            return False
        self.last_roam, self.target, self.streak = mono, None, 0
        return True
