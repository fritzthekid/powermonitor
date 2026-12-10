"""Real I2C bus on aletheia (Debian package python3-smbus). Hardware part; verified only by use."""


def open_bus(number: int = 1):
    import smbus  # imported here so tests run without it

    return smbus.SMBus(number)
