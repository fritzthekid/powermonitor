"""Issue 02, AC2 (register parsing and scaling) and AC3 (fake bus)."""

import pytest

from powermonitor.fakebus import FakeBus
from powermonitor.ina219 import (
    CALIBRATION,
    CONFIG,
    INA219,
    REG_BUS,
    REG_CALIBRATION,
    REG_CONFIG,
    REG_CURRENT,
    REG_POWER,
    REG_SHUNT,
    Raw,
    scale,
    to_signed16,
)


# --- AC2: two's complement ------------------------------------------------------------------
@pytest.mark.parametrize(
    "raw, value",
    [(0xFFFF, -1), (0x8000, -32768), (0x7FFF, 32767), (0x0000, 0), (0x0001, 1), (0xFF38, -200)],
)
def test_ac2_twos_complement(raw, value):
    assert to_signed16(raw) == value


def test_ac2_twos_complement_fixes_vendor_65535_bug():
    # vendor: 0xFFFF - 65535 = 0 (wrong), correct is -1
    assert to_signed16(0xFFFF) == -1


@pytest.mark.parametrize("bad", [-1, 0x10000])
def test_ac2_twos_complement_rejects_non_16_bit(bad):
    with pytest.raises(ValueError):
        to_signed16(bad)


# --- AC2: unit scaling with fixed register values ---------------------------------------------
def raw(shunt=0, bus=0, current=0, power=0, cal=CALIBRATION):
    return Raw(shunt, bus, current, power, cal)


def test_ac2_shunt_lsb_10uV():
    assert scale(raw(shunt=218)).shunt_mv == pytest.approx(2.18)
    assert scale(raw(shunt=0xFFFF - 202)).shunt_mv == pytest.approx(-2.03)  # -203 * 10 µV


def test_ac2_bus_lsb_4mV_after_shift_3():
    # 8.392 V = 2098 * 4 mV -> register 2098 << 3 = 0x4190, low bits are status flags
    assert scale(raw(bus=2098 << 3)).bus_v == pytest.approx(8.392)
    assert scale(raw(bus=(2098 << 3) | 0b011)).bus_v == pytest.approx(8.392)


def test_ac2_bus_overflow_flag():
    assert scale(raw(bus=0x0001)).overflow is True
    assert scale(raw(bus=0x0002)).overflow is False


def test_ac2_current_lsb_0_1mA():
    assert scale(raw(current=218)).current_ma == pytest.approx(21.8)
    assert scale(raw(current=0x10000 - 203)).current_ma == pytest.approx(-20.3)


def test_ac2_power_lsb_2mW():
    assert scale(raw(power=75)).power_w == pytest.approx(0.150)


def test_ac2_config_register_matches_vendor_setup():
    assert CONFIG == 0x3EEF
    assert CALIBRATION == 4096


# --- AC3: fake bus, reader without hardware ---------------------------------------------------
def bus_with(**regs):
    names = {"shunt": REG_SHUNT, "bus": REG_BUS, "current": REG_CURRENT, "power": REG_POWER}
    b = FakeBus({REG_CALIBRATION: CALIBRATION})
    for k, v in regs.items():
        b.regs[names[k]] = v
    return b


def test_ac3_reader_reads_and_scales_from_fake_bus():
    b = bus_with(shunt=218, bus=2098 << 3, current=218, power=91)
    s = INA219(b).read()
    assert (s.bus_v, s.shunt_mv, s.current_ma, s.power_w) == pytest.approx((8.392, 2.18, 21.8, 0.182))
    assert s.raw.cal == CALIBRATION


def test_ac3_configure_writes_vendor_values():
    b = FakeBus()
    INA219(b).configure()
    assert b.writes == [(REG_CALIBRATION, CALIBRATION), (REG_CONFIG, CONFIG)]


def test_ac3_lost_calibration_is_recorded_and_rewritten():
    b = bus_with(current=0)
    b.regs[REG_CALIBRATION] = 0  # chip reset
    s = INA219(b).read()
    assert s.raw.cal == 0
    assert b.regs[REG_CALIBRATION] == CALIBRATION


def test_ac3_intact_calibration_is_not_rewritten():
    b = bus_with()
    INA219(b).read()
    assert b.writes == []


def test_ac3_read_error_propagates_as_oserror():
    b = bus_with()
    b.fail.append(REG_BUS)
    with pytest.raises(OSError):
        INA219(b).read()
    INA219(b).read()  # next read works again


def test_ac3_wrong_address_fails_like_hardware():
    with pytest.raises(OSError):
        INA219(FakeBus(), addr=0x40).read()


# --- follow-up: shunt correction (factor 10, docs/HAT-MEASUREMENTS.md) ---------------------------
def test_shunt_default_is_vendor_scaling():
    raw = Raw(shunt=0xFF49, bus=2101 << 3, current=0xFF49, power=77, cal=CALIBRATION)  # -18.3 mA as read
    assert scale(raw).current_ma == pytest.approx(-18.3)


def test_shunt_0_01_ohm_scales_current_and_power_by_10_not_voltages():
    raw = Raw(shunt=0xFF49, bus=2101 << 3, current=0xFF49, power=77, cal=CALIBRATION)
    s = scale(raw, shunt_ohm=0.01)
    assert (s.current_ma, s.power_w) == pytest.approx((-183.0, 1.54))
    assert (s.bus_v, s.shunt_mv) == pytest.approx((8.404, -1.83))
    assert s.raw == raw


def test_shunt_reader_uses_its_shunt_and_keeps_vendor_registers():
    b = bus_with(shunt=218, bus=2098 << 3, current=218, power=91)
    assert INA219(b, shunt_ohm=0.01).read().current_ma == pytest.approx(218.0)
    INA219(b, shunt_ohm=0.01).configure()
    assert b.regs[REG_CALIBRATION] == CALIBRATION


@pytest.mark.parametrize("bad", [0, -0.1])
def test_shunt_must_be_positive(bad):
    with pytest.raises(ValueError):
        scale(Raw(0, 0, 0, 0, CALIBRATION), shunt_ohm=bad)
