"""BLE adapter for tiwaz: feeds bleak scan results into powermonitor.ble.Monitor.

Run: python -m powermonitor.adapters.ble_scan --log FILE
Hardware part; only verified by use on tiwaz (no unit tests).
"""

import argparse
import asyncio
import sys
import time
from datetime import datetime

from powermonitor.ble import DEFAULT_ADDR, DEFAULT_GAP, Monitor, format_event, is_target, parse_adv


async def run(addr, gap, out):
    from bleak import BleakScanner  # imported here so tests run without bleak

    mon = Monitor(gap=gap)

    def emit(lines):
        for line in lines:
            out.write(line + "\n")
        out.flush()

    def cb(dev, adv):
        if not is_target(dev.address, addr):
            return
        parsed = parse_adv(adv.manufacturer_data)
        if parsed is None:
            return
        emit(mon.feed(time.monotonic(), datetime.now().astimezone(), *parsed))

    emit([format_event("START", datetime.now().astimezone(), adresse=addr, gap_s=gap)])
    async with BleakScanner(cb):
        while True:
            await asyncio.sleep(1)
            emit(mon.tick(time.monotonic(), datetime.now().astimezone()))


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--addr", default=DEFAULT_ADDR)
    ap.add_argument("--gap", type=float, default=DEFAULT_GAP)
    ap.add_argument("--log", help="log file (append); stdout if omitted")
    a = ap.parse_args()
    out = open(a.log, "a", buffering=1) if a.log else sys.stdout
    try:
        asyncio.run(run(a.addr, a.gap, out))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
