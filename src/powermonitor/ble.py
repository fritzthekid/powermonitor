"""powermonitor BLE logger, pure logic: the Nano's BLE advertising (voltage, counter).

Packet format (manufacturer data, company id 0xFFFF): mV (uint16 LE), seq (uint16 LE).
An outage is: GAP seconds without a new seq. The logic (Monitor, parse_adv,
format_event) is hardware-free and tested in tests/test_ble.py. The bleak scanner is in
adapters/ble_scan.py.

The log format (event kinds and keys) is legacy German and kept stable on purpose,
because existing logs use it: START, MESSUNG (measurement), AUSFALL (outage),
WIEDER_DA (back), NEUSTART (Nano restart). Renaming needs an explicit decision.
"""

import struct
from datetime import datetime

COMPANY_ID = 0xFFFF
DEFAULT_ADDR = "94:8A:4A:F1:28:39"
DEFAULT_GAP = 8.0  # seconds without a new seq until AUSFALL
MV_STEP = 20  # change in mV from which a measurement is logged
MV_EVERY = 60.0  # log a measurement at least this often (seconds)


def parse_adv(manufacturer_data):
    """Return (mv, seq), or None if the packet is not from our Nano."""
    if not manufacturer_data:
        return None
    d = manufacturer_data.get(COMPANY_ID)
    if d is None or len(d) < 4:
        return None
    mv, seq = struct.unpack("<HH", bytes(d[:4]))
    return mv, seq


def is_target(address, target):
    return bool(address) and address.upper() == target.upper()


TIME_FMT = "%Y-%m-%d %H:%M:%S"


def fmt_time(wall):
    return wall.strftime(TIME_FMT)


def format_event(kind, wall, **kv):
    """One line: 'YYYY-MM-DD hh:mm:ss KIND key=value ...' (times inside quotes)."""
    parts = [fmt_time(wall), kind]
    for k, v in kv.items():
        parts.append(f'{k}="{fmt_time(v)}"' if isinstance(v, datetime) else f"{k}={v}")
    return " ".join(parts)


def _is_wrap(last_seq, seq):
    """65535 -> 0 is normal (uint16 overflow), not a restart."""
    return last_seq >= 0xFFF0 and seq <= 0x000F


class Monitor:
    """State machine. Times: now = monotonic seconds, wall = datetime."""

    def __init__(self, gap=DEFAULT_GAP, mv_step=MV_STEP, mv_every=MV_EVERY):
        self.gap = gap
        self.mv_step = mv_step
        self.mv_every = mv_every
        self.last_seq = None
        self.last_now = None
        self.last_wall = None
        self.down = False
        self.down_since_wall = None
        self.logged_mv = None
        self.logged_now = None

    def feed(self, now, wall, mv, seq):
        """Process one packet. Returns a list of lines."""
        out = []
        if self.last_seq is not None and seq == self.last_seq:
            return out  # duplicate
        restart = self.last_seq is not None and seq < self.last_seq and not _is_wrap(self.last_seq, seq)
        if self.down:
            duration = (wall - self.down_since_wall).total_seconds()
            out.append(
                format_event("WIEDER_DA", wall, ausfall_seit=self.down_since_wall, dauer_s=round(duration))
            )
            self.down = False
            self.down_since_wall = None
        if restart:
            out.append(format_event("NEUSTART", wall, seq=seq, vorher=self.last_seq))
        self.last_seq, self.last_now, self.last_wall = seq, now, wall
        first = self.logged_mv is None
        if (
            first
            or restart
            or abs(mv - self.logged_mv) >= self.mv_step
            or now - self.logged_now >= self.mv_every
        ):
            out.append(format_event("MESSUNG", wall, mv=mv, seq=seq))
            self.logged_mv, self.logged_now = mv, now
        return out

    def tick(self, now, wall):
        """Call regularly. Reports AUSFALL exactly once."""
        if self.down or self.last_now is None:
            return []
        if now - self.last_now > self.gap:
            self.down = True
            self.down_since_wall = self.last_wall
            return [format_event("AUSFALL", wall, letzte_meldung=self.last_wall, seq=self.last_seq)]
        return []
