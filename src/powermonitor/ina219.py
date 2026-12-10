"""INA219 on the Waveshare UPS HAT: register setup, parsing and scaling.

Pure parsing (`to_signed16`, `scale`) plus a small reader that works with any object offering the
smbus methods `read_i2c_block_data(addr, reg, 2)` and `write_i2c_block_data(addr, reg, [msb, lsb])`:
the real bus (adapters/i2c.py) or FakeBus (fakebus.py) in tests.

Register setup is the same as the vendor script (vendor/waveshare/INA219.py, "32V_2A"):
calibration 4096 for a 0.1 Ω shunt (schematic R1 = 0.1 Ω), current LSB 0.1 mA, power LSB 2 mW,
config 0x3EEF (32 V range, gain /8 = ±320 mV, 12 bit × 32 samples, continuous).
Differences from the vendor script: two's complement uses 65536 (vendor: 65535),
and the raw registers are kept so that calibration or shunt problems are visible in the data.

Shunt correction: the registers stay as the vendor sets them (scaled for 0.1 Ω). If the real shunt differs,
`shunt_ohm` rescales current and power in software (factor 0.1 / shunt_ohm). The shunt voltage is physical
and is not rescaled. aletheia's HAT reads 10× too low, so it uses 0.01 Ω (docs/HAT-MEASUREMENTS.md).
"""

from __future__ import annotations

from dataclasses import dataclass

DEFAULT_ADDR = 0x42

REG_CONFIG = 0x00
REG_SHUNT = 0x01
REG_BUS = 0x02
REG_POWER = 0x03
REG_CURRENT = 0x04
REG_CALIBRATION = 0x05

CALIBRATION = 4096
CONFIG = (0x01 << 13) | (0x03 << 11) | (0x0D << 7) | (0x0D << 3) | 0x07  # = 0x3EEF

SHUNT_LSB_MV = 0.01  # 10 µV
BUS_LSB_V = 0.004  # 4 mV, after >> 3
CURRENT_LSB_MA = 0.1
POWER_LSB_W = 0.002
VENDOR_SHUNT_OHM = 0.1  # what CALIBRATION is computed for


def to_signed16(value: int) -> int:
    """Two's complement of a 16-bit register value."""
    if not 0 <= value <= 0xFFFF:
        raise ValueError(f"not a 16-bit value: {value!r}")
    return value - 0x10000 if value & 0x8000 else value


@dataclass(frozen=True)
class Raw:
    """Register contents as read. `cal` is the calibration register read *before* it is rewritten."""

    shunt: int
    bus: int
    current: int
    power: int
    cal: int


@dataclass(frozen=True)
class Sample:
    bus_v: float
    shunt_mv: float
    current_ma: float
    power_w: float
    overflow: bool
    raw: Raw


def scale(raw: Raw, shunt_ohm: float = VENDOR_SHUNT_OHM) -> Sample:
    if shunt_ohm <= 0:
        raise ValueError(f"shunt_ohm must be > 0: {shunt_ohm!r}")
    f = VENDOR_SHUNT_OHM / shunt_ohm
    return Sample(
        bus_v=(raw.bus >> 3) * BUS_LSB_V,
        shunt_mv=to_signed16(raw.shunt) * SHUNT_LSB_MV,
        current_ma=to_signed16(raw.current) * CURRENT_LSB_MA * f,
        power_w=raw.power * POWER_LSB_W * f,  # power register is unsigned
        overflow=bool(raw.bus & 0x1),
        raw=raw,
    )


class INA219:
    def __init__(self, bus, addr: int = DEFAULT_ADDR, shunt_ohm: float = VENDOR_SHUNT_OHM):
        self.bus = bus
        self.addr = addr
        self.shunt_ohm = shunt_ohm

    def _read(self, reg: int) -> int:
        msb, lsb = self.bus.read_i2c_block_data(self.addr, reg, 2)
        return (msb << 8) | lsb

    def _write(self, reg: int, value: int) -> None:
        self.bus.write_i2c_block_data(self.addr, reg, [(value >> 8) & 0xFF, value & 0xFF])

    def configure(self) -> None:
        """Same values the vendor script writes at start. Not a calibration change."""
        self._write(REG_CALIBRATION, CALIBRATION)
        self._write(REG_CONFIG, CONFIG)

    def read_raw(self) -> Raw:
        """One sample. The calibration register is read back first (it is 0 after a chip reset),
        then rewritten, as the vendor script does, so current and power are always scaled."""
        cal = self._read(REG_CALIBRATION)
        if cal != CALIBRATION:
            self.configure()
        return Raw(
            shunt=self._read(REG_SHUNT),
            bus=self._read(REG_BUS),
            current=self._read(REG_CURRENT),
            power=self._read(REG_POWER),
            cal=cal,
        )

    def read(self) -> Sample:
        return scale(self.read_raw(), self.shunt_ohm)
