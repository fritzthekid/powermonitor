"""Fake I2C bus with the smbus methods INA219 uses, so every test runs without hardware."""

from __future__ import annotations


class FakeBus:
    """Registers per (addr, reg) as 16-bit values. `fail` holds reg numbers whose next read raises
    OSError (consumed one per read); `fail_all` makes every access raise."""

    def __init__(self, registers: dict[int, int] | None = None, addr: int = 0x42):
        self.addr = addr
        self.regs: dict[int, int] = dict(registers or {})
        self.writes: list[tuple[int, int]] = []
        self.fail: list[int] = []
        self.fail_all = False

    def _check(self, addr: int) -> None:
        if self.fail_all:
            raise OSError(121, "Remote I/O error")
        if addr != self.addr:
            raise OSError(6, "No such device or address")

    def read_i2c_block_data(self, addr: int, reg: int, length: int) -> list[int]:
        self._check(addr)
        if reg in self.fail:
            self.fail.remove(reg)
            raise OSError(121, "Remote I/O error")
        assert length == 2
        v = self.regs.get(reg, 0)
        return [(v >> 8) & 0xFF, v & 0xFF]

    def write_i2c_block_data(self, addr: int, reg: int, data: list[int]) -> None:
        self._check(addr)
        value = (data[0] << 8) | data[1]
        self.regs[reg] = value
        self.writes.append((reg, value))
